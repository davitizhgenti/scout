"""The one shared HTTP client: contact User-Agent, timeouts, retries, per-host delay."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Callable, Iterator
from urllib.parse import urlsplit

import httpx

log = logging.getLogger("opp.http")

RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


class Http:
    def __init__(
        self,
        contact: str = "",
        *,
        timeout: float = 20.0,
        retries: int = 3,
        backoff: float = 2.0,
        min_delay: float = 1.0,
        solver: str | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        agent = "opportunity-engine/0.1"
        if contact:
            agent += f" (+{contact})"
        self._client = httpx.Client(
            headers={"User-Agent": agent}, timeout=timeout,
            follow_redirects=True, transport=transport,
        )
        self.solver = solver
        self.retries = retries
        self.backoff = backoff
        self.min_delay = min_delay
        self._sleep = sleep
        self._clock = clock
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    def get(self, url: str, **kw: Any) -> httpx.Response:
        return self.request("GET", url, **kw)

    def post(self, url: str, **kw: Any) -> httpx.Response:
        return self.request("POST", url, **kw)

    def request(self, method: str, url: str, **kw: Any) -> httpx.Response:
        """Send with retries on transport errors and retryable statuses.
        Raises httpx.HTTPStatusError for any final non-2xx response."""
        host = urlsplit(url).netloc
        for attempt in range(self.retries + 1):
            self._wait_turn(host)
            last_try = attempt == self.retries
            try:
                response = self._client.request(method, url, **kw)
            except httpx.TransportError as exc:
                if last_try:
                    raise
                log.warning("%s %s failed (%s), retrying", method, url, exc)
                self._sleep(self.backoff * 2 ** attempt)
                continue
            if response.status_code in RETRY_STATUS and not last_try:
                delay = _retry_after(response) or self.backoff * 2 ** attempt
                log.warning("%s %s returned %d, retrying in %.0fs",
                            method, url, response.status_code, delay)
                self._sleep(delay)
                continue
            response.raise_for_status()
            return response
        raise AssertionError("unreachable")

    @contextmanager
    def solver_session(self) -> Iterator[str]:
        """A browser session held open by the solver, so cookies and server-side page state
        survive across `solve(url, session=...)` calls (needed to follow stateful links)."""
        if not self.solver:
            raise RuntimeError("this page needs a solver: set `solver:` in pipeline.yaml")
        name = f"opp-{uuid.uuid4().hex[:12]}"
        self._solver_call({"cmd": "sessions.create", "session": name})
        try:
            yield name
        finally:
            try:
                self._solver_call({"cmd": "sessions.destroy", "session": name})
            except Exception:   # never mask the real error; the solver reaps idle sessions anyway
                log.warning("could not destroy solver session %s", name)

    def _solver_call(self, payload: dict, timeout: float = 30.0) -> dict:
        reply = self._client.post(self.solver, json=payload, timeout=timeout)
        reply.raise_for_status()
        body = reply.json()
        if body.get("status") != "ok":
            raise RuntimeError(f"solver: {body.get('message') or body.get('status')}")
        return body

    def solve(self, url: str, timeout_ms: int = 60_000, session: str | None = None) -> httpx.Response:
        """GET a page through a FlareSolverr instance (config key `solver`), which loads it in
        a real browser, waits out the Cloudflare challenge and returns the final HTML.
        Slow (seconds per page) and fragile; use it only for pages that need it."""
        if not self.solver:
            raise RuntimeError("this page needs a solver: set `solver:` in pipeline.yaml "
                               "(FlareSolverr, e.g. http://localhost:8191/v1)")
        self._wait_turn(urlsplit(url).netloc)    # be as polite to the site as for a direct request
        payload = {"cmd": "request.get", "url": url, "maxTimeout": timeout_ms}
        if session:
            payload["session"] = session
        try:
            solution = self._solver_call(payload, timeout=timeout_ms / 1000 + 15)["solution"]
        except RuntimeError as exc:
            raise RuntimeError(f"{exc} (while loading {url})") from None
        request = httpx.Request("GET", url)
        response = httpx.Response(int(solution.get("status") or 200), text=solution.get("response") or "",
                                  headers={"content-type": "text/html; charset=utf-8"}, request=request)
        response.raise_for_status()
        return response

    def _wait_turn(self, host: str) -> None:
        with self._lock:
            now = self._clock()
            wait = self._last.get(host, float("-inf")) + self.min_delay - now
            if wait > 0:
                self._sleep(wait)
                now += wait
            self._last[host] = now

    def close(self) -> None:
        self._client.close()


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after", "")
    try:
        return min(float(value), 300.0)
    except ValueError:
        return None
