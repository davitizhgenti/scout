"""`scout run · serve · collect · process · train · check · backup · feeds · feed · domains`"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import warnings
from pathlib import Path

from scout.core.pipeline import Config, ConfigError, Pipeline, env
from scout.core.store import Store


def build_parser() -> argparse.ArgumentParser:
    """The whole command line. docs/cli.md is generated from this, so every command carries a
    one-line `help` and a longer `description`, and every option its own help."""
    parser = argparse.ArgumentParser(
        prog="scout", description="Scout: finds, filters, ranks and serves opportunities.",
        epilog="Exit codes: 0 success, 1 the command ran and reported a problem (failed check, unknown source, "
               "stale docs), 2 the configuration is invalid.")
    parser.add_argument("--config", help="path to pipeline.yaml (default: $SCOUT_CONFIG, else config/pipeline.yaml)")
    parser.add_argument("--data", help="data directory holding scout.db, backups and models (default: $SCOUT_DATA, else ./data)")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging, including every HTTP request")
    sub = parser.add_subparsers(dest="command", required=True, metavar="command")

    def cmd(name: str, help: str, description: str) -> argparse.ArgumentParser:
        return sub.add_parser(name, help=help, description=description)

    init = cmd("init", "create a configuration to edit",
               "Copies the default configuration (pipeline.yaml, the topic vocabulary, the template profile and feeds) to "
               "a folder you own, without overwriting anything, and starts your personal profile from the template. "
               "The folder is $SCOUT_HOME, else your platform's app-data folder (~/.local/share/scout on Linux).")
    init.add_argument("--dir", type=Path, help="create it here instead")
    service = cmd("service", "print a service definition that runs scout in the background",
                  "Prints a systemd user unit and timer (Linux) or a launchd agent (macOS) that run `scout fetch` every 15 "
                  "minutes and `scout serve` all the time, with this installation's paths filled in. Save the output where "
                  "the comments say.")
    service.add_argument("system", choices=["systemd", "launchd"], help="systemd (Linux) or launchd (macOS)")
    fetch = cmd("fetch", "do what is due, once",
                "One pass: every source whose interval has passed, then processing, then the train, backup and notify jobs "
                "if their time has come. What is due is judged from the run history, so this is what a systemd timer or "
                "cron calls (`scout service print`). A pass already running makes it skip.")
    fetch.add_argument("--all", action="store_true", help="fetch every source now, due or not")
    cmd("run", "start the worker: fetch passes forever",
        "Repeats `scout fetch` passes, sleeping until the next job is due, and rebuilds a feed within 30 seconds of its "
        "definition changing. Stops cleanly on Ctrl-C or SIGTERM.")
    serve = cmd("serve", "start the page and the API",
                "Serves the page and the API (see docs/api.md) with uvicorn. It binds to 127.0.0.1 by default; reach it "
                "from your other devices over a VPN such as Tailscale rather than opening a port.")
    serve.add_argument("--worker", action="store_true", help="also run the worker in the same process: one command does everything")
    serve.add_argument("--host", default=env("HOST", "127.0.0.1"), help="address to bind (default: $SCOUT_HOST, else 127.0.0.1)")
    serve.add_argument("--port", type=int, default=int(env("PORT", "8480")), help="port (default: $SCOUT_PORT, else 8480)")
    collect = cmd("collect", "run one source now",
                  "Fetches one configured source and stores its native records in its own database (data/sources/). Run `scout process` "
                  "afterwards to turn new records into items.")
    collect.add_argument("source", help="name of a source entry in pipeline.yaml")
    collect.add_argument("--dry-run", action="store_true",
                         help="print the mapped items as JSON lines and store nothing; use it to check a new source or a field map")
    process = cmd("process", "process new raw records",
                  "Runs the shared stages (normalize, embed, dedup, extract, classify, topics) over raw records not "
                  "processed yet, then each feed's stages (match, eligibility, rank) over what changed since it last ran. "
                  "With --feed, only that feed's stages run, from the items already stored.")
    process.add_argument("--all", action="store_true",
                         help="rebuild every item from the sources' databases, e.g. after changing a mapping; fetches nothing")
    process.add_argument("--feed", metavar="NAME", help="process only this feed (with --all: rebuild it from the stored items)")
    train = cmd("train", "run every fit() now and report the promotion decision",
                "Runs every stage that learns (the kind classifier, and the ranker once per feed from that feed's own "
                "labels) and prints what each decided. The ranker promotes a learned model only if it beats the rules "
                "on that feed's recent labels. Exits 1 if a stage failed.")
    train.add_argument("--feed", metavar="NAME", help="train only this feed's stages")
    cmd("check", "validate the config and confirm every source returns records",
        "Validates pipeline.yaml (unknown keys, bad parameters, unknown plugins), then makes a live request for every "
        "target of every source and reports how many records came back, plus any fields the site now sends that the "
        "source's schema does not declare (schema drift). Exits 1 if any target failed. Run it after every config change.")
    cmd("feeds", "list the feeds with what each shows",
        "Every feed defined in config/feeds: its profile, how many opportunities it shows and has rejected, the verdicts "
        "among them, and when it last ran. Reads the database; run `scout process` first to fill it.")
    feed = cmd("feed", "create a feed, issue its token, or explain a decision",
               "`scout feed new NAME [--profile P]` writes config/feeds/NAME.yaml (and the profile, if it does not exist yet). "
               "`scout feed token NAME` prints that feed's API token once; `scout feed token --admin` prints the operator token. "
               "Only a hash is stored, so a lost token is replaced by issuing a new one. "
               "`scout feed explain NAME ITEM` says why an item is, or is not, in the feed.")
    feed.add_argument("action", choices=["new", "token", "explain"], help="what to do")
    feed.add_argument("name", nargs="?", help="the feed's name: lowercase letters, digits, - and _, starting with a letter")
    feed.add_argument("item", nargs="?", help="explain: the item's id, from any listing")
    feed.add_argument("--profile", metavar="P", help="new: the profile whose eligibility facts the feed uses (created as a template if missing)")
    feed.add_argument("--admin", action="store_true", help="token: issue the operator token instead of a feed's")
    cmd("domains", "list the topic vocabulary",
        "The topics items are tagged with and feeds choose from (config/domains.yaml), indented by level, with how many "
        "items each currently has.")
    cmd("backup", "write a database backup now",
        "Writes data/backups/<date>/ (a consistent copy of every database, via VACUUM INTO) and keeps the newest 14.")
    cmd("notify", "send the deadline reminders that are due",
        "For items you saved, a reminder a week, two days and on the day before the deadline, through every notifier "
        "in pipeline.yaml (`notifiers:`). Each is sent once. The worker does this every hour.")
    cmd("sources", "list sources and connectors with their status and stored data",
        "Every concrete source and every connector usable as a source: its connector, access type, status, how many "
        "native records are stored, which pipeline.yaml entries use it, and what it needs (a key, FlareSolverr).")
    cmd("plugins", "list connectors, stages and formats",
        "The reusable parts: connectors (and which sources use them), stages (what each writes, whether it is enabled), formats.")
    docs = cmd("docs", "regenerate the generated documentation",
               "Writes every plugin README and the generated reference pages in docs/ (data reference, API, CLI, "
               "plugins). The tests fail when any of them is out of date.")
    docs.add_argument("--check", action="store_true", help="change nothing; exit 1 and list the files that are stale")
    new = cmd("new-source", "scaffold a source folder built on a connector",
              "Creates sources/<name>/ with a manifest, a schema, a thin source on the chosen connector's Reader, a recorded "
              "example response and a test. It passes the contract tests as created; replace the example with the real thing.")
    new.add_argument("name", help="lowercase letters, digits and underscores, starting with a letter")
    new.add_argument("--connector", default="json_api", choices=["json_api", "rss", "html_list"],
                     help="which connector's Reader the source reads with (default: json_api)")
    newp = cmd("new-plugin", "scaffold a stage, format or connector folder",
               "Creates plugins/<kind>s/<name>/ with a manifest, working example code and a test.")
    newp.add_argument("kind", choices=["stage", "format", "connector"], help="what to create")
    newp.add_argument("name", help="lowercase letters, digits and underscores, starting with a letter")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    if not args.verbose:
        _quiet_libraries()
    if args.command in WITHOUT_CONFIG:                  # these make or describe an installation: no config needed yet
        return WITHOUT_CONFIG[args.command](args)
    try:
        config = Config.load(args.config, args.data)
        return COMMANDS[args.command](config, args)
    except ConfigError as exc:
        print(f"config error:\n{exc}", file=sys.stderr)
        return 2


def _quiet_libraries() -> None:
    """Keep the log to what scout does: no per-request lines, no model download bars, no warnings the ML libraries print
    about themselves (truncated sentences, deprecations, Hugging Face rate limits). `-v` shows everything."""
    for name, value in (("HF_HUB_DISABLE_PROGRESS_BARS", "1"), ("TRANSFORMERS_VERBOSITY", "error"),
                        ("TRANSFORMERS_NO_ADVISORY_WARNINGS", "1"), ("TOKENIZERS_PARALLELISM", "false"), ("HF_HUB_VERBOSITY", "error"),
                        ("DATASETS_VERBOSITY", "error")):
        os.environ.setdefault(name, value)
    for module in ("gliner", "torch", "huggingface_hub", "transformers", "sentence_transformers", "setfit", "datasets"):
        warnings.filterwarnings("ignore", module=rf"{module}(\..*)?$")
    warnings.filterwarnings("ignore", message=".*unauthenticated requests to the HF Hub.*")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    for noisy in ("huggingface_hub", "huggingface_hub.utils._http", "sentence_transformers", "transformers", "gliner", "setfit", "datasets", "filelock"):
        logging.getLogger(noisy).setLevel(logging.ERROR)


def _pipeline(config: Config, store: Store | None = None) -> Pipeline:
    return Pipeline(config, store or Store(config.db_path))


def cmd_init(args: argparse.Namespace) -> int:
    from scout.core import paths
    target, written = paths.init(args.dir)
    print(f"scout lives in {target}" + "".join(f"\n  wrote {p.relative_to(target)}" for p in written))
    print(f"""
Next:
  1. Edit {target / 'personal/profiles/me.yaml'}: who you are and your goals.
  2. Put your contact address in {target / 'config/pipeline.yaml'} (`contact:`), or set SCOUT_CONTACT.
  3. scout fetch          # collect and rank once
  4. scout serve --worker # the page on http://127.0.0.1:8480/, kept up to date""" +
          ("" if args.dir is None else f"\n(Set SCOUT_HOME={target} so scout finds this folder.)"))
    return 0


def cmd_service(args: argparse.Namespace) -> int:
    from scout.core import paths, services
    print(services.render(args.system, paths.home()))
    return 0


def cmd_fetch(config: Config, args: argparse.Namespace) -> int:
    from scout.core.scheduler import Worker
    ran = Worker(_pipeline(config)).run_due(every_source=args.all)
    print("ran: " + (", ".join(ran) if ran else "nothing was due"))
    return 0


def cmd_run(config: Config, args: argparse.Namespace) -> int:
    from scout.core.scheduler import Worker
    Worker(_pipeline(config)).run_forever()
    return 0


def cmd_serve(config: Config, args: argparse.Namespace) -> int:
    import uvicorn

    from scout.core.api import create_app
    store = Store(config.db_path)
    if args.worker:
        from scout.core.scheduler import Worker
        Worker(_pipeline(config, store)).start_in_background()
    uvicorn.run(create_app(config, store), host=args.host, port=args.port)
    return 0


def cmd_collect(config: Config, args: argparse.Namespace) -> int:
    pipeline = _pipeline(config)
    try:
        result = pipeline.collect(args.source, dry_run=args.dry_run)
    except KeyError as exc:
        print(exc.args[0], file=sys.stderr)
        return 1
    if args.dry_run:
        for item in result.items:
            print(json.dumps(_preview(item), ensure_ascii=False))
        print(f"{len(result.items)} items (dry run, nothing stored)", file=sys.stderr)
    else:
        print(f"{result.source}: {len(result.items)} items, {result.new} new")
    return 0


def _preview(item) -> dict:
    d = item.to_dict()
    d["description"] = d["description"][:200]
    for key in ("why", "score", "explore", "status", "simhash", "sightings", "first_seen", "last_seen"):
        d.pop(key, None)
    return d


def cmd_process(config: Config, args: argparse.Namespace) -> int:
    pipeline = _pipeline(config)
    if args.feed:
        try:
            saved = pipeline.process_feeds(only=args.feed, rebuild=args.all)
        except KeyError as exc:
            print(exc.args[0], file=sys.stderr)
            return 2
        print(f"feed {args.feed}: {saved.get(args.feed, 0)} items decided")
        return 0 if args.feed in saved else 1
    saved = pipeline.process(rebuild=args.all)
    print(f"{saved} items saved")
    return 0


def cmd_train(config: Config, args: argparse.Namespace) -> int:
    try:
        reports = _pipeline(config).train(only=args.feed)
    except KeyError as exc:
        print(exc.args[0], file=sys.stderr)
        return 2
    if not reports:
        print("no configured stage learns anything")
    print(json.dumps(reports, indent=2, default=str))
    return 1 if any(isinstance(r, dict) and "error" in r for r in reports.values()) else 0


def cmd_check(config: Config, args: argparse.Namespace) -> int:
    pipeline = _pipeline(config)   # constructing it validates every plugin's params
    print(f"config ok: {len(pipeline.sources)} sources, {len(pipeline.stages)} stages, "
          f"{len(pipeline.formats)} formats, device {pipeline.device}")
    feeds = pipeline.feedset()                    # raises ConfigError (exit 2) when a feed or profile file is invalid
    broken = {}
    for feed in feeds:                            # a feed's overrides must be valid parameters of the stages they name
        try:
            pipeline.feed_plan(feed)
        except Exception as exc:
            broken[feed.name] = exc
    print(f"feeds ok: {len(feeds)} defined" if not broken else f"feeds: {len(broken)} of {len(feeds)} cannot run")
    for name, exc in broken.items():
        print(f"FAIL  feed {name}: {exc}")
    books = pipeline.playbooks()                  # raises ConfigError when a playbook file is invalid
    for profile_name, profile in feeds.profiles.items():
        for goal in profile.goals:
            if goal.playbook and goal.playbook not in books:
                broken[f"profile {profile_name}"] = f"goal {goal.id}: no playbook {goal.playbook!r}"
                print(f"FAIL  profile {profile_name}: goal {goal.id} names no playbook {goal.playbook!r} "
                      f"(known: {', '.join(sorted(books)) or 'none'})")
    print(f"playbooks ok: {len(books)}")
    results = pipeline.check()
    width = max((len(r.target) for r in results), default=0)
    for r in results:
        print(f"{'ok  ' if r.ok else 'FAIL'}  {r.target:<{width}}  {r.detail}")
    failed = sum(not r.ok for r in results)
    print(f"{len(results) - failed}/{len(results)} checks passed")
    return 1 if failed or broken else 0


FEED_TEMPLATE = """\
# A feed: what you want to see. `scout domains` lists the topics; `scout check` validates this file.
title: {title}
description: What this feed is for, in one sentence.
{profile}
interests:
  description: |
    Say what you are looking for in a few concrete sentences. Items are matched and ranked against this text.
  topics: []                    # topic ids, e.g. [finance.quant, cs.algorithms]; each covers everything below it
  keywords: {{}}                 # weighted words: {{A: [market making], B: [probability], negative: [sales]}}
  orgs: []                      # organisations to favour
kinds: []                       # internship, competition, scholarship, ... ; empty = any
sources: {{}}                    # {{names: [...]}} or {{domains: [...]}}; empty = every source
"""
PROFILE_TEMPLATE = """\
# A person: the facts eligibility is judged against. Any parameter of the eligibility stage goes here
# (see docs/eligibility.md), for example:
#   citizenship: GE            study_country: BG         year_of_study: 3
#   work_countries: [GE]       exchanges: [erasmus, isep]
title: {name}
eligibility: {{}}
"""


def cmd_feeds(config: Config, args: argparse.Namespace) -> int:
    from scout.core.pipeline import load_feeds
    store = Store(config.db_path)
    feeds = load_feeds(config)
    if not len(feeds):
        print(f"no feeds defined in {config.feeds_dir}; `scout feed new NAME` creates one")
        return 0
    width = max(len(f.name) for f in feeds)
    print(f"{'feed':<{width}}  {'profile':<12} {'items':>5} {'dropped':>7}  verdicts")
    for f in feeds:
        counts = store.feed_item_counts(f.name)
        dropped = counts.pop("dropped", 0)
        verdicts = ", ".join(f"{n} {v}" for v, n in sorted(counts.items())) or "-"
        print(f"{f.name:<{width}}  {f.profile_name or '-':<12} {sum(counts.values()):>5} {dropped:>7}  {verdicts}")
    return 0


def cmd_feed(config: Config, args: argparse.Namespace) -> int:
    from scout.core import feeds as feedlib
    if args.action == "token" and args.admin:
        print(feedlib.Tokens(Store(config.db_path)).issue_admin())
        return 0
    if not args.name:
        print(f"scout feed {args.action} needs a feed name", file=sys.stderr)
        return 2
    if args.action == "new":
        return _feed_new(config, args)
    pipeline = _pipeline(config)
    if pipeline.feedset().get(args.name) is None:
        print(f"no feed named {args.name!r} (defined: {', '.join(f.name for f in pipeline.feedset()) or 'none'})", file=sys.stderr)
        return 1
    if args.action == "token":
        pipeline.sync_feeds()                       # the feed needs a database row to hold its token
        print(feedlib.Tokens(pipeline.store).issue_feed(args.name))
        return 0
    if not args.item:
        print("scout feed explain needs an item id", file=sys.stderr)
        return 2
    found = feedlib.explain(pipeline.store, args.name, args.item)
    if found is None:
        print(f"no item {args.item!r}", file=sys.stderr)
        return 1
    print(json.dumps(found, indent=2, ensure_ascii=False, default=str))
    return 0


def _feed_new(config: Config, args: argparse.Namespace) -> int:
    from scout.core.feeds import NAME
    if not NAME.match(args.name):
        print("a feed name is lowercase letters, digits, - and _, starting with a letter", file=sys.stderr)
        return 2
    path = config.feeds_dir / f"{args.name}.yaml"
    if path.exists():
        print(f"{path} already exists", file=sys.stderr)
        return 1
    made = [path]
    if args.profile:
        if not NAME.match(args.profile):
            print("a profile name is lowercase letters, digits, - and _, starting with a letter", file=sys.stderr)
            return 2
        profile = config.profiles_dir / f"{args.profile}.yaml"
        if not profile.exists():
            profile.parent.mkdir(parents=True, exist_ok=True)
            profile.write_text(PROFILE_TEMPLATE.format(name=args.profile))
            made.append(profile)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(FEED_TEMPLATE.format(title=args.name.replace("-", " ").replace("_", " ").capitalize(),
                                         profile=f"profile: {args.profile}" if args.profile else "# profile: someone   # a file in config/profiles; without one no eligibility check runs"))
    print("created " + ", ".join(str(p) for p in made) + f"\nnext: edit it, then `scout check`, `scout process`, `scout feed token {args.name}`")
    return 0


def cmd_domains(config: Config, args: argparse.Namespace) -> int:
    from scout.core.domains import DomainTree
    from scout.core.store import FeedQuery
    if not config.domains.exists():
        print(f"no topic vocabulary at {config.domains}", file=sys.stderr)
        return 1
    store = Store(config.db_path)
    for t in DomainTree.load(config.domains).topics.values():
        depth = t.id.count(".")
        n = store.count_corpus(FeedQuery(topics=[t.id], everything=True))
        print(f"{'  ' * depth}{t.id.rsplit('.', 1)[-1]:<{22 - 2 * depth}} {t.title}  ({n})")
    return 0


def cmd_backup(config: Config, args: argparse.Namespace) -> int:
    print(f"backup written to {_pipeline(config).backup()}")
    return 0


def cmd_notify(config: Config, args: argparse.Namespace) -> int:
    pipeline = _pipeline(config)
    if not pipeline.notifiers:
        print("no notifiers configured: add one under `notifiers:` in pipeline.yaml (see docs/configuration.md)")
        return 1
    print(f"{pipeline.notify()} reminders sent")
    return 0


def cmd_sources(config: Config, args: argparse.Namespace) -> int:
    from scout.core.catalog import Catalog
    catalog = Catalog(config, Store(config.db_path))
    for heading, category in (("sources (real sites)", "source"), ("connectors usable as sources", "connector")):
        rows = [catalog.summary(n) for n in catalog.plugin_names(category)]
        if not rows:
            continue
        width = max(len(r["name"]) for r in rows)
        print(f"{heading}\n  {'name':<{width}}  {'access':<6} {'connector':<10} {'status':<12} {'records':>7}  configured as")
        for r in rows:
            note = "needs FlareSolverr" if r["requires_solver"] else ""
            if r["auth_env"] and not r["auth_ok"]:
                note = (note + "; " if note else "") + "needs $" + ", $".join(r["auth_env"])
            if r["aliases"]:
                note = (note + "; " if note else "") + "formerly " + ", ".join(r["aliases"])
            print(f"  {r['name']:<{width}}  {r['access']:<6} {r['connector'] or '-':<10} {r['status']:<12} "
                  f"{r['records']:>7}  {', '.join(r['configured']) or '-'}{'   (' + note + ')' if note else ''}")
        print()
    return 0


def cmd_plugins(config: Config, args: argparse.Namespace) -> int:
    from scout.core.catalog import Catalog
    for group, entries in Catalog(config, Store(config.db_path)).plugins().items():
        print(group)
        for e in entries:
            if group == "connectors":
                fact = f"provides {', '.join(e['provides']) or '-'}; used by {', '.join(e['used_by']) or '-'}"
            elif group == "stages":
                fact = f"{'on ' if e['enabled'] else 'off'}  writes {', '.join(e['writes']) or 'nothing on the item'}"
            else:
                fact = f"{'on ' if e['enabled'] else 'off'}  {e.get('media_type') or e['title']}"
            print(f"  {e['name']:<13} {fact}")
        print()
    return 0


def cmd_docs(config: Config, args: argparse.Namespace) -> int:
    from scout.core import docgen
    if args.check:
        stale = docgen.stale(config.base)
        for path in stale:
            print(f"stale: {path}", file=sys.stderr)
        print("docs are up to date" if not stale else "run `scout docs` to regenerate")
        return 1 if stale else 0
    written = docgen.write_all(config.base)
    print(f"wrote {len(written)} file(s)" + "".join(f"\n  {p}" for p in written))
    return 0


def _scaffolded(config: Config, folder) -> int:
    from scout.core import docgen, registry
    registry.rescan()                                  # load just the new folder
    docgen.write_all(config.base)
    print(f"created {folder}\nnext: edit plugin.yaml and the code, record real input in fixtures/ where there is one, "
          f"run `scout docs`, then `pytest {folder}`")
    return 0


def cmd_new_source(config: Config, args: argparse.Namespace) -> int:
    from scout.core import scaffold
    try:
        folder = scaffold.create_source(config.sources_dir, args.name, args.connector)
    except (ValueError, FileExistsError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return _scaffolded(config, folder)


def cmd_new_plugin(config: Config, args: argparse.Namespace) -> int:
    from scout.core import scaffold
    try:
        folder = scaffold.create_plugin(config.plugins_dir, args.kind, args.name)
    except (ValueError, FileExistsError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return _scaffolded(config, folder)


WITHOUT_CONFIG = {"init": cmd_init, "service": cmd_service}
COMMANDS = {"sources": cmd_sources, "plugins": cmd_plugins, "docs": cmd_docs, "new-source": cmd_new_source,
            "new-plugin": cmd_new_plugin, "fetch": cmd_fetch, "run": cmd_run, "serve": cmd_serve, "collect": cmd_collect, "notify": cmd_notify, "process": cmd_process,
            "train": cmd_train, "check": cmd_check, "backup": cmd_backup,
            "feeds": cmd_feeds, "feed": cmd_feed, "domains": cmd_domains}

if __name__ == "__main__":
    sys.exit(main())
