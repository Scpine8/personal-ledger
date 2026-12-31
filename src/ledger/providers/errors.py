from __future__ import annotations

import json
import re
from typing import Any

_JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)
_CODE_MESSAGE = re.compile(
    r"\b([A-Z][A-Z0-9_]{2,})\s*:\s*(.+)$",
    re.DOTALL,
)


class ProviderError(Exception):
    """A provider failure reduced to Plaid-style error_code and error_message."""

    def __init__(self, error_code: str = "", error_message: str = "") -> None:
        self.error_code = error_code.strip()
        self.error_message = error_message.strip()
        super().__init__(self.summary())

    def summary(self) -> str:
        if self.error_code and self.error_message:
            return f"{self.error_code}: {self.error_message}"
        return self.error_code or self.error_message or "Sync failed"


def parse_error_fields(value: Any) -> tuple[str, str]:
    payload = _as_mapping(value)
    if payload is None:
        return "", ""
    nested = payload.get("error")
    source = nested if isinstance(nested, dict) else payload
    code = str(source.get("error_code") or "").strip()
    message = str(source.get("error_message") or "").strip()
    return code, message


def provider_error_from_exception(exc: BaseException) -> ProviderError:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ProviderError):
            return current
        code, message = parse_error_fields(getattr(current, "body", None))
        if code or message:
            return ProviderError(code, message or str(current))
        code, message = parse_error_fields(str(current))
        if code or message:
            return ProviderError(code, message)
        current = current.__cause__ or current.__context__

    text = str(exc).strip()
    match = _CODE_MESSAGE.search(text.splitlines()[0] if text else "")
    if match:
        return ProviderError(match.group(1), match.group(2).strip())
    return ProviderError("", text or "Sync failed")


def _as_mapping(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    candidates = [text]
    match = _JSON_OBJECT.search(text)
    if match and match.group(0) != text:
        candidates.append(match.group(0))
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None
