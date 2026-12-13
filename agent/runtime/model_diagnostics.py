"""Private exact request evidence; operational logs contain hashes and timings only."""
import hashlib
import json
import logging
import os
from pathlib import Path
from uuid import uuid4


def capture_request(request, *, request_id=None, call_kind=None):
    encoded = json.dumps(request, ensure_ascii=False, sort_keys=True, default=str)
    digest = hashlib.sha256(encoded.encode()).hexdigest()
    if os.getenv("ATLAS_DEBUG_ERRORS") == "1":
        from config import DB_PATH
        try:
            directory = Path(DB_PATH).parent / "model_requests"
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / (uuid4().hex + ".json")
            temporary = target.with_suffix(".tmp")
            temporary.write_text(json.dumps({"request_id": request_id, "call_kind": call_kind,
                "request_fingerprint": digest, "request": request}, ensure_ascii=False, default=str), encoding="utf8")
            temporary.replace(target)
        except OSError as exc:
            logging.getLogger("atlas.performance").warning("model_request_evidence_unavailable error_type=%s", type(exc).__name__)
    return digest


def capture_output(fingerprint, content, *, request_id=None, complete=False, failure=None):
    if os.getenv("ATLAS_DEBUG_ERRORS") != "1":
        return
    from config import DB_PATH
    try:
        directory = Path(DB_PATH).parent / "model_outputs"
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / (uuid4().hex + ".json")
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps({"request_id": request_id, "request_fingerprint": fingerprint,
            "complete": complete, "content": content, "failure": failure}, ensure_ascii=False), encoding="utf8")
        temporary.replace(target)
    except OSError as exc:
        logging.getLogger("atlas.performance").warning("model_output_evidence_unavailable error_type=%s", type(exc).__name__)
