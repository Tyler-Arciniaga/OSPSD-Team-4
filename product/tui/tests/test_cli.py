"""Launch options: checked before the UI opens (issue #88)."""

import subprocess
import sys
from importlib.metadata import version

import pytest

from focus_day_tui.cli import parse_args


def test_defaults() -> None:
    args = parse_args([], environ={})
    # The deployed service, so an installed binary works with no flags.
    assert args.api_url == "https://ospsd-team4-product.onrender.com"
    assert args.agent_url == "https://ospsd-team4-product-agent.onrender.com"
    assert args.timeout == 60


def test_the_environment_sets_the_agent_url() -> None:
    args = parse_args([], environ={"FOCUS_DAY_AGENT_URL": "http://localhost:8003/"})
    assert args.agent_url == "http://localhost:8003"


def test_version_prints_the_package_version(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        parse_args(["--version"], environ={})
    assert exit_info.value.code == 0
    assert capsys.readouterr().out == f"focus-day {version('focus-day-tui')}\n"


def test_the_environment_sets_the_api_url() -> None:
    args = parse_args([], environ={"FOCUS_DAY_API_URL": "https://focus.example/"})
    assert args.api_url == "https://focus.example"


def test_options_override_the_environment() -> None:
    args = parse_args(
        ["--api-url", "http://localhost:9000", "--timeout", "2.5"],
        environ={"FOCUS_DAY_API_URL": "https://focus.example"},
    )
    assert (args.api_url, args.timeout) == ("http://localhost:9000", 2.5)


@pytest.mark.parametrize(
    ("argv", "environ", "problem"),
    [
        (["--timeout", "soon"], {}, "'soon' is not a number"),
        (["--timeout", "0"], {}, "positive number of seconds"),
        (["--timeout", "nan"], {}, "positive number of seconds"),
        (["--api-url", "localhost:8000"], {}, "not an http:// or https:// URL"),
        ([], {"FOCUS_DAY_API_URL": "ftp://x"}, "FOCUS_DAY_API_URL"),
        (["--verbose"], {}, "unrecognized arguments"),
    ],
)
def test_bad_launch_options_exit_with_code_2_and_usage(
    argv: list[str],
    environ: dict[str, str],
    problem: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        parse_args(argv, environ=environ)
    assert exit_info.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith("usage: focus-day")
    assert problem in err


def test_the_console_script_exits_before_the_ui_opens() -> None:
    """`focus-day --timeout soon` as a person would type it."""
    result = subprocess.run(
        [sys.executable, "-c", "from focus_day_tui.cli import main; main()"]
        + ["--timeout", "soon"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 2
    assert "usage: focus-day" in result.stderr
    assert result.stdout == ""
