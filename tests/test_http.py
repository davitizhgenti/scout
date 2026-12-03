import httpx
import pytest

from scout.core.http import Http


def client(handler, **kw):
    sleeps: list[float] = []
    http = Http(contact="me@example.com", transport=httpx.MockTransport(handler),
                sleep=sleeps.append, **{"min_delay": 0, **kw})
    return http, sleeps


def test_sends_contact_user_agent():
    seen = []
    http, _ = client(lambda r: seen.append(r.headers["user-agent"]) or httpx.Response(200))
    http.get("https://a.example/")
    assert "me@example.com" in seen[0]


def test_retries_retryable_status_then_succeeds():
    calls = iter([httpx.Response(503), httpx.Response(429, headers={"retry-after": "7"}), httpx.Response(200)])
    http, sleeps = client(lambda r: next(calls), retries=3, backoff=1)
    assert http.get("https://a.example/").status_code == 200
    assert sleeps == [1, 7]


def test_gives_up_after_retries():
    http, _ = client(lambda r: httpx.Response(500), retries=2, backoff=0)
    with pytest.raises(httpx.HTTPStatusError):
        http.get("https://a.example/")


def test_does_not_retry_client_errors():
    calls = []
    http, sleeps = client(lambda r: calls.append(1) or httpx.Response(404), retries=3)
    with pytest.raises(httpx.HTTPStatusError):
        http.get("https://a.example/")
    assert len(calls) == 1 and sleeps == []


def test_retries_transport_errors():
    attempts = []

    def handler(request):
        attempts.append(1)
        if len(attempts) == 1:
            raise httpx.ConnectError("boom", request=request)
        return httpx.Response(200)

    http, _ = client(handler, retries=1, backoff=0)
    assert http.get("https://a.example/").status_code == 200


def test_waits_between_requests_to_the_same_host():
    now = [100.0]
    sleeps: list[float] = []

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    http = Http(transport=httpx.MockTransport(lambda r: httpx.Response(200)), min_delay=1.0,
                sleep=sleep, clock=lambda: now[0])
    http.get("https://a.example/1")
    http.get("https://b.example/1")      # other host: no wait
    now[0] += 0.25
    http.get("https://a.example/2")
    assert sleeps == [pytest.approx(0.75)]
