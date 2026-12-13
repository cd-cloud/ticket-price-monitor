from __future__ import annotations

import json
from typing import Any

from domain.sanitization import sanitize_payload_urls, sanitize_sensitive_text


def _safe_export_payload(value: Any) -> str:
    try:
        decoded = json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        decoded = value
    return json.dumps(sanitize_payload_urls(decoded), ensure_ascii=False)


def _sanitize_stored_row(row: dict[str, Any]) -> dict[str, Any]:
    item = dict(row)
    for field in ("notes", "raw_payload"):
        if field in item and item[field] is not None:
            item[field] = _safe_export_payload(item[field])
    return item


def _safe_text(value: Any) -> Any:
    return sanitize_sensitive_text(value) if isinstance(value, str) else value


