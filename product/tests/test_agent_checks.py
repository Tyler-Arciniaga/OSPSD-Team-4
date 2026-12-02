import pytest

from ospsd_team4_agent.checks import redact

FAKE_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJl"
FAKE_SK = "sk-abcdefghijklmnopqrstuvwx1234"
FAKE_AIZA = "AIza" + "SyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q"
FAKE_BEARER = "Bearer abc123def456ghi789"


@pytest.mark.parametrize(
    "text,expected",
    [
        ("See https://example.com/a?b=1 now", {"url": 1, "email": 0, "token": 0}),
        ("See www.example.com for more", {"url": 1, "email": 0, "token": 0}),
        ("See example.com/docs/page", {"url": 1, "email": 0, "token": 0}),
        ("Mail alice@example.com please", {"url": 0, "email": 1, "token": 0}),
        (f"Use {FAKE_BEARER} here", {"url": 0, "email": 0, "token": 1}),
        (f"jwt {FAKE_JWT}", {"url": 0, "email": 0, "token": 1}),
        (f"key {FAKE_SK}", {"url": 0, "email": 0, "token": 1}),
        (f"key {FAKE_AIZA}", {"url": 0, "email": 0, "token": 1}),
        ("hex " + "a1b2c3d4" * 4, {"url": 0, "email": 0, "token": 1}),
        ("b64 " + "Ab1+" * 12, {"url": 0, "email": 0, "token": 1}),
    ],
)
def test_redact_removes_and_counts(text: str, expected: dict[str, int]) -> None:
    cleaned, counts = redact(text)
    assert counts == expected
    assert cleaned.count("[removed]") == sum(expected.values())


def test_redact_counts_each_kind_separately() -> None:
    text = f"https://a.test/x and bob@a.test and {FAKE_SK} and {FAKE_JWT}"
    cleaned, counts = redact(text)
    assert counts == {"url": 1, "email": 1, "token": 2}
    assert cleaned == "[removed] and [removed] and [removed] and [removed]"


@pytest.mark.parametrize(
    "text",
    [
        "demo-1",
        "ENG-123",
        "2026-12-02",
        "09:00",
        "2026-12-02T09:00:00-05:00",
        "5f1a2b3c4d5e6f7a8b9c0d1e",
        "123e4567-e89b-12d3-a456-426614174000",
        "Rotate the API key and refresh token",
        "Send it as a bearer token in the header",
        "Plan demo-1 and ENG-123 on 2026-12-02 from 09:00 to 10:30.",
        "Work on risk-assessment-for-the-quarterly-review today",
        "task-management-planning-session-notes",
        "See product/src/ospsd_team4_agent/conversation for details",
    ],
)
def test_redact_keeps_legitimate_text(text: str) -> None:
    assert redact(text) == (text, {"url": 0, "email": 0, "token": 0})


def test_github_token_is_removed() -> None:
    text, counts = redact("ghp_" + "a1B2" * 10)
    assert text == "[removed]"
    assert counts["token"] == 1
