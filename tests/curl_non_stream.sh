#!/usr/bin/env bash
set -euo pipefail
: "${OPENAI_API_KEY:?Set OPENAI_API_KEY}"
curl -s http://localhost:8080/proxy/openai/v1/chat/completions   -H "Content-Type: application/json"   -H "Authorization: Bearer ${OPENAI_API_KEY}"   -d '{"model":"gpt-4o-mini","messages":[{"role":"user","content":"Write a haiku about the sea"}]}' | jq .
