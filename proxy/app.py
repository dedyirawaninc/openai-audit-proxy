import os, json, uuid, datetime, asyncio
from typing import AsyncIterator, Dict, Any, List
import httpx
from fastapi import FastAPI, Request, Response, Header, HTTPException
from fastapi.responses import StreamingResponse, JSONResponse, FileResponse
from .audit import canonical_json, sha256_hex, append_line, top_hash
from .signer import ensure_keypair, load_signer
from .sse import sse_event, frame_sha256

OPENAI_BASE = os.getenv("OPENAI_API_BASE", "https://api.openai.com/v1")
AUDIT_LOG_PATH = os.getenv("AUDIT_LOG_PATH", "./audit/audit.log.jsonl")

app = FastAPI(title="OpenAI Proxy with Signed Audit Chain")

@app.get("/healthz")
async def healthz():
    return {"ok": True, "top_hash": top_hash()}

def now_iso():
    return datetime.datetime.utcnow().replace(tzinfo=datetime.timezone.utc).isoformat()

async def forward_non_stream(client: httpx.AsyncClient, path: str, headers: Dict[str, str], body: dict):
    url = f"{OPENAI_BASE}{path}"
    r = await client.post(url, headers=headers, json=body, timeout=None)
    r.raise_for_status()
    return r

@app.post("/proxy/openai/v1/chat/completions")
async def proxy_chat_completions(
    request: Request,
    authorization: str | None = Header(default=None),
):
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Missing Authorization: Bearer <OPENAI_API_KEY>")

    # Read and forward the JSON body as-is (BYO-Key)
    body = await request.json()
    stream = bool(body.get("stream", False))
    input_hash = sha256_hex(canonical_json(body).encode("utf-8"))
    request_id = str(uuid.uuid4())
    prev = top_hash()
    ts = now_iso()

    # Strip any local-only fields (none by default), ensure seed/temperature if not provided
    body.setdefault("temperature", 0)
    # OpenAI supports seed for determinism (optional); include one if missing
    body.setdefault("seed", 12345)

    # Upstream headers
    fwd_headers = {
        "Authorization": authorization,
        "Content-Type": "application/json",
    }

    async with httpx.AsyncClient(timeout=None) as client:
        url = f"{OPENAI_BASE}/chat/completions"
        if not stream:
            # Non-streaming: just forward and log
            upstream = await client.post(url, headers=fwd_headers, json=body)
            # Bubble errors to client with same status & body
            if upstream.status_code >= 400:
                return Response(upstream.content, status_code=upstream.status_code, media_type=upstream.headers.get("content-type","application/json"))
            data = upstream.json()
            # Extract output text deterministically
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
            # Return upstream JSON to client
            return JSONResponse(content=data, status_code=upstream.status_code)
        else:
            # Streaming: pass through frames, compute per-frame and final hashes, inject rem.* events
            async def event_generator() -> AsyncIterator[bytes]:
                nonlocal input_hash, request_id, prev, ts
                output_accum = []
                final_hash = None
                frame_index = 0
                async with client.stream("POST", url, headers=fwd_headers, json=body) as r:
                    # Stream headers to client
                    if r.status_code >= 400:
                        # pass through error
                        body_bytes = await r.aread()
                        yield body_bytes
                        return
                    async for line in r.aiter_lines():
                        if line is None:
                            continue
                        if not line:
                            continue
                        # SSE frames are like "data: {...}" or "data: [DONE]"
                        if line.startswith("data: "):
                            payload = line[len("data: "):]
                            if payload.strip() == "[DONE]":
                                # Inject manifest BEFORE forwarding [DONE]
                                output_text = "".join(output_accum)
                                final_hash = sha256_hex(output_text.encode("utf-8"))
                                _, signer_id = load_signer()
                                manifest_obj = {
                                    "final_sha256": final_hash,
                                    "signer_id": signer_id,
                                    "request_id": request_id,
                                }
                                yield sse_event("rem.manifest", json.dumps(manifest_obj, separators=(",", ":")))
                                # Forward original [DONE]
                                yield (line + "\n").encode("utf-8")
                                # Log after stream ends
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
                            # Normal data frame
                            # Hash the JSON payload string (as-is)
                            per_hash = frame_sha256(payload)
                            # Forward original frame
                            yield (line + "\n\n").encode("utf-8")
                            # Emit rem.chunk
                            meta = {"n": frame_index, "sha256": per_hash}
                            yield sse_event("rem.chunk", json.dumps(meta, separators=(",", ":")))
                            frame_index += 1
                            # Try to extract delta content for final hash
                            try:
                                obj = json.loads(payload)
                                for ch in obj.get("choices", []):
                                    delta = ch.get("delta") or {}
                                    if "content" in delta and delta["content"]:
                                        output_accum.append(delta["content"])
                            except Exception:
                                pass
                        else:
                            # Forward other lines unchanged
                            yield (line + "\n").encode("utf-8")

            return StreamingResponse(event_generator(), media_type="text/event-stream")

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
    from .audit import canonical_json
    _, signer_id = load_signer()
    man = {
        "export_ts": datetime.datetime.utcnow().replace(tzinfo=datetime.timezone.utc).isoformat(),
        "signer_id": signer_id,
        "audit_files": sorted(files),
        "top_hash": top_hash(),
    }
    man_json = canonical_json(man).encode("utf-8")
    # Sign MANIFEST by hashing then signing hash
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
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
