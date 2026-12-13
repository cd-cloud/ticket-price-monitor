import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
UPPER_LAYERS = {"browser", "backends", "core", "services", "providers", "tail", "experiments", "web", "scheduling"}


def _imported_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def test_domain_layer_has_no_upper_layer_imports() -> None:
    for path in (ROOT / "domain").rglob("*.py"):
        imported = _imported_roots(path)
        violations = imported & UPPER_LAYERS
        assert not violations, f"{path.relative_to(ROOT)} imports upper layers: {sorted(violations)}"


def test_core_layer_does_not_import_application_or_provider_packages() -> None:
    forbidden = UPPER_LAYERS - {"core"}
    failures = {}
    for path in (ROOT / "core").rglob("*.py"):
        violations = _imported_roots(path) & forbidden
        if violations:
            failures[str(path.relative_to(ROOT))] = sorted(violations)
    assert not failures, f"core boundary violations: {failures}"


def test_ordinary_provider_handlers_do_not_depend_on_tail_or_services() -> None:
    for name in (
        "ctrip/result.py",
        "feizhu/__init__.py",
        "airchina/__init__.py",
        "priceline/__init__.py",
        "ctrip/itinerary.py",
    ):
        path = ROOT / "providers" / name
        imported = _imported_roots(path)
        violations = imported & {"tail", "services", "experiments", "web"}
        assert not violations, f"providers/{name} imports {sorted(violations)}"


def test_provider_package_aliases_resolve_to_identical_modules() -> None:
    import importlib

    for legacy, canonical in (
        ("providers.ctrip_page", "providers.ctrip.page"),
        ("providers.ctrip_network_parser", "providers.ctrip.network_parser"),
        ("providers.airchina_parser", "providers.airchina.parser"),
        ("providers.feizhu_tail_runner", "providers.feizhu.tail_runner"),
    ):
        assert importlib.import_module(legacy) is importlib.import_module(canonical)


def test_frontend_uses_native_es_modules_without_window_state_mirrors() -> None:
    html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    assert '<script type="module" src="/static/app.js?v={{ static_version }}"></script>' in html
    assert '<script src="/static/app/' not in html
    app_entry = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
    assert '\nimport "./airchina_experiment.js";' not in app_entry
    assert app_entry.index("organizeDashboardLayout();") < app_entry.index('import("./airchina_experiment.js")')
    for path in (ROOT / "static").rglob("*.js"):
        text = path.read_text(encoding="utf-8")
        assert "window.tailCandidateNames" not in text, path.name
        assert "window.AIRPORT_SUGGESTIONS =" not in text, path.name
