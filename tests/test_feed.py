"""The feed framework: record semantics and the manifest."""

import pytest
from pydantic import Field, ValidationError

from scout.core.plugin import Record, SourceManifest


class Sample(Record):
    title: str = Field(description="required")
    tags: list[str] = Field([], description="a list that defaults to empty")
    flag: bool = Field(False, description="a flag that defaults to false")
    note: str | None = Field(None, description="optional")


def test_null_means_absent_for_fields_with_a_default():
    r = Sample.model_validate({"title": "T", "tags": None, "flag": None, "note": None})
    assert r.tags == [] and r.flag is False and r.note is None


def test_required_fields_still_reject_null():
    with pytest.raises(ValidationError):
        Sample.model_validate({"title": None})


def test_unknown_fields_are_kept_for_drift_reporting():
    assert Sample.model_validate({"title": "T", "new_upstream": 1}).model_extra == {"new_upstream": 1}


def test_manifest_rejects_unknown_keys_and_bad_access():
    with pytest.raises(ValidationError):
        SourceManifest.model_validate({"name": "x", "title": "X", "access": "api", "colour": "red"})
    with pytest.raises(ValidationError):
        SourceManifest.model_validate({"name": "x", "title": "X", "access": "carrier-pigeon"})
    with pytest.raises(ValueError, match="unknown kinds"):
        SourceManifest.model_validate({"name": "x", "title": "X", "access": "api", "kinds": ["gig"]}).validate_kinds()
