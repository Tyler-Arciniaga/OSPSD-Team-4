"""Standup doc path and content."""

from datetime import date

from ospsd_team4_product.doc import doc_path, render_doc
from ospsd_team4_product.fakes.storage import check_path
from ospsd_team4_product.planner import Block, Plan, Unscheduled

DAY = date(2026, 11, 18)
PLAN = Plan(
    blocks=(
        Block(
            "abc", "Fix login", "2026-11-18T09:00:00-05:00", "2026-11-18T10:30:00-05:00"
        ),
        Block(
            "def",
            "Two\nlines",
            "2026-11-18T10:30:00-05:00",
            "2026-11-18T12:00:00-05:00",
        ),
    ),
    unscheduled=(Unscheduled("xyz", "no_free_slot"),),
)


def test_doc_path_holds_only_the_day() -> None:
    assert doc_path(DAY) == "/standup-2026-11-18.md"


def test_doc_path_is_a_valid_storage_path() -> None:
    check_path(doc_path(DAY))


def test_render_doc() -> None:
    content = render_doc(
        PLAN, day=DAY, display_name="Tyler Arciniaga", timezone="America/New_York"
    )

    assert content.decode("utf-8") == (
        "# Standup: Tyler Arciniaga, 2026-11-18\n"
        "\n"
        "Times are in America/New_York.\n"
        "\n"
        "## Focus blocks\n"
        "\n"
        "- 09:00-10:30 `abc` Fix login\n"
        "- 10:30-12:00 `def` Two lines\n"
        "\n"
        "## Unscheduled\n"
        "\n"
        "- `xyz`: no free slot\n"
    )


def test_the_heading_stays_on_one_line_whatever_the_display_name() -> None:
    content = render_doc(
        PLAN, day=DAY, display_name="Tyler\n## Injected", timezone="UTC"
    ).decode("utf-8")

    assert content.splitlines()[0] == "# Standup: Tyler ## Injected, 2026-11-18"


def test_render_empty_plan() -> None:
    content = render_doc(
        Plan(blocks=(), unscheduled=()),
        day=DAY,
        display_name="Tyler Arciniaga",
        timezone="UTC",
    ).decode("utf-8")

    assert "None scheduled." in content
    assert "None." in content


def test_same_plan_gives_same_bytes() -> None:
    def render() -> bytes:
        return render_doc(PLAN, day=DAY, display_name="Tyler Arciniaga", timezone="UTC")

    assert render() == render()
