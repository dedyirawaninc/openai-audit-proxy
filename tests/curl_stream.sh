#!/usr/bin/env bash
set -euo pipefail
: "${OPENAI_API_KEY:?Set OPENAI_API_KEY}"
curl -N http://localhost:8080/proxy/openai/v1/chat/completions   -H "Content-Type: application/json"   -H "Authorization: Bearer ${OPENAI_API_KEY}"   -d '{"model":"gpt-4o-mini","stream":true,"messages":[{"role":"user","content":"Count to three"}]}'
