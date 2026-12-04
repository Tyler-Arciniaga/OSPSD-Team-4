"""Release helpers for the focus-day TUI, used by .github/workflows/release-tui.yml.

Standard library only, so the workflow can run it without installing anything.

    release.py check-version TAG          the tag focus-day-vX.Y.Z must match
                                          the version in pyproject.toml
    release.py notes VERSION              print VERSION's section of CHANGELOG.md
    release.py formula VERSION SHA256SUMS print the Homebrew formula
    release.py scoop VERSION SHA256SUMS   print the Scoop manifest

Each command exits 1 with a message on stderr when its check fails.
"""

import argparse
import re
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path
from string import Template

HERE = Path(__file__).resolve().parent
TUI_DIR = HERE.parent
REPO = "Tyler-Arciniaga/OSPSD-Team-4"
TAG_PREFIX = "focus-day-v"

# The release asset of each platform; the workflow builds exactly these.
ASSETS = {
    "linux_x64": "focus-day-linux-x64",
    "macos_arm64": "focus-day-macos-arm64",
    "macos_x64": "focus-day-macos-x64",
    "windows_x64": "focus-day-windows-x64.exe",
}


class ReleaseError(Exception):
    """A release check failed; the message says what to fix."""


def project_version(pyproject: Path = TUI_DIR / "pyproject.toml") -> str:
    version = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["version"]
    assert isinstance(version, str)
    return version


def check_version(tag: str, pyproject: Path = TUI_DIR / "pyproject.toml") -> str:
    """Return the version the tag names, if it equals pyproject.toml's."""
    if not re.fullmatch(rf"{TAG_PREFIX}\d+\.\d+\.\d+", tag):
        raise ReleaseError(f"{tag!r} is not a tag like {TAG_PREFIX}1.2.3")
    version = tag.removeprefix(TAG_PREFIX)
    declared = project_version(pyproject)
    if version != declared:
        raise ReleaseError(
            f"tag {tag} says {version}, but product/tui/pyproject.toml says "
            f"{declared}. Fix the version and tag again."
        )
    return version


def changelog_section(version: str, changelog: Path = TUI_DIR / "CHANGELOG.md") -> str:
    """The body of `## [VERSION] - date` in the changelog, without its heading."""
    lines = changelog.read_text(encoding="utf-8").splitlines()
    heading = re.compile(rf"##\s+\[{re.escape(version)}\](\s|$)")
    start = next((i for i, line in enumerate(lines) if heading.match(line)), None)
    if start is None:
        raise ReleaseError(f"CHANGELOG.md has no section for version {version}")
    body: list[str] = []
    for line in lines[start + 1 :]:
        # The next release's heading, or the link references at the end.
        if line.startswith("## ") or re.match(r"\[[^\]]+\]:\s", line):
            break
        body.append(line)
    text = "\n".join(body).strip()
    if not text:
        raise ReleaseError(f"CHANGELOG.md section {version} is empty")
    return text + "\n"


def parse_sums(sums: str) -> dict[str, str]:
    """Map file name to SHA-256 from `sha256sum` output (`<hash>  <name>`)."""
    hashes: dict[str, str] = {}
    for line in sums.splitlines():
        if not line.strip():
            continue
        digest, _, name = line.partition(" ")
        hashes[name.strip().removeprefix("*")] = digest
    return hashes


def _values(version: str, sums: str) -> dict[str, str]:
    hashes = parse_sums(sums)
    values = {"version": version}
    for key, asset in ASSETS.items():
        if asset not in hashes:
            raise ReleaseError(f"SHA256SUMS has no entry for {asset}")
        values[f"sha_{key}"] = hashes[asset]
        values[f"url_{key}"] = (
            f"https://github.com/{REPO}/releases/download/{TAG_PREFIX}{version}/{asset}"
        )
    return values


def render(template: str, version: str, sums: str) -> str:
    return Template((HERE / template).read_text(encoding="utf-8")).substitute(
        _values(version, sums)
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check-version").add_argument("tag")
    commands.add_parser("notes").add_argument("version")
    for name in ("formula", "scoop"):
        sub = commands.add_parser(name)
        sub.add_argument("version")
        sub.add_argument("sums", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "check-version":
            print(check_version(args.tag))
        elif args.command == "notes":
            print(changelog_section(args.version), end="")
        else:
            template = (
                "focus-day.rb.tmpl"
                if args.command == "formula"
                else "focus-day.json.tmpl"
            )
            sums = args.sums.read_text(encoding="utf-8")
            print(render(template, args.version, sums), end="")
    except ReleaseError as exc:
        print(f"release.py: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
