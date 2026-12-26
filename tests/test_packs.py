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
@pytest.mark.parametrize("name", NAMES)
def test_every_property_rule_is_carried_for_every_subclass_or_listed(name):
    """Read the source again, without the converter, and account for each part of each rule."""
    from rdflib import RDFS, SH, SKOS, XSD, Graph
    from rdflib.collection import Collection

    folder = Path(CHECKOUT) / "docs" / "ontology" / "pwm"
    graph, onto = Graph().parse(folder / "pwm-shapes.ttl"), Graph().parse(folder / "pwm.ttl")
    pack = json.loads((ROOT / "src" / "kognita_ontologies" / "packs" / f"{name}.json").read_text())
    lost = json.loads((ROOT / "tools" / "not_carried.json").read_text())[name]
    classes = {e["name"] for e in pack["entity_types"]}
    shapes = {s["shape_id"]: s["properties"] for s in pack["shapes"]}
    kinds = {XSD.boolean: "boolean", XSD.integer: "integer", XSD.nonNegativeInteger: "integer",
             XSD.positiveInteger: "integer", XSD.decimal: "number", XSD.double: "number"}
    harmless = {SH.path, SH.message, SH.name, SH.description}

    def local(term):
        return str(term).rsplit("#", 1)[-1]

    def carried(rules, path, term, value):
        rules = [r for r in rules if r["path"] == path]
        if term == SH.minCount:
            return any(r.get("min_count") == int(value) and r["required"] == (int(value) > 0) for r in rules)
        if term == SH.maxCount:
            return any(r.get("max_count") == int(value) for r in rules)
        if term == SH.pattern:
            return any(r.get("pattern") == str(value) for r in rules)
        if term == SH["in"]:
            codes = sorted(str(onto.value(m, SKOS.notation) or local(m)) for m in Collection(graph, value))
            return any(r.get("allowed_values") == codes for r in rules)
        if term == SH.datatype:
            return any(r.get("datatype") == kinds.get(value, "string") for r in rules)
        return False

    missing, checked = [], 0
    for shape, target in graph.subject_objects(SH.targetClass):
        below = {local(c) for c in onto.transitive_subjects(RDFS.subClassOf, target)} & classes
        for constraint in graph.objects(shape, SH.property) if local(target) in classes else ():
            path = local(graph.value(constraint, SH.path))
            for term, value in graph.predicate_objects(constraint):
                if term in harmless or not str(term).startswith(str(SH)):
                    continue
                checked += 1
                listed = any(line.startswith((f"{local(shape)}: {path}: sh:{local(term)} ",
                                              f"{local(shape)}: {path}: relation sh:{local(term)} ")) for line in lost)
                external = any(line.startswith(f"{local(shape)}: constraint on a path") and f"path {path}" in line for line in lost)
                missing += [(local(shape), cls, path, local(term)) for cls in below
                            if not (listed or external or carried(shapes.get(f"{local(shape)}:{cls}", []), path, term, value))]
    for shape, prop in graph.subject_objects(SH.targetSubjectsOf):
        for constraint in graph.objects(shape, SH.property):
            if graph.value(constraint, SH.path) != prop:
                continue
            for term, where in ((SH.pattern, "format"), (SH["in"], "declared")):
                value = graph.value(constraint, term)
                for cls in classes if value is not None else ():
                    if any(r["path"] == local(prop) for r in shapes[f"declared:{cls}"]):
                        checked += 1
                        if not carried(shapes.get(f"{where}:{cls}", []), local(prop), term, value):
                            missing.append((local(shape), cls, local(prop), local(term)))
    assert checked > 500
    assert not missing


ADDED_RULES = {
    "a query on any subject of a property": "pwmsh:Added a sh:NodeShape ; sh:targetSubjectsOf pwm:currency ; sh:sparql [ sh:select 'SELECT 1' ] .",
    "a second rule on an existing class": "pwmsh:FactShape sh:property [ sh:path pwm:currency ; sh:maxLength 1 ] .",
    "a node rule": "pwmsh:FactShape sh:nodeKind sh:IRI .",
    "a stricter rule in a shape other shapes use": "pwmsh:ApprovedMaterialityShape sh:property [ sh:path pwm:approvedBy ; sh:minCount 2 ] .",
    "a general rule softened to a warning": "pwmsh:ISINShape sh:severity sh:Warning .",
    "rules about objects": "pwmsh:Added a sh:NodeShape ; sh:targetObjectsOf pwm:currency ; sh:nodeKind sh:IRI .",
}


def check_with(tmp_path, added):
    folder = tmp_path / "docs" / "ontology" / "pwm"
    shutil.copytree(Path(CHECKOUT) / "docs" / "ontology" / "pwm" / "src", folder / "src")
    for name in ("pwm.ttl", "pwm-shapes.ttl"):
        shutil.copy(Path(CHECKOUT) / "docs" / "ontology" / "pwm" / name, folder / name)
    with (folder / "pwm-shapes.ttl").open("a") as shapes:
        shapes.write("\n" + added + "\n")
    for command in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-qm", "x"]):
        subprocess.run(["git", "-C", str(tmp_path), *command], check=True)
    return subprocess.run([sys.executable, str(ROOT / "tools" / "convert.py"), str(tmp_path), "--check"], capture_output=True, text=True)


@needs_source
@pytest.mark.parametrize("added", ADDED_RULES)
def test_a_new_rule_the_packs_cannot_carry_stops_the_build(tmp_path, added):
    result = check_with(tmp_path, ADDED_RULES[added])
    assert result.returncode and "newly not carried" in result.stdout


@needs_source
def test_a_rule_turned_off_in_the_source_is_not_enforced(tmp_path):
    sys.path.insert(0, str(ROOT / "tools"))
    try:
        import convert
    finally:
        sys.path.pop(0)
    config = json.loads((ROOT / "tools" / "packs.json").read_text())
    source = convert.Source(Path(CHECKOUT) / config["source_path"], config)
    source.shapes.parse(data=f"@prefix sh: <{convert.SH}> . <{shape_named(source, 'ISINShape')}> sh:deactivated true .", format="turtle")
    packs, _ = convert.build(source, config)
    rules = [p for s in packs["kognita-pwm-full-ontology"]["shapes"] for p in s["properties"] if p["path"] == "isin"]
    assert rules and not any("pattern" in r for r in rules)


@needs_source
def test_a_changed_query_prefix_changes_the_list():
    sys.path.insert(0, str(ROOT / "tools"))
    try:
        import convert
    finally:
        sys.path.pop(0)
    config = json.loads((ROOT / "tools" / "packs.json").read_text())
    source = convert.Source(Path(CHECKOUT) / config["source_path"], config)
    declaration = next(source.shapes.subjects(convert.SH.namespace))
    source.shapes.remove((declaration, convert.SH.namespace, None))
    _, lost = convert.build(source, config)
    assert lost != json.loads((ROOT / "tools" / "not_carried.json").read_text())


@needs_source
def test_every_axiom_on_a_class_or_property_is_listed():
    from rdflib import OWL, RDF, RDFS, BNode, Graph

    onto = Graph().parse(Path(CHECKOUT) / "docs" / "ontology" / "pwm" / "pwm.ttl")
    pack = kognita_ontologies.pwm_full()
    lost = json.loads((ROOT / "tools" / "not_carried.json").read_text())["kognita-pwm-full-ontology"]
    namespace = str(dict(onto.namespaces())["pwm"])
    used = {p["path"] for s in pack["shapes"] for p in s["properties"]} | {r["name"] for r in pack["relations"]}
    used |= {e["name"] for e in pack["entity_types"]}
    checked, missing = 0, []
    for term in set(onto.subjects()):
        name = str(term)[len(namespace):]
        if not str(term).startswith(namespace) or name not in used:
            continue
        for predicate, value in onto.predicate_objects(term):
            kind = str(predicate).rsplit("#", 1)[-1]
            named_parent = predicate == RDFS.subClassOf and not isinstance(value, BNode)
            if predicate not in (RDFS.subClassOf, RDFS.subPropertyOf, OWL.disjointWith, OWL.equivalentClass,
                                 OWL.inverseOf, OWL.equivalentProperty) or named_parent:
                continue
            checked += 1
            kind = "class restriction" if kind == "subClassOf" else kind
            if not any(line.startswith(f"{name}: OWL {kind} not carried") for line in lost):
                missing.append((name, kind))
    groups = list(onto.subjects(RDF.type, OWL.AllDisjointClasses))
    assert checked >= 8 and groups
    assert sum("OWL AllDisjointClasses not carried" in line for line in lost) == len(groups)
    assert not missing


@needs_source
@pytest.mark.parametrize("added", [
    "pwm:citesSource rdfs:subPropertyOf pwm:assesses .",
    "pwm:assesses owl:inverseOf pwm:citesSource .",
    "[] a owl:AllDisjointClasses ; owl:members ( pwm:Fact pwm:AIAgent ) .",
    "pwm:citesSource rdfs:domain [ a owl:Class ; owl:intersectionOf ( pwm:Fact pwm:AIAgent ) ] .",
])
def test_a_new_axiom_changes_the_list(added):
    sys.path.insert(0, str(ROOT / "tools"))
    try:
        import convert
    finally:
        sys.path.pop(0)
    config = json.loads((ROOT / "tools" / "packs.json").read_text())
    source = convert.Source(Path(CHECKOUT) / config["source_path"], config)
    prefixes = "".join(f"@prefix {p}: <{n}> . " for p, n in source.graph.namespaces() if p in ("pwm", "owl", "rdfs"))
    source.graph.parse(data=prefixes + added, format="turtle")
    _, lost = convert.build(source, config)
    assert lost != json.loads((ROOT / "tools" / "not_carried.json").read_text())


def shape_named(source, name):
    return next(s for s in source.shapes.subjects() if str(s).endswith("#" + name))
