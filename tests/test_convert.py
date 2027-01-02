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


def convert(source, config, out, *extra, env=None):
    return subprocess.run([sys.executable, str(ROOT / "tools" / "convert.py"), str(source), "--config", str(config),
                           "--out", str(out), *extra], capture_output=True, text=True,
                          env={**os.environ, **env} if env else None)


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
    assert (list(relation.source_classes), list(relation.target_classes)) == (["Book", "Item"], ["Member"])
    assert "mystery: property of no stated kind left out" in lost


@pytest.mark.parametrize("start", [
    "Item: constraint on a path that is not a single pack property",
    "note: several domains are read as any of them",
    "origin: domain is external or unreadable",
    "superclass: https://example.org/elsewhere#Thing is not a class of this pack, named by Item",
    "source: unnamed class subClassOf",
    "source: negative property assertion",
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


HEAD = """@prefix lib: <https://example.org/library#> .
@prefix ext: <https://example.org/elsewhere#> .
@prefix owl: <http://www.w3.org/2002/07/owl#> .
@prefix rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix sh: <http://www.w3.org/ns/shacl#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
lib:Book a owl:Class .
"""


def build(tmp_path, turtle, *extra):
    (tmp_path / "library.ttl").write_text(HEAD + turtle)
    result = convert(tmp_path, LIBRARY / "library.json", tmp_path / "out", *extra)
    if result.returncode:
        return result, None, []
    pack = ontology.load_ontology_pack(tmp_path / "out" / "kognita-library-ontology.json")
    return result, pack, json.loads((tmp_path / "out" / "not_carried.json").read_text()).get(
        "kognita-library-ontology", [])


def test_a_property_with_no_range_takes_any_value(tmp_path):
    _, pack, _ = build(tmp_path, """lib:n a owl:DatatypeProperty ; rdfs:domain lib:Book .
        lib:S a sh:NodeShape ; sh:targetClass lib:Book ; sh:property [ sh:path lib:n ; sh:datatype xsd:int ] .""")
    assert not violations(pack, "Book", {"n": 5})
    assert ("n", "Expected integer") in violations(pack, "Book", {"n": "5"})


def test_a_rule_on_an_outside_superclass_still_applies(tmp_path):
    _, pack, _ = build(tmp_path, """lib:Book rdfs:subClassOf ext:Doc .
        lib:code a owl:DatatypeProperty ; rdfs:domain lib:Book .
        lib:S a sh:NodeShape ; sh:targetClass ext:Doc ; sh:property [ sh:path lib:code ; sh:minCount 1 ] .""")
    assert ("code", "Property count is outside allowed range") in violations(pack, "Book", {})


def test_number_and_boolean_lists_accept_their_values(tmp_path):
    _, pack, lost = build(tmp_path, """lib:n a owl:DatatypeProperty ; rdfs:domain lib:Book ; rdfs:range xsd:integer .
        lib:b a owl:DatatypeProperty ; rdfs:domain lib:Book ; rdfs:range xsd:boolean .
        lib:S a sh:NodeShape ; sh:targetClass lib:Book ;
            sh:property [ sh:path lib:n ; sh:in (1 2 3) ; sh:pattern "^[0-9]+$" ] , [ sh:path lib:b ; sh:in (true) ] .""")
    assert not violations(pack, "Book", {"n": 2, "b": True})
    assert ("n", "Value is not allowed") in violations(pack, "Book", {"n": 4})
    assert any(line.startswith("S: n: sh:pattern") for line in lost), lost


@pytest.mark.parametrize("turtle,start", [
    ("ext:Foo a owl:Class .", "https://example.org/elsewhere: terms outside"),
    ("lib:r a owl:TransitiveProperty .", "r: term not carried"),
    ("lib:n a owl:DatatypeProperty ; rdfs:domain ext:Doc . lib:Book rdfs:subClassOf ext:Other .", "n: domain is external"),
    ("lib:x owl:sameAs lib:y .", "source: https://example.org/library#x sameAs"),
    ("<https://example.org/library> a owl:Ontology ; owl:imports <https://example.org/other> .", "source: import of"),
    ("lib:r a owl:ObjectProperty ; rdfs:range lib:Book, lib:Member . lib:Member a owl:Class .", "r: several ranges"),
    ('lib:S a sh:NodeShape ; sh:targetClass ext:Doc ; sh:closed true .', "S: shape not carried"),
    ("lib:S a sh:NodeShape ; sh:targetSubjectsOf rdfs:label ; sh:property [ sh:path lib:n ] .", "S: shape not carried"),
    ('lib:code a owl:DatatypeProperty ; rdfs:domain lib:Book . '
     'lib:S a sh:NodeShape ; sh:targetClass lib:Book ; sh:property [ sh:path lib:code ; sh:pattern "^\\\\p{L}+$" ] .',
     "S: code: sh:pattern"),
])
def test_what_was_silent_is_now_listed(tmp_path, turtle, start):
    result, _, lost = build(tmp_path, turtle)
    assert result.returncode == 0, result.stderr
    assert any(line.startswith(start) for line in lost), lost


def test_a_class_declared_only_with_the_shapes_is_kept(tmp_path):
    (tmp_path / "shapes.ttl").write_text(HEAD + "lib:Zine a rdfs:Class, sh:NodeShape .")
    (tmp_path / "library.ttl").write_text(HEAD)
    config = json.loads((LIBRARY / "library.json").read_text())
    config["layout"]["shapes"] = ["shapes.ttl"]
    (tmp_path / "c.json").write_text(json.dumps(config))
    assert convert(tmp_path, tmp_path / "c.json", tmp_path / "out").returncode == 0
    pack = ontology.load_ontology_pack(tmp_path / "out" / "kognita-library-ontology.json")
    assert "Zine" in {e.name for e in pack.entity_types}


def test_a_property_of_both_kinds_stops_the_build(tmp_path):
    result, _, _ = build(tmp_path, "lib:r a owl:ObjectProperty, owl:DatatypeProperty .")
    assert result.returncode != 0 and "cannot be both" in result.stderr


def test_an_unnamed_shape_builds_the_same_twice(tmp_path):
    turtle = "[] a sh:NodeShape ; sh:targetClass lib:Book ; sh:closed true ."
    assert build(tmp_path, turtle)[0].returncode == 0
    assert build(tmp_path, turtle, "--check")[0].returncode == 0


def test_check_fails_without_the_list(tmp_path):
    assert build(tmp_path, "")[0].returncode == 0
    (tmp_path / "out" / "not_carried.json").unlink()
    result = build(tmp_path, "", "--check")[0]
    assert result.returncode != 0 and "is missing" in result.stderr
    result = build(tmp_path, "lib:x owl:sameAs lib:y .")[0]
    assert result.returncode != 0 and "newly not carried" in result.stdout


D = "a owl:DatatypeProperty ; rdfs:domain lib:Book"


@pytest.mark.parametrize("turtle,values", [
    (f"lib:n {D} ; rdfs:range rdfs:Literal .", [5, "x"]),
    (f"lib:n {D} ; rdfs:range rdfs:Literal . lib:S a sh:NodeShape ; sh:targetClass lib:Book ;"
     " sh:property [ sh:path lib:n ; sh:datatype rdfs:Literal ] .", [5]),
    (f"lib:n {D} ; rdfs:range xsd:integer . lib:S a sh:NodeShape ; sh:targetSubjectsOf lib:n ;"
     " sh:property [ sh:path lib:n ; sh:in (1 2) ; sh:maxCount 1 ] .", [1]),
    (f"lib:n {D} . lib:S a sh:NodeShape ; sh:targetSubjectsOf lib:n ; sh:property [ sh:path lib:n ; sh:in (1 2.5) ] .",
     [1, 2.5]),
    (f'lib:n {D} . lib:S a sh:NodeShape ; sh:targetSubjectsOf lib:n ; sh:property [ sh:path lib:n ; sh:in (1 "Total") ] .',
     [1, "Total"]),
])
def test_valid_values_are_not_refused(tmp_path, turtle, values):
    _, pack, _ = build(tmp_path, turtle)
    for value in values:
        assert not violations(pack, "Book", {"n": value}), value


@pytest.mark.parametrize("turtle,start", [
    ("<http://www.w3.org/ns/prov#p> a owl:DatatypeProperty ; rdfs:domain lib:Book .",
     "http://www.w3.org/ns/prov: terms outside"),
    ("lib:note a owl:AnnotationProperty .", "https://example.org/library: annotation properties"),
    ("lib:source a owl:TransitiveProperty . lib:x owl:sameAs lib:y .", "source: term not carried"),
    ("lib:S a sh:NodeShape ; sh:targetClass lib:Book ; sh:targetSubjectsOf rdfs:label ; sh:property"
     " [ sh:path lib:n ; sh:minCount 1 ] .", "S: target sh:targetSubjectsOf label"),
    (f"lib:n {D}, owl:DatatypeProperty ; rdfs:range [ owl:unionOf (xsd:string) ] . lib:r a owl:ObjectProperty ;"
     " rdfs:range [ owl:unionOf (lib:Book lib:Ghost) ] .", "r: range names Ghost"),
    ("lib:Code a sh:PropertyShape, owl:Class ; sh:path lib:n ; sh:minCount 1 .", "source: property shape"),
])
def test_more_of_what_was_silent_is_listed(tmp_path, turtle, start):
    result, _, lost = build(tmp_path, turtle)
    assert result.returncode == 0, result.stderr
    assert any(line.startswith(start) for line in lost), lost


def test_identical_unnamed_shapes_are_one(tmp_path):
    shape = "[] a sh:NodeShape ; sh:targetClass lib:Book ; sh:property [ sh:path lib:n ; sh:minCount 1 ] .\n"
    result, pack, _ = build(tmp_path, f"lib:n {D} .\n" + shape * 2)
    assert result.returncode == 0, result.stderr
    assert violations(pack, "Book", {})
    assert len([s for s in pack.shapes if s.shape_id.startswith("shape-")]) == 1


def test_a_superclass_written_with_the_shapes_counts(tmp_path):
    (tmp_path / "shapes.ttl").write_text(HEAD + """lib:Zine a owl:Class ; rdfs:subClassOf lib:Book .
        lib:S a sh:NodeShape ; sh:targetClass lib:Book ; sh:property [ sh:path lib:code ; sh:minCount 1 ] .""")
    (tmp_path / "library.ttl").write_text(HEAD + f"lib:code {D} .")
    config = json.loads((LIBRARY / "library.json").read_text())
    config["layout"]["shapes"] = ["shapes.ttl"]
    (tmp_path / "c.json").write_text(json.dumps(config))
    result = convert(tmp_path, tmp_path / "c.json", tmp_path / "out")
    assert result.returncode == 0, result.stderr
    pack = ontology.load_ontology_pack(tmp_path / "out" / "kognita-library-ontology.json")
    assert ("code", "Property count is outside allowed range") in violations(pack, "Zine", {})


def test_an_import_from_the_shapes_file_is_listed(tmp_path):
    (tmp_path / "shapes.ttl").write_text(HEAD + "<https://example.org/shapes> a owl:Ontology ;"
                                         " owl:imports <https://example.org/moreshapes> .")
    (tmp_path / "library.ttl").write_text(HEAD)
    config = json.loads((LIBRARY / "library.json").read_text())
    config["layout"]["shapes"] = ["shapes.ttl"]
    (tmp_path / "c.json").write_text(json.dumps(config))
    result = convert(tmp_path, tmp_path / "c.json", tmp_path / "out")
    assert result.returncode == 0, result.stderr
    lost = json.loads((tmp_path / "out" / "not_carried.json").read_text())["kognita-library-ontology"]
    assert "source: import of https://example.org/moreshapes not loaded" in lost, lost


def only(on, what):
    return f"[ a owl:Restriction ; owl:onProperty lib:{on} ; {what} ]"


def test_restrictions_on_values_are_carried(tmp_path):
    result, pack, lost = build(tmp_path, f"""lib:n a owl:DatatypeProperty . lib:when a owl:DatatypeProperty .
        lib:Novel a owl:Class ; rdfs:subClassOf lib:Book .
        lib:Book rdfs:subClassOf {only('n', 'owl:allValuesFrom xsd:integer')}, {only('n', 'owl:cardinality 1')} .
        lib:Novel owl:equivalentClass [ owl:intersectionOf (lib:Book {only('when', 'owl:allValuesFrom xsd:date')}
            {only('when', 'owl:minCardinality 1')}) ] .""")
    assert result.returncode == 0, result.stderr
    assert not violations(pack, "Book", {"n": 5})
    assert ("n", "Expected integer") in violations(pack, "Book", {"n": "5"})
    assert ("n", "Property count is outside allowed range") in violations(pack, "Book", {})
    assert ("n", "Property count is outside allowed range") in violations(pack, "Novel", {"when": "2026-01-02"})
    assert ("when", "Value does not match pattern") in violations(pack, "Novel", {"n": 1, "when": "soon"})
    assert not violations(pack, "Novel", {"n": 1, "when": "2026-01-02"})
    assert not any("restriction" in line for line in lost), lost


def test_restrictions_on_links_are_listed(tmp_path):
    _, pack, lost = build(tmp_path, f"""lib:by a owl:ObjectProperty . lib:Author a owl:Class .
        lib:Book rdfs:subClassOf {only('by', 'owl:allValuesFrom lib:Author')}, {only('by', 'owl:maxCardinality 2')} .""")
    assert "Book: link rules not checked: by at most 2, by to Author" in lost, lost
    assert [(list(r.source_classes), list(r.target_classes)) for r in pack.relations] == [([], [])]


def test_links_can_be_held_to_the_classes_that_restrict_them(tmp_path):
    (tmp_path / "library.ttl").write_text(HEAD + f"""lib:by a owl:ObjectProperty . lib:Author a owl:Class .
        lib:Editor a owl:Class . lib:Film a owl:Class .
        lib:Book rdfs:subClassOf {only('by', 'owl:allValuesFrom lib:Author')} .
        lib:Film rdfs:subClassOf {only('by', 'owl:allValuesFrom lib:Editor')} .""")
    config = json.loads((LIBRARY / "library.json").read_text())
    config["links_only_as_restricted"] = True
    (tmp_path / "c.json").write_text(json.dumps(config))
    result = convert(tmp_path, tmp_path / "c.json", tmp_path / "out")
    assert result.returncode == 0, result.stderr
    pack = ontology.load_ontology_pack(tmp_path / "out" / "kognita-library-ontology.json")
    assert [(sorted(r.source_classes), sorted(r.target_classes)) for r in pack.relations] == [
        (["Book", "Film"], ["Author", "Editor"])]
    lost = json.loads((tmp_path / "out" / "not_carried.json").read_text())["kognita-library-ontology"]
    assert "by: its target is checked across all classes that use it, not per class" in lost, lost


@pytest.mark.parametrize("what", ["owl:hasValue 3", "owl:someValuesFrom xsd:integer",
                                  "owl:allValuesFrom [ owl:unionOf (xsd:integer xsd:string) ]"])
def test_a_restriction_a_pack_cannot_state_in_full_stays_listed(tmp_path, what):
    result, pack, lost = build(tmp_path, f"lib:n a owl:DatatypeProperty . lib:Book rdfs:subClassOf {only('n', what)} .")
    assert result.returncode == 0, result.stderr
    assert any(line.startswith("Book: OWL class restriction not carried") for line in lost), lost
    assert not violations(pack, "Book", {"n": 3})


@pytest.mark.parametrize("other,targets", [
    (lambda: f"[ owl:unionOf ({only('by', 'owl:allValuesFrom lib:Editor')} {only('by', 'owl:maxCardinality 1')}) ]",
     ["Author", "Editor"]),
    (lambda: f"[ owl:complementOf {only('by', 'owl:allValuesFrom lib:Editor')} ]", []),
])
def test_a_link_used_in_another_way_is_not_refused(tmp_path, other, targets):
    (tmp_path / "library.ttl").write_text(HEAD + f"""lib:by a owl:ObjectProperty . lib:Author a owl:Class .
        lib:Editor a owl:Class . lib:Film a owl:Class .
        lib:Book rdfs:subClassOf {only('by', 'owl:allValuesFrom lib:Author')} .
        lib:Film rdfs:subClassOf {other()} .""")
    config = json.loads((LIBRARY / "library.json").read_text())
    config["links_only_as_restricted"] = True
    (tmp_path / "c.json").write_text(json.dumps(config))
    result = convert(tmp_path, tmp_path / "c.json", tmp_path / "out")
    assert result.returncode == 0, result.stderr
    pack = ontology.load_ontology_pack(tmp_path / "out" / "kognita-library-ontology.json")
    (relation,) = pack.relations
    assert sorted(relation.target_classes) == targets
    assert not relation.source_classes or "Film" in relation.source_classes


@pytest.mark.parametrize("how", ["owl:equivalentClass", "rdfs:subClassOf"])
def test_a_class_named_in_an_intersection_is_a_superclass(tmp_path, how):
    _, pack, lost = build(tmp_path, f"""lib:n a owl:DatatypeProperty . lib:m a owl:DatatypeProperty .
        lib:code a owl:DatatypeProperty ; rdfs:domain lib:Book .
        lib:Book rdfs:subClassOf {only('n', 'owl:minCardinality 1')} .
        lib:Novel a owl:Class ; {how} [ owl:intersectionOf (lib:Book {only('m', 'owl:minCardinality 1')}) ] .""")
    assert ("n", "Property count is outside allowed range") in violations(pack, "Novel", {"m": "x"})
    assert not violations(pack, "Novel", {"n": "x", "m": "x", "code": "c"})
    assert not any("Class" in line or "restriction" in line for line in lost), lost


@pytest.mark.parametrize("extra", [
    "lib:by rdfs:domain lib:Book .",
    f"lib:Film rdfs:subClassOf [ owl:complementOf {only('by', 'owl:allValuesFrom lib:Editor')} ] .",
    f"lib:Film rdfs:subClassOf {only('by', 'owl:maxCardinality 1')} .",
])
def test_a_link_that_cannot_be_narrowed_is_listed(tmp_path, extra):
    (tmp_path / "library.ttl").write_text(HEAD + f"""lib:by a owl:ObjectProperty . lib:Author a owl:Class .
        lib:Editor a owl:Class . lib:Film a owl:Class .
        lib:Book rdfs:subClassOf {only('by', 'owl:allValuesFrom lib:Author')} .
        {extra}""")
    config = json.loads((LIBRARY / "library.json").read_text())
    config["links_only_as_restricted"] = True
    (tmp_path / "c.json").write_text(json.dumps(config))
    result = convert(tmp_path, tmp_path / "c.json", tmp_path / "out")
    assert result.returncode == 0, result.stderr
    lost = json.loads((tmp_path / "out" / "not_carried.json").read_text())["kognita-library-ontology"]
    assert any(line.startswith("Book: link rules not checked: by to Author") for line in lost), lost


@pytest.mark.parametrize("turtle,line", [
    (f"lib:Book rdfs:subClassOf {only('n', 'owl:minCardinality 1')}, {only('n', 'owl:maxCardinality 0')} .",
     "Book: restrictions not checked: the counts on n allow no value"),
    (f"lib:Book rdfs:subClassOf {only('n', 'owl:allValuesFrom xsd:date')}, {only('n', 'owl:allValuesFrom xsd:dateTime')} .",
     "Book: restrictions not checked: n must have two forms at once"),
    (f"lib:k a owl:DatatypeProperty ; rdfs:subPropertyOf lib:n . lib:Book rdfs:subClassOf {only('n', 'owl:minCardinality 1')} .",
     "Book: OWL class restriction not carried"),
])
def test_restrictions_that_would_refuse_valid_data_are_only_listed(tmp_path, turtle, line):
    result, pack, lost = build(tmp_path, "lib:n a owl:DatatypeProperty . " + turtle)
    assert result.returncode == 0, result.stderr
    assert any(found.startswith(line) for found in lost), lost
    assert not violations(pack, "Book", {})


def test_a_choice_with_some_value_leaves_the_link_open(tmp_path):
    (tmp_path / "library.ttl").write_text(HEAD + f"""lib:by a owl:ObjectProperty . lib:Author a owl:Class .
        lib:Editor a owl:Class .
        lib:Book rdfs:subClassOf [ owl:unionOf ({only('by', 'owl:allValuesFrom lib:Author')}
            {only('by', 'owl:someValuesFrom lib:Editor')}) ] .""")
    config = json.loads((LIBRARY / "library.json").read_text())
    config["links_only_as_restricted"] = True
    (tmp_path / "c.json").write_text(json.dumps(config))
    assert convert(tmp_path, tmp_path / "c.json", tmp_path / "out").returncode == 0
    (relation,) = ontology.load_ontology_pack(tmp_path / "out" / "kognita-library-ontology.json").relations
    assert list(relation.target_classes) == []


def test_code_lists_of_different_types_do_not_overlap(tmp_path):
    shape = "lib:S{0} a sh:NodeShape ; sh:targetSubjectsOf lib:n ; sh:property [ sh:path lib:n ; sh:in ({1}) ] .\n"
    _, pack, _ = build(tmp_path, f"lib:n {D} .\n" + shape.format(1, "1") + shape.format(2, "true"))
    assert violations(pack, "Book", {"n": 1}) and violations(pack, "Book", {"n": True})


def test_unnamed_shapes_that_differ_only_by_type_both_count(tmp_path):
    shape = "[] a sh:NodeShape ; sh:targetClass lib:Book ; sh:property [ sh:path lib:n ; sh:in ({0}) ] .\n"
    result, pack, _ = build(tmp_path, f"lib:n {D} .\n" + shape.format("1") + shape.format('"1"'))
    assert result.returncode == 0, result.stderr
    assert len([s for s in pack.shapes if s.shape_id.startswith("shape-")]) == 2


@pytest.mark.parametrize("in_shapes,expected", [
    ("lib:n rdfs:domain lib:Book ; rdfs:range xsd:integer .", None),
    ("[] a owl:AllDisjointClasses ; owl:members (lib:Book lib:Film) .", "OWL AllDisjointClasses not carried"),
])
def test_statements_in_the_shapes_file_are_read(tmp_path, in_shapes, expected):
    (tmp_path / "shapes.ttl").write_text(HEAD + in_shapes)
    (tmp_path / "library.ttl").write_text(HEAD + "lib:Film a owl:Class . lib:n a owl:DatatypeProperty .")
    config = json.loads((LIBRARY / "library.json").read_text())
    config["layout"]["shapes"] = ["shapes.ttl"]
    (tmp_path / "c.json").write_text(json.dumps(config))
    result = convert(tmp_path, tmp_path / "c.json", tmp_path / "out")
    assert result.returncode == 0, result.stderr
    pack = ontology.load_ontology_pack(tmp_path / "out" / "kognita-library-ontology.json")
    lost = json.loads((tmp_path / "out" / "not_carried.json").read_text()).get("kognita-library-ontology", [])
    if expected:
        assert any(expected in line for line in lost), lost
    else:
        assert ("n", "Expected integer") in violations(pack, "Book", {"n": "5"})
        assert ("n", "Undeclared property") in violations(pack, "Film", {"n": 5})


def test_an_object_property_that_holds_codes_is_listed(tmp_path):
    _, _, lost = build(tmp_path, """lib:kind a owl:ObjectProperty ; rdfs:domain lib:Book .
        lib:S a sh:NodeShape ; sh:targetSubjectsOf lib:kind ; sh:property [ sh:path lib:kind ; sh:in (lib:a) ] .""")
    assert any(line.startswith("codes: ") and "kind" in line for line in lost), lost


def test_a_property_with_several_ranges_builds_the_same_every_time(tmp_path):
    (tmp_path / "library.ttl").write_text(HEAD + """lib:p a rdf:Property ; rdfs:range lib:Book, ext:Person .
        lib:n a owl:DatatypeProperty ; rdfs:range xsd:string, xsd:integer .
        lib:S a sh:NodeShape ; sh:targetSubjectsOf lib:n ; sh:property [ sh:path lib:n ; sh:pattern "a" ] .""")
    seen = set()
    for seed in range(8):
        result = convert(tmp_path, LIBRARY / "library.json", tmp_path / str(seed), env={"PYTHONHASHSEED": str(seed)})
        assert result.returncode == 0, result.stderr
        seen.add(tuple((tmp_path / str(seed) / name).read_text()
                       for name in ("kognita-library-ontology.json", "not_carried.json")))
    assert len(seen) == 1


def test_a_domain_that_is_not_read_is_listed_with_what_it_says(tmp_path):
    _, _, lost = build(tmp_path, "lib:n a owl:DatatypeProperty ; rdfs:domain [ owl:complementOf lib:Book ] .")
    assert any(line.startswith("n: OWL domain not carried: [") and "Book" in line for line in lost), lost


def test_a_subclass_link_makes_a_class(tmp_path):
    _, pack, _ = build(tmp_path, """lib:code a owl:DatatypeProperty ; rdfs:domain lib:Book .
        lib:Novella rdfs:subClassOf lib:Short . lib:Short rdfs:subClassOf lib:Book .
        lib:Leaflet rdfs:subClassOf lib:Printed .
        lib:code rdfs:subClassOf lib:Book .
        lib:unique a owl:FunctionalProperty ; rdfs:subClassOf lib:Book .""")
    names = {e.name for e in pack.entity_types}
    assert {"Novella", "Short", "Leaflet", "Printed"} <= names and not {"code", "unique"} & names
    assert not violations(pack, "Novella", {"code": "x"})


def test_a_source_can_name_types_whose_members_are_classes(tmp_path):
    turtle = """lib:Kind a owl:Class . lib:Atlas a lib:Kind .
        lib:S a sh:NodeShape ; sh:targetClass lib:Kind ; sh:property [ sh:path lib:n ; sh:minCount 1 ] .
        lib:n a owl:DatatypeProperty ."""
    _, pack, lost = build(tmp_path, turtle)
    assert "Atlas" not in {e.name for e in pack.entity_types} and "Atlas: term not carried" not in lost
    config = json.loads((LIBRARY / "library.json").read_text())
    config["class_types"] = ["https://example.org/library#Kind"]
    (tmp_path / "c.json").write_text(json.dumps(config))
    assert convert(tmp_path, tmp_path / "c.json", tmp_path / "out").returncode == 0
    pack = ontology.load_ontology_pack(tmp_path / "out" / "kognita-library-ontology.json")
    # A member of the type is not a subclass of it, so the type's rules do not reach it.
    assert not violations(pack, "Atlas", {})


@pytest.mark.parametrize("datatype", [
    "lib:Pct a rdfs:Datatype ; rdfs:subClassOf rdfs:Literal .",
    "lib:Pct rdfs:subClassOf lib:Number . lib:Number rdfs:subClassOf rdfs:Literal .",
    "lib:Pct rdfs:subClassOf xsd:integer .",
])
def test_a_datatype_is_not_a_class(tmp_path, datatype):
    _, pack, lost = build(tmp_path, datatype + " lib:q a rdf:Property ; rdfs:domain lib:Book ; rdfs:range lib:Pct .")
    assert not {"Pct", "Number"} & {e.name for e in pack.entity_types}
    assert "Pct: term not carried" in lost and any(line.startswith("q: ") for line in lost), lost


def test_a_type_the_config_names_treats_its_members_as_classes(tmp_path):
    (tmp_path / "library.ttl").write_text(HEAD + """lib:Kind a owl:Class . lib:Atlas a lib:Kind, sh:NodeShape ;
            sh:property [ sh:path lib:n ; sh:minCount 1 ] .
        lib:n a owl:DatatypeProperty . lib:Pct a lib:Kind, rdfs:Datatype .""")
    config = json.loads((LIBRARY / "library.json").read_text())
    config["class_types"] = ["https://example.org/library#Kind"]
    (tmp_path / "c.json").write_text(json.dumps(config))
    assert convert(tmp_path, tmp_path / "c.json", tmp_path / "out").returncode == 0
    pack = ontology.load_ontology_pack(tmp_path / "out" / "kognita-library-ontology.json")
    assert ("n", "Property count is outside allowed range") in violations(pack, "Atlas", {})
    lost = json.loads((tmp_path / "out" / "not_carried.json").read_text())["kognita-library-ontology"]
    assert "Pct" not in {e.name for e in pack.entity_types} and "Pct: term not carried" in lost


@pytest.mark.parametrize("marker", ["a owl:DeprecatedClass", "owl:deprecated true"])
def test_a_deprecated_class_is_left_out_even_when_a_link_names_it(tmp_path, marker):
    _, pack, lost = build(tmp_path, f"lib:Old rdfs:subClassOf lib:Book ; {marker} .")
    assert "Old" not in {e.name for e in pack.entity_types} and "Old: deprecated term left out" in lost


def test_a_long_chain_of_datatypes_builds(tmp_path):
    chain = "".join(f"lib:D{i} rdfs:subClassOf lib:D{i + 1} . " for i in range(1500))
    _, pack, _ = build(tmp_path, chain + "lib:D1500 rdfs:subClassOf rdfs:Literal .")
    assert not any(e.name.startswith("D") for e in pack.entity_types)


@pytest.mark.parametrize("value", [
    ["https://example.org/library#Kindd"], ["lib:Kind"], "https://example.org/library#Kind",
    ["http://www.w3.org/2002/07/owl#DatatypeProperty"], None, 3, [3],
])
def test_class_types_that_name_nothing_stop_the_build(tmp_path, value):
    (tmp_path / "library.ttl").write_text(HEAD + "lib:Kind a owl:Class . lib:Atlas a lib:Kind . lib:n a owl:DatatypeProperty .")
    config = json.loads((LIBRARY / "library.json").read_text())
    config["class_types"] = value
    (tmp_path / "c.json").write_text(json.dumps(config))
    result = convert(tmp_path, tmp_path / "c.json", tmp_path / "out")
    assert result.returncode != 0 and "ValueError: class_types" in result.stderr


def test_undeclared_classes_belong_to_the_module_that_links_them(tmp_path):
    (tmp_path / "core.ttl").write_text(HEAD + "lib:Leaflet rdfs:subClassOf lib:Printed . lib:Book rdfs:subClassOf lib:Elsewhere .")
    (tmp_path / "library.ttl").write_text(HEAD + "lib:Leaflet rdfs:subClassOf lib:Printed . lib:Book rdfs:subClassOf lib:Elsewhere ."
                                          " lib:Elsewhere a owl:Class .")
    config = json.loads((LIBRARY / "library.json").read_text())
    config["layout"]["module_files"] = "{}.ttl"
    for pack in config["packs"].values():
        pack["modules"] = ["core"]
    (tmp_path / "c.json").write_text(json.dumps(config))
    result = convert(tmp_path, tmp_path / "c.json", tmp_path / "out")
    assert result.returncode == 0, result.stderr
    names = {e.name for e in ontology.load_ontology_pack(tmp_path / "out" / "kognita-library-ontology.json").entity_types}
    # Another file declares Elsewhere, so it is not taken into this module.
    assert {"Leaflet", "Printed"} <= names and "Elsewhere" not in names


def test_named_query_tracks_target_class_independently_of_order(tmp_path):
    def omitted(targets):
        folder = tmp_path / str(len(list(tmp_path.iterdir())))
        folder.mkdir()
        result, _, lost = build(folder, f"""lib:Gift a owl:Class .
            lib:LoanShape a sh:NodeShape ; sh:targetClass {targets} ;
            sh:sparql [ sh:select "SELECT ?this WHERE {{ ?this ?p ?o }}" ] .""")
        assert result.returncode == 0, result.stderr
        line, = [line for line in lost if "SPARQL constraint" in line]
        return line

    assert omitted("lib:Book") != omitted("lib:Gift")
    assert omitted("lib:Book, lib:Gift") == omitted("lib:Gift, lib:Book")
