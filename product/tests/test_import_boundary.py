"""Which modules may know about which packages.

- No module imports a provider implementation or SDK, except the real
  connectors in connectors/ (#113), the only place they live. Nothing imports
  connectors/: each connector is reached only through its *_CONNECTOR import
  path, which config.py resolves with importlib.
- Partner contract types (calendar, storage, and the tracker's interface and
  models) are known only to the adapters, the factories, the fakes, the
  connectors and the connector protocol (connections/connector.py), whose
  `build` returns them. The
  orchestrator, planner, doc and endpoint see StepError and plain values.
  The HW1 error model (`issue_tracker_contract.errors`) is shared by all.
- The planner and doc renderer are pure: standard library only.
- Only store.py talks to the database; everything else uses StateStore.
  The sign-in store (auth/store.py) and the connection repository
  (connections/store.py) are the only other modules that do.
- httpx is a provider SDK everywhere except auth/clerk.py, where it is this
  service's own client for Clerk (#107), and connectors/.
"""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

PACKAGE = Path(__file__).parents[1] / "src" / "ospsd_team4_product"

IMPLEMENTATIONS = {
    "team5_calendar",
    "dropbox_client_impl",
    "team1_dropbox",
    "cloud_storage_client_api",
    "team_4_issue_tracker_trello",
}
SDKS = {
    "dropbox",
    "google",
    "googleapiclient",
    "google_auth_oauthlib",
    "google_auth_httplib2",
    "httplib2",
    "requests",
    "requests_oauthlib",
    "httpx",
    "httpx2",
    "dotenv",
}
PARTNER_CONTRACTS = {
    "calendar_contract",
    "cloud_storage_api",
    "issue_tracker_contract.interface",
    "issue_tracker_contract.models",
}
# Modules (relative to the package) allowed to import partner contracts.
CONTRACT_AWARE = (
    "adapters/",
    "fakes/",
    "connectors/",
    "factories.py",
    "connections/connector.py",
)
PURE = {"planner.py", "doc.py"}
STDLIB_FOR_PURE = {"re", "collections", "dataclasses", "datetime", "typing", "zoneinfo"}


def modules() -> list[Path]:
    return sorted(PACKAGE.rglob("*.py"))


def imported_names(path: Path) -> set[str]:
    """Every module named by an import statement, in full and by prefix."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        if isinstance(node, ast.Import):
            found = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found = [node.module]
        else:
            continue
        for name in found:
            parts = name.split(".")
            names.update(".".join(parts[: i + 1]) for i in range(len(parts)))
    return names


def relative(path: Path) -> str:
    return path.relative_to(PACKAGE).as_posix()


# The service's own HTTP client, for Clerk's token and JWKS endpoints.
CLERK_CLIENT = "auth/clerk.py"
CLERK_SDKS = {"httpx"}


# The real connectors (#113): the only modules that import provider SDKs and
# implementations, and reached by nothing else.
CONNECTORS = "connectors/"


def in_connectors(path: Path) -> bool:
    return relative(path).startswith(CONNECTORS)


@pytest.mark.parametrize("path", modules(), ids=relative)
def test_no_module_imports_an_implementation_or_sdk(path: Path) -> None:
    if in_connectors(path):
        return
    allowed = CLERK_SDKS if relative(path) == CLERK_CLIENT else set()
    assert imported_names(path) & (IMPLEMENTATIONS | SDKS) - allowed == set()


@pytest.mark.parametrize("path", modules(), ids=relative)
def test_nothing_imports_the_real_connectors(path: Path) -> None:
    if in_connectors(path):
        return
    assert not {
        name
        for name in imported_names(path)
        if name.startswith("ospsd_team4_product.connectors")
    }, relative(path)


def test_the_connectors_are_the_only_modules_that_import_the_dropbox_packages() -> None:
    importers = {
        relative(path)
        for path in modules()
        if imported_names(path)
        & {"dropbox", "dropbox_client_impl", "team1_dropbox", "httpx"}
    }

    assert importers == {
        CLERK_CLIENT,
        "connectors/dropbox.py",
        "connectors/google_calendar.py",
        "connectors/trello.py",
    }


@pytest.mark.parametrize("path", modules(), ids=relative)
def test_only_the_adapter_layer_knows_partner_contracts(path: Path) -> None:
    if relative(path).startswith(CONTRACT_AWARE):
        return
    assert imported_names(path) & PARTNER_CONTRACTS == set()


@pytest.mark.parametrize("name", sorted(PURE))
def test_planner_and_doc_are_pure(name: str) -> None:
    roots = {n.split(".")[0] for n in imported_names(PACKAGE / name)}
    assert roots <= STDLIB_FOR_PURE | {"ospsd_team4_product"}
    assert {
        n
        for n in imported_names(PACKAGE / name)
        if n.startswith("ospsd_team4_product.")
    } <= {"ospsd_team4_product.planner"}


DATABASE_DRIVERS = {"psycopg", "psycopg_pool", "sqlite3"}
DATABASE_MODULES = ("store.py", "auth/store.py", "connections/store.py")


@pytest.mark.parametrize("path", modules(), ids=relative)
def test_only_the_store_knows_the_database(path: Path) -> None:
    if relative(path) in DATABASE_MODULES:
        return
    assert imported_names(path) & DATABASE_DRIVERS == set()


def test_only_tests_and_configuration_select_the_fakes() -> None:
    for path in modules():
        if relative(path).startswith("fakes/"):
            continue
        assert "ospsd_team4_product.fakes" not in imported_names(path), relative(path)


def test_the_real_connectors_import_only_what_they_need() -> None:
    """connectors/ may use SDKs, implementations, jwt and partner contracts,
    but never the fakes."""
    for path in modules():
        if in_connectors(path):
            assert "ospsd_team4_product.fakes" not in imported_names(path)


def test_importing_the_app_loads_no_implementation() -> None:
    """At runtime too: only configuration brings a provider in."""
    script = (
        "import sys, ospsd_team4_product.main\n"
        f"loaded = sorted(m for m in sys.modules if m.split('.')[0] in {sorted(IMPLEMENTATIONS | SDKS - CLERK_SDKS)!r})\n"
        "print(','.join(loaded))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == ""
