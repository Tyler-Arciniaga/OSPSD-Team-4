import pytest
from scripts.agent_switch import main

from ospsd_team4_product.store import PostgresStateStore


def test_operator_commands_persist_controls(
    postgres_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    env = {"STATE_DB_URL": postgres_url}
    assert main(["--list"], env) == 0
    assert "agent: enabled" in capsys.readouterr().out
    assert main(["--disable", "propose_progress", "--reason", "maintenance"], env) == 0
    for argv in (
        ["--disable", "unknown", "--reason", "maintenance"],
        ["--disable", "agent"],
        ["--enable", "propose_progress", "--reason", "invalid"],
        ["--list", "--enable", "propose_progress"],
    ):
        with pytest.raises(SystemExit) as exc:
            main(argv, env)
        assert exc.value.code == 2
    store = PostgresStateStore.connect(postgres_url)
    try:
        flags = store.get_agent_controls()
        assert flags["agent"].enabled
        assert not flags["propose_progress"].enabled
        assert flags["propose_progress"].reason == "maintenance"
        assert main(["--enable", "propose_progress"], env) == 0
        assert store.get_agent_controls()["propose_progress"].enabled
        assert store.get_agent_controls()["propose_progress"].reason is None
    finally:
        store.close()


def test_operator_database_error_is_sanitized(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["--list"], {"STATE_DB_URL": "invalid-private-dsn"}) == 1
    assert capsys.readouterr().err == "Could not access the agent controls database.\n"
