"""Scaffolding: `opp new-source` and `opp new-plugin` create folders that already pass their contract.

A new source is a thin layer over a connector's Reader: replace the example endpoint, record a
real response in fixtures/, declare every field in schema.py and write `to_item()`. Then run
`opp docs` and the folder's tests.
"""

from __future__ import annotations

import re
from pathlib import Path
from string import Template

NAME = re.compile(r"^[a-z][a-z0-9_]*$")
SOURCE_CONNECTORS = ("json_api", "rss", "html_list")
PLUGIN_KINDS = ("stage", "format", "connector")

# -- sources ----------------------------------------------------------------------------------

SOURCE_MANIFEST = """kind: source
name: $name
title: $title
description: >
  What this source is, who runs it, and what it gives us. Say which parts are public and which need an account.
homepage: https://example.org
access: $access
connector: $connector
rate_limit: null            # the site's published limit, if any
terms: null                 # attribution / link-back rules
default_every: 24h
kinds: [job]                # Item kinds this source produces
status: experimental        # stable once checked against live responses with `opp check`
fixtures:
  routes:
    $route: $fixture
"""

SOURCE_TEST = """from opp.core import registry
from opp.testing import source_fixture


def feed():
    cls = registry.get("source", "$name")
    return cls(cls.Params())


def test_maps_the_recorded_response(web, ctx):
    web.routes["$route"] = source_fixture(__file__, "$fixture")
    f = feed()
    items = [f.to_item(r) for r in f.fetch(ctx)]
    assert items and items[0].source == "$name" and items[0].url.startswith("https://")
"""

SOURCES = {
    "json_api": dict(access="api", route="example.test/$name.json", fixture="example.json",
        schema='''    id: str = Field(description="The source's own id")
    title: str = Field(description="Title")
    url: str = Field(description="Address of the posting")
    description: str = Field("", description="Free text")
''',
        imports="from opp_plugins.connectors.json_api.reader import JsonReader",
        params='''        url: str = Field("https://example.test/$name.json", description="Endpoint to read")''',
        reader='''        return JsonReader(self.params.url, targets=[self.instance_name], items="items")''',
        to_item='''        return Item.new(url=r.url, title=r.title, source="$name", kind="job", description=r.description)''',
        example='''{"items": [{"id": "1", "title": "Example role", "url": "https://example.test/jobs/1",
            "description": "Replace with a real recorded response."}]}
'''),
    "rss": dict(access="rss", route="example.test/$name/feed.xml", fixture="feed.xml",
        schema='''    id: str = Field(description="Entry guid")
    title: str = Field(description="Entry title")
    link: str = Field(description="Entry link")
    summary: str = Field("", description="Entry summary or content (HTML)")
    published: str | None = Field(None, description="Publication time as the feed gives it")
''',
        imports="from opp_plugins.connectors.rss.reader import RssReader",
        params='''        feed: str = Field("https://example.test/$name/feed.xml", description="Feed address")''',
        reader='''        return RssReader([self.params.feed], require=("link", "title"),
                         fields={"id": "id", "title": "title", "link": "link", "summary": "summary", "published": "published"})''',
        to_item='''        return Item.new(url=r.link, title=r.title, source="$name", kind="job", description=r.summary)''',
        example='''<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Example</title><link>https://example.test</link><description>Example</description>
  <item><title>Example role</title><link>https://example.test/jobs/1</link><guid>https://example.test/jobs/1</guid>
    <description>Replace with a real recorded feed.</description><pubDate>Mon, 02 Nov 2026 09:00:00 +0000</pubDate></item>
</channel></rss>
'''),
    "html_list": dict(access="html", route="example.test/$name/listing.html", fixture="listing.html",
        schema='''    page: str = Field(description="Listing page it was found on")
    title: str = Field(description="Text of the title element")
    link: str = Field(description="Absolute address of the item")
    description: str = Field("", description="Text of the description element")
    deadline: str | None = Field(None, description="Text of the deadline element")
''',
        imports="from opp_plugins.connectors.html_list.reader import ListingReader",
        params='''        page: str = Field("https://example.test/$name/listing.html", description="Listing page")''',
        reader='''        return ListingReader([self.params.page], item="li.opportunity", title="a", description="p")''',
        to_item='''        return Item.new(url=r.link, title=r.title, source="$name", kind="job", description=r.description)''',
        example='''<html><body><ul>
  <li class="opportunity"><a href="/jobs/1">Example role</a><p>Replace with a real recorded page.</p></li>
</ul></body></html>
'''),
}

SOURCE_SCHEMA = '''from __future__ import annotations

from pydantic import Field

from opp.core.feed import Record as Base


class Record(Base):
    """One entry as the source sends it. Declare EVERY field it provides, with a description."""

$schema'''

SOURCE_CODE = '''"""$title."""

from __future__ import annotations

from pydantic import BaseModel, Field

from opp.core.feed import Feed
from opp.core.item import Item
from opp.core.plugin import Reader
from opp.core.registry import source

$imports

from .schema import Record


@source("$name")
class $cls(Feed):
    Record = Record

    class Params(BaseModel):
$params

    def reader(self) -> Reader:
$reader

    def to_item(self, r: Record) -> Item:
        """Map one native record to the normalised Item. Pure: no network, no clock."""
$to_item
'''

# -- stages, formats, connectors ----------------------------------------------------------

STAGE = {
    "plugin.yaml": """kind: stage
name: $name
title: $title
description: >
  What this stage does to each item.
reads: [title]
writes: [tags]
""",
    "plugin.py": '''"""$title: tags items whose title contains a word (replace with the real step)."""

from __future__ import annotations

from pydantic import BaseModel, Field

from opp.core.item import Item
from opp.core.plugin import Context, Stage
from opp.core.registry import stage


@stage("$name")
class $cls(Stage):
    class Params(BaseModel):
        word: str = Field("intern", description="Word to look for in the title")
        tag: str = Field("$name", description="Tag to add")

    def run(self, items: list[Item], ctx: Context) -> list[Item]:
        for item in items:
            if self.params.word in item.title.lower() and self.params.tag not in item.tags:
                item.tags.append(self.params.tag)
        return items
''',
    "tests/test_$name.py": '''from opp.core import registry
from opp.testing import make_item


def test_tags_matching_titles(ctx):
    cls = registry.get("stage", "$name")
    out = cls(cls.Params()).run([make_item("Quant Intern"), make_item("Quant Trader")], ctx)
    assert ["$name" in i.tags for i in out] == [True, False]
''',
}

FORMAT = {
    "plugin.yaml": """kind: format
name: $name
title: $title
description: >
  What this format renders and who reads it.
media_type: "text/plain; charset=utf-8"
""",
    "plugin.py": '''"""$title: one line per item (replace with the real format)."""

from __future__ import annotations

from typing import ClassVar

from pydantic import BaseModel

from opp.core.item import Item
from opp.core.plugin import Format
from opp.core.registry import format


@format("$name")
class $cls(Format):
    media_type: ClassVar[str] = "text/plain; charset=utf-8"

    class Params(BaseModel):
        pass

    def render(self, items: list[Item]) -> str:
        return "".join(f"{i.title}\\t{i.url}\\n" for i in items)
''',
    "tests/test_$name.py": '''from opp.core import registry
from opp.testing import make_item


def test_one_line_per_item():
    cls = registry.get("format", "$name")
    out = cls(cls.Params()).render([make_item("A"), make_item("B")])
    assert out.count("\\n") == 2 and out.startswith("A\\t")
''',
}

CONNECTOR = {
    "plugin.yaml": """kind: connector
name: $name
title: $title
description: >
  How this connector reads data, and which kinds of sites need it.
provides: [${cls}Reader]
access: api
default_every: 24h
fixtures:
  routes:
    example.test/$name.txt: lines.txt
  params: {url: "https://example.test/$name.txt"}
""",
    "reader.py": '''"""${cls}Reader: one record per line of a text resource, as "title | url" (replace with the real reading)."""

from __future__ import annotations

from typing import Iterable

from opp.core.plugin import Context


class ${cls}Reader:
    """Reads `url` and yields {title, url} for each non-empty "title | url" line."""

    def __init__(self, url: str):
        self.url = url

    def targets(self) -> list[str]:
        return [self.url]

    def read(self, url: str, ctx: Context) -> Iterable[dict]:
        for line in ctx.http.get(url).text.splitlines():
            if "|" in line:
                title, link = (part.strip() for part in line.split("|", 1))
                yield {"title": title, "url": link}
''',
    "schema.py": '''from __future__ import annotations

from pydantic import Field

from opp.core.feed import Record as Base


class Record(Base):
    """One line read by the generic plugin."""

    title: str = Field(description="Text before the bar")
    url: str = Field(description="Text after the bar")
''',
    "plugin.py": '''"""$title: the generic plugin, so `use: $name` works from pipeline.yaml."""

from __future__ import annotations

from pydantic import BaseModel, Field

from opp.core.feed import Feed
from opp.core.item import Item
from opp.core.plugin import Reader
from opp.core.registry import source

from .reader import ${cls}Reader
from .schema import Record


@source("$name")
class $cls(Feed):
    Record = Record

    class Params(BaseModel):
        url: str = Field(description="Address to read")

    def reader(self) -> Reader:
        return ${cls}Reader(self.params.url)

    def to_item(self, r: Record) -> Item:
        return Item.new(url=r.url, title=r.title, source=self.instance_name)
''',
    "fixtures/lines.txt": "Example role | https://example.test/jobs/1\n",
    "tests/test_$name.py": '''from opp.core.pipeline import PluginSpec, instantiate


def test_reads_lines(web, ctx):
    web.routes["example.test/$name.txt"] = "A | https://example.test/a\\nnot a record\\nB | https://example.test/b\\n"
    feed = instantiate(PluginSpec("source", "$name", "$name", {"url": "https://example.test/$name.txt"}))
    assert [feed.to_item(r).title for r in feed.fetch(ctx)] == ["A", "B"]
''',
}

PLUGIN_TEMPLATES = {"stage": ("stages", STAGE), "format": ("formats", FORMAT), "connector": ("connectors", CONNECTOR)}


def _check_name(name: str, folder: Path) -> None:
    if not NAME.match(name):
        raise ValueError("a name is lowercase letters, digits and underscores, starting with a letter")
    if folder.exists():
        raise FileExistsError(f"{folder} already exists")


def _write(folder: Path, files: dict[str, str], values: dict[str, str]) -> Path:
    for relative, template in files.items():
        path = folder / Template(relative).substitute(values)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(Template(template).substitute(values))
    return folder


def _values(name: str) -> dict[str, str]:
    return {"name": name, "title": name.replace("_", " ").title(),
            "cls": "".join(p.capitalize() for p in name.split("_"))}


def create_source(sources_dir: Path, name: str, connector: str = "json_api") -> Path:
    """A source folder built on `connector`'s Reader, with a recorded example response."""
    if connector not in SOURCE_CONNECTORS:
        raise ValueError(f"connector must be one of {', '.join(SOURCE_CONNECTORS)}")
    folder = sources_dir / name
    _check_name(name, folder)
    spec, values = SOURCES[connector], _values(name)
    values = {**values, "connector": connector, "access": spec["access"],
              "route": Template(spec["route"]).substitute(values), "fixture": spec["fixture"]}
    parts = {k: Template(spec[k]).substitute(values) for k in ("schema", "imports", "params", "reader", "to_item")}
    files = {"plugin.yaml": SOURCE_MANIFEST, "schema.py": SOURCE_SCHEMA, "plugin.py": SOURCE_CODE,
             f"fixtures/{spec['fixture']}": spec["example"], "tests/test_$name.py": SOURCE_TEST}
    return _write(folder, files, {**values, **parts})


def create_plugin(plugins_dir: Path, kind: str, name: str) -> Path:
    """A stage, format or connector folder with a working example and its test."""
    if kind not in PLUGIN_TEMPLATES:
        raise ValueError(f"kind must be one of {', '.join(PLUGIN_TEMPLATES)}")
    subdir, files = PLUGIN_TEMPLATES[kind]
    folder = plugins_dir / subdir / name
    _check_name(name, folder)
    return _write(folder, files, _values(name))
