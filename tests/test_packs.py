import collections
import json
import os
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
