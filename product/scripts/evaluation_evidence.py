"""Sanitize evaluation records before they reach disk."""

import json
import re
from pathlib import Path

from ospsd_team4_agent.checks import redact

_APPROVAL = re.compile(
    r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.IGNORECASE
)
_SESSION = re.compile(r"\bfd_(?:at|rt)_[A-Za-z0-9_-]+")
_BEARER = re.compile(r"(?i)\bBearer[ \t]+[A-Za-z0-9._~+/=-]+")
_PRIVATE = {
    "authorization",
    "apikey",
    "xgoogapikey",
    "accesstoken",
    "refreshtoken",
    "token",
    "password",
    "clientsecret",
    "statedburl",
    "dsn",
    "cookie",
    "setcookie",
    "sessiontoken",
    "encryptionkey",
}


def sanitize_evidence(value: object) -> object:
    if isinstance(value, str):
        value = _APPROVAL.sub("[id removed]", value)
        value = _SESSION.sub("[removed]", _BEARER.sub("[removed]", value))
        return redact(value)[0]
    if isinstance(value, dict):
        cleaned: dict[str, object] = {}
        for key, item in value.items():
            label = str(key)
            normalized = re.sub(r"[^a-z0-9]", "", label.lower())
            clean_key = str(sanitize_evidence(label))
            if normalized == "approvalid":
                cleaned[clean_key] = "[id removed]"
            elif normalized in _PRIVATE:
                cleaned[clean_key] = "[removed]"
            else:
                cleaned[clean_key] = sanitize_evidence(item)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [sanitize_evidence(item) for item in value]
    return value


def append_evidence(destination: str, record: dict[str, object]) -> None:
    with Path(destination).open("a", encoding="utf-8") as output:
        output.write(json.dumps(sanitize_evidence(record), ensure_ascii=True) + "\n")
