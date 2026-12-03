import httpx
import pytest

from scout.testing import make_http
from scout.core.http import Http
from scout.core.pipeline import PluginSpec, instantiate

PAGE = "https://sirop.org/app/search?q=quant"
SOLVER = "http://solver.test:8191/v1"


def solver_reply(html="<html></html>", status="ok", http_status=200, message=""):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": status, "message": message, "solution": {
            "url": PAGE, "status": http_status, "response": html, "userAgent": "Mozilla/5.0", "cookies": []}})
    return handler


def http(web, **kw):
    web.routes["solver.test"] = kw.pop("handler", solver_reply())
    h = make_http(web)
    h.solver = SOLVER
    return h


def test_solve_posts_the_flaresolverr_protocol(web):
    seen = []
    web.routes["solver.test"] = lambda r: seen.append(r) or solver_reply("<p>hello</p>")(r)
    h = make_http(web)
    h.solver = SOLVER
    response = h.solve(PAGE)
    assert response.text == "<p>hello</p>" and response.status_code == 200
    import json
    assert json.loads(seen[0].content) == {"cmd": "request.get", "url": PAGE, "maxTimeout": 60000}


def test_solve_needs_a_configured_solver(web):
    with pytest.raises(RuntimeError, match="solver:"):
        make_http(web).solve(PAGE)


def test_solve_reports_solver_errors(web):
    h = http(web, handler=solver_reply(status="error", message="Cloudflare challenge not solved"))
    with pytest.raises(RuntimeError, match="not solved"):
        h.solve(PAGE)


def test_solve_surfaces_http_errors_from_the_site(web):
    with pytest.raises(httpx.HTTPStatusError):
        http(web, handler=solver_reply(http_status=403)).solve(PAGE)


def test_solve_is_polite_to_the_target_host():
    sleeps, now = [], [0.0]
    h = Http(transport=httpx.MockTransport(solver_reply()), min_delay=2.0, solver=SOLVER,
             sleep=lambda s: (sleeps.append(s), now.__setitem__(0, now[0] + s)), clock=lambda: now[0])
    h.solve(PAGE)
    h.solve(PAGE)
    assert sleeps == [pytest.approx(2.0)]


def test_solver_session_is_created_and_always_destroyed(web, ctx):
    from scout.testing import FakeSolver
    fake = FakeSolver([])
    web.routes["solver.test"] = fake
    ctx.http.solver = SOLVER
    with pytest.raises(ZeroDivisionError):
        with ctx.http.solver_session():
            assert len(fake.sessions) == 1
            1 / 0
    assert fake.sessions == set()
