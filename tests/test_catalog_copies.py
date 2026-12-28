"""A check does not deep-copy the whole library once per call, and copies stay isolated."""

import pydantic
from test_fixes import _apply, _copy, _declare

from lockwire import catalog, fixes
from lockwire.schema import load_contract


def test_a_full_check_copies_the_library_a_few_times_at_most(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(catalog, "_CACHE", {})
    copies = []
    real = pydantic.BaseModel.model_copy

    def counting(self, *a, **k):
        if isinstance(self, (catalog.Catalog, catalog.Robot)):
            copies.append(type(self).__name__)
        return real(self, *a, **k)

    monkeypatch.setattr(pydantic.BaseModel, "model_copy", counting)
    lock = _copy(tmp_path / "wrist", "servo-bench.yaml")
    _declare(lock, ("topology/rails/rail.servo-5v/voltage", "12 V"))
    _apply(lock, {"steps": [{"command": "swap", "args": {"joint": "wrist", "part_id": "dynamixel.xc430-w150"}}]})
    contract = load_contract(lock)
    copies.clear()
    fixes._check(contract, lock)
    assert copies.count("Catalog") <= 3 and copies.count("Robot") < 50, copies


def test_a_caller_changing_its_copy_cannot_change_the_next_caller(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(catalog, "_CACHE", {})
    first = catalog.load_catalog()
    first.parts[0].name = "changed"
    first.parts.pop()
    assert catalog.load_catalog().parts[0].name != "changed"
    assert len(catalog.load_catalog().parts) == len(first.parts) + 1
    rows = catalog.load_robots()
    rows[0].name = "changed"
    assert catalog.load_robots()[0].name != "changed"
    row = catalog.recognise(rows[1].aliases[0], [])
    assert row is not None
    row.name = "changed"
    assert catalog.recognise(rows[1].aliases[0], []).name != "changed"
    mass = _mass_of_a_part()
    mass.value = -1
    assert _mass_of_a_part().value != -1


def _mass_of_a_part():
    from lockwire import checks

    ref = next(p.id for p in catalog.load_catalog().parts if "mass" in p.numbers)
    return checks._catalog_part_mass(ref)[1]
