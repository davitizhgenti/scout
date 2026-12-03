"""The page is served by the API and shows text scraped from the web, so it must never turn data into markup."""

import re
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from scout.core.api import PAGE, create_app
from scout.testing import write_project

HTML = PAGE.read_text()


def test_data_is_never_inserted_as_markup():
    for dangerous in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "srcdoc"):
        assert dangerous not in HTML, f"{dangerous} would let scraped text become markup"


def test_no_external_resources_and_no_inline_handlers():
    assert not re.search(r'<(script|link|img|iframe)[^>]+(src|href)="https?://', HTML)
    assert "@import" not in HTML and "url(http" not in HTML
    assert not re.search(r"\son(click|load|error|input)=", HTML)          # handlers are attached from the script


def test_links_to_scraped_addresses_are_checked_first():
    assert "safeUrl" in HTML and 'rel: "noopener noreferrer"' in HTML


def test_the_script_parses():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    script = re.search(r"<script>(.*)</script>", HTML, re.S).group(1)
    # a page script is not a module: parse it as a function body, which accepts everything a page script does
    result = subprocess.run([node, "-e", "new Function(require('fs').readFileSync(0, 'utf8'))"], input=script, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_it_is_packaged_with_the_engine():
    assert PAGE.name == "index.html" and PAGE.parent.name == "web" and (PAGE.parent / "__init__.py").exists()
    assert '"scout.web" = ["*.html"]' in (PAGE.parents[2] / "pyproject.toml").read_text()


def test_the_api_serves_it_at_the_root(tmp_path, store):
    config = write_project(tmp_path)
    from scout.core.pipeline import Config
    client = TestClient(create_app(Config.load(config, data_dir=tmp_path / "data"), store))
    r = client.get("/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html") and r.headers["cache-control"] == "no-cache"
    assert "<title>Scout</title>" in r.text
    assert "/" not in client.get("/openapi.json").json()["paths"]            # a page, not part of the data API
