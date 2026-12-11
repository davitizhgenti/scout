import httpx

from scout.core.plugin import Notice
from scout_plugins.notifiers.ntfy.plugin import Ntfy


def test_a_notice_is_one_post_to_the_topic(web, ctx, monkeypatch):
    monkeypatch.setenv("NTFY_TOKEN", "tk")
    sent = []
    web.routes["ntfy.sh/scout-test"] = lambda request: sent.append(request) or httpx.Response(200, json={})
    Ntfy(Ntfy.Params(topic="scout-test")).send(Notice("2 days left: Zürich fellowship", "ETH · closes 13 Dec",
                                                      url="https://eth.example/f", priority="high",
                                                      tags=("hourglass",)), ctx)
    (request,) = sent
    assert request.method == "POST" and request.content == "ETH · closes 13 Dec".encode()
    assert request.headers["Click"] == "https://eth.example/f" and request.headers["Priority"] == "4"
    assert request.headers["Authorization"] == "Bearer tk" and request.headers["Tags"] == "hourglass"
    assert request.headers["Title"].startswith("=?UTF-8?B?")                 # non-latin text, encoded for the header
