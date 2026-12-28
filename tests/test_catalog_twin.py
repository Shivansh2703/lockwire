"""The bundled parts and robots files have a generated JSON twin that loads fast."""

import hashlib
import json

import pytest
from ruamel.yaml import YAML

from lockwire import catalog


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))  # no private parts file
    monkeypatch.setattr(catalog, "_CACHE", {})


def _count_yaml_parses(monkeypatch) -> list:
    parses: list = []

    class Counting(YAML):
        def load(self, stream):
            parses.append(1)
            return super().load(stream)

    monkeypatch.setattr(catalog, "YAML", Counting)
    return parses


def test_bundled_load_parses_no_yaml(fresh, monkeypatch):
    parses = _count_yaml_parses(monkeypatch)
    catalog.load_catalog()
    catalog.load_robots()
    assert parses == []


def test_twins_are_fresh():
    for p in (catalog._SEED_PATH, catalog._ROBOTS_PATH):
        twin = json.loads(p.with_suffix(".json").read_text(encoding="utf-8"))
        text = p.read_text(encoding="utf-8")
        assert twin["sha256"] == hashlib.sha256(text.encode()).hexdigest(), (
            f"{p.name} changed: run `uv run python -m lockwire.catalog`"
        )
        regenerated = json.loads(json.dumps(YAML(typ="safe").load(text), default=str))
        assert twin["data"] == regenerated


def test_missing_or_stale_twin_falls_back_to_yaml_with_equal_result(fresh, monkeypatch):
    via_twin = (catalog.load_catalog(), catalog.load_robots())
    monkeypatch.setattr(catalog, "_CACHE", {})
    real = catalog.Path.read_text

    def no_twin(self, *a, **k):
        if self.suffix == ".json" and self.name.startswith("catalog_"):
            raise FileNotFoundError(self)
        return real(self, *a, **k)

    monkeypatch.setattr(catalog.Path, "read_text", no_twin)
    parses = _count_yaml_parses(monkeypatch)
    via_yaml = (catalog.load_catalog(), catalog.load_robots())
    assert len(parses) == 2
    assert via_twin == via_yaml


def test_stale_twin_is_ignored(tmp_path, fresh, monkeypatch):
    stale = {"sha256": "0" * 64, "data": {"parts": []}}
    real = catalog.Path.read_text

    def bad_twin(self, *a, **k):
        if self.name == "catalog_seed.json":
            return json.dumps(stale)
        return real(self, *a, **k)

    monkeypatch.setattr(catalog.Path, "read_text", bad_twin)
    assert catalog.load_catalog().parts
