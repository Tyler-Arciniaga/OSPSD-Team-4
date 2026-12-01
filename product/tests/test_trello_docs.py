"""The Trello OAuth documentation (#112) answers what the issue asks."""

import re
from pathlib import Path

import pytest

DOCS = Path(__file__).resolve().parents[1] / "docs"


def test_k1_the_evidence_file_answers_every_spike_question_with_the_date() -> None:
    """K1"""
    text = (DOCS / "evidence" / "trello-oauth.md").read_text(encoding="utf-8")

    assert "Date checked (documentation): 2026-11-30" in text
    assert "Date checked (live): 2026-11-30 to 2026-12-01" in text
    for letter in "abcdefgh":
        row = re.search(rf"^\| \({letter}\) \|.*$", text, re.MULTILINE)
        assert row is not None, letter
        # question | documentation | default | live check: all filled in,
        # and the live check answered
        cells = [cell.strip() for cell in row.group(0).strip("|").split("|")]
        assert len(cells) == 5 and all(cells), letter
        assert not cells[-1].startswith("pending"), letter
    assert "developer.atlassian.com/cloud/trello" in text


@pytest.mark.parametrize(
    "needle",
    [
        "OAuth 2.0",
        "/v1/connections/trello/callback",
        "TRELLO_CLIENT_ID",
        "TRELLO_CLIENT_SECRET",
        "read:board:trello",
        "write:board:trello",
        "offline_access",
    ],
)
def test_k2_deployment_has_the_trello_client_setup(needle: str) -> None:
    """K2"""
    text = (DOCS / "DEPLOYMENT.md").read_text(encoding="utf-8")
    section = text.split("### 4. Trello", 1)[1].split("### 5.", 1)[0]

    assert needle in section


def test_k2_the_threat_model_records_the_trello_limitations() -> None:
    """K2"""
    text = (DOCS / "DESIGN.md").read_text(encoding="utf-8")
    section = text.split("### Trello OAuth 2.0 limitations", 1)[1].split("\n## ", 1)[0]

    for needle in ("`state`", "Revocation", "rotate", "Power-Up", "new"):
        assert needle in section
