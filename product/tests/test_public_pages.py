"""The public home page and privacy policy (`GET /`, `GET /privacy`)."""

import pytest
from fastapi.testclient import TestClient

from ospsd_team4_product.config import ConfigError
from ospsd_team4_product.main import app
from ospsd_team4_product.public_pages import home_page
from tests.test_focus_day import FAKES

PRIVACY_SECTIONS = [
    "Who we are and how to contact us",
    "Information we collect",
    "Logs and rate-limit data",
    "Google user data we request",
    "How we use your Google Calendar data",
    "The assistant and AI",
    "Google API Services User Data Policy",
    "Storage and security",
    "Retention",
    "Deleting your data",
    "Other parties that handle data",
    "Children",
    "Changes to this policy",
    "Effective date: 2026-12-01",
]


@pytest.fixture(autouse=True)
def configured(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in FAKES.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("GOOGLE_SITE_VERIFICATION", raising=False)


@pytest.mark.parametrize("path", ["/", "/privacy"])
def test_public_pages_are_html_without_a_session(path: str) -> None:
    with TestClient(app) as client:
        response = client.get(path)

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert "google-site-verification" not in response.text
    assert "<style" not in response.text
    assert "<script" not in response.text
    assert len(response.content) < 20_000


def test_home_page_links_to_the_policy_and_the_docs() -> None:
    with TestClient(app) as client:
        text = client.get("/").text

    assert 'href="/privacy"' in text
    assert (
        "https://github.com/Tyler-Arciniaga/OSPSD-Team-4/blob/main/product/README.md"
        in text
    )
    assert "Team 4" in text
    assert "CS-3943" in text


def test_home_page_links_to_the_landing_page() -> None:
    with TestClient(app) as client:
        text = client.get("/").text

    assert 'href="https://tyler-arciniaga.github.io/OSPSD-Team-4/"' in text


def test_site_verification_meta_tag_only_when_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GOOGLE_SITE_VERIFICATION", "abc_DEF-123")

    with TestClient(app) as client:
        home = client.get("/").text
        privacy = client.get("/privacy").text

    assert '<meta name="google-site-verification" content="abc_DEF-123">' in home
    assert "google-site-verification" not in privacy


@pytest.mark.parametrize("empty", ["", "   "])
def test_empty_site_verification_is_unset(
    monkeypatch: pytest.MonkeyPatch, empty: str
) -> None:
    monkeypatch.setenv("GOOGLE_SITE_VERIFICATION", empty)

    with TestClient(app) as client:
        assert "google-site-verification" not in client.get("/").text


@pytest.mark.parametrize(
    "value", ['"><script>x</script>', "a b", "a" * 129, "tok.en", "é"]
)
def test_startup_refuses_an_invalid_site_verification(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("GOOGLE_SITE_VERIFICATION", value)

    with (
        pytest.raises(ConfigError, match="GOOGLE_SITE_VERIFICATION") as raised,
        TestClient(app),
    ):
        pass

    assert value not in str(raised.value)


def test_site_verification_is_html_escaped() -> None:
    assert 'content="a&quot;&gt;&lt;b"' in home_page('a"><b')


def test_privacy_policy_has_the_required_content() -> None:
    with TestClient(app) as client:
        text = client.get("/privacy").text

    for section in PRIVACY_SECTIONS:
        assert section in text
    assert (
        "Focus Day's use and transfer to any other app of information received "
        "from Google APIs will adhere to the Google API Services User Data "
        "Policy, including the Limited Use requirements."
    ) in text
    assert "https://developers.google.com/terms/api-services-user-data-policy" in text
    assert "https://myaccount.google.com/permissions" in text
    assert "https://github.com/Tyler-Arciniaga/OSPSD-Team-4/issues" in text
    assert "calendar.events" in text
    assert "AES-256-GCM" in text
    assert "SHA-256" in text
    assert "Gemini" in text
    assert "DELETE /v1/me" in text
