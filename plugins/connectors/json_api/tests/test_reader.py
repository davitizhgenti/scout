"""JsonReader options, each on its own (seven sources depend on them)."""

import httpx
import pytest

from scout_plugins.connectors.json_api.reader import JsonReader, dig


def read(reader, ctx, target=None):
    return list(reader.read(target or reader.targets()[0], ctx))


def test_url_template_targets_and_annotate(web, ctx):
    web.routes["api.test/boards/a"] = {"jobs": [{"id": 1}]}
    web.routes["api.test/boards/b"] = {"jobs": [{"id": 2}]}
    r = JsonReader("https://api.test/boards/{target}", targets=["a", "b"], items="jobs", annotate="board")
    assert r.targets() == ["a", "b"]
    assert read(r, ctx, "a") + read(r, ctx, "b") == [{"id": 1, "board": "a"}, {"id": 2, "board": "b"}]


def test_fallback_on_404_is_remembered(web, ctx):
    web.routes["eu.api.test/x"] = []
    r = JsonReader("https://us.api.test/{target}", fallbacks=["https://eu.api.test/{target}"], targets=["x"])
    read(r, ctx), read(r, ctx)
    assert [q.url.host for q in web.requests] == ["us.api.test", "eu.api.test", "eu.api.test"]


def test_non_404_errors_do_not_fall_back(web, ctx):
    web.routes["us.api.test"] = httpx.Response(500)
    r = JsonReader("https://us.api.test/{target}", fallbacks=["https://eu.api.test/{target}"], targets=["x"])
    with pytest.raises(httpx.HTTPStatusError):
        read(r, ctx)


def test_paging_stops_at_the_total(web, ctx):
    pages = {"1": [{"n": 1}, {"n": 2}], "2": [{"n": 3}], "3": [{"n": 99}]}
    web.routes["api.test/s"] = lambda q: httpx.Response(200, json={"total": 3, "items": pages[q.url.params["p"]]})
    r = JsonReader("https://api.test/s", items="items", params={"q": "quant"}, page_param="p", total_key="total", max_pages=5)
    assert [x["n"] for x in read(r, ctx)] == [1, 2, 3]
    assert [q.url.params["p"] for q in web.requests] == ["1", "2"] and web.requests[0].url.params["q"] == "quant"


def test_paging_stops_on_an_empty_page_and_at_max_pages(web, ctx):
    web.routes["api.test/s"] = lambda q: httpx.Response(200, json={"items": [{"p": q.url.params["p"]}]})
    assert len(read(JsonReader("https://api.test/s", items="items", page_param="p", max_pages=3), ctx)) == 3
    web.routes["api.test/e"] = lambda q: httpx.Response(200, json={"items": [] if q.url.params["p"] == "2" else [{}]})
    assert len(read(JsonReader("https://api.test/e", items="items", page_param="p", max_pages=9), ctx)) == 1


def test_callable_params_and_headers_are_evaluated_per_read(web, ctx):
    web.routes["api.test/h"] = []
    calls = []
    r = JsonReader("https://api.test/h", headers=lambda: calls.append(1) or {"Authorization": "ApiKey k"},
                   params=lambda: {"since": str(len(calls))})
    read(r, ctx), read(r, ctx)
    assert len(calls) == 2 and web.requests[0].headers["authorization"] == "ApiKey k"


def test_check_keep_and_non_dict_records(web, ctx):
    web.routes["api.test/c"] = {"status": "OK", "result": ["notice", {"ok": True}, {"ok": False}]}
    def ok(body):
        if body["status"] != "OK":
            raise RuntimeError("api error")
    assert read(JsonReader("https://api.test/c", items="result", check=ok, keep=lambda r: r["ok"]), ctx) == [{"ok": True}]
    web.routes["api.test/c"] = {"status": "FAILED", "result": []}
    with pytest.raises(RuntimeError, match="api error"):
        read(JsonReader("https://api.test/c", items="result", check=ok), ctx)


def test_items_must_be_a_list(web, ctx):
    web.routes["api.test/l"] = {"jobs": {"not": "a list"}}
    with pytest.raises(ValueError, match="not a list"):
        read(JsonReader("https://api.test/l", items="jobs"), ctx)


def test_dig():
    data = {"a": {"b": [{"c": 1}]}}
    assert dig(data, "a.b.0.c") == 1 and dig(data, "a.x") is None and dig(data, "") is data
