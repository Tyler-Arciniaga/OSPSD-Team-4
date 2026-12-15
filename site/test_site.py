"""Checks for the Focus Day landing page (site/index.html, #181).

Standard library only, so they run with any Python 3.9+ and no install:

    python3 -m unittest discover -s site

They keep the page honest against the repository: commands must be the
ones in product/docs/INSTALL.md or GETTING_STARTED.md, "What's new" must name
the newest release in product/tui/CHANGELOG.md, and every link to a
repository file or to a file in the built site must resolve.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

SITE_DIR = Path(__file__).resolve().parent
REPO_ROOT = SITE_DIR.parent
INDEX = SITE_DIR / "index.html"
INSTALL_GUIDE = REPO_ROOT / "product" / "docs" / "INSTALL.md"
GETTING_STARTED = REPO_ROOT / "product" / "docs" / "GETTING_STARTED.md"
CHANGELOG = REPO_ROOT / "product" / "tui" / "CHANGELOG.md"
REPO_URL = "https://github.com/Tyler-Arciniaga/OSPSD-Team-4"
PRIVACY_URL = "https://ospsd-team4-product.onrender.com/privacy"
INLINE_CODE = re.compile(r"`([^`\n]+)`")
RELEASE_HEADING = re.compile(r"^## \[(\d+\.\d+\.\d+)\]", re.MULTILINE)
EXTERNAL_PREFIXES = ("http://", "https://", "mailto:", "#")


class PageParser(HTMLParser):
    """Collects what the checks need from one HTML document."""

    def __init__(self) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str]]] = []
        self.ids: set[str] = set()
        self.pre_blocks: list[str] = []
        self.whats_new_text = ""
        self._pre_depth = 0
        self._whats_new_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {name: value or "" for name, value in attrs}
        self.tags.append((tag, attributes))
        if "id" in attributes:
            self.ids.add(attributes["id"])
        if tag == "pre":
            self._pre_depth += 1
            self.pre_blocks.append("")
        if tag == "section" and (
            self._whats_new_depth or attributes.get("id") == "whats-new"
        ):
            self._whats_new_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "pre" and self._pre_depth:
            self._pre_depth -= 1
        if tag == "section" and self._whats_new_depth:
            self._whats_new_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._pre_depth:
            self.pre_blocks[-1] += data
        if self._whats_new_depth:
            self.whats_new_text += data

    def attribute_values(self, name: str) -> list[str]:
        return [attrs[name] for _, attrs in self.tags if name in attrs]


def parse_index() -> PageParser:
    parser = PageParser()
    parser.feed(INDEX.read_text(encoding="utf-8"))
    parser.close()
    return parser


def latest_release() -> str:
    match = RELEASE_HEADING.search(CHANGELOG.read_text(encoding="utf-8"))
    if match is None:
        raise AssertionError(f"No released version heading in {CHANGELOG}")
    return match.group(1)


class LandingPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.page = parse_index()
        cls.links = cls.page.attribute_values("href") + cls.page.attribute_values("src")

    def test_page_is_a_complete_accessible_document(self) -> None:
        tags = [tag for tag, _ in self.page.tags]
        html_attrs = next(attrs for tag, attrs in self.page.tags if tag == "html")

        self.assertEqual(html_attrs.get("lang"), "en")
        for required in ("title", "main", "header", "footer", "h1"):
            self.assertIn(required, tags)
        self.assertEqual(tags.count("h1"), 1)
        viewports = [
            attrs
            for tag, attrs in self.page.tags
            if tag == "meta" and attrs.get("name") == "viewport"
        ]
        self.assertEqual(len(viewports), 1)

    def test_every_image_has_alt_text_and_a_size(self) -> None:
        images = [attrs for tag, attrs in self.page.tags if tag == "img"]

        self.assertTrue(images, "the page shows the TUI demo")
        for attrs in images:
            self.assertTrue(attrs.get("alt", "").strip(), attrs)
            self.assertTrue(attrs.get("width") and attrs.get("height"), attrs)

    def test_commands_match_the_install_and_getting_started_guides(self) -> None:
        # A command counts when it is a whole line (in a code block) or a whole
        # inline code span in a guide, so a cut-off command does not pass.
        guide_commands: set[str] = set()
        for guide in (INSTALL_GUIDE, GETTING_STARTED):
            text = guide.read_text(encoding="utf-8")
            guide_commands.update(line.strip() for line in text.splitlines())
            guide_commands.update(INLINE_CODE.findall(text))
        commands = [
            line.strip()
            for block in self.page.pre_blocks
            for line in block.splitlines()
            if line.strip()
        ]

        self.assertTrue(commands, "the page shows install commands")
        for command in commands:
            self.assertTrue(
                command in guide_commands, f"not a command in the guides: {command}"
            )

    def test_install_covers_every_os(self) -> None:
        for os_id in ("install-macos", "install-windows", "install-linux"):
            self.assertIn(os_id, self.page.ids)

    def test_whats_new_names_the_latest_release(self) -> None:
        self.assertIn(f"focus-day {latest_release()}", self.page.whats_new_text)

    def test_fragment_links_point_to_an_element(self) -> None:
        for link in self.links:
            if link.startswith("#") and link != "#":
                self.assertIn(link[1:], self.page.ids, link)

    def test_repository_file_links_exist(self) -> None:
        prefixes = (f"{REPO_URL}/blob/main/", f"{REPO_URL}/tree/main/")
        checked = 0
        for link in self.links:
            for prefix in prefixes:
                if link.startswith(prefix):
                    path = link[len(prefix) :].split("#", 1)[0]
                    self.assertTrue((REPO_ROOT / path).exists(), link)
                    checked += 1

        self.assertGreater(checked, 0)

    def test_privacy_policy_and_bug_reports_are_linked(self) -> None:
        self.assertIn(PRIVACY_URL, self.links)
        self.assertIn(f"{REPO_URL}/issues/new?template=bug_report.md", self.links)
        self.assertIn(f"{REPO_URL}/blob/main/product/tui/CHANGELOG.md", self.links)

    def test_built_site_contains_every_local_link(self) -> None:
        with tempfile.TemporaryDirectory() as out:
            subprocess.run(
                ["sh", str(SITE_DIR / "build.sh"), out], check=True, cwd=REPO_ROOT
            )
            built = Path(out)

            local = [
                link for link in self.links if not link.startswith(EXTERNAL_PREFIXES)
            ]
            self.assertTrue(local, "the page loads its stylesheet and demo")
            for link in local:
                self.assertTrue((built / link).is_file(), link)
            self.assertFalse((built / "test_site.py").exists())


if __name__ == "__main__":
    unittest.main()
