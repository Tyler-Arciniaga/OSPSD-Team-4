"""The release helpers in packaging/release.py (issue #182).

Loaded by path: a top-level `packaging` package would shadow the PyPA
library of that name for the tools that import it.
"""

import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

TUI_DIR = Path(__file__).resolve().parents[1]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "focus_day_release", TUI_DIR / "packaging" / "release.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


release = _load()

CHANGELOG = """# Changelog

Policy text.

## [Unreleased]

## [1.2.0] - 2026-12-10

### Added

- A new thing.

## [1.0.0] - 2026-12-03

First release.

[Unreleased]: https://example.test/compare
[1.2.0]: https://example.test/1.2.0
"""


def _sums() -> str:
    return "".join(
        f"{index:064x}  {asset}\n"
        for index, asset in enumerate(release.ASSETS.values(), start=1)
    )


def _pyproject(tmp_path: Path, version: str) -> Path:
    path = tmp_path / "pyproject.toml"
    path.write_text(f'[project]\nname = "x"\nversion = "{version}"\n')
    return path


def test_a_tag_that_matches_the_project_version_passes(tmp_path: Path) -> None:
    pyproject = _pyproject(tmp_path, "1.2.3")
    assert release.check_version("focus-day-v1.2.3", pyproject) == "1.2.3"


@pytest.mark.parametrize("tag", ["focus-day-v1.2.4", "focus-day-v1.2", "v1.2.3", "x"])
def test_a_tag_that_does_not_match_fails(tmp_path: Path, tag: str) -> None:
    with pytest.raises(release.ReleaseError):
        release.check_version(tag, _pyproject(tmp_path, "1.2.3"))


def test_the_real_changelog_has_the_projects_version() -> None:
    version = release.project_version()
    assert release.changelog_section(version).strip()


def test_notes_are_the_versions_section_only(tmp_path: Path) -> None:
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(CHANGELOG)
    notes = release.changelog_section("1.2.0", changelog)
    assert notes == "### Added\n\n- A new thing.\n"
    # The last section stops at the link references, not at the end of file.
    assert release.changelog_section("1.0.0", changelog) == "First release.\n"


def test_missing_or_empty_notes_fail(tmp_path: Path) -> None:
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(CHANGELOG)
    with pytest.raises(release.ReleaseError, match="no section"):
        release.changelog_section("2.0.0", changelog)
    with pytest.raises(release.ReleaseError, match="empty"):
        release.changelog_section("Unreleased", changelog)


def test_the_formula_has_every_url_and_hash() -> None:
    formula = release.render("focus-day.rb.tmpl", "1.2.3", _sums())
    assert 'version "1.2.3"' in formula
    for index, asset in enumerate(release.ASSETS.values(), start=1):
        if asset.endswith(".exe"):
            continue
        assert (
            f"https://github.com/Tyler-Arciniaga/OSPSD-Team-4/releases/download/"
            f"focus-day-v1.2.3/{asset}"
        ) in formula
        assert f'sha256 "{index:064x}"' in formula
    assert "$" not in formula


def test_the_scoop_manifest_is_json_with_the_windows_hash() -> None:
    manifest = json.loads(release.render("focus-day.json.tmpl", "1.2.3", _sums()))
    windows = manifest["architecture"]["64bit"]
    assert manifest["version"] == "1.2.3"
    assert windows["url"].endswith("/focus-day-v1.2.3/focus-day-windows-x64.exe")
    assert re.fullmatch(r"0{63}4", windows["hash"])
    # Scoop's own $version placeholder survives for autoupdate.
    autoupdate = manifest["autoupdate"]["architecture"]["64bit"]["url"]
    assert "focus-day-v$version/" in autoupdate


def test_a_missing_hash_fails() -> None:
    with pytest.raises(release.ReleaseError, match="focus-day-linux-x64"):
        release.render("focus-day.rb.tmpl", "1.2.3", "")


def test_the_cli_reports_failures_with_exit_code_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert release.main(["check-version", "focus-day-v0.0.0"]) == 1
    assert "pyproject.toml says" in capsys.readouterr().err
    sums = tmp_path / "SHA256SUMS"
    sums.write_text(_sums())
    assert release.main(["scoop", "1.0.0", str(sums)]) == 0
