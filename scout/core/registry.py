"""Plugin registration (`@source`, `@stage`, `@format`) and discovery.

Every plugin is a folder with the same shape (plugin.yaml + plugin.py + tests + README), loaded by
path so it can be added or removed without touching the engine:

    <plugins_dir>/connectors/<name>/   reusable ways of reading data      -> scout_plugins.connectors.<name>
    <plugins_dir>/stages/<name>/       processing steps                   -> scout_plugins.stages.<name>
    <plugins_dir>/formats/<name>/      feed renderers                     -> scout_plugins.formats.<name>
    <sources_dir>/<name>/              concrete providers (real sites)    -> scout_sources.<name>

Connectors load first, because sources build on their Readers.
"""

from __future__ import annotations

import importlib
import logging
import sys
import types
from pathlib import Path
from typing import Callable, TypeVar

log = logging.getLogger("scout.registry")

# The one table of plugin kinds: manifest kind -> (folder, registered as). Sources live in sources_dir; the others in a
# folder of plugins_dir, loaded in this order (connectors first: sources build on them).
PLUGIN_KINDS = {"source": ("sources", "source"), "connector": ("connectors", "source"),
                "stage": ("stages", "stage"), "format": ("formats", "format"),
                "notifier": ("notifiers", "notifier"), "planner": ("planners", "planner")}
KINDS = tuple(dict.fromkeys(registered for _, registered in PLUGIN_KINDS.values()))   # what the registry holds
PLUGIN_SUBDIRS = tuple(folder for kind, (folder, _) in PLUGIN_KINDS.items() if kind != "source")
SUBDIR_KIND = {folder: kind for kind, (folder, _) in PLUGIN_KINDS.items()}
REGISTRY_KIND = {kind: registered for kind, (_, registered) in PLUGIN_KINDS.items()}
SOURCES_PACKAGE = "scout_sources"
PLUGINS_PACKAGE = "scout_plugins"

_registry: dict[str, dict[str, type]] = {kind: {} for kind in KINDS}
_aliases: dict[str, dict[str, str]] = {kind: {} for kind in KINDS}
_plugin_dirs: list[Path] = []
_source_dirs: list[Path] = []
_loaded_dirs: set[Path] = set()
_loaded_folders: set[Path] = set()
load_errors: dict[str, str] = {}      # folder name -> why it could not be loaded
_tools: dict[str, types.SimpleNamespace] = {}

T = TypeVar("T", bound=type)


def _register(kind: str, name: str) -> Callable[[T], T]:
    def decorator(cls: T) -> T:
        existing = _registry[kind].get(name)
        if existing is not None and existing is not cls:
            raise ValueError(f"{kind} plugin {name!r} is already registered by {existing.__module__}")
        cls.name = name
        _registry[kind][name] = cls
        return cls
    return decorator


def register(kind: str, name: str) -> Callable[[T], T]:
    """The decorator for any plugin kind in PLUGIN_KINDS; `source`, `stage`, ... below are its named forms."""
    if kind not in KINDS:
        raise ValueError(f"unknown plugin kind {kind!r} (known: {', '.join(KINDS)})")
    return _register(kind, name)


def source(name: str) -> Callable[[T], T]:
    return _register("source", name)


def stage(name: str) -> Callable[[T], T]:
    return _register("stage", name)


def format(name: str) -> Callable[[T], T]:  # noqa: A001 - mirrors the plugin kind
    return _register("format", name)


def notifier(name: str) -> Callable[[T], T]:
    return _register("notifier", name)


def planner(name: str) -> Callable[[T], T]:
    return _register("planner", name)


def use_plugins_dir(path: str | Path) -> None:
    """Add a directory holding connectors/, stages/ and formats/; loaded on the next lookup."""
    path = Path(path).resolve()
    if path not in _plugin_dirs:
        _plugin_dirs.append(path)


def use_sources_dir(path: str | Path) -> None:
    """Add a directory of source folders; loaded on the next lookup, after every plugins dir."""
    path = Path(path).resolve()
    if path not in _source_dirs:
        _source_dirs.append(path)


def discover() -> None:
    """Load every plugin and source folder not yet loaded: plugins before sources."""
    for directory in _plugin_dirs:
        if directory not in _loaded_dirs:
            _loaded_dirs.add(directory)
            _package(PLUGINS_PACKAGE, directory)
            for sub in PLUGIN_SUBDIRS:
                _load_folders(directory / sub, f"{PLUGINS_PACKAGE}.{sub}", SUBDIR_KIND[sub])
    for directory in _source_dirs:
        if directory not in _loaded_dirs:
            _loaded_dirs.add(directory)
            _load_folders(directory, SOURCES_PACKAGE, "source")


def _package(name: str, path: Path) -> types.ModuleType:
    """A namespace package in sys.modules whose __path__ includes `path`."""
    module = sys.modules.get(name) or sys.modules.setdefault(name, types.ModuleType(name))
    if not hasattr(module, "__path__"):
        module.__path__ = []
    if str(path) not in module.__path__:
        module.__path__.append(str(path))
    return module


def _load_folders(directory: Path, package: str, kind: str) -> None:
    if not directory.is_dir():
        return
    _package(package, directory)
    for folder in sorted(p for p in directory.iterdir() if (p / "plugin.py").is_file()):
        _load_folder(folder, package, kind)


def _load_folder(folder: Path, package: str, expected_kind: str) -> None:
    from scout.core.plugin import load_manifest     # local: plugin imports item, not registry

    if folder in _loaded_folders:
        return
    _loaded_folders.add(folder)
    name = folder.name
    try:
        manifest = load_manifest(folder / "plugin.yaml")
        if manifest.name != name:
            raise ValueError(f"plugin.yaml name {manifest.name!r} must equal the folder name {name!r}")
        if manifest.kind != expected_kind:
            raise ValueError(f"a {manifest.kind} cannot live in a {expected_kind} directory")
        kind = REGISTRY_KIND[manifest.kind]
        before = set(_registry[kind])
        module = f"{package}.{name}"
        sys.modules[module] = types.ModuleType(module)
        sys.modules[module].__path__ = [str(folder)]
        importlib.import_module(f"{module}.plugin")
        added = set(_registry[kind]) - before
        if added != {name}:
            raise ValueError(f"plugin.py must register exactly one {kind} named {name!r}, registered {sorted(added)}")
        cls = _registry[kind][name]
        cls.manifest, cls.folder = manifest, folder
        for alias in manifest.aliases:
            _aliases[kind][alias] = name
    except Exception as exc:
        log.exception("failed to load plugin folder %s", folder)
        load_errors[name] = f"{type(exc).__name__}: {exc}"


def connector_tools(name: str) -> types.SimpleNamespace:
    """The objects connector `name` provides (its manifest's `provides:`), found in its folder's modules. This is how
    a source reaches its connector's Readers without importing another plugin."""
    if name not in _tools:
        cls = get("source", name)
        if getattr(cls.manifest, "kind", None) != "connector":
            raise KeyError(f"{name!r} is not a connector")
        modules = [importlib.import_module(f"{PLUGINS_PACKAGE}.connectors.{cls.folder.name}.{p.stem}")
                   for p in sorted(Path(cls.folder).glob("*.py"))]
        tools = {}
        for wanted in cls.manifest.provides:
            found = next((getattr(m, wanted) for m in modules if hasattr(m, wanted)), None)
            if found is None:
                raise KeyError(f"connector {name!r} declares {wanted!r} in plugin.yaml but defines no such thing")
            tools[wanted] = found
        _tools[name] = types.SimpleNamespace(**tools)
    return _tools[name]


def rescan() -> None:
    """Look again for folders added since the last discovery (e.g. by `scout new-source`)."""
    _loaded_dirs.clear()
    discover()


def canonical(kind: str, name: str) -> str:
    """The registered name for `name`, following aliases (imap -> mailbox)."""
    discover()
    return _aliases[kind].get(name, name)


def get(kind: str, name: str) -> type:
    discover()
    try:
        return _registry[kind][_aliases[kind].get(name, name)]
    except KeyError:
        known = ", ".join(sorted(_registry[kind])) or "none"
        raise KeyError(f"unknown {kind} {name!r} (known: {known})") from None


def names(kind: str) -> list[str]:
    discover()
    return sorted(_registry[kind])
