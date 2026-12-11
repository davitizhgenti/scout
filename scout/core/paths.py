"""Where scout keeps things, so it runs the same from a checkout, from `uv tool install`, or in a container.

    config     $SCOUT_CONFIG, else ./config/pipeline.yaml (a checkout), else <home>/config/pipeline.yaml
    home       $SCOUT_HOME, else the platform's place for an app's data (made by `scout init`)
    data       $SCOUT_DATA, else data/ beside the config folder
    plugins    the configured folders, else the copies inside the installed package
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

BUNDLED = Path(__file__).resolve().parent.parent / "_bundled"     # inside an installed wheel; absent in a checkout


def home() -> Path:
    if os.environ.get("SCOUT_HOME"):
        return Path(os.environ["SCOUT_HOME"]).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "scout"
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home())) / "scout"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "scout"


def default_config() -> Path:
    if os.environ.get("SCOUT_CONFIG"):
        return Path(os.environ["SCOUT_CONFIG"])
    here = Path("config/pipeline.yaml")
    return here if here.exists() else home() / "config" / "pipeline.yaml"


def bundled(name: str) -> Path | None:
    """The package's own copy of plugins/, sources/ or config/, if this is an installed package."""
    path = BUNDLED / name
    return path if path.is_dir() else None


def init(target: Path | None = None) -> tuple[Path, list[Path]]:
    """Copy the default configuration to `target` (default: home) without overwriting anything, and start a personal
    profile from the template. Returns the folder and the files written."""
    target = target or home()
    source = bundled("config") or Path(__file__).resolve().parents[2] / "config"
    written: list[Path] = []
    for path in sorted(source.rglob("*")):
        dest = target / "config" / path.relative_to(source)
        if path.is_dir() or dest.exists() or "__pycache__" in path.parts:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        written.append(dest)
    profile = target / "personal" / "profiles" / "me.yaml"
    if not profile.exists() and (source / "profiles" / "me.yaml").exists():
        profile.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / "profiles" / "me.yaml", profile)
        written.append(profile)
    (target / "personal" / "feeds").mkdir(parents=True, exist_ok=True)
    return target, written
