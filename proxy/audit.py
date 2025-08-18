# Append-only signed JSONL audit chain with atomic write and fsync
import os, json, hashlib, fcntl, io, time
from typing import Optional, Dict, Any
from .signer import ensure_keypair, load_signer

AUDIT_LOG_PATH = os.getenv("AUDIT_LOG_PATH", "./audit/audit.log.jsonl")

def canonical_json(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

def sha256_hex(data: bytes) -> str:
    h = hashlib.sha256()
    h.update(data)
    return h.hexdigest()

def _read_last_hash(fp) -> Optional[str]:
    # Read last non-empty line efficiently
    try:
        fp.seek(0, os.SEEK_END)
        pos = fp.tell()
        if pos == 0:
            return None
        # Walk back to find last line break
        block = 1024
        buf = b""
        while pos > 0:
            r = min(block, pos)
            pos -= r
            fp.seek(pos)
            chunk = fp.read(r)
            buf = chunk + buf
            if b"\n" in buf:
                lines = buf.splitlines()
                last = lines[-1] if lines[-1].strip() else lines[-2] if len(lines) > 1 else b""
                if last.strip():
                    try:
                        j = json.loads(last.decode("utf-8"))
                        return j.get("hash")
                    except Exception:
                        return None
        # File small or single line
        fp.seek(0)
        first = fp.readline()
        if first:
            try:
                j = json.loads(first.decode("utf-8"))
                return j.get("hash")
            except Exception:
                return None
    except Exception:
        return None

def append_line(entry_core: Dict[str, Any]) -> Dict[str, Any]:
    """
    entry_core: all fields EXCEPT 'hash' and 'sig' (we compute).
    Required fields per spec: ts, request_id, input_hash, output_hash, prev_hash
    We'll compute: hash, sig, signer_id (if not already given).
    """
    sk, signer_id = ensure_keypair()
    if "signer_id" not in entry_core:
        entry_core["signer_id"] = signer_id
    # Canonical without hash/sig
    canon = canonical_json(entry_core).encode("utf-8")
    h = sha256_hex(canon)
    sig = sk.sign(bytes.fromhex(h))
    line = dict(entry_core)
    line["hash"] = h
    line["sig"] = sig.hex()
    # Atomic append with lock + fsync
    os.makedirs(os.path.dirname(AUDIT_LOG_PATH), exist_ok=True)
    with open(AUDIT_LOG_PATH, "a+b", buffering=0) as fp:
        fcntl.flock(fp.fileno(), fcntl.LOCK_EX)
        # recalc prev_hash with actual last line at time of write
        last = _read_last_hash(fp)
        if entry_core.get("prev_hash") != last:
            # Update prev_hash if race
            entry_core["prev_hash"] = last
            canon = canonical_json(entry_core).encode("utf-8")
            h = sha256_hex(canon)
            sig = sk.sign(bytes.fromhex(h))
            line = dict(entry_core)
            line["hash"] = h
            line["sig"] = sig.hex()
        fp.seek(0, os.SEEK_END)
        fp.write(json.dumps(line, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        fp.write(b"\n")
        fp.flush()
        os.fsync(fp.fileno())
        fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
    return line

def top_hash() -> Optional[str]:
    try:
        with open(AUDIT_LOG_PATH, "rb") as fp:
            return _read_last_hash(fp)
    except FileNotFoundError:
        return None
