"""YamlListReader: entries of a hand-maintained YAML list."""

from __future__ import annotations

from typing import Iterable

import yaml

from scout.core.sdk import Context


class YamlListReader:
    """Reads `path` (relative to the project) as a YAML list and yields its entries as they are;
    validation is the job of the record schema. `label` names the single target in `scout check`."""

    def __init__(self, path: str, *, label: str, also: tuple[str, ...] = ()):
        self.path, self.label, self.also = path, label, also

    def targets(self) -> list[str]:
        return [self.label]

    def read(self, target: str, ctx: Context) -> Iterable[dict]:
        entries: list[dict] = []
        for path, required in [(self.path, True), *((p, False) for p in self.also)]:
            file = ctx.path(path)
            if not required and not file.exists():
                continue                                     # your own extra file is optional
            data = yaml.safe_load(file.read_text()) or []
            if not isinstance(data, list):
                raise ValueError(f"{path}: expected a list of programmes")
            entries += data
        return entries
