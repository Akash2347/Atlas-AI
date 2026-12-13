"""Shared HTTP headers for every request made by an Ollama client."""
import json
from urllib.parse import urlsplit


def client_options(host):
    from config import OLLAMA_HTTP_HEADERS
    try:
        configured = json.loads(OLLAMA_HTTP_HEADERS)
    except (TypeError, ValueError) as exc:
        raise ValueError("OLLAMA_HTTP_HEADERS must be a JSON object of string header names and values") from exc
    if not isinstance(configured, dict) or any(not isinstance(k, str) or not k or not isinstance(v, str) for k, v in configured.items()):
        raise ValueError("OLLAMA_HTTP_HEADERS must be a JSON object of string header names and values")
    headers = {key.lower(): value for key, value in configured.items()}
    hostname = (urlsplit(host).hostname or "").lower()
    if hostname.endswith((".ngrok-free.app", ".ngrok-free.dev", ".ngrok.app", ".ngrok.dev", ".ngrok.io")):
        headers.setdefault("ngrok-skip-browser-warning", "true")
    return {"headers": headers} if headers else {}
