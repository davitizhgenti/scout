import json

import pytest

from scout.testing import write_project
from scout.cli import main

RECURRING_ONLY = """
profile: config/profile.md
sources:
  - use: recurring
stages: [normalize, dedup, extract, {use: classify, model: null}, eligibility, rank]
formats: [ics]
"""


@pytest.fixture
def args(tmp_path):
    config = write_project(tmp_path, RECURRING_ONLY, feeds=False)
    return ["--config", str(config), "--data", str(tmp_path / "data")]


def test_collect_process_and_backup(args, capsys, tmp_path):
    entries = (tmp_path / "config" / "recurring.yaml").read_text().count("- title:")
    assert main([*args, "collect", "recurring"]) == 0
    assert f"recurring: {entries} items, {entries} new" in capsys.readouterr().out
    assert main([*args, "process"]) == 0
    assert "items saved" in capsys.readouterr().out
    assert main([*args, "process", "--all"]) == 0
    assert main([*args, "backup"]) == 0
    assert list((tmp_path / "data" / "backups").glob("*/sources/recurring.db"))


def test_dry_run_prints_json_lines(args, capsys):
    assert main([*args, "collect", "recurring", "--dry-run"]) == 0
    out = capsys.readouterr()
    lines = [json.loads(line) for line in out.out.splitlines()]
    assert any(line["title"].startswith("ETH Excellence Scholarship") for line in lines)
    assert "nothing stored" in out.err


def test_check(args, capsys):
    assert main([*args, "check"]) == 0
    out = capsys.readouterr().out
    assert "config ok: 1 sources, 6 stages, 1 formats" in out and "1/1 checks passed" in out


def test_train(tmp_path, capsys):
    config = write_project(tmp_path, RECURRING_ONLY)                     # with the test feed `me`: rank learns per feed
    assert main(["--config", str(config), "--data", str(tmp_path / "data"), "train"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["rank@me"]["live"] == "rules"


def test_unknown_source(args, capsys):
    assert main([*args, "collect", "nope"]) == 1
    assert "no source named 'nope'" in capsys.readouterr().err


def test_config_error_exit_code(tmp_path, capsys):
    config = write_project(tmp_path, "sources:\n  - use: nope\n")
    assert main(["--config", str(config), "--data", str(tmp_path / "d"), "check"]) == 2
    assert "unknown source 'nope'" in capsys.readouterr().err


def test_sources_lists_every_source(args, capsys):
    assert main([*args, "sources"]) == 0
    out = capsys.readouterr().out
    for name in ("greenhouse", "sirop_search", "eurodesk", "push", "mailbox", "curated_file"):
        assert name in out
    assert "needs FlareSolverr" in out and "$IMAP_PASSWORD" in out


@pytest.fixture
def isolated_registry():
    """Snapshot the process-wide registry and restore it, so plugins a test creates cannot leak."""
    import copy
    import sys
    from scout.core import registry
    saved = {name: copy.copy(getattr(registry, name)) for name in
             ("_plugin_dirs", "_source_dirs", "_loaded_dirs", "_loaded_folders", "load_errors")}
    saved_registry = {k: dict(v) for k, v in registry._registry.items()}
    saved_aliases = {k: dict(v) for k, v in registry._aliases.items()}
    modules = set(sys.modules)
    yield
    for name, value in saved.items():
        current = getattr(registry, name)
        current.clear()
        current.update(value) if isinstance(current, (set, dict)) else current.extend(value)
    for kind in registry.KINDS:
        registry._registry[kind].clear(); registry._registry[kind].update(saved_registry[kind])
        registry._aliases[kind].clear(); registry._aliases[kind].update(saved_aliases[kind])
    for name in set(sys.modules) - modules:
        if name.startswith((registry.SOURCES_PACKAGE, registry.PLUGINS_PACKAGE)):
            del sys.modules[name]


def scratch_project(tmp_path):
    from scout.testing import write_project
    sources, plugins = tmp_path / "sources", tmp_path / "plugins"
    sources.mkdir()
    plugins.mkdir()
    config = write_project(tmp_path, f"sources: []\nstages: []\nformats: []\n")
    return ["--config", str(config), "--data", str(tmp_path / "data")], sources, plugins


@pytest.mark.parametrize("connector", ["json_api", "rss", "html_list"])
def test_new_source_on_each_connector_works_out_of_the_box(connector, tmp_path, web, ctx, isolated_registry):
    from scout.core import registry
    from scout.core.scaffold import create_source
    folder = create_source(tmp_path / "sources", f"probe_{connector}", connector)
    registry.use_sources_dir(tmp_path / "sources")
    registry.rescan()
    cls = registry.get("source", folder.name)
    assert cls.manifest.connector == connector and folder.name not in registry.load_errors
    for route, file in cls.manifest.fixtures.routes.items():
        web.routes[route] = (folder / "fixtures" / file).read_text()
    feed = cls(cls.Params())
    items = [feed.to_item(r) for r in feed.records(ctx)]
    assert [i.source for i in items] == [folder.name] and items[0].url.startswith("https://example.test/")
    for f in ("plugin.yaml", "schema.py", "plugin.py", f"tests/test_{folder.name}.py"):
        assert (folder / f).is_file(), f


def test_new_source_command(tmp_path, capsys, isolated_registry):
    from scout.testing import write_project
    sources = tmp_path / "sources"
    sources.mkdir()
    config = write_project(tmp_path, f"sources_dir: {sources}\nsources: []\nstages: []\nformats: []\n")
    base = ["--config", str(config), "--data", str(tmp_path / "data")]
    assert main([*base, "new-source", "scaffold_probe", "--connector", "rss"]) == 0
    assert "Available data" in (sources / "scaffold_probe" / "README.md").read_text()       # docs generated
    assert main([*base, "new-source", "scaffold_probe"]) == 1             # never overwrites
    assert main([*base, "new-source", "Bad-Name"]) == 1
    assert "already exists" in capsys.readouterr().err


@pytest.mark.parametrize("kind", ["stage", "format", "connector"])
def test_new_plugin_works_out_of_the_box(kind, tmp_path, web, ctx, isolated_registry):
    from scout.core import registry
    from scout.core.docgen import render_readme
    from scout.core.scaffold import create_plugin
    from scout.testing import make_item
    folder = create_plugin(tmp_path / "plugins", kind, f"probe_{kind}")
    registry.use_plugins_dir(tmp_path / "plugins")
    registry.rescan()
    assert folder.name not in registry.load_errors, registry.load_errors.get(folder.name)
    cls = registry.get({"connector": "source"}.get(kind, kind), folder.name)
    assert cls.manifest.kind == kind and render_readme(cls)
    if kind == "stage":
        out = cls(cls.Params()).run([make_item("Quant Intern")], ctx)
        assert set(cls.manifest.writes) == {"tags"} and folder.name in out[0].tags
    elif kind == "format":
        assert cls(cls.Params()).render([make_item("A")]).startswith("A\t")
    else:
        web.routes["example.test"] = (folder / "fixtures" / "lines.txt").read_text()
        feed = cls(cls.Params(url=f"https://example.test/{folder.name}.txt"))
        assert [feed.to_item(r).title for r in feed.records(ctx)] == ["Example role"]


def test_new_plugin_command(tmp_path, capsys, isolated_registry):
    from scout.testing import write_project
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    config = write_project(tmp_path, f"plugins_dir: {plugins}\nsources: []\nstages: []\nformats: []\n")
    base = ["--config", str(config), "--data", str(tmp_path / "data")]
    assert main([*base, "new-plugin", "stage", "probe_cmd"]) == 0
    assert (plugins / "stages" / "probe_cmd" / "README.md").is_file()
    assert main([*base, "new-plugin", "stage", "probe_cmd"]) == 1


def test_plugins_command(args, capsys):
    assert main([*args, "plugins"]) == 0
    out = capsys.readouterr().out
    assert "connectors" in out and "JsonReader" in out and "used by" in out and "writes kind" in out


def test_docs_command(tmp_path, capsys):
    from scout.testing import write_project
    config = write_project(tmp_path)
    base = ["--config", str(config), "--data", str(tmp_path / "data")]
    assert main([*base, "docs", "--check"]) == 1             # the temporary project has no docs/schema.md yet
    assert main([*base, "docs"]) == 0 and (tmp_path / "docs" / "schema.md").is_file()
    assert main([*base, "docs", "--check"]) == 0


class TestFeedCommands:
    def run(self, args, capsys, *argv):
        code = main([*args, *argv])
        out = capsys.readouterr()
        return code, out.out, out.err

    def test_no_feeds_yet(self, args, capsys):
        code, out, _ = self.run(args, capsys, "feeds")
        assert code == 0 and "no feeds defined" in out and "scout feed new" in out

    def test_new_writes_a_valid_feed_and_a_profile_template(self, args, capsys, tmp_path):
        code, out, _ = self.run(args, capsys, "feed", "new", "study-abroad", "--profile", "me")
        assert code == 0 and "study-abroad.yaml" in out and "me.yaml" in out
        assert (tmp_path / "config/feeds/study-abroad.yaml").read_text().count("profile: me") == 1
        assert (tmp_path / "config/profiles/me.yaml").exists()
        code, out, _ = self.run(args, capsys, "check")                       # the templates are valid as written
        assert code == 0 and "feeds ok: 1 defined" in out

    def test_new_refuses_to_overwrite_and_bad_names(self, args, capsys):
        assert self.run(args, capsys, "feed", "new", "a")[0] == 0
        code, _, err = self.run(args, capsys, "feed", "new", "a")
        assert code == 1 and "already exists" in err
        code, _, err = self.run(args, capsys, "feed", "new", "Bad Name")
        assert code == 2 and "lowercase" in err

    def test_an_existing_profile_is_left_alone(self, args, capsys, tmp_path):
        profile = tmp_path / "config/profiles/me.yaml"
        profile.parent.mkdir(parents=True)
        profile.write_text("title: Mine\neligibility: {citizenship: GE}\n")
        assert self.run(args, capsys, "feed", "new", "a", "--profile", "me")[0] == 0
        assert "citizenship: GE" in profile.read_text()

    def test_check_names_a_broken_feed(self, args, capsys, tmp_path):
        self.run(args, capsys, "feed", "new", "a")
        (tmp_path / "config/feeds/a.yaml").write_text("interests: {topics: []}\nranking: {no_such: 1}\n")
        code, out, _ = self.run(args, capsys, "check")
        assert code == 1 and "FAIL  feed a" in out and "no_such" in out

    def test_check_rejects_an_invalid_feed_file(self, args, capsys, tmp_path):
        (tmp_path / "config/feeds").mkdir(parents=True)
        (tmp_path / "config/feeds/a.yaml").write_text("colour: red\n")
        code, _, err = self.run(args, capsys, "check")
        assert code == 2 and "feed a.yaml" in err

    def test_token_explain_and_listing(self, args, capsys, tmp_path):
        self.run(args, capsys, "feed", "new", "a", "--profile", "me")
        self.run(args, capsys, "collect", "recurring")
        assert self.run(args, capsys, "process")[0] == 0
        code, out, _ = self.run(args, capsys, "feeds")
        assert code == 0 and out.splitlines()[1].startswith("a ")
        code, token, _ = self.run(args, capsys, "feed", "token", "a")
        assert code == 0 and token.strip().startswith("scout_")
        code, admin, _ = self.run(args, capsys, "feed", "token", "--admin")
        assert code == 0 and admin.strip().startswith("scout_") and admin != token
        from scout.core.feeds import Tokens
        from scout.core.store import Store
        tokens = Tokens(Store(tmp_path / "data/scout.db"))
        assert tokens.resolve(token.strip()).feed == "a" and tokens.resolve(admin.strip()).kind == "admin"
        item_id = Store(tmp_path / "data/scout.db")._query("SELECT item_id FROM feed_items WHERE feed = 'a' LIMIT 1")[0][0]
        code, out, _ = self.run(args, capsys, "feed", "explain", "a", item_id)
        assert code == 0 and json.loads(out)["decision"] == "kept"

    def test_usage_errors(self, args, capsys):
        assert self.run(args, capsys, "feed", "token")[0] == 2
        assert self.run(args, capsys, "feed", "token", "ghost")[0] == 1
        self.run(args, capsys, "feed", "new", "a")
        assert self.run(args, capsys, "feed", "explain", "a")[0] == 2
        assert self.run(args, capsys, "feed", "explain", "a", "nonexistent")[0] == 1

    def test_domains_lists_the_vocabulary(self, args, capsys, tmp_path):
        assert self.run(args, capsys, "domains")[0] == 1                       # no vocabulary in this project
        (tmp_path / "config/domains.yaml").write_text(
            "domains:\n  finance:\n    title: Finance\n    children:\n      quant: {title: Quant}\n")
        code, out, _ = self.run(args, capsys, "domains")
        assert code == 0 and "finance" in out and "  quant" in out

    def test_process_and_train_for_one_feed(self, args, capsys):
        self.run(args, capsys, "feed", "new", "a")
        assert self.run(args, capsys, "process", "--feed", "a")[0] == 0
        assert self.run(args, capsys, "process", "--feed", "ghost")[0] == 2
        assert self.run(args, capsys, "train", "--feed", "ghost")[0] == 2


def test_fetch_does_what_is_due_once(args, capsys):
    assert main([*args, "fetch"]) == 0
    first = capsys.readouterr().out
    assert "source:recurring" in first and "process" in first
    assert main([*args, "fetch"]) == 0
    assert "nothing was due" in capsys.readouterr().out
    assert main([*args, "fetch", "--all"]) == 0
    assert "source:recurring" in capsys.readouterr().out


def test_init_makes_a_configuration_without_overwriting(tmp_path, capsys):
    home = tmp_path / "home"
    assert main(["init", "--dir", str(home)]) == 0
    assert (home / "config" / "pipeline.yaml").exists() and (home / "personal" / "profiles" / "me.yaml").exists()
    (home / "personal" / "profiles" / "me.yaml").write_text("title: mine\n")
    assert main(["init", "--dir", str(home)]) == 0
    assert (home / "personal" / "profiles" / "me.yaml").read_text() == "title: mine\n"


@pytest.mark.parametrize("system, marker", [("systemd", "OnUnitActiveSec=15min"), ("launchd", "<integer>900</integer>")])
def test_service_prints_units_with_this_installations_paths(system, marker, capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("SCOUT_HOME", str(tmp_path))
    assert main(["service", system]) == 0
    out = capsys.readouterr().out
    assert marker in out and str(tmp_path) in out and "fetch" in out and "serve" in out
