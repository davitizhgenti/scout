"""The page in a real browser: headless Chromium, driven over the DevTools protocol, against a real server.

Skipped when Chromium or websocket-client is missing. It checks what a person would see and do: the list, filters,
search, details, dismissing and undoing, creating and deleting interests with a live preview, and the status page."""

import json
import shutil
import socket
import subprocess
import threading
import time
import urllib.request

import pytest
import uvicorn

from scout.core.api import create_app
from scout.core.store import FeedQuery
from tests.test_feed_pipeline import pipeline  # noqa: F401  (three feeds over four items)

websocket = pytest.importorskip("websocket")
CHROMIUM = shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")
pytestmark = pytest.mark.skipif(not CHROMIUM, reason="no Chromium installed")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(pipeline):  # noqa: F811
    pipeline.process_feeds()
    pipeline.config.auth = "none"
    port = free_port()
    srv = uvicorn.Server(uvicorn.Config(create_app(pipeline.config, pipeline.store), host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1)
            break
        except OSError:
            time.sleep(0.1)
    yield f"http://127.0.0.1:{port}/", pipeline
    srv.should_exit = True
    thread.join(5)


class Browser:
    def __init__(self, tmp_path):
        self.port = free_port()
        self.proc = subprocess.Popen([CHROMIUM, "--headless=new", "--disable-gpu", "--no-sandbox", f"--remote-debugging-port={self.port}",
                                      "--remote-allow-origins=*", "--window-size=1300,1800", f"--user-data-dir={tmp_path / 'chrome'}", "about:blank"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                tabs = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json", timeout=1).read())
                break
            except OSError:
                time.sleep(0.2)
        self.ws = websocket.create_connection(next(t for t in tabs if t["type"] == "page")["webSocketDebuggerUrl"], timeout=30)
        self.n, self.errors = 0, []
        self.send("Runtime.enable")
        self.send("Page.enable")

    def send(self, method, **params):
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("method") == "Runtime.exceptionThrown":
                self.errors.append(msg["params"]["exceptionDetails"].get("exception", {}).get("description", "exception"))
            if msg.get("method") == "Runtime.consoleAPICalled" and msg["params"]["type"] == "error":
                self.errors.append(" ".join(str(a.get("value", a.get("description", ""))) for a in msg["params"]["args"]))
            if msg.get("id") == self.n:
                return msg.get("result", {})

    def js(self, expression):
        r = self.send("Runtime.evaluate", expression=expression, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in r:
            self.errors.append(str(r["exceptionDetails"])[:300])
        return r.get("result", {}).get("value")

    def wait(self, condition, seconds=15):
        for _ in range(int(seconds * 10)):
            if self.js(condition):
                return True
            time.sleep(0.1)
        return False

    def text(self):
        return self.js("document.body.innerText") or ""

    def close(self):
        self.proc.terminate()
        self.proc.wait(10)


@pytest.fixture
def browser(tmp_path):
    b = Browser(tmp_path)
    yield b
    b.close()


def click_text(selector, text):
    return f"[...document.querySelectorAll({json.dumps(selector)})].find(b => b.textContent.trim() === {json.dumps(text)}).click()"


def test_a_person_can_read_filter_act_and_edit_interests(server, browser):
    url, pipeline = server  # noqa: F811
    b = browser

    def check(what, condition, seconds=15):
        assert b.wait(condition, seconds), f"{what}\nerrors: {b.errors[:3]}\npage: {b.text()[:500]!r}"

    # the list: every item once, the ones you can apply to first
    b.send("Page.navigate", url=url + "#opportunities")
    check("the four opportunities load", "document.querySelectorAll('article.card').length === 4")
    assert b.js("document.querySelector('.count').textContent").startswith("4 opportunities")
    assert b.js("document.querySelector('article.card h3').textContent") == "EU Only Analyst"
    assert b.js("document.querySelector('article.card .badge').textContent") == "You can apply"
    assert b.js("[...document.querySelectorAll('article.card a.btn')].every(a => /^https?:/.test(a.href))")

    # filters and search
    b.js(click_text("button.chip", "Check eligibility"))
    check("the verdict filter keeps only that verdict", "document.querySelectorAll('article.card').length === 3 && [...document.querySelectorAll('article.card .badge.check_eligibility')].length === 3")
    b.js(click_text("button.chip", "Check eligibility"))
    check("clearing it brings them back", "document.querySelectorAll('article.card').length === 4")
    b.js("const i = document.querySelector('input[type=search]'); i.value = 'Researcher'; i.dispatchEvent(new Event('input'))")
    check("search narrows the list", "document.querySelectorAll('article.card').length === 1 && document.querySelector('article.card h3').textContent === 'ML Researcher'")

    # details
    b.js(click_text("article.card .actions button", "Details"))
    check("details show who kept it and where it came from", "document.body.innerText.toLowerCase().includes('why each interest kept it') && document.body.innerText.toLowerCase().includes('reported by')")

    # dismiss, then undo
    b.js(click_text("article.card .actions button", "Dismiss"))
    check("dismissing removes it and offers undo", "document.querySelectorAll('article.card').length === 0 && document.getElementById('toast').textContent.includes('Undo')")
    ml_id = next(i.id for i in pipeline.store.corpus(FeedQuery(everything=True)) if i.title == "ML Researcher")
    assert {pipeline.store.get_feed_item(f, ml_id).status for f in ("ml", "everything-eu")} == {"dismissed"}      # in every feed that keeps it
    b.js(click_text("#toast button", "Undo"))
    check("undo brings it back", "document.querySelectorAll('article.card').length === 1")

    # interests: a new one, with a live preview, then deleted
    b.send("Page.navigate", url=url + "#interests/new")
    check("the editor opens", "!!document.getElementById('f-name')")
    b.js("""(() => { const set = (id, v) => { const e = document.getElementById(id); e.value = v; e.dispatchEvent(new Event('input')); };
        set('f-name', 'ui-test'); set('f-title', 'UI test'); set('f-desc', 'Machine learning research.'); })()""")
    b.js("[...document.querySelectorAll('#topic-list input')].find(c => c.parentElement.textContent.includes('Machine learning and data science')).click()")
    check("the preview says what it would keep", "document.getElementById('preview').textContent.includes('Would keep 3 of 4')", 20)
    b.js("document.getElementById('save').click()")
    check("saving creates it", "document.getElementById('toast').textContent.includes('Created')", 20)
    assert pipeline.store.list_feed_defs("feed")["ui-test"]["interests"]["topics"] == ["cs.ml"]
    pipeline.process_feeds()
    b.send("Page.navigate", url=url + "#interests/ui-test")
    check("it opens for editing", "!!document.getElementById('save') && !document.getElementById('f-title').disabled")
    b.js("window.confirm = () => true;" + click_text("button", "Delete"))
    check("deleting removes it", "![...document.querySelectorAll('.feedrow')].some(r => r.textContent.includes('UI test'))", 20)
    assert "ui-test" not in pipeline.store.list_feed_defs("feed")

    # a feed from a file cannot be changed here
    b.send("Page.navigate", url=url + "#interests/quant")
    check("a file feed is read-only", "!!document.querySelector('.banner') && document.querySelector('.banner').textContent.includes('read-only') && document.getElementById('f-title').disabled")

    # status
    b.send("Page.navigate", url=url + "#status")
    check("status shows the feeds, sources and jobs", "document.body.innerText.includes('Your interests') && document.body.innerText.includes('Background jobs')")
    assert not b.errors, b.errors
