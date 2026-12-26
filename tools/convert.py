"""Build Kognos ontology packs from the OWL and SHACL sources.

A pack carries classes, relations and simple property rules. Everything else is
listed in not_carried.json, and the build fails when that list changes until the
change is accepted with --accept.

    python tools/convert.py /path/to/kognita [--accept] [--check]
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

from rdflib import OWL, RDF, RDFS, SH, XSD, BNode, Graph, Namespace, URIRef
from rdflib.collection import Collection

ROOT = Path(__file__).resolve().parents[1]
PACKS = ROOT / "src" / "kognita_ontologies" / "packs"
BASELINE = ROOT / "tools" / "not_carried.json"
SKOS = Namespace("http://www.w3.org/2004/02/skos/core#")
DATATYPES = {XSD.boolean: "boolean", XSD.integer: "integer", XSD.nonNegativeInteger: "integer",
             XSD.positiveInteger: "integer", XSD.decimal: "number", XSD.double: "number"}
# Constraint components a pack can express. Anything else on a shape is reported.
CARRIED = {SH.path, SH.minCount, SH.maxCount, SH.datatype, SH["in"], SH.pattern, SH.message}
# Not constraints.
ANNOTATIONS = {SH.name, SH.description, SH.order, SH.group, SH.severity}


class Source:
    def __init__(self, folder, config):
        self.ns = None
        head_file = folder / "src" / "00-header.ttl"
        prefixes = "".join(line for line in head_file.read_text().splitlines(True) if line.startswith("@prefix"))
        self.graph = Graph().parse(folder / "pwm.ttl")
        self.shapes = Graph().parse(folder / "pwm-shapes.ttl")
        self.ns = str(dict(self.graph.namespaces())["pwm"])
        self.module = {}
        for name in sorted({m for pack in config["packs"].values() for m in pack["modules"]}):
            text = (folder / "src" / f"{name}.ttl").read_text()
            if name == "00-header":
                text = "".join(line for line in text.splitlines(True) if not line.startswith("@prefix"))
            for subject in Graph().parse(data=prefixes + text, format="turtle").subjects(RDF.type, None):
                self.module.setdefault(subject, name)

    def local(self, term):
        return str(term)[len(self.ns):] if str(term).startswith(self.ns) else None

    def members(self, node):
        """The named classes of a domain or range, which may be a union."""
        if not isinstance(node, BNode):
            return [node]
        union = self.graph.value(node, OWL.unionOf)
        return list(Collection(self.graph, union)) if union else []

    def deprecated(self, term):
        value = self.graph.value(term, OWL.deprecated)
        return value is not None and str(value) == "true"


def build(source, config):
    g, s = source.graph, source.shapes
    classes = {c for c in g.subjects(RDF.type, OWL.Class)
               if source.local(c) and c in source.module and not source.deprecated(c)}

    def ancestors(cls):
        found, todo = {cls}, [cls]
        while todo:
            for parent in g.objects(todo.pop(), RDFS.subClassOf):
                if parent in classes and parent not in found:
                    found.add(parent)
                    todo.append(parent)
        return found

    lineage = {c: ancestors(c) for c in classes}
    below = {c: {d for d in classes if c in lineage[d]} for c in classes}
    properties = {}
    for kind in (OWL.ObjectProperty, OWL.DatatypeProperty):
        for p in g.subjects(RDF.type, kind):
            if source.local(p) and p in source.module and not source.deprecated(p):
                properties[p] = kind

    codes = {}  # property -> allowed notations, from the generated code-list shapes
    for shape in s.subjects(RDF.type, SH.NodeShape):
        prop = s.value(shape, SH.targetSubjectsOf)
        for constraint in s.objects(shape, SH.property):
            values = s.value(constraint, SH["in"])
            if prop is not None and values is not None and s.value(constraint, SH.path) == prop:
                members = list(Collection(s, values))
                codes[prop] = sorted(str(g.value(m, SKOS.notation) or source.local(m) or m) for m in members)

    packs, lost = {}, {}

    def note(pack, where, what):
        lost.setdefault(pack, set()).add(f"{where}: {what}")

    for pack_name, spec in config["packs"].items():
        names = {c for c in classes if source.module[c] in spec["modules"]}
        floors = config["classification_floors"]
        entity_types = [{"name": source.local(c), "classification_floor": floors.get(source.module[c], floors["default"])}
                        for c in sorted(names, key=source.local)]
        relations, shapes = [], []
        declared = {c: {"name": {"path": "name", "datatype": "string"}} for c in names}

        for p, kind in sorted(properties.items(), key=lambda item: source.local(item[0])):
            name = source.local(p)
            domain = [m for node in g.objects(p, RDFS.domain) for m in source.members(node)]
            open_domain = any(source.local(m) is None for m in domain)  # An external term does not restrict.
            if open_domain:
                domain = []
            holders = {d for m in domain if m in classes for d in below[m]} & names
            if not domain:
                holders = set(names)  # A property with no domain is general, wherever it is defined.
            if kind == OWL.DatatypeProperty or p in codes:
                ranged = g.value(p, RDFS.range)
                entry = {"path": name, "datatype": "string" if p in codes else DATATYPES.get(ranged, "string")}
                if p in codes:
                    entry["allowed_values"] = codes[p]
                for c in holders:
                    declared[c][name] = dict(entry)
                continue
            if source.module[p] not in spec["modules"] and not holders:
                continue  # Belongs to another pack and is used by no class here.
            target = [m for node in g.objects(p, RDFS.range) for m in source.members(node)]
            open_target = any(source.local(m) is None for m in target)
            if open_target:
                target = []
            targets = {d for m in target if m in classes for d in below[m]} & names
            # An empty list means "any class" to Kognos, so a restriction that left the pack drops the relation.
            if (domain and not holders) or (target and not targets):
                note(pack_name, name, "relation dropped: its source or target classes are not in this pack")
                continue
            if open_domain or open_target:
                note(pack_name, name, "relation not restricted: its source or target is an external term")
            relations.append({"name": name, "source_classes": sorted(source.local(c) for c in holders) if domain else [],
                              "target_classes": sorted(source.local(c) for c in targets) if target else []})

        for shape in sorted(s.subjects(RDF.type, SH.NodeShape), key=str):
            label = source.local(shape) or str(shape).rsplit("#", 1)[-1]
            if str(s.value(shape, SH.deactivated)) == "true":
                continue
            if label.startswith("CodeList_"):
                continue  # Carried as allowed_values.
            targets = [t for t in s.objects(shape, SH.targetClass) if t in names]
            touches = targets or any(s.value(c, SH.path) in properties and source.module.get(s.value(c, SH.path)) in spec["modules"]
                                     for c in s.objects(shape, SH.property))
            if not touches:
                continue
            if not list(s.objects(shape, SH.targetClass)):
                note(pack_name, label, "shape not carried: it does not target a class")
                continue
            for predicate, value in s.predicate_objects(shape):
                if predicate == SH.sparql:
                    message = s.value(value, SH.message) or s.value(shape, RDFS.label) or "SPARQL constraint"
                    note(pack_name, label, f"SPARQL constraint not carried: {message}")
                elif predicate in (SH["not"], SH["or"], SH["xone"], SH["and"], SH.node, SH.closed):
                    note(pack_name, label, f"sh:{str(predicate).rsplit('#', 1)[-1]} not carried")
            rules = []
            for constraint in s.objects(shape, SH.property):
                path = s.value(constraint, SH.path)
                name = source.local(path) if isinstance(path, URIRef) else None
                if name is None:
                    note(pack_name, label, "property constraint on a path that is not a single pack property")
                    continue
                severity = s.value(constraint, SH.severity) or s.value(shape, SH.severity)
                if severity not in (None, SH.Violation):
                    note(pack_name, label, f"{name}: {str(severity).rsplit('#', 1)[-1]} severity rule not enforced")
                    continue
                extra = sorted({str(k).rsplit("#", 1)[-1] for k in s.predicates(constraint)
                                if k not in CARRIED | ANNOTATIONS})
                if extra:
                    note(pack_name, label, f"{name}: sh:{', sh:'.join(extra)} not carried")
                minimum, maximum = s.value(constraint, SH.minCount), s.value(constraint, SH.maxCount)
                if properties.get(path) == OWL.ObjectProperty and path not in codes:
                    if minimum is not None or maximum is not None:
                        note(pack_name, label, f"{name}: relation cardinality not carried")
                    continue
                rule = {"path": name}
                datatype = s.value(constraint, SH.datatype)
                if datatype is not None:
                    rule["datatype"] = DATATYPES.get(datatype, "string")
                if minimum is not None:
                    rule["min_count"], rule["required"] = int(minimum), int(minimum) > 0
                if maximum is not None:
                    rule["max_count"] = int(maximum)
                values = s.value(constraint, SH["in"])
                if values is not None:
                    rule["allowed_values"] = sorted(str(g.value(m, SKOS.notation) or source.local(m) or m)
                                                    for m in Collection(s, values))
                pattern = s.value(constraint, SH.pattern)
                if pattern is not None:
                    rule["pattern"] = str(pattern)
                if maximum is not None and maximum.toPython() < rule.get("min_count", 0):
                    raise ValueError(f"{label}: maxCount below minCount on {name}")
                rules.append(rule)
            # SHACL targets include subclass instances; Kognos matches one class, so repeat the shape.
            for cls in sorted({d for t in targets for d in below[t]} & names, key=source.local):
                if rules:
                    shapes.append({"shape_id": f"{label}:{source.local(cls)}", "target_class": source.local(cls), "properties": rules})
                for rule in rules:
                    declared[cls].setdefault(rule["path"], {"path": rule["path"]})

        for cls in sorted(names, key=source.local):
            shapes.append({"shape_id": f"declared:{source.local(cls)}", "target_class": source.local(cls),
                           "properties": [declared[cls][k] for k in sorted(declared[cls])]})
        packs[pack_name] = {"name": pack_name, "version": str(next(g.objects(None, OWL.versionInfo), "")),
                            "entity_types": entity_types, "relations": relations, "shapes": shapes}
    return packs, {name: sorted(items) for name, items in sorted(lost.items())}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("kognita", type=Path, help="a checkout of the source repository")
    parser.add_argument("--accept", action="store_true", help="accept a changed list of what is not carried")
    parser.add_argument("--check", action="store_true", help="fail if the committed packs are out of date")
    args = parser.parse_args()
    config = json.loads((ROOT / "tools" / "packs.json").read_text())
    folder = args.kognita / config["source_path"]
    packs, lost = build(Source(folder, config), config)
    commit = subprocess.run(["git", "-C", str(folder), "log", "-1", "--format=%H", "--", "."],
                            capture_output=True, text=True, check=True).stdout.strip()
    old = json.loads(BASELINE.read_text()) if BASELINE.exists() else {}
    if lost != old and not args.accept:
        for pack in sorted(set(lost) | set(old)):
            for line in sorted(set(lost.get(pack, [])) - set(old.get(pack, []))):
                print(f"newly not carried  {pack}  {line}")
            for line in sorted(set(old.get(pack, [])) - set(lost.get(pack, []))):
                print(f"no longer listed   {pack}  {line}")
        sys.exit("The list of what packs do not carry changed. Review it, then rerun with --accept.")
    stale = []
    for name, pack in packs.items():
        pack["source"] = {"repository": config["source_repository"], "path": config["source_path"], "commit": commit}
        text = json.dumps(pack, indent=1, sort_keys=True) + "\n"
        path = PACKS / f"{name}.json"
        if args.check:
            if not path.exists() or path.read_text() != text:
                stale.append(name)
        else:
            path.write_text(text)
    if args.check:
        sys.exit(f"Out of date: {', '.join(stale)}" if stale else 0)
    BASELINE.write_text(json.dumps(lost, indent=1, sort_keys=True) + "\n")
    for name, pack in packs.items():
        print(f"{name}: {len(pack['entity_types'])} classes, {len(pack['relations'])} relations, "
              f"{len(pack['shapes'])} shapes, {len(lost.get(name, []))} not carried")


if __name__ == "__main__":
    main()
