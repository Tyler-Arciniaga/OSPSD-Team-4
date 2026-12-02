import pytest
from fastapi.testclient import TestClient

from ospsd_team4_agent.main import app


@pytest.mark.parametrize(
    "missing", ["GEMINI_API_KEY", "GEMINI_MODEL", "PRODUCT_API_URL"]
)
def test_agent_release_probes(monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_MODEL", "test-model")
    monkeypatch.setenv("PRODUCT_API_URL", "https://product.example.org")
    monkeypatch.setenv("GIT_SHA", "a" * 40)
    with TestClient(app) as client:
        assert client.get("/readyz").json() == {"status": "ready", "commit": "a" * 40}
        monkeypatch.delenv(missing)
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code == 503
