"""The dependency rule, enforced on every import in the code (tests excluded):

    scout      imports nothing from plugins or sources
    plugins  (sources, connectors, stages, formats) import only `scout.core.sdk` from the engine, and never each other:
             a source reaches its connector's Readers through `self.connector`
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from scout.testing import REPO

PLUGIN_ROOTS = {"sources": REPO / "sources", "connectors": REPO / "plugins" / "connectors",
                "stages": REPO / "plugins" / "stages", "formats": REPO / "plugins" / "formats"}
OTHER_PLUGINS = ("scout_plugins", "scout_sources")


def code_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.py") if "tests" not in p.relative_to(root).parts and "__pycache__" not in p.parts)


def imports(path: Path) -> list[tuple[int, str, int]]:
    """(line, absolute module or relative target, relative level) for every import in a file."""
    found = []
    for node in ast.walk(ast.parse(path.read_text(), str(path))):
        if isinstance(node, ast.Import):
            found += [(node.lineno, alias.name, 0) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            found.append((node.lineno, node.module or "", node.level))
    return found


def violations_in(path: Path, plugin: bool) -> list[str]:
    out = []
    for line, module, level in imports(path):
        where = f"{path.relative_to(REPO) if path.is_relative_to(REPO) else path.name}:{line}"
        if level > 1:                                                   # `from ..x import`: leaving the plugin folder
            out.append(f"{where} relative import leaves its folder")
        elif level == 0 and (module in OTHER_PLUGINS or module.startswith(tuple(p + "." for p in OTHER_PLUGINS))):
            out.append(f"{where} imports {module}")
        elif plugin and level == 0 and (module == "scout" or module.startswith("scout.")) and module != "scout.core.sdk":
            out.append(f"{where} imports {module}; plugins use scout.core.sdk")
    return out


def test_the_engine_imports_no_plugin():
    found = [v for path in code_files(REPO / "scout") for v in violations_in(path, plugin=False)]
    assert not found, "\n".join(found)


@pytest.mark.parametrize("kind", list(PLUGIN_ROOTS))
def test_plugins_import_only_the_sdk_and_never_each_other(kind):
    found = [v for path in code_files(PLUGIN_ROOTS[kind]) for v in violations_in(path, plugin=True)]
    assert not found, "\n".join(found)


def test_the_rule_catches_a_violation(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text("from scout_plugins.stages.rank.plugin import Rank\nfrom ..elsewhere import x\nfrom scout.core.store import Store\n"
                   "from scout.core.sdk import Item\nfrom .schema import Record\n")
    assert len(violations_in(bad, plugin=True)) == 3                    # the sdk and the plugin's own files are fine
