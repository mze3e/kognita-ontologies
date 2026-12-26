"""Build Kognos ontology packs from the OWL and SHACL sources.

A pack carries classes, relations and simple property rules. Everything else is
listed in not_carried.json, and the build fails when that list changes until the
change is accepted with --accept.

    python tools/convert.py /path/to/kognita [--accept] [--check]
"""
import argparse
import hashlib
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
ZONE = r"(Z|[+-]\d{2}:\d{2})?$"
# Kognos reads dates as text, so only their form is checked: 2026-02-30 passes.
FORMATS = {XSD.date: r"^\d{4}-\d{2}-\d{2}" + ZONE, XSD.dateTime: r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?" + ZONE}
# Datatypes a pack states in full. Any other loses something and is reported.
EXACT = {XSD.boolean, XSD.integer, XSD.decimal, XSD.double, XSD.string}
# What the converter handles on a property constraint and on a shape. Every other SHACL term is reported.
CARRIED = {SH.path, SH.minCount, SH.maxCount, SH.datatype, SH["in"], SH.pattern}
ANNOTATIONS = {SH.name, SH.description, SH.order, SH.group, SH.severity, SH.message}
NODE_HANDLED = {SH.targetClass, SH.property, SH.message, SH.severity, SH.deactivated, SH.prefixes, SH.targetSubjectsOf}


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

    def describe(self, graph, node, seen=()):
        """A stable description of a value, so a changed bound or query changes the list."""
        if isinstance(node, URIRef):
            name = self.local(node) or str(node).rsplit("#", 1)[-1]
            rules = [(p, o) for p, o in graph.predicate_objects(node) if str(p).startswith(str(SH)) and p != SH.message]
            if graph is not self.shapes or not rules or node in seen:
                return name
            # Another shape used here: a change to its rules must show, not only a change of name.
            text = "; ".join(sorted(f"{self.describe(graph, p)} {self.describe(graph, o, (*seen, node))}" for p, o in rules))
            return f"{name} [rules {hashlib.sha256(text.encode()).hexdigest()[:12]}]"
        if not isinstance(node, BNode):
            text = str(node)
            return text if len(text) <= 60 else "text " + hashlib.sha256(text.encode()).hexdigest()[:12]
        if node in seen:
            return "..."
        if graph.value(node, RDF.first) is not None:
            return "(" + " ".join(self.describe(graph, item, (*seen, node)) for item in Collection(graph, node)) + ")"
        return "[" + "; ".join(sorted(f"{self.describe(graph, p)} {self.describe(graph, o, (*seen, node))}"
                                      for p, o in graph.predicate_objects(node))) + "]"

    def deprecated(self, term):
        value = self.graph.value(term, OWL.deprecated)
        return value is not None and str(value) == "true"


# OWL and RDFS terms that describe a term and restrict nothing, or that build() handles itself.
AXIOMS_HANDLED = {RDFS.label, RDFS.comment, RDFS.isDefinedBy, RDFS.seeAlso, RDFS.domain, RDFS.range, OWL.deprecated}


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

    def active(node):
        return str(s.value(node, SH.deactivated)) != "true"

    def severity(shape, constraint):
        return s.value(constraint, SH.severity) or s.value(shape, SH.severity) or SH.Violation

    def notations(values):
        return sorted(str(g.value(m, SKOS.notation) or source.local(m) or m) for m in Collection(s, values))

    # Rules for any subject of a property, about that property, travel with the property.
    coded = set()  # properties whose values are codes, whether or not the list is enforced
    codes, patterns, general = {}, {}, set()
    for shape in s.subjects(RDF.type, SH.NodeShape):
        subjects = set(s.objects(shape, SH.targetSubjectsOf))
        for constraint in s.objects(shape, SH.property):
            prop, values = s.value(constraint, SH.path), s.value(constraint, SH["in"])
            if prop in subjects and values is not None:
                coded.add(prop)
    for shape in s.subjects(RDF.type, SH.NodeShape):
        subjects = set(s.objects(shape, SH.targetSubjectsOf))
        for constraint in s.objects(shape, SH.property):
            prop = s.value(constraint, SH.path)
            if prop not in subjects or not active(shape) or not active(constraint) or severity(shape, constraint) != SH.Violation:
                continue
            terms = {t for t in s.predicates(constraint) if str(t).startswith(str(SH))} - ANNOTATIONS - {SH.deactivated}
            if not terms <= {SH.path, SH["in"], SH.pattern} or (properties.get(prop) != OWL.DatatypeProperty and prop not in coded):
                continue  # Reported below.
            general.add(constraint)
            if SH["in"] in terms:
                allowed = notations(s.value(constraint, SH["in"]))
                codes[prop] = [c for c in allowed if c in codes.get(prop, allowed)]
            if SH.pattern in terms:
                patterns.setdefault(prop, set()).add(str(s.value(constraint, SH.pattern)))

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
        forms = {c: {} for c in names}  # class -> extra pattern rules, one shape each
        used = set()  # properties some class of this pack has

        def axioms(term):
            """Report every axiom on a term that nothing here handles."""
            for predicate, value in g.predicate_objects(term):
                if not str(predicate).startswith((str(OWL), str(RDFS))) or predicate in AXIOMS_HANDLED:
                    continue
                if predicate == RDFS.subClassOf and not isinstance(value, BNode):
                    continue  # Named superclasses are flattened into the pack.
                kind = "class restriction" if predicate == RDFS.subClassOf else predicate.rsplit("#", 1)[-1]
                note(pack_name, source.local(term), f"OWL {kind} not carried: {source.describe(g, value)}")

        for c in names:
            axioms(c)
        for group in (OWL.AllDisjointClasses, OWL.AllDisjointProperties, OWL.AllDifferent):
            for node in g.subjects(RDF.type, group):
                members = [m for head in g.objects(node, OWL.members) for m in Collection(g, head)]
                here = sorted(source.local(m) for m in members
                              if source.local(m) and source.module.get(m) in spec["modules"])
                if here:
                    note(pack_name, here[0], f"OWL {group.rsplit('#', 1)[-1]} not carried: {source.describe(g, node)}")

        for term in g.subjects(OWL.deprecated, None):
            if source.local(term) and source.deprecated(term) and source.module.get(term) in spec["modules"]:
                note(pack_name, source.local(term), "deprecated term left out")

        for p, kind in sorted(properties.items(), key=lambda item: source.local(item[0])):
            name = source.local(p)
            for predicate in (RDFS.domain, RDFS.range):
                for node in g.objects(p, predicate):
                    if not source.members(node):  # Only a union is read. Anything else restricts nothing.
                        note(pack_name, name, f"OWL {predicate.rsplit('#', 1)[-1]} not carried: {source.describe(g, node)}")
            domain = [m for node in g.objects(p, RDFS.domain) for m in source.members(node)]
            open_domain = any(source.local(m) is None for m in domain)  # An external term does not restrict.
            if open_domain:
                domain = []
            holders = {d for m in domain if m in classes for d in below[m]} & names
            if not domain:
                holders = set(names)  # A property with no domain is general, wherever it is defined.
            if holders:
                used.add(p)
                axioms(p)
                for flag in g.objects(p, RDF.type):
                    if flag not in (OWL.ObjectProperty, OWL.DatatypeProperty):
                        note(pack_name, name, f"OWL {str(flag).rsplit('#', 1)[-1]} not carried")
            if kind == OWL.DatatypeProperty or p in coded:
                ranged = g.value(p, RDFS.range)
                entry = {"path": name, "datatype": "string" if p in coded else DATATYPES.get(ranged, "string")}
                if p in codes:
                    entry["allowed_values"] = codes[p]
                if ranged is not None and ranged not in EXACT and p not in coded:
                    note(pack_name, name, f"range {source.describe(g, ranged)} only partly carried")
                for c in holders:
                    declared[c][name] = dict(entry)
                    for i, pattern in enumerate(sorted(patterns.get(p, set()) | ({FORMATS[ranged]} if ranged in FORMATS else set()))):
                        forms[c][f"{name}:{i}"] = {"path": name, "pattern": pattern}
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

        every_shape = set(s.subjects(RDF.type, SH.NodeShape)) | set(s.subjects(SH.targetClass, None)) \
            | set(s.subjects(SH.targetSubjectsOf, None)) | set(s.subjects(SH.targetObjectsOf, None))
        for shape in sorted(every_shape, key=str):
            label = source.local(shape) or str(shape).rsplit("#", 1)[-1]
            if not active(shape):
                continue
            classes_targeted = list(s.objects(shape, SH.targetClass))
            subjects = list(s.objects(shape, SH.targetSubjectsOf))
            targets = [t for t in classes_targeted if t in names]
            # Left out only when every target is known to be absent from this pack.
            others = set(s.predicates(shape)) & {SH.targetNode, SH.targetObjectsOf, SH.target}
            if (classes_targeted or subjects) and not targets and not others and not set(subjects) & used:
                continue
            constraints = [c for c in s.objects(shape, SH.property) if active(c)]
            for predicate, value in s.predicate_objects(shape):
                if not str(predicate).startswith(str(SH)) or predicate in NODE_HANDLED:
                    continue
                if predicate == SH.sparql:
                    query = str(s.value(value, SH.select) or s.value(value, SH.ask) or "")
                    message = s.value(value, SH.message) or s.value(shape, RDFS.label) or "SPARQL constraint"
                    # A prefix can change what a query means, so it is part of the digest.
                    prefixes = sorted(f"{s.value(d, SH.prefix)}={s.value(d, SH.namespace)}"
                                      for owner in s.objects(value, SH.prefixes) for d in s.objects(owner, SH.declare))
                    digest = hashlib.sha256("\n".join([query, *prefixes]).encode()).hexdigest()[:12]
                    note(pack_name, label, f"SPARQL constraint not carried: {message} [query {digest}]")
                else:
                    note(pack_name, label, f"sh:{str(predicate).rsplit('#', 1)[-1]} {source.describe(s, value)} not carried")
            left = sorted(source.describe(s, c) for c in constraints if c not in general)
            for prop in subjects:
                if prop in used and (left or not constraints):
                    note(pack_name, label, f"rule for any subject of {source.local(prop)} not carried: {'; '.join(left) or 'see the shape'}")
            if not targets and not subjects:  # Used by other shapes, or aimed at nodes a pack cannot name.
                for text in left:
                    note(pack_name, label, f"rule not carried: {text}")
            rules = []
            for constraint in constraints if targets else []:
                path = s.value(constraint, SH.path)
                name = source.local(path) if isinstance(path, URIRef) else None
                if name is None:
                    note(pack_name, label, f"constraint on a path that is not a single pack property: {source.describe(s, constraint)}")
                    continue
                level = severity(shape, constraint)
                if level != SH.Violation:
                    note(pack_name, label, f"{name}: {str(level).rsplit('#', 1)[-1]} severity rule not enforced: {source.describe(s, constraint)}")
                    continue
                for predicate, value in s.predicate_objects(constraint):
                    if str(predicate).startswith(str(SH)) and predicate not in CARRIED | ANNOTATIONS | {SH.deactivated}:
                        note(pack_name, label, f"{name}: sh:{str(predicate).rsplit('#', 1)[-1]} {source.describe(s, value)} not carried")
                minimum, maximum = s.value(constraint, SH.minCount), s.value(constraint, SH.maxCount)
                datatype, values = s.value(constraint, SH.datatype), s.value(constraint, SH["in"])
                pattern = s.value(constraint, SH.pattern)
                if properties.get(path) == OWL.ObjectProperty and path not in coded:
                    for term, value in (("minCount", minimum), ("maxCount", maximum), ("in", values), ("datatype", datatype), ("pattern", pattern)):
                        if value is not None:
                            note(pack_name, label, f"{name}: relation sh:{term} {source.describe(s, value)} not carried")
                    continue
                rule = {"path": name}
                if datatype is not None:
                    rule["datatype"] = DATATYPES.get(datatype, "string")
                    if datatype not in EXACT:
                        note(pack_name, label, f"{name}: sh:datatype {source.describe(s, datatype)} only partly carried")
                    if datatype in FORMATS:
                        rule["pattern"] = FORMATS[datatype]
                if minimum is not None:
                    rule["min_count"], rule["required"] = int(minimum), int(minimum) > 0
                if maximum is not None:
                    rule["max_count"] = int(maximum)
                if values is not None:
                    rule["allowed_values"] = notations(values)
                if pattern is not None:
                    if rule.get("pattern"):
                        rules.append({"path": name, "pattern": rule["pattern"]})
                    rule["pattern"] = str(pattern)
                    if s.value(constraint, SH.flags) is not None:
                        rule.pop("pattern")
                if maximum is not None and maximum.toPython() < rule.get("min_count", 0):
                    raise ValueError(f"{label}: maxCount below minCount on {name}")
                rules.append(rule)
            rules.sort(key=lambda r: json.dumps(r, sort_keys=True))
            # SHACL targets include subclass instances; Kognos matches one class, so repeat the shape.
            for cls in sorted({d for t in targets for d in below[t]} & names, key=source.local):
                if rules:
                    shapes.append({"shape_id": f"{label}:{source.local(cls)}", "target_class": source.local(cls), "properties": rules})
                for rule in rules:
                    declared[cls].setdefault(rule["path"], {"path": rule["path"]})

        for cls in sorted(names, key=source.local):
            if forms[cls]:
                shapes.append({"shape_id": f"format:{source.local(cls)}", "target_class": source.local(cls),
                               "properties": [rule for _, rule in sorted(forms[cls].items())]})
        for cls in sorted(names, key=source.local):
            shapes.append({"shape_id": f"declared:{source.local(cls)}", "target_class": source.local(cls),
                           "properties": [declared[cls][k] for k in sorted(declared[cls])]})
        packs[pack_name] = {"name": pack_name, "version": str(next(g.objects(None, OWL.versionInfo), "")),
                            "entity_types": entity_types, "relations": relations, "shapes": shapes}
    return packs, {name: sorted(items) for name, items in sorted(lost.items())}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("kognita", type=Path, help="a checkout of the source repository")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--accept", action="store_true", help="accept a changed list of what is not carried")
    mode.add_argument("--check", action="store_true", help="fail if the committed packs are out of date")
    args = parser.parse_args()
    config = json.loads((ROOT / "tools" / "packs.json").read_text())
    folder = args.kognita / config["source_path"]
    packs, lost = build(Source(folder, config), config)

    def git(*command):
        return subprocess.run(["git", "-C", str(folder), *command, "--", "pwm.ttl", "pwm-shapes.ttl", "src"],
                              capture_output=True, text=True, check=True).stdout.strip()

    if git("status", "--porcelain"):
        sys.exit("The source has uncommitted changes, so its commit would not describe the packs.")
    commit = git("log", "-1", "--format=%H")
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
