"""The documentation is part of the product: these tests keep it complete and correct.

Generated pages (API, CLI, data reference, plugin pages) are kept current by
test_plugin_contracts.py::test_generated_docs_are_up_to_date. These check the rest."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scout.core import registry
from scout.core.plugin import FormatManifest, PluginManifest, SourceManifest, StageManifest
from scout.core.pipeline import CORE_KEYS, TOP_LEVEL_KEYS
from scout.core.docgen import examples, sample_client
from scout.testing import REPO

DOCS = REPO / "docs"
GUIDES = ["index", "getting-started", "architecture", "pipeline", "eligibility", "ranking", "configuration", "plugins", "operations"]


def text(name: str) -> str:
    return (DOCS / f"{name}.md").read_text()


def test_every_guide_exists_and_is_in_the_menu():
    nav = yaml.safe_load((REPO / "mkdocs.yml").read_text())["nav"]
    listed = {p for entry in nav for v in entry.values() for p in ([v] if isinstance(v, str) else [x for e in v for x in e.values()])}
    on_disk = {p.name for p in DOCS.glob("*.md")}
    assert on_disk <= listed, f"pages missing from the menu in mkdocs.yml: {sorted(on_disk - listed)}"
    assert {f"{g}.md" for g in GUIDES} <= on_disk


def test_every_config_key_is_documented():
    page = text("configuration")
    missing = [k for k in sorted(TOP_LEVEL_KEYS | CORE_KEYS) if f"`{k}`" not in page]
    assert not missing, f"configuration.md does not explain: {missing}"


def test_every_manifest_field_is_documented():
    page = text("plugins")
    fields = set()
    for model in (PluginManifest, SourceManifest, StageManifest, FormatManifest):
        fields |= set(model.model_fields)
    missing = [f for f in sorted(fields) if f"`{f}`" not in page]
    assert not missing, f"plugins.md does not explain these manifest fields: {missing}"


def test_every_environment_variable_in_the_code_is_documented():
    page = text("configuration")
    used = set()
    for path in (REPO / "scout").rglob("*.py"):
        used |= set(re.findall(r'environ\.get\(\s*"([A-Z][A-Z0-9_]+)"', path.read_text()))
    for path in list((REPO / "plugins").rglob("*.py")) + list((REPO / "sources").rglob("*.py")):
        used |= set(re.findall(r'environ\.get\(\s*"([A-Z][A-Z0-9_]+)"', path.read_text()))
    used -= {"IMAP_PASSWORD"}                      # documented as the default of `password_env`
    missing = [v for v in sorted(used) if f"`{v}`" not in page]
    assert not missing, f"configuration.md does not list these environment variables: {missing}"
    assert "IMAP_PASSWORD" in page


def test_every_endpoint_has_a_worked_example():
    client, store = sample_client()
    spec = client.get("/openapi.json").json()
    shown = examples(client, store)
    endpoints = {f"{m.upper()} {path}" for path, ops in spec["paths"].items() for m in ops}
    assert endpoints <= set(shown), f"endpoints with no example in the API reference: {sorted(endpoints - set(shown))}"


def test_every_command_and_option_is_in_the_cli_reference():
    from scout.cli import build_parser
    page = text("cli")
    parser = build_parser()
    sub = next(a for a in parser._actions if a.__class__.__name__ == "_SubParsersAction")
    for name, p in sub.choices.items():
        assert f"### `scout {name}`" in page
        for action in p._actions:
            for flag in action.option_strings:
                if flag != "-h" and flag != "--help":
                    assert flag in page


def test_the_guides_link_to_pages_that_exist():
    """A quick check independent of mkdocs: every relative markdown link points at a file."""
    broken = []
    for path in DOCS.glob("*.md"):
        for target in re.findall(r"\]\(([^)#\s]+\.md)(?:#[^)]*)?\)", path.read_text()):
            if not target.startswith("http") and not (path.parent / target).exists():
                broken.append(f"{path.name} -> {target}")
    assert not broken, "\n".join(broken)


@pytest.mark.skipif(shutil.which("mkdocs") is None and not (Path(sys.executable).parent / "mkdocs").exists(),
                    reason="mkdocs is not installed (pip install -e '.[docs]')")
def test_the_site_builds_without_broken_links_or_anchors(tmp_path):
    mkdocs = shutil.which("mkdocs") or str(Path(sys.executable).parent / "mkdocs")
    result = subprocess.run([mkdocs, "build", "--strict", "--site-dir", str(tmp_path / "site")],
                            cwd=REPO, capture_output=True, text=True, env={"NO_MKDOCS_2_WARNING": "1", "PATH": "/usr/bin:/bin"})
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "site" / "index.html").is_file() and (tmp_path / "site" / "api.html").is_file()
