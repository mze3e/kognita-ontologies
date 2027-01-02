"""An invented clinic becomes an ontology pack that Kognos uses with no healthcare code of its own.

A pack checks the shape of a note. The three care controls are enforced in
Kognita, by control packs, not here.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("rdflib", reason="rdflib is not installed")
ontology = pytest.importorskip("kognos.ontology", reason="Kognos is not installed")

ROOT = Path(__file__).resolve().parents[1]
CLINIC = ROOT / "tests" / "fixtures" / "clinic"
NOTE = """---
title: {id}
ontology_class: {cls}
classification: {level}
{extra}---
{id}
"""


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    out = tmp_path_factory.mktemp("clinic")
    result = subprocess.run([sys.executable, str(ROOT / "tools" / "convert.py"), str(CLINIC), "--config",
                             str(CLINIC / "clinic.json"), "--out", str(out)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return out / "kognita-clinic-ontology.json", json.loads((out / "not_carried.json").read_text())


def entity(cls, classification="confidential", **properties):
    return {"id": "a", "ontology_class": cls, "classification": classification, "properties": properties}


def problems(pack, item):
    return {(v.property_path, v.message) for v in ontology.validate_entity(item, pack).violations}


def test_the_whole_source_is_carried(built):
    pack, lost = ontology.load_ontology_pack(built[0]), built[1]
    assert not any(lost.values()), lost
    assert {e.name for e in pack.entity_types} == {"Patient", "Clinician", "Consent", "Recommendation"}


def test_records_keep_their_floor_and_consent_names_a_purpose(built):
    pack = ontology.load_ontology_pack(built[0])
    assert not problems(pack, entity("Consent", carePurpose="CARE"))
    assert ("classification", "Classification is below the required floor") in problems(
        pack, entity("Patient", "internal"))
    assert ("carePurpose", "Property count is outside allowed range") in problems(pack, entity("Consent"))
    assert ("carePurpose", "Value is not allowed") in problems(pack, entity("Consent", carePurpose="MARKETING"))


@pytest.mark.parametrize("kind, start, end, ok", [
    ("approvedBy", "Recommendation", "Clinician", True), ("approvedBy", "Recommendation", "Patient", False),
    ("assignedTo", "Clinician", "Patient", True), ("givenBy", "Consent", "Clinician", False),
    ("givenBy", "Consent", "Patient", True),
])
def test_links_join_only_the_right_kinds(built, kind, start, end, ok):
    pack = ontology.load_ontology_pack(built[0])
    ends = {"s": {**entity(start), "id": "s"}, "t": {**entity(end), "id": "t"}}
    report = ontology.validate_relation({"source": "s", "type": kind, "target": "t"}, ends, pack)
    assert (not report.violations) is ok, report.violations


def test_the_kognos_command_accepts_and_refuses_clinic_notes(built, tmp_path):
    def validate(**fields):
        (tmp_path / "note.md").write_text(NOTE.format(**fields))
        return subprocess.run([sys.executable, "-m", "kognos.cli", "validate", str(tmp_path / "note.md"), "--vault", str(tmp_path),
                               "--pack", str(built[0])],
                              capture_output=True, text=True)
    good = validate(id="consent-1", cls="Consent", level="confidential", extra="carePurpose: CARE\n")
    assert good.returncode == 0, good.stdout + good.stderr
    bad = validate(id="consent-1", cls="Consent", level="internal", extra="carePurpose: CARE\n")
    assert bad.returncode != 0 and "floor" in bad.stdout + bad.stderr


def test_kognos_holds_no_word_from_this_domain():
    words = re.compile(r"\b(patient|clinician|clinical|hospital|care.?purpose)", re.I)
    source = Path(ontology.__file__).parent
    assert not [p.name for p in source.rglob("*.py") if words.search(p.read_text(encoding="utf-8"))]
