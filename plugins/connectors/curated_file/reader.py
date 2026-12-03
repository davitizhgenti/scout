"""YamlListReader: entries of a hand-maintained YAML list."""

from __future__ import annotations

from typing import Iterable

import yaml

from scout.core.sdk import Context


class YamlListReader:
    """Reads `path` (relative to the project) as a YAML list and yields its entries as they are;
    validation is the job of the record schema. `label` names the single target in `scout check`."""

    def __init__(self, path: str, *, label: str):
        self.path, self.label = path, label

    def targets(self) -> list[str]:
        return [self.label]

    def read(self, target: str, ctx: Context) -> Iterable[dict]:
        data = yaml.safe_load(ctx.path(self.path).read_text()) or []
        if not isinstance(data, list):
            raise ValueError(f"{self.path}: expected a list of programmes")
        return data
