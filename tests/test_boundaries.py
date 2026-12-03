"""The dependency rule, enforced on every import in the code (tests excluded):

    opp            imports nothing from plugins or sources
    connectors     import only opp
    stages/formats import only opp
    sources        import opp and connectors; never stages, formats or other sources
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from opp.testing import REPO

LAYERS = {
    "opp": (REPO / "opp", ("opp_plugins", "opp_sources")),
    "connectors": (REPO / "plugins" / "connectors", ("opp_plugins", "opp_sources")),
    "stages": (REPO / "plugins" / "stages", ("opp_plugins", "opp_sources")),
    "formats": (REPO / "plugins" / "formats", ("opp_plugins", "opp_sources")),
    "sources": (REPO / "sources", ("opp_plugins.stages", "opp_plugins.formats", "opp_sources")),
}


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


@pytest.mark.parametrize("layer", list(LAYERS))
def test_layer_imports_only_inward(layer):
    root, forbidden = LAYERS[layer]
    violations = []
    for path in code_files(root):
        for line, module, level in imports(path):
            if level > 1:      # `from ..x import`: reaching outside the plugin folder
                violations.append(f"{path.relative_to(REPO)}:{line} relative import leaves its folder")
            elif level == 0 and any(module == f or module.startswith(f + ".") for f in forbidden):
                violations.append(f"{path.relative_to(REPO)}:{line} imports {module}")
    assert not violations, "\n".join(violations)


def test_sources_import_only_the_connector_they_declare():
    import yaml
    violations = []
    for folder in sorted(p for p in (REPO / "sources").iterdir() if (p / "plugin.yaml").is_file()):
        declared = yaml.safe_load((folder / "plugin.yaml").read_text()).get("connector")
        for path in code_files(folder):
            for line, module, level in imports(path):
                if level == 0 and module.startswith("opp_plugins.connectors."):
                    used = module.split(".")[2]
                    if used != declared:
                        violations.append(f"{path.relative_to(REPO)}:{line} uses connector {used!r}, "
                                          f"plugin.yaml declares {declared!r}")
    assert not violations, "\n".join(violations)


def test_the_rule_catches_a_violation(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text("from opp_plugins.stages.rank.plugin import Rank\nfrom ..elsewhere import x\n")
    assert [(m, lvl) for _, m, lvl in imports(bad)] == [("opp_plugins.stages.rank.plugin", 0), ("elsewhere", 2)]
