"""Reference pages generated from the code, so they cannot drift from it:

    docs/api.md   every endpoint, parameter and response model (from the OpenAPI spec), with real
                  example responses from a small deterministic sample dataset
    docs/cli.md   every command and option (from the argparse parser)

`opp docs` writes them and `opp docs --check` (and the tests) fail when they are stale.
"""

from __future__ import annotations

import argparse
import functools
import json
import re
import tempfile
from pathlib import Path
from typing import Any

SAMPLE_PIPELINE = """
profile: config/profile.md
contact: you@example.com
stages:
  - use: normalize
  - use: dedup
  - use: extract
  - use: classify
    model: null
  - use: topics
  - use: match
  - use: eligibility
    levels: [bachelor, any]
    year_of_study: 2
    work_countries: [NL, DE, BE, FR]
  - use: rank
    explore: 1
    protect_top: 1
formats: [atom, ics]
sources:
  - use: greenhouse
    boards: [janestreet]
  - use: curated_file
    name: recurring
    file: {repo}/plugins/connectors/curated_file/fixtures/sample.yaml
"""
SAMPLE_PROFILE = """\
title: A bachelor student in the Netherlands with an EU passport
eligibility: {citizenship: EU, study_country: NL}
"""
SAMPLE_FEED = """\
title: Programmes and internships for a student
description: Everything the sample sources offer, ranked for a student.
profile: student
interests:
  description_file: config/profile.md
matching: {min_word_overlap: 0}
"""
SAMPLE_DRAFT = {"title": "Reading list", "description": "Things worth reading about quantitative finance.",
                "interests": {"description": "Quantitative finance, markets and probability.", "topics": ["finance.quant"],
                              "keywords": {"A": ["market making"], "negative": ["sales"]}},
                "kinds": ["internship", "competition"]}
FIXED_TIME = "2026-11-06T08:00:00Z"
TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z")


# -- the sample dataset -----------------------------------------------------------------------------

def sample_client():
    """A TestClient over a small, fully deterministic dataset built from the engine's recorded fixtures."""
    from fastapi.testclient import TestClient

    from opp.core.api import create_app
    from opp.core.feeds import Tokens
    from opp.core.pipeline import Config, Pipeline
    from opp.core.store import Store
    from opp.testing import REPO as repo
    from opp.testing import FakeWeb, make_http, write_project

    work = Path(tempfile.mkdtemp(prefix="opp-docs-"))
    config_path = write_project(work, SAMPLE_PIPELINE.replace("{repo}", str(repo)))
    config = Config.load(config_path, data_dir=work / "data")
    (work / "config").joinpath("domains.yaml").write_text((repo / "config/domains.yaml").read_text())
    for folder, name, text in ((config.profiles_dir, "student", SAMPLE_PROFILE), (config.feeds_dir, "study-abroad", SAMPLE_FEED)):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}.yaml").write_text(text)
    web = FakeWeb({"boards-api.greenhouse.io/v1/boards/janestreet/jobs":
                   (repo / "sources/greenhouse/fixtures/janestreet.json").read_text()})
    store = Store(work / "data" / "opp.db")
    pipeline = Pipeline(config, store, http=make_http(web), device="cpu")
    for name in pipeline.sources:
        pipeline.collect(name)
    pipeline.process()
    pipeline.store.set_meta("device", "cpu")
    client = TestClient(create_app(config, store))
    client.headers["Authorization"] = f"Bearer {Tokens(store).issue_admin()}"
    return client, store


def shorten(value: Any, depth: int = 0) -> Any:
    """Make a response readable: long text cut, long lists and wide objects abbreviated."""
    if isinstance(value, str):
        value = TIME.sub(FIXED_TIME, value)
        return value if len(value) <= 110 else value[:107] + "..."
    if isinstance(value, list):
        n = 1 if value and isinstance(value[0], dict) else 3     # one example object is enough
        keep = [shorten(v, depth + 1) for v in value[:n]]
        return keep + [f"... {len(value) - n} more"] if len(value) > n else keep
    if isinstance(value, dict):
        limit = 30 if depth <= 2 else 12
        out = {k: shorten(v, depth + 1) for k, v in list(value.items())[:limit]}
        if len(value) > limit:
            out["..."] = f"{len(value) - limit} more"
        return out
    return value


def pretty(value: Any) -> str:
    return json.dumps(shorten(value), indent=2, ensure_ascii=False)


# -- OpenAPI -> markdown -----------------------------------------------------------------------------

def ref_name(ref: str) -> str:
    return ref.rsplit("/", 1)[-1]


def type_of(schema: dict[str, Any]) -> str:
    """A readable type for a JSON Schema fragment, linking model names."""
    if "$ref" in schema:
        name = ref_name(schema["$ref"])
        return f"[{name}](#{name.lower()})"
    if "allOf" in schema and len(schema["allOf"]) == 1:
        return type_of(schema["allOf"][0])
    if "anyOf" in schema:
        parts = [type_of(s) for s in schema["anyOf"] if s.get("type") != "null"]
        text = " or ".join(parts) or "any"
        return text + (" or null" if any(s.get("type") == "null" for s in schema["anyOf"]) else "")
    if "enum" in schema:
        return " | ".join(f"`{v}`" for v in schema["enum"])
    kind = schema.get("type", "any")
    if kind == "array":
        return f"list of {type_of(schema.get('items', {}))}"
    if kind == "object" and "additionalProperties" in schema and isinstance(schema["additionalProperties"], dict):
        return f"object of {type_of(schema['additionalProperties'])}"
    return {"integer": "integer", "number": "number", "string": "string", "boolean": "boolean", "object": "object"}.get(kind, kind)


def cell(text: Any) -> str:
    return str(text if text not in (None, "") else "").replace("|", "\\|").replace("\n", " ")


def default_of(param: dict[str, Any]) -> str:
    schema = param.get("schema", {})
    if "default" in schema:
        return f"`{json.dumps(schema['default'])}`" if schema["default"] not in ([], "") else "none"
    return "required" if param.get("required") else "none"


def model_section(name: str, schema: dict[str, Any]) -> str:
    rows = [(f"`{prop}`", type_of(p), p.get("description", "")) for prop, p in schema.get("properties", {}).items()]
    out = [f"### {name}\n"]
    if schema.get("description"):
        out.append(schema["description"].strip().split("\n\n")[0] + "\n")
    out.append("| Field | Type | Meaning |\n|---|---|---|")
    out += [f"| {a} | {cell(b)} | {cell(c)} |" for a, b, c in rows]
    return "\n".join(out) + "\n"


class Example:
    def __init__(self, title: str, method: str, path: str, curl_path: str | None = None, body: Any = None,
                 show: Any = None, text_lines: int = 0, before: Any = None, after: Any = None):
        self.title, self.method, self.path, self.body = title, method, path, body
        self.curl_path, self.show, self.text_lines = curl_path or path, show, text_lines
        self.before, self.after = before, after       # set up and undo what the call changes, so examples never affect each other


def examples(client: Any, store: Any) -> dict[str, list[Example]]:
    """The example calls shown per endpoint, with the ids they need discovered from the sample data."""
    feed = "/feeds/study-abroad"
    trader = client.get(f"{feed}/items", params={"q": "trader"}).json()["items"]
    item_id = (trader or client.get(f"{feed}/items").json()["items"])[0]["id"]
    dropped = store._query("SELECT item_id FROM feed_items WHERE feed = 'study-abroad' AND verdict = 'dropped' LIMIT 1")
    return {
        "GET /feeds": [Example("The feeds, with what each shows", "GET", "/feeds")],
        "GET /feeds/{feed}": [Example("One feed: its definition, counts and ranker", "GET", feed)],
        "GET /feeds/{feed}/items": [
            Example("The top of a feed", "GET", f"{feed}/items", f"{feed}/items?limit=1"),
            Example("Scholarships and programmes you can apply to, soonest deadline first", "GET", f"{feed}/items",
                    f"{feed}/items?kind=scholarship&tag=eligible&sort=deadline&limit=1"),
            Example("Items about one topic, from one source, a page at a time", "GET", f"{feed}/items",
                    f"{feed}/items?topic=finance&source=greenhouse&sort=newest&limit=1&offset=0"),
            Example("A calendar to subscribe to (first lines)", "GET", f"{feed}/items", f"{feed}/items?format=ics&min_score=0.5", text_lines=14)],
        "GET /feeds/{feed}/items/{item_id}": [Example("One item with everything known about it, as this feed sees it", "GET", f"{feed}/items/{item_id}")],
        "POST /feeds/{feed}/items/{item_id}/label": [Example("Mark an item as applied (in this feed only)", "POST", f"{feed}/items/{item_id}/label", body={"label": "applied"})],
        "GET /feeds/{feed}/explain/{item_id}": [Example("Why an item is in the feed", "GET", f"{feed}/explain/{item_id}")]
                                                + ([Example("Why an item is not", "GET", f"{feed}/explain/{dropped[0][0]}")] if dropped else []),
        "GET /feeds/{feed}/definition": [Example("A feed as written, ready to edit", "GET", f"{feed}/definition")],
        "POST /feeds/preview": [Example("Try a draft on the corpus before saving it", "POST", "/feeds/preview", body={
            "name": "reading-list", "feed": {"title": "Reading list", "interests": {"topics": ["finance.quant"]}}})],
        "PUT /feeds/{feed}": [Example("Create a feed (or replace one made in the page)", "PUT", "/feeds/reading-list", body=SAMPLE_DRAFT,
                                      after=lambda c, s: s.delete_feed_def("feed", "reading-list"))],
        "DELETE /feeds/{feed}": [Example("Delete a feed made in the page", "DELETE", "/feeds/reading-list",
                                         before=lambda c, s: s.save_feed_def("feed", "reading-list", SAMPLE_DRAFT),
                                         after=lambda c, s: s.delete_feed_def("feed", "reading-list"))],
        "GET /profiles": [Example("The profiles and which feeds use them", "GET", "/profiles")],
        "PUT /profiles/{name}": [Example("Create a profile (or replace one made in the page)", "PUT", "/profiles/exchange-student",
                                         body={"title": "An exchange student", "eligibility": {"citizenship": "EU", "study_country": "NL", "year_of_study": 2}},
                                         after=lambda c, s: s.delete_feed_def("profile", "exchange-student"))],
        "DELETE /profiles/{name}": [Example("Delete a profile no feed uses", "DELETE", "/profiles/exchange-student",
                                            before=lambda c, s: s.save_feed_def("profile", "exchange-student", {"title": "x"}),
                                            after=lambda c, s: s.delete_feed_def("profile", "exchange-student"))],
        "GET /opportunities": [Example("Everything every feed keeps, once, best first", "GET", "/opportunities", "/opportunities?limit=1"),
                               Example("Only what one feed keeps and you can apply to", "GET", "/opportunities",
                                       "/opportunities?feed=study-abroad&verdict=eligible&sort=deadline&limit=1")],
        "POST /opportunities/{item_id}/label": [Example("Save an item in every feed that keeps it", "POST", f"/opportunities/{item_id}/label", body={"label": "saved"})],
        "GET /healthz": [Example("Liveness, for a supervisor", "GET", "/healthz")],
        "GET /corpus/items": [Example("The newest opportunities, whoever they suit", "GET", "/corpus/items", "/corpus/items?limit=1")],
        "GET /corpus/items/{item_id}": [Example("One opportunity with no feed's opinion of it", "GET", f"/corpus/items/{item_id}")],
        "GET /domains": [Example("The topic vocabulary (first entries)", "GET", "/domains")],
        "GET /sources": [Example("All sources and connectors", "GET", "/sources")],
        "GET /sources/{name}": [Example("What Greenhouse provides and how often each field is filled", "GET", "/sources/greenhouse")],
        "GET /sources/{name}/records": [Example("The native record of one posting, as Greenhouse sent it", "GET", "/sources/greenhouse/records",
                                                "/sources/greenhouse/records?limit=1")],
        "GET /plugins": [Example("The processing stages", "GET", "/plugins", "/plugins?kind=stages")],
        "GET /schema": [Example("The whole data model (abbreviated)", "GET", "/schema")],
        "POST /ingest": [Example("Push one item in from a page watcher (operator token)", "POST", "/ingest",
                                 body={"url": "https://www.imc.com/prosperity", "title": "IMC Prosperity 4",
                                       "source": "watch:imc", "deadline": "2099-02-01"})],
        "GET /health": [Example("Health of a freshly processed system", "GET", "/health")],
    }


def curl_command(ex: Example) -> str:
    base = "http://127.0.0.1:8080"
    auth = "" if ex.path in ("/health", "/healthz") else " -H \"Authorization: Bearer $TOKEN\""
    if ex.method == "GET":
        return f"curl{auth} '{base}{ex.curl_path}'"
    if ex.body is None:
        return f"curl -X {ex.method}{auth} '{base}{ex.curl_path}'"
    return (f"curl -X {ex.method}{auth} '{base}{ex.curl_path}' -H 'content-type: application/json' \\\n     -d '{json.dumps(ex.body)}'")


def run_example(client: Any, ex: Example, store: Any = None) -> str:
    if ex.before:
        ex.before(client, store)
    try:
        response = client.request(ex.method, ex.curl_path if ex.method == "GET" else ex.path, json=ex.body)
    finally:
        if ex.after:
            ex.after(client, store)
    if response.status_code == 204:
        return "// HTTP 204: no body"
    if "json" not in response.headers.get("content-type", ""):
        lines = response.text.replace("\r\n", "\n").splitlines()[: ex.text_lines or 12]
        return re.sub(r"DTSTAMP:\d{8}T\d{6}Z", "DTSTAMP:20261106T080000Z", "\n".join(lines) + "\n...")
    data = response.json()
    if ex.path.startswith("/sources/") and not ex.path.endswith("/records"):
        data = {k: ("... (the manifest, the JSON Schema of the records and of the parameters; see GET /schema)" if k in ("manifest", "record_schema", "params_schema") else v)
                for k, v in data.items()}
        data["fields_table"] = data["fields_table"][:3]
    if ex.path == "/schema":
        data = {"item": {"title": data["item"]["title"], "properties": "..."}, "vocabularies": data["vocabularies"],
                "sources": {"greenhouse": {"title": data["sources"]["greenhouse"]["title"], "record_schema": "..."}, "...": "..."}}
    status = "" if response.status_code == 200 else f"// HTTP {response.status_code}\n"
    return status + pretty(data)


def _registered() -> tuple:
    """What is registered right now: the API pages depend on it, so it keys their cache."""
    from opp.core import registry
    return tuple((kind, tuple(registry.names(kind))) for kind in registry.KINDS)


def render_api_md() -> str:
    return _render_api_md(_registered())


@functools.lru_cache(maxsize=4)
def _render_api_md(registered: tuple) -> str:
    client, store = sample_client()
    spec = client.get("/openapi.json").json()
    shown = examples(client, store)

    out = ["# API reference\n",
           "_Generated by `opp docs` from the running API's OpenAPI spec; the example responses come from a small sample dataset "
           "built from recorded fixtures. The live, interactive version is at `/docs` on the running server._\n",
           "## Conventions\n",
           "- **Base address:** `http://127.0.0.1:8080`. The server binds to localhost only; reach it from other devices over a VPN.",
           "- **Authentication:** with `auth: tokens` (the default) and at least one feed defined, every call except `/health` needs "
           "a token: `Authorization: Bearer <token>`. A **feed token** reads and labels only its own feed; the **operator token** "
           "sees every feed and may call `/ingest`. `opp feed token NAME` prints a feed's token once (only a hash is stored); "
           "`opp feed token --admin` does the same for the operator. On `GET`, `?token=<token>` also works, for calendars and "
           "feed readers that cannot set headers; URLs end up in logs, so treat such a link as a password. "
           "With `auth: none`, or no feeds defined, the API is open and `/feed` and `/items` mean the default feed. "
           "A token for another feed is refused with `403`, a missing or unknown one with `401`.",
           "- **The page:** `GET /` serves the [web page](page.md), which uses `/opportunities`, `/feeds`, `/feeds/preview`, `/corpus/items` and "
           "`/domains` in open mode (`auth: none`). `GET /healthz` is a liveness check for a supervisor; `GET /health` also says whether "
           "processing is current.",
           "- **Formats:** JSON, except `/feeds/{feed}/items?format=ics` (iCalendar) and `format=atom` (Atom). Dates are ISO 8601 "
           "(`2026-12-16`); times are UTC (`2026-11-06T08:00:00Z`). Missing values are `null`, never omitted.",
           "- **Ids:** an item's `id` is a stable hash of its canonical URL, so it survives re-collecting and rebuilding, and is the "
           "same in every feed and in the corpus.",
           "- **Corpus and feeds:** `/corpus/...` is what is true of an opportunity for everyone; `/feeds/{feed}/...` is one feed's "
           "view of it (verdict, score, status, labels). Labelling an item in one feed never changes another.",
           "- **Paging:** the item listings and the record listing take `limit` (1-500) and `offset`, and return `total`.",
           "- **Errors:** `401`/`403` for a missing, unknown or foreign token, `404` for an unknown feed, item or source, `400` for an "
           "unknown format, `422` for a parameter of the wrong type or out of range (the body lists what is wrong), `503` from "
           "`/health` when processing is stale. Error bodies are `{\"detail\": \"...\"}`.",
           "- **Browsers:** a web page can read the API only if its origin is listed under `cors_origins` in `pipeline.yaml`; "
           "writes (label, ingest) are never allowed from a web page.",
           "- **Former names:** the single-person addresses `/feed`, `/feed/{id}`, `/items` and `/items/{id}` still answer, as aliases "
           "for the default feed, when `auth: none` (or no feeds are defined); `/sources/recurring`, `/sources/imap` and "
           "`/sources/ingest` resolve to `curated_file`, `mailbox` and `push`.\n",
           "## Endpoints\n"]
    tag_desc = {t["name"]: t["description"] for t in spec.get("tags", [])}
    by_tag: dict[str, list[tuple[str, str, dict]]] = {}
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            by_tag.setdefault(op["tags"][0], []).append((method.upper(), path, op))
    for tag in tag_desc:
        out += [f"### {tag.capitalize()}\n", tag_desc[tag] + "\n"]
        for method, path, op in by_tag.get(tag, []):
            key = f"{method} {path}"
            out += [f"#### `{method} {path}`\n", (op.get("description") or op.get("summary", "")).strip() + "\n"]
            params = op.get("parameters", [])
            if params:
                out.append("| Parameter | In | Type | Default | Meaning |\n|---|---|---|---|---|")
                out += [f"| `{p['name']}` | {p['in']} | {cell(type_of(p['schema']))} | {default_of(p)} | {cell(p.get('description'))} |" for p in params]
                out.append("")
            body = op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
            if body:
                out.append(f"**Body:** {type_of(body)}\n")
            for code, resp in op["responses"].items():
                schema = resp.get("content", {}).get("application/json", {}).get("schema")
                if code == "422":
                    continue
                note = f"**Response {code}:** " + (resp.get("description", "") if code != "200" else "")
                if schema:
                    note = f"**Response {code}:** {type_of(schema)}"
                out.append(note.strip() + "\n")
            for ex in shown.get(key, []):
                body_text = run_example(client, ex, store)
                fence = "text" if body_text.startswith("BEGIN:") else "json"
                out += [f"**Example: {ex.title}**\n", "```bash", curl_command(ex), "```\n", f"```{fence}", body_text, "```\n"]
    out.append("## Models\n")
    out.append("Every response is one of these. Every field is present in every response; `null` means unknown or not applicable.\n")
    for name, schema in spec["components"]["schemas"].items():
        if name not in ("HTTPValidationError", "ValidationError"):
            out.append(model_section(name, schema))
    out.append("_The `422` error body follows FastAPI's standard validation format (`detail` is a list of `{loc, msg, type}`)._\n")
    return "\n".join(out)


# -- CLI -> markdown ---------------------------------------------------------------------------------

@functools.lru_cache(maxsize=1)
def render_cli_md() -> str:
    from opp.cli import build_parser

    parser = build_parser()
    subparsers = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    out = ["# Command-line reference\n",
           "_Generated by `opp docs` from the argument parser._\n",
           f"`{parser.prog}` {parser.description}\n",
           "## Global options\n", "Put these before the command: `opp --config my.yaml check`.\n",
           "| Option | Meaning |\n|---|---|"]
    for action in parser._actions:
        if action.option_strings and not isinstance(action, argparse._HelpAction):
            out.append(f"| `{', '.join(action.option_strings)}` | {cell(action.help)} |")
    out += ["", "**Environment:** `OPP_CONFIG` (config path), `OPP_DATA` (data directory), `OPP_HOST` / `OPP_PORT` (for `serve`), "
            "`OPP_SOLVER` (FlareSolverr address, overrides `solver:`), `OPP_SOURCES` / `OPP_PLUGINS` (plugin folders), "
            "`OPP_CONTACT` (contact address for the User-Agent), `OPP_AUTH` (`tokens` or `none`).\n", parser.epilog + "\n", "## Commands\n",
            "| Command | Does |\n|---|---|"]
    help_of = {a.dest: a.help for a in subparsers._choices_actions}
    for name in subparsers.choices:
        out.append(f"| [`{name}`](#opp-{name}) | {help_of[name]} |")
    out.append("")
    for name, sub in subparsers.choices.items():
        out += [f"### `opp {name}`\n", sub.description + "\n"]
        usage = sub.format_usage().replace("usage: ", "").strip()
        out += ["```text", usage, "```\n"]
        args = [a for a in sub._actions if not isinstance(a, argparse._HelpAction)]
        if args:
            out.append("| Argument | Meaning |\n|---|---|")
            for a in args:
                label = ", ".join(a.option_strings) if a.option_strings else a.dest
                extra = f" Choices: {', '.join(f'`{c}`' for c in a.choices)}." if a.choices else ""
                default = f" Default: `{a.default}`." if a.option_strings and a.default not in (None, False, argparse.SUPPRESS) else ""
                out.append(f"| `{label}` | {cell(a.help)}{extra}{default} |")
            out.append("")
    return "\n".join(out)
