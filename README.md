# openai-audit-proxy

Implements an OpenAI-compatible proxy server that:
- Proxies `/proxy/openai/v1/chat/completions` to OpenAI with SSE passthrough.
- Emits `rem.chunk` per SSE frame + final `rem.manifest`.
- Logs an append-only **signed JSONL chain** (Ed25519, prev_hash linked).
- Provides `repro/inference_replay.py` for deterministic replays.
- Exports `audit_pack.zip` via `/admin/export`.

**How to run**

**Create OpenAI API Key file**

nano keys/OPENAI_API_KEY.pem

**Run the docker compose file**

./docker-compose.sh

**Run and test for non-streaming**

./non-streaming.sh

**Run and test for streaming**

./streaming.sh

**Example calls**: see `docs/README.md` and `tests/` scripts.
