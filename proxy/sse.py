# Helpers for SSE formatting and hashing of per-frame payloads
import json, hashlib

def sse_event(event: str=None, data: str=None) -> bytes:
    lines = []
    if event:
        lines.append(f"event: {event}\n")
    if data is not None:
        # SSE allows multi-line data; we keep it single line
        for line in str(data).splitlines() or [""]:
            lines.append(f"data: {line}\n")
    lines.append("\n")
    return "".join(lines).encode("utf-8")

def frame_sha256(payload_str: str) -> str:
    # Hash the exact payload string after "data: " (no trailing newline)
    h = hashlib.sha256()
    h.update(payload_str.encode("utf-8"))
    return h.hexdigest()
