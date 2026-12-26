import collections
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import kognita_ontologies

ontology = pytest.importorskip("kognos.ontology", reason="Kognos is not installed")

ROOT = Path(__file__).resolve().parents[1]
NAMES = ["kognita-agov-ontology", "kognita-pwm-full-ontology"]
CHECKOUT = os.environ.get("KOGNITA_CHECKOUT")
needs_source = pytest.mark.skipif(not CHECKOUT, reason="KOGNITA_CHECKOUT is not set")


@pytest.mark.parametrize("name", NAMES)
def test_kognos_finds_and_loads_the_installed_pack(name):
    assert ontology.load_ontology_pack(name).name == name


@pytest.mark.parametrize("name", NAMES)
def test_every_class_accepts_a_note_title(name):
    pack = ontology.load_ontology_pack(name)
    declared = collections.defaultdict(set)
    for shape in pack.shapes:
        declared[shape.target_class] |= {p.path for p in shape.properties}
    assert all("name" in declared[e.name] for e in pack.entity_types)


def test_agov_has_no_wealth_classes():
    agov = {e["name"] for e in kognita_ontologies.agov()["entity_types"]}
    full = {e["name"] for e in kognita_ontologies.pwm_full()["entity_types"]}
    assert agov < full
    assert not agov & {"Client", "Account", "Portfolio", "Mandate", "Product"}


def test_wealth_classes_are_not_below_confidential():
    floors = {e["name"]: e["classification_floor"] for e in kognita_ontologies.pwm_full()["entity_types"]}
    assert {floors[n] for n in ("Client", "Account", "Portfolio", "Mandate")} == {"confidential"}


def test_a_code_outside_its_list_is_refused():
    pack = ontology.load_ontology_pack("kognita-agov-ontology")
    entity = {"id": "a", "ontology_class": "AIAgent", "classification": "internal", "properties": {"agentStatus": "Sleeping"}}
    assert any(v.property_path == "agentStatus" and "not allowed" in v.message
               for v in ontology.validate_entity(entity, pack).violations)


@needs_source
def test_committed_packs_match_the_source():
    subprocess.run([sys.executable, str(ROOT / "tools" / "convert.py"), CHECKOUT, "--check"], check=True)


@needs_source
def test_the_valid_example_data_passes_the_full_pack():
    from rdflib import RDF, XSD, Graph, Literal, Namespace

    skos = Namespace("http://www.w3.org/2004/02/skos/core#")
    folder = Path(CHECKOUT) / "docs" / "ontology" / "pwm"
    data, onto = Graph().parse(folder / "examples" / "pwm-example.ttl"), Graph().parse(folder / "pwm.ttl")
    namespace = str(dict(onto.namespaces())["pwm"])
    pack = ontology.load_ontology_pack("kognita-pwm-full-ontology")
    classes = {e.name for e in pack.entity_types}
    relations = {r.name for r in pack.relations}

    def local(term):
        return str(term)[len(namespace):] if str(term).startswith(namespace) else None

    def value(term):
        if not isinstance(term, Literal):
            return str(onto.value(term, skos.notation) or local(term) or term)
        if term.datatype == XSD.decimal:
            return float(term)
        native = term.toPython()
        return native if isinstance(native, (bool, int)) else str(term)

    entities, edges = {}, []
    for subject in set(data.subjects(RDF.type, None)):
        types = sorted(local(t) for t in data.objects(subject, RDF.type) if local(t) in classes)
        if not types:
            continue
        properties = collections.defaultdict(list)
        for predicate, obj in data.predicate_objects(subject):
            key = local(predicate)
            if key in relations:
                edges.append((key, subject, obj))
            elif key:
                properties[key].append(value(obj))
        entities[subject] = (types, {k: v if len(v) > 1 else v[0] for k, v in properties.items()})

    def entity(subject, cls):
        return {"id": str(subject), "ontology_class": cls, "classification": "confidential",
                "properties": entities[subject][1]}

    failures = [(cls, str(s), v.property_path, v.message) for s, (types, _) in entities.items() for cls in types
                for v in ontology.validate_entity(entity(s, cls), pack).violations]
    failures += [(key, str(a), str(b)) for key, a, b in edges if a in entities and b in entities and not any(
        ontology.validate_relation({"type": key, "source": x, "target": y},
                                   {x: entity(a, x), y: entity(b, y)}, pack).conforms
        for x in entities[a][0] for y in entities[b][0])]
    assert entities and edges
    assert not failures


def violations(cls, properties, classification="confidential", pack="kognita-pwm-full-ontology"):
    entity = {"id": "a", "ontology_class": cls, "classification": classification, "properties": properties}
    return {(v.property_path, v.message) for v in ontology.validate_entity(entity, ontology.load_ontology_pack(pack)).violations}


def rule(pack, want):
    for shape in ontology.load_ontology_pack(pack).shapes:
        for prop in shape.properties:
            if want(prop):
                return shape.target_class, prop
    raise AssertionError("the pack has no such rule")


@pytest.mark.parametrize("name", NAMES)
def test_a_missing_required_property_is_refused(name):
    cls, prop = rule(name, lambda p: p.required)
    assert (prop.path, "Property count is outside allowed range") in violations(cls, {}, pack=name)


@pytest.mark.parametrize("name", NAMES)
def test_too_many_values_are_refused(name):
    cls, prop = rule(name, lambda p: p.max_count == 1)
    assert (prop.path, "Property count is outside allowed range") in violations(cls, {prop.path: ["a", "b"]}, pack=name)


@pytest.mark.parametrize("name", NAMES)
def test_a_general_code_property_keeps_its_pattern(name):
    cls = "Fact"
    assert ("currency", "Value does not match pattern") in violations(cls, {"currency": "zzz"}, pack=name)
    assert ("asOf", "Value does not match pattern") in violations(cls, {"asOf": "hello"}, pack=name)


def test_a_relation_to_the_wrong_class_is_refused():
    pack = ontology.load_ontology_pack("kognita-pwm-full-ontology")
    relation = next(r for r in pack.relations if r.source_classes and r.target_classes)
    wrong = next(e.name for e in pack.entity_types if e.name not in relation.target_classes)
    entities = {"a": {"ontology_class": relation.source_classes[0]}, "b": {"ontology_class": wrong}}
    assert not ontology.validate_relation({"type": relation.name, "source": "a", "target": "b"}, entities, pack).conforms


def test_a_note_file_is_validated(tmp_path):
    from kognos.vault import load_note

    cls, prop = rule("kognita-agov-ontology", lambda p: p.required and p.allowed_values)
    note = tmp_path / "a.md"
    front = f"---\ntitle: A\nontology_class: {cls}\nclassification: confidential\n"
    note.write_text(front + f"{prop.path}: nonsense\n---\nbody\n")
    report = ontology.validate_note(load_note(note, tmp_path), "kognita-agov-ontology")
    assert any(v.property_path == prop.path and "not allowed" in v.message for v in report.violations)


@needs_source
def test_every_value_rule_is_carried_or_listed():
    from rdflib import SH, Graph

    graph = Graph().parse(Path(CHECKOUT) / "docs" / "ontology" / "pwm" / "pwm-shapes.ttl")
    lost = json.loads((ROOT / "tools" / "not_carried.json").read_text())["kognita-pwm-full-ontology"]
    pack = kognita_ontologies.pwm_full()
    carried = {(s["shape_id"].split(":")[0], p["path"]) for s in pack["shapes"] for p in s["properties"]}
    classes = {e["name"] for e in pack["entity_types"]}
    listed = {line.split(": ", 1)[0] for line in lost}
    missing = []
    for shape, target in graph.subject_objects(SH.targetClass):
        label = str(shape).rsplit("#", 1)[-1]
        if str(target).rsplit("#", 1)[-1] not in classes:
            continue
        for constraint in graph.objects(shape, SH.property):
            path = str(graph.value(constraint, SH.path)).rsplit("#", 1)[-1]
            if (label, path) not in carried and label not in listed:
                missing.append((label, path))
    assert not missing


ADDED_RULES = {
    "a query on any subject of a property": "pwmsh:Added a sh:NodeShape ; sh:targetSubjectsOf pwm:currency ; sh:sparql [ sh:select 'SELECT 1' ] .",
    "a second rule on an existing class": "pwmsh:FactShape sh:property [ sh:path pwm:currency ; sh:maxLength 1 ] .",
    "a node rule": "pwmsh:FactShape sh:nodeKind sh:IRI .",
    "rules about objects": "pwmsh:Added a sh:NodeShape ; sh:targetObjectsOf pwm:currency ; sh:nodeKind sh:IRI .",
}


@needs_source
@pytest.mark.parametrize("added", ADDED_RULES)
def test_a_new_rule_the_packs_cannot_carry_stops_the_build(tmp_path, added):
    folder = tmp_path / "docs" / "ontology" / "pwm"
    shutil.copytree(Path(CHECKOUT) / "docs" / "ontology" / "pwm" / "src", folder / "src")
    for name in ("pwm.ttl", "pwm-shapes.ttl"):
        shutil.copy(Path(CHECKOUT) / "docs" / "ontology" / "pwm" / name, folder / name)
    with (folder / "pwm-shapes.ttl").open("a") as shapes:
        shapes.write("\n" + ADDED_RULES[added] + "\n")
    for command in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-qm", "x"]):
        subprocess.run(["git", "-C", str(tmp_path), *command], check=True)
    result = subprocess.run([sys.executable, str(ROOT / "tools" / "convert.py"), str(tmp_path), "--check"], capture_output=True, text=True)
    assert result.returncode and "newly not carried" in result.stdout
