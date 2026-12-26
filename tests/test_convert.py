"""The converter on sources other than PWM: a made-up library, and Brick when it is at hand."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("rdflib", reason="rdflib is not installed")
ontology = pytest.importorskip("kognos.ontology", reason="Kognos is not installed")

ROOT = Path(__file__).resolve().parents[1]
LIBRARY = ROOT / "tests" / "fixtures" / "library"
BRICK = os.environ.get("BRICK_DIR")


def convert(source, config, out, *extra):
    return subprocess.run([sys.executable, str(ROOT / "tools" / "convert.py"), str(source), "--config", str(config),
                           "--out", str(out), *extra], capture_output=True, text=True)


@pytest.fixture(scope="module")
def library(tmp_path_factory):
    out = tmp_path_factory.mktemp("library")
    result = convert(LIBRARY, LIBRARY / "library.json", out)
    assert result.returncode == 0, result.stderr
    pack = ontology.load_ontology_pack(out / "kognita-library-ontology.json")
    lost = json.loads((out / "not_carried.json").read_text())["kognita-library-ontology"]
    return out, pack, lost


def violations(pack, cls, properties, classification="internal"):
    entity = {"id": "a", "ontology_class": cls, "classification": classification, "properties": properties}
    return {(v.property_path, v.message) for v in ontology.validate_entity(entity, pack).violations}


def test_another_namespace_is_prefixed_and_keeps_its_floor(library):
    _, pack, _ = library
    assert {e.name: e.classification_floor for e in pack.entity_types} == {
        "Item": "internal", "Book": "internal", "Member": "internal", "arc.Item": "confidential"}
    assert pack.version == "2.1"


def test_a_class_that_is_a_shape_applies_to_its_subclasses(library):
    _, pack, _ = library
    missing = ("shelfMark", "Property count is outside allowed range")
    assert missing in violations(pack, "Item", {})
    assert missing in violations(pack, "Book", {})
    assert missing not in violations(pack, "Member", {})


def test_a_plain_property_is_a_value_or_a_link_by_its_range(library):
    _, pack, lost = library
    assert ("pages", "Expected integer") in violations(pack, "Book", {"shelfMark": "x", "pages": "many"})
    relation = next(r for r in pack.relations if r.name == "borrowedBy")
    assert (relation.source_classes, relation.target_classes) == (["Book", "Item"], ["Member"])
    assert "mystery: property of no stated kind left out" in lost


@pytest.mark.parametrize("start", [
    "Item: constraint on a path that is not a single pack property",
    "note: several domains are read as any of them",
    "origin: domain is external or unreadable",
    "superclasses: 1 links to classes outside this pack",
    "axioms: 3 on external terms, unnamed classes or negative assertions",
])
def test_what_is_not_carried_is_listed(library, start):
    assert any(line.startswith(start) for line in library[2]), library[2]


def test_the_pack_names_its_files_by_hash(library):
    out, _, _ = library
    source = json.loads((out / "kognita-library-ontology.json").read_text())["source"]
    assert list(source["files"]) == ["library.ttl"] and len(source["files"]["library.ttl"]) == 64


def test_a_changed_list_fails_until_accepted(library, tmp_path):
    out, _, _ = library
    assert convert(LIBRARY, LIBRARY / "library.json", out, "--check").returncode == 0
    for name in ("library.ttl", "library.json"):
        (tmp_path / name).write_text((LIBRARY / name).read_text())
    (tmp_path / "library.ttl").write_text((tmp_path / "library.ttl").read_text()
                                          + "\nlib:Member owl:disjointWith lib:Book .\n")
    result = convert(tmp_path, tmp_path / "library.json", out)
    assert result.returncode != 0 and "newly not carried" in result.stdout
    assert convert(tmp_path, tmp_path / "library.json", tmp_path / "new", "--check").returncode != 0
    assert not (tmp_path / "new").exists()


def test_two_terms_with_one_name_stop_the_build(tmp_path):
    text = (LIBRARY / "library.ttl").read_text() + "\n<https://example.org/library#arc.Item> a owl:Class .\n"
    (tmp_path / "library.ttl").write_text(text)
    result = convert(tmp_path, LIBRARY / "library.json", tmp_path / "out")
    assert result.returncode != 0 and "share a name" in result.stderr


def test_another_config_must_say_where_to_write():
    result = subprocess.run([sys.executable, str(ROOT / "tools" / "convert.py"), str(LIBRARY),
                             "--config", str(LIBRARY / "library.json")], capture_output=True, text=True)
    assert result.returncode != 0 and "--out is required" in result.stderr


@pytest.mark.skipif(not BRICK, reason="BRICK_DIR is not set")
def test_brick_converts_and_its_rules_hold(tmp_path):
    result = convert(BRICK, ROOT / "tools" / "examples" / "brick.json", tmp_path)
    assert result.returncode == 0, result.stderr
    pack = ontology.load_ontology_pack(tmp_path / "kognita-brick-ontology.json")
    names = {e.name for e in pack.entity_types}
    assert {"Temperature_Sensor", "Meter", "rec.Atrium"} <= names
    assert not violations(pack, "Temperature_Sensor", {"name": "T1"})
    assert ("rec.poeType", "Value is not allowed") in violations(pack, "Ethernet_Port", {"rec.poeType": "zzz"})
    assert ("ref.ifcGlobalID", "Property count is outside allowed range") in violations(
        pack, "ref.IFCReference", {})
