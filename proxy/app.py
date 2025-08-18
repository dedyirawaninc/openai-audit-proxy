import os, json, uuid, datetime, asyncio, hashlib
from typing import AsyncIterator, Dict, Any, List
import httpx
from fastapi import FastAPI, Request, Response, Header, HTTPException
from fastapi.responses import StreamingResponse, JSONResponse, FileResponse
from .audit import canonical_json, sha256_hex, append_line, top_hash
from .signer import load_signer
from .sse import sse_event, frame_sha256

OPENAI_BASE = os.getenv("OPENAI_API_BASE", "https://api.openai.com/v1")
AUDIT_LOG_PATH = os.getenv("AUDIT_LOG_PATH", "./audit/audit.log.jsonl")

app = FastAPI(title="OpenAI Proxy with Signed Audit Chain")

@app.get("/healthz")
async def healthz():
    return {"ok": True, "top_hash": top_hash()}

def now_iso():
    return datetime.datetime.utcnow().replace(tzinfo=datetime.timezone.utc).isoformat()

@app.post("/proxy/openai/v1/chat/completions")
async def proxy_chat_completions(
    request: Request,
    authorization: str | None = Header(default=None),
):
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Missing Authorization: Bearer <OPENAI_API_KEY>")

    body = await request.json()
    stream = bool(body.get("stream", False))
    input_hash = sha256_hex(canonical_json(body).encode("utf-8"))
    request_id = str(uuid.uuid4())
    prev = top_hash()
    ts = now_iso()

    # Deterministic defaults if not provided
    body.setdefault("temperature", 0)
    body.setdefault("seed", 12345)

    fwd_headers = {
        "Authorization": authorization,
        "Content-Type": "application/json",
    }
    url = f"{OPENAI_BASE}/chat/completions"

    if not stream:
        # Non-streaming path: use a short-lived client here
        async with httpx.AsyncClient(timeout=None) as client:
            upstream = await client.post(url, headers=fwd_headers, json=body)
        if upstream.status_code >= 400:
            return Response(
                upstream.content,
                status_code=upstream.status_code,
                media_type=upstream.headers.get("content-type", "application/json"),
            )
        data = upstream.json()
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
        return JSONResponse(content=data, status_code=upstream.status_code)

    # Streaming path: create the client *inside* the generator so it's alive while streaming.
    async def event_generator() -> AsyncIterator[bytes]:
        output_accum: List[str] = []
        frame_index = 0
        async with httpx.AsyncClient(timeout=None) as client:
            async with client.stream("POST", url, headers=fwd_headers, json=body) as r:
                if r.status_code >= 400:
                    body_bytes = await r.aread()
                    yield body_bytes
                    return
                async for line in r.aiter_lines():
                    if line is None:
                        continue
                    # Preserve upstream blank lines (SSE frame delimiter)
                    if line == "":
                        yield b"\n"
                        continue
                    # Expect "data: ..." lines
                    if line.startswith("data: "):
                        payload = line[len("data: "):]
                        if payload.strip() == "[DONE]":
                            # Inject rem.manifest BEFORE forwarding [DONE]
                            output_text = "".join(output_accum)
                            final_hash = sha256_hex(output_text.encode("utf-8"))
                            _, signer_id = load_signer()
                            manifest_obj = {
                                "final_sha256": final_hash,
                                "signer_id": signer_id,
                                "request_id": request_id,
                            }
                            # emit manifest as a proper SSE event (ends with blank line)
                            yield sse_event("rem.manifest", json.dumps(manifest_obj, separators=(",", ":")))
                            # forward original [DONE] with blank-line terminator
                            yield (line + "\n\n").encode("utf-8")
                            # append audit line after stream ends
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
                            continue

                        # Normal data frame: hash raw JSON payload string
                        per_hash = frame_sha256(payload)
                        # forward original frame with blank-line terminator
                        yield (line + "\n\n").encode("utf-8")
                        # emit rem.chunk metadata event
                        meta = {"n": frame_index, "sha256": per_hash}
                        yield sse_event("rem.chunk", json.dumps(meta, separators=(",", ":")))
                        frame_index += 1

                        # accumulate delta content for final hash
                        try:
                            obj = json.loads(payload)
                            for ch in obj.get("choices", []):
                                delta = ch.get("delta") or {}
                                if "content" in delta and delta["content"]:
                                    output_accum.append(delta["content"])
                        except Exception:
                            pass
                    else:
                        # Forward non-data lines as-is (single newline)
                        yield (line + "\n").encode("utf-8")

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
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
    # Sign MANIFEST by hashing then signing hash
    sk, _ = load_signer()
    h = hashlib.sha256(man_json).hexdigest()
    sig = sk.sign(bytes.fromhex(h)).hex()

    out_path = "./audit_pack.zip"
    import zipfile
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("MANIFEST.json", man_json)
        z.writestr("MANIFEST.sig", sig)
        for f in files:
            z.write(f, arcname=f)
        for path in ("./repro/inference_replay.py", "./docs/README.md"):
            if os.path.exists(path):
                z.write(path, arcname=path)
    return FileResponse(out_path, filename="audit_pack.zip", media_type="application/zip")
