from scout_plugins.connectors.html_list.reader import PageLoader
from scout.testing import FakeSolver


def test_direct_session_is_plain_get(web, ctx):
    web.routes["site.test"] = "<p>hi</p>"
    with PageLoader("direct").session(ctx) as load:
        assert load("https://site.test/a") == "<p>hi</p>"


def test_solver_session_shares_one_browser_session_and_closes_it(web, ctx):
    fake = FakeSolver(["<p>one</p>", "<p>two</p>"])
    web.routes["solver.test"] = fake
    ctx.http.solver = "http://solver.test:8191/v1"
    with PageLoader("solver").session(ctx) as load:
        assert [load("https://site.test/1"), load("https://site.test/2")] == ["<p>one</p>", "<p>two</p>"]
    assert len({c["session"] for c in fake.loads}) == 1 and fake.sessions == set()


def test_single_load_via_the_solver(web, ctx):
    import httpx
    web.routes["solver.test"] = lambda r: httpx.Response(200, json={"status": "ok", "solution": {"status": 200, "response": "<p>x</p>"}})
    ctx.http.solver = "http://solver.test:8191/v1"
    assert PageLoader("solver").load("https://site.test/x", ctx) == "<p>x</p>"
