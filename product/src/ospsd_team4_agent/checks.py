"""Output check: redact URLs, email addresses and token-shaped strings (#148)."""

import re

REMOVED = "[removed]"

_URL = re.compile(
    r"""(?ix)
    (?: https?:// | \bwww\. ) [^\s<>"')\]]+
    | \b(?:[a-z0-9-]+\.)+[a-z]{2,}/[^\s<>"')\]]*
    """
)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")

# A base64-like run must mix upper case, lower case and digits, so words,
# hyphenated titles and lower-case file paths stay. UUIDs (36) and Trello IDs
# (24) are too short.
_BASE64 = (
    r"(?<![A-Za-z0-9+/_=-])(?=[A-Za-z0-9+/_-]*[a-z])(?=[A-Za-z0-9+/_-]*[A-Z])"
    r"(?=[A-Za-z0-9+/_-]*\d)"
    r"[A-Za-z0-9+/_-]{40,}={0,2}"
)
_TOKENS = [
    # "Bearer" must be followed by a credential-looking value with a digit.
    re.compile(
        r"\bBearer\s+(?=[A-Za-z0-9._~+/=-]*\d)[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE
    ),
    re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]*"),
    re.compile(r"\bfd_(?:at|rt)_[A-Za-z0-9_-]{16,}(?![A-Za-z0-9_-])"),
    re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{16,}"),
    re.compile(
        r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{30,}|xox[abprs]-[\w-]{10,})"
    ),
    re.compile(r"AIza[0-9A-Za-z_-]{30,}"),
    re.compile(_BASE64),
    re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{32,}(?![0-9A-Za-z])"),
]


def redact(text: str) -> tuple[str, dict[str, int]]:
    """Replace each match with `[removed]` and count matches per kind."""
    counts = {"url": 0, "email": 0, "token": 0}
    text, counts["url"] = _URL.subn(REMOVED, text)
    text, counts["email"] = _EMAIL.subn(REMOVED, text)
    for pattern in _TOKENS:
        text, found = pattern.subn(REMOVED, text)
        counts["token"] += found
    return text, counts
