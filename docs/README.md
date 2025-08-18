# OpenAI-Compatible Proxy with Signed JSONL Audit Chain

This repo provides a minimal, production-leaning reference proxy that:
- Forwards `POST /proxy/openai/v1/chat/completions` to OpenAI using your API key.
- Streams SSE without breaking frames (passes upstream frames as-is).
- Emits per-frame `rem.chunk` events with a SHA-256 of each `data:` payload.
- Injects a `rem.manifest` event before `[DONE]` containing the final output hash and signer id.
- Writes an append-only, **signed JSONL audit chain** with `prev_hash` linkage and Ed25519 signatures.
- Exports a replay-ready **audit_pack.zip** with MANIFEST + signature, logs, docs, and a `repro/inference_replay.py` script.

> **Determinism**: The proxy defaults to `temperature=0` and `seed=12345` if they are not explicitly provided.

---

## Quickstart

```bash
git clone <this-repo>
cd openai-audit-proxy

# 1) Build & run
docker-compose up --build

# 2) In a separate shell, call the proxy (BYO OpenAI key)
export OPENAI_API_KEY=sk-...

# Non-streaming example
curl -s http://localhost:8080/proxy/openai/v1/chat/completions \
-H "Content-Type: application/json" \
-H "Authorization: Bearer $OPENAI_API_KEY" \
-d '{"model":"gpt-4o-mini","messages":[{"role":"user","content":"Write a haiku about the sea"}]}' | jq .

# Streaming example (note the extra rem.chunk and rem.manifest events)
curl -N http://localhost:8080/proxy/openai/v1/chat/completions \
-H "Content-Type: application/json" \
-H "Authorization: Bearer $OPENAI_API_KEY" \
-d '{"model":"gpt-4o-mini","stream":true,"messages":[{"role":"user","content":"Count to three"}]}'
```

Health check:
```bash
curl http://localhost:8080/healthz
```

Export an audit pack:
```bash
curl -L -o audit_pack.zip http://localhost:8080/admin/export
```

---

## Design

### Endpoints
- `POST /proxy/openai/v1/chat/completions` — forwards to OpenAI `/v1/chat/completions`.
- `GET  /admin/export` — creates and returns `audit_pack.zip` with MANIFEST, logs, repro script, docs.
- `GET  /healthz` — light health check with current `top_hash` of the chain.

### Streaming Behavior
- The proxy forwards upstream `data: ...\n\n` frames verbatim.
- After each upstream frame, it **also** emits:
  - `event: rem.chunk` with `data: {"n": <index>, "sha256": "<hash-of-payload>"}`
- When it sees `data: [DONE]`, it **first** injects:
  - `event: rem.manifest` with `data: {"final_sha256":"...","signer_id":"...","request_id":"..."}`
  - Then it forwards the original `[DONE]` frame.
- The final output hash equals `sha256(concat(all delta.content strings))` for streaming, or
  `sha256(concat(all choices[*].message.content))` for non-streaming.

**Per-frame hash input**: the **raw JSON string** after `data: ` (verbatim).

### Audit JSONL Chain

One line per request, with at least the required fields:
```json
{
  "ts": "2025-08-16T02:00:00+00:00",
  "request_id": "UUID",
  "input_hash": "sha256(canonical request body)",
  "output_hash": "sha256(final output text)",
  "prev_hash": "sha256(previous line canonical json) or null for genesis",
  "hash": "sha256(this line's canonical json excluding 'hash' and 'sig')",
  "sig": "ed25519(signature over 'hash')",
  "signer_id": "dev:<base64url public key>",
  "path": "/proxy/openai/v1/chat/completions",
  "streaming": true/false,
  "model": "gpt-..."
}
```

- Lines are written with a file lock and `fsync()` to ensure durability.
- `prev_hash` is **rebased** under the lock to the actual last hash at commit time, preventing races.

### Keys & Signing
- On first run a **dev** Ed25519 keypair is generated at `./keys/dev_ed25519_sk.pem`.
- Set `SIGNER_ID` to label the signer. In production, you’d load the private key from a KMS.

### Replay
A minimal reproduction script is included: `repro/inference_replay.py`.

```bash
python repro/inference_replay.py --jsonl audit/audit.log.jsonl --line 1 --api-key $OPENAI_API_KEY
```

It prints a JSON with `{"text": "...","sha256":"..."}`. In a production setup, you’d store the full request in each audit line for exact replay. This sample keeps the log minimal per the required fields, but still demonstrates deterministic hashing.

---

## Configuration

Environment variables:
- `OPENAI_API_BASE` (default `https://api.openai.com/v1`)
- `AUDIT_LOG_PATH` (default `./audit/audit.log.jsonl`)
- `SIGNER_ID` (default `dev`)
- `ED25519_SK_FILE` (default `./keys/dev_ed25519_sk.pem`)

---

## Docker

Builds a slim image that runs Uvicorn.

```bash
docker-compose up --build
```

---

## Example Test Commands

See `tests` folder:

- `tests/curl_non_stream.sh`
- `tests/curl_stream.sh`
- `tests/export_pack.sh`

---

## Notes

- For complete bit-for-bit replay in production, store the full request body and relevant response metadata in each audit line (additional fields are allowed).
- If you need OS portability for file locks, add a Windows path using `msvcrt`. The provided image is Linux-based.
