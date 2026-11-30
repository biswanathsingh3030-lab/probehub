"""Classify pasted request bodies into a category, payload metadata and content.

Pure standard-library function; no I/O.
"""

from __future__ import annotations

import base64
import json

_DEFAULT_MIME = "application/octet-stream"
_TEXTUAL_EXACT = frozenset({"application/json", "application/xml"})


def _normalize_mime(mime: str) -> str:
    base = (mime or "").replace("\x00", "").split(";", 1)[0].strip().lower()
    return base or _DEFAULT_MIME


def _is_textual(mime: str) -> bool:
    return (
        mime.startswith("text/")
        or mime in _TEXTUAL_EXACT
        or mime.endswith("+json")
        or mime.endswith("+xml")
    )


def _decode_text(body: bytes) -> str | None:
    """Return the strict UTF-8 decoding of body, or None if it is not text."""
    if b"\x00" in body:
        return None
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _is_json_container(text: str) -> bool:
    stripped = text.strip()
    if not stripped or stripped[0] not in "{[":
        return False
    try:
        parsed = json.loads(stripped)
    except (ValueError, RecursionError):
        return False
    return isinstance(parsed, (dict, list))


def classify(body: bytes, mime: str, filename: str | None) -> tuple[str, dict, str]:
    """Return (category, payload, content) for a pasted body.

    payload carries metadata only; content is the body as text (kind text/json,
    encoding utf-8) or as standard base64 (kind image/file, encoding base64).
    """
    norm_mime = _normalize_mime(mime)
    size = len(body)
    # PostgreSQL JSONB rejects NUL characters, so strip them from metadata.
    name = (filename or "").replace("\x00", "") or None

    if norm_mime.startswith("image/"):
        kind, encoding = "image", "base64"
        content = base64.b64encode(body).decode("ascii")
    else:
        text = _decode_text(body) if _is_textual(norm_mime) else None
        if text is not None:
            encoding = "utf-8"
            if _is_json_container(text):
                kind = "json"
            else:
                kind = "text"
            content = text
        else:
            kind, encoding = "file", "base64"
            content = base64.b64encode(body).decode("ascii")

    payload = {
        "kind": kind,
        "mime": norm_mime,
        "bytes": size,
        "filename": name,
        "encoding": encoding,
    }
    return "paste." + kind, payload, content
