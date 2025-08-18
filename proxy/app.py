import os, json, uuid, datetime, hashlib
from typing import AsyncIterator, List
import httpx
from fastapi import FastAPI, Request, Response, Header, HTTPException
from fastapi.responses import StreamingResponse, JSONResponse, FileResponse

from .audit import canonical_json, sha256_hex, append_line, top_hash
from .signer import load_signer
from .sse import sse_event, frame_sha256  # expects raw joined "data:" payload string

OPENAI_BASE = os.getenv("OPENAI_API_BASE", "https://api.openai.com/v1")
AUDIT_LOG_PATH = os.getenv("AUDIT_LOG_PATH", "./audit/audit.log.jsonl")

app = FastAPI(title="OpenAI Proxy with Signed Audit Chain")

@app.get("/healthz")
async def healthz():
    return {"ok": True, "top_hash": top_hash()}

def now_iso():
    return datetime.datetime.utcnow().replace(tzinfo=datetime.timezone.utc).isoformat()

def extract_bearer(authorization: str | None) -> str:
    """
    Return the bearer token (without 'Bearer ') or raise 401 if missing/blank.
    """
    if not authorization:
        raise HTTPException(401, "Missing Authorization: Bearer <OPENAI_API_KEY>")
    parts = authorization.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(401, "Authorization must be of form: Bearer <OPENAI_API_KEY>")
    token = parts[1].strip()
    if not token:
        raise HTTPException(401, "Empty Bearer token")
    return token


@app.post("/proxy/openai/v1/chat/completions")
async def proxy_chat_completions(
    request: Request,
    authorization: str | None = Header(default=None),
):
    # Validate BYO key
    token = extract_bearer(authorization)

    # Read inbound request
    body = await request.json()
    stream = bool(body.get("stream", False))
    input_hash = sha256_hex(canonical_json(body).encode("utf-8"))
    request_id = str(uuid.uuid4())
    prev = top_hash()
    ts = now_iso()

    # Deterministic defaults if caller didn't set them
    body.setdefault("temperature", 0)
    body.setdefault("seed", 12345)

    fwd_headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    url = f"{OPENAI_BASE}/chat/completions"

    if not stream:
        # ---------- Non-streaming ----------
        async with httpx.AsyncClient(timeout=None) as client:
            upstream = await client.post(url, headers=fwd_headers, json=body)

        # Try to parse JSON; if it isn't JSON, bubble the raw response
        try:
            data = upstream.json()
        except Exception:
            return Response(
                upstream.content,
                status_code=upstream.status_code,
                media_type=upstream.headers.get("content-type", "application/json"),
            )

        # Bubble upstream error codes but keep JSON so jq can parse it
        if upstream.status_code >= 400:
            return JSONResponse(content=data, status_code=upstream.status_code)

        # Compute output hash deterministically from concatenated assistant text
        outs: List[str] = []
        for ch in data.get("choices", []):
            if "message" in ch and ch["message"].get("content"):
                outs.append(ch["message"]["content"])
        output_text = "".join(outs)
        output_hash = sha256_hex(output_text.encode("utf-8"))

        entry_core = {
            "ts": ts,
            "request_id": request_id,
            "input_hash": input_hash,
            "output_hash": output_hash,
            "prev_hash": prev,
            "path": "/proxy/openai/v1/chat/completions",
            "streaming": False,
            "model": body.get("model"),
        }
        append_line(entry_core)

        return JSONResponse(content=data, status_code=200)

    # ---------- Streaming ----------
    async def event_generator() -> AsyncIterator[bytes]:
        """
        Byte-level SSE passthrough that never breaks frames:
          - Buffer bytes until '\\n\\n' → one complete SSE event ('frame').
          - Forward each upstream frame verbatim (exact bytes, including the trailing blank line).
          - For each non-DONE frame:
              * compute rem.chunk over the joined 'data:' payload string
              * emit event: rem.chunk
              * accumulate assistant delta.content for final hash
          - On any termination (DONE seen or upstream silent close):
              * emit event: rem.manifest
              * emit final 'data: [DONE]'
              * append audit line
        """
        output_accum: List[str] = []
        frame_index = 0
        done_seen = False
        buf = bytearray()

        # Helper: parse one complete frame from buffer (returns frame bytes or None)
        def pop_frame() -> bytes | None:
            nonlocal buf
            i = buf.find(b"\n\n")
            if i == -1:
                return None
            frame = bytes(buf[: i + 2])
            del buf[: i + 2]
            return frame

        # Helper: extract joined 'data:' payload string from a frame
        def joined_payload_from_frame(frame: bytes) -> str:
            # Split by single '\n' and gather 'data:' lines; join with '\n'
            payload_lines: List[str] = []
            for ln in frame.split(b"\n"):
                if ln.startswith(b"data:"):
                    content = ln.split(b":", 1)[1]
                    if content.startswith(b" "):
                        content = content[1:]
                    payload_lines.append(content.decode("utf-8", errors="replace"))
            return "\n".join(payload_lines)

        client_timeout = httpx.Timeout(60.0, read=None)
        async with httpx.AsyncClient(timeout=client_timeout) as client:
            async with client.stream(
                "POST",
                url,
                headers={**fwd_headers, "Accept": "text/event-stream"},
                json=body,
            ) as r:
                if r.status_code >= 400:
                    body_bytes = await r.aread()
                    yield body_bytes
                    return

                try:
                    async for chunk in r.aiter_bytes():
                        if not chunk:
                            continue
                        buf.extend(chunk)

                        # Drain all complete frames
                        while True:
                            frame = pop_frame()
                            if frame is None:
                                break

                            payload_joined = joined_payload_from_frame(frame)

                            if payload_joined.strip() == "[DONE]":
                                # Don't forward DONE yet; we will emit manifest first, then DONE
                                done_seen = True
                                # Swallow the upstream DONE frame (do not forward)
                                continue

                            # Forward the original upstream frame verbatim
                            yield frame

                            # Emit rem.chunk with hash over the joined payload
                            per_hash = frame_sha256(payload_joined)
                            meta = {"n": frame_index, "sha256": per_hash}
                            yield sse_event("rem.chunk", json.dumps(meta, separators=(",", ":")))
                            frame_index += 1

                            # Accumulate assistant text for final hash
                            try:
                                if payload_joined:
                                    obj = json.loads(payload_joined)
                                    for ch in obj.get("choices", []):
                                        delta = ch.get("delta") or {}
                                        if "content" in delta and delta["content"]:
                                            output_accum.append(delta["content"])
                            except Exception:
                                # Ignore non-JSON payloads
                                pass

                finally:
                    # Flush any trailing partial frame (treat as complete by appending '\n\n')
                    if buf:
                        if not buf.endswith(b"\n\n"):
                            buf.extend(b"\n\n")
                        frame = pop_frame()
                        if frame:
                            payload_joined = joined_payload_from_frame(frame)
                            if payload_joined.strip() == "[DONE]":
                                done_seen = True
                            else:
                                # Forward last frame
                                yield frame
                                per_hash = frame_sha256(payload_joined)
                                meta = {"n": frame_index, "sha256": per_hash}
                                yield sse_event("rem.chunk", json.dumps(meta, separators=(",", ":")))
                                frame_index += 1
                                try:
                                    if payload_joined:
                                        obj = json.loads(payload_joined)
                                        for ch in obj.get("choices", []):
                                            delta = ch.get("delta") or {}
                                            if "content" in delta and delta["content"]:
                                                output_accum.append(delta["content"])
                                except Exception:
                                    pass

                    # ---- Always emit manifest BEFORE final DONE ----
                    output_text = "".join(output_accum)
                    final_hash = sha256_hex(output_text.encode("utf-8"))
                    _, signer_id = load_signer()
                    manifest_obj = {
                        "final_sha256": final_hash,
                        "signer_id": signer_id,
                        "request_id": request_id,
                    }
                    yield sse_event("rem.manifest", json.dumps(manifest_obj, separators=(",", ":")))

                    # ---- Then end the stream with DONE (even if upstream didn't send it) ----
                    yield b"data: [DONE]\n\n"

                    # Append audit entry after stream completion
                    entry_core = {
                        "ts": ts,
                        "request_id": request_id,
                        "input_hash": input_hash,
                        "output_hash": final_hash,
                        "prev_hash": prev,
                        "path": "/proxy/openai/v1/chat/completions",
                        "streaming": True,
                        "model": body.get("model"),
                    }
                    append_line(entry_core)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "Content-Type": "text/event-stream; charset=utf-8",
        },
    )


@app.get("/admin/export")
async def export_audit_pack():
    """Create audit_pack.zip with MANIFEST.json (+sig), audit/*.jsonl, repro/inference_replay.py, docs/README.md"""
    # Collect audit files
    audit_dir = "./audit"
    files = []
    if os.path.isdir(audit_dir):
        for name in os.listdir(audit_dir):
            if name.endswith(".jsonl"):
                files.append(os.path.join(audit_dir, name))

    # Prepare MANIFEST
    _, signer_id = load_signer()
    man = {
        "export_ts": datetime.datetime.utcnow().replace(tzinfo=datetime.timezone.utc).isoformat(),
        "signer_id": signer_id,
        "audit_files": sorted(files),
        "top_hash": top_hash(),
    }
    man_json = canonical_json(man).encode("utf-8")

    # Sign MANIFEST: Ed25519 over sha256(MANIFEST.json)
    sk, _ = load_signer()
    h = hashlib.sha256(man_json).hexdigest()
    sig = sk.sign(bytes.fromhex(h)).hex()

    out_path = "./audit_pack.zip"
    import zipfile
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("MANIFEST.json", man_json)
        z.writestr("MANIFEST.sig", sig)
        # Include audit logs
        for f in files:
            z.write(f, arcname=f)
        # Include repro + docs for convenience if present
        for path in ("./repro/inference_replay.py", "./docs/README.md"):
            if os.path.exists(path):
                z.write(path, arcname=path)

    return FileResponse(out_path, filename="audit_pack.zip", media_type="application/zip")
