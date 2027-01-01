"""Build Kognos ontology packs from the OWL and SHACL sources.

A pack carries classes, relations and simple property rules. Everything else is
listed in not_carried.json, and the build fails when that list changes until the
change is accepted with --accept.

    python tools/convert.py /path/to/kognita [--accept] [--check]
    python tools/convert.py /path/to/files --config domain.json --out build

The config names the source files, the namespaces and the packs.
"""
import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

from rdflib import OWL, RDF, RDFS, SH, XSD, BNode, Graph, Literal, Namespace, URIRef
from rdflib.collection import Collection

ROOT = Path(__file__).resolve().parents[1]
PACKS = ROOT / "src" / "kognita_ontologies" / "packs"
BASELINE = ROOT / "tools" / "not_carried.json"
SKOS = Namespace("http://www.w3.org/2004/02/skos/core#")
DATATYPES = {XSD.boolean: "boolean", XSD.integer: "integer", XSD.nonNegativeInteger: "integer",
             XSD.positiveInteger: "integer", XSD.decimal: "number", XSD.double: "number", XSD.float: "number"}
DATATYPES.update({kind: "integer" for kind in (XSD.int, XSD.long, XSD.short, XSD.byte, XSD.unsignedInt,
                                               XSD.unsignedLong, XSD.unsignedShort, XSD.unsignedByte,
                                               XSD.negativeInteger, XSD.nonPositiveInteger)})
# Values of these are text. A datatype in neither table is left unstated, so no valid value is refused.
DATATYPES.update({kind: "string" for kind in (XSD.string, XSD.normalizedString, XSD.token, XSD.language, XSD.anyURI,
                                              XSD.date, XSD.dateTime, XSD.time, XSD.gYear, XSD.gYearMonth,
                                              XSD.gMonthDay, XSD.duration, RDF.langString)})
# The languages themselves: their terms are not domain terms.
CORE = tuple(str(space) for space in (RDF, RDFS, OWL, SH, XSD))
# Terms of these vocabularies are named by their last part in the list; any other external term keeps its IRI.
KNOWN = ("http://www.w3.org/",)
# Subjects of these types, or with these axioms, are the terms a pack must carry or list.
TERM_TYPES = (OWL.Class, RDFS.Class, OWL.DeprecatedClass, OWL.DeprecatedProperty, RDF.Property, OWL.ObjectProperty,
              OWL.DatatypeProperty, OWL.FunctionalProperty, OWL.InverseFunctionalProperty,
              OWL.TransitiveProperty, OWL.SymmetricProperty, OWL.AsymmetricProperty, OWL.ReflexiveProperty,
              OWL.IrreflexiveProperty)
TERM_AXIOMS = (RDFS.subClassOf, RDFS.subPropertyOf, RDFS.domain, RDFS.range)
ZONE = r"(Z|[+-]\d{2}:\d{2})?$"
# Kognos reads dates as text, so only their form is checked: 2026-02-30 passes.
FORMATS = {XSD.date: r"^\d{4}-\d{2}-\d{2}" + ZONE, XSD.dateTime: r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?" + ZONE}
# Datatypes a pack states in full. Any other loses something and is reported.
EXACT = {XSD.boolean, XSD.integer, XSD.decimal, XSD.double, XSD.string}
PROPERTY_TYPES = (RDF.Property, OWL.ObjectProperty, OWL.DatatypeProperty, OWL.AnnotationProperty, OWL.OntologyProperty,
                  OWL.FunctionalProperty, OWL.InverseFunctionalProperty, OWL.TransitiveProperty, OWL.SymmetricProperty,
                  OWL.AsymmetricProperty, OWL.ReflexiveProperty, OWL.IrreflexiveProperty, OWL.DeprecatedProperty)
# What the converter handles on a property constraint and on a shape. Every other SHACL term is reported.
CARRIED = {SH.path, SH.minCount, SH.maxCount, SH.datatype, SH["in"], SH.pattern}
ANNOTATIONS = {SH.name, SH.description, SH.order, SH.group, SH.severity, SH.message}
NODE_HANDLED = {SH.targetClass, SH.property, SH.message, SH.severity, SH.deactivated, SH.prefixes, SH.targetSubjectsOf}


class Source:
    """The graphs of one domain, and the names and group each of its terms gets in a pack.

    A term of the main namespace keeps its local name. A term of another listed
    namespace is written prefix.name. Any other term is external. Its group is
    the module file that declares it, or its prefix when there are no modules.
    """

    def __init__(self, folder, config):
        layout = config["layout"]
        head = ""
        if "prefix_file" in layout:
            head = "".join(line for line in (folder / layout["prefix_file"]).read_text(encoding="utf-8").splitlines(True)
                           if line.startswith("@prefix"))
        self.files = set(layout["graph"]) | set(layout["shapes"])
        if "prefix_file" in layout:
            self.files.add(layout["prefix_file"])
        if "module_files" in layout:
            self.files |= {layout["module_files"].format(m) for pack in config["packs"].values() for m in pack["modules"]}
        self.files = sorted(self.files)
        self.graph, self.shapes = Graph(), Graph()
        for target, names in ((self.graph, layout["graph"]), (self.shapes, layout["shapes"])):
            for name in names:
                target.parse(folder / name, format="turtle")
        self.extra = Graph()
        for name in layout["shapes"]:
            if name not in layout["graph"]:
                self.extra.parse(folder / name, format="turtle")
        main = layout.get("namespace") or str(dict(self.graph.namespaces())[layout["namespace_prefix"]])
        spaces = [("", main), *layout.get("other_namespaces", {}).items()]
        self.spaces = sorted(spaces, key=lambda item: -len(item[1]))  # The longest match wins.
        self.module = {}
        if "module_files" in layout:
            linked = {}
            for name in sorted({m for pack in config["packs"].values() for m in pack["modules"]}):
                text = (folder / layout["module_files"].format(name)).read_text(encoding="utf-8")
                if layout.get("prefix_file") == layout["module_files"].format(name):
                    text = "".join(line for line in text.splitlines(True) if not line.startswith("@prefix"))
                found = Graph().parse(data=head + text, format="turtle")
                for subject in found.subjects(RDF.type, None):
                    self.module.setdefault(subject, name)
                linked[name] = {term for link in found.subject_objects(RDFS.subClassOf) for term in link}
            # A term that no file declares belongs to the first module that links it.
            for name, terms in linked.items():
                for term in terms:
                    if (term, RDF.type, None) not in self.graph and (term, RDF.type, None) not in self.extra:
                        self.module.setdefault(term, name)
        else:
            parents = [o for graph in (self.graph, self.shapes) for o in graph.objects(None, RDFS.subClassOf)]
            for subject in [*self.graph.subjects(), *self.shapes.subjects(), *parents]:
                for prefix, space in self.spaces:
                    if str(subject).startswith(space):
                        self.module.setdefault(subject, prefix or "main")
                        break

    def local(self, term):
        for prefix, space in self.spaces:
            if str(term).startswith(space):
                rest = str(term)[len(space):]
                return f"{prefix}.{rest}" if prefix else rest
        return None

    def version(self):
        main = next(space for prefix, space in self.spaces if not prefix).rstrip("#/")
        for ontology in sorted(self.graph.subjects(RDF.type, OWL.Ontology),
                               key=lambda o: (str(o).rstrip("#/") != main, str(o))):
            value = self.graph.value(ontology, OWL.versionInfo)
            if value is not None:
                return str(value)
        return str(next(self.graph.objects(None, OWL.versionInfo), ""))

    def members(self, node):
        """The named classes of a domain or range, which may be a union."""
        if not isinstance(node, BNode):
            return [node]
        union = self.stated.value(node, OWL.unionOf)
        return list(Collection(self.stated, union)) if union else []

    def describe(self, graph, node, seen=()):
        """A stable description of a value, so a changed bound or query changes the list."""
        if isinstance(node, URIRef):
            name = self.local(node) or (str(node).rsplit("#", 1)[-1] if str(node).startswith(KNOWN) else str(node))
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
        return value is not None and str(value) == "true" or (term, RDF.type, OWL.DeprecatedClass) in self.graph


# OWL and RDFS terms that describe a term and restrict nothing, or that build() handles itself.
AXIOMS_HANDLED = {RDFS.label, RDFS.comment, RDFS.isDefinedBy, RDFS.seeAlso, RDFS.domain, RDFS.range, OWL.deprecated}


def choice(graph, node):
    """The restrictions of a union, when all of them are on the same property."""
    union = graph.value(node, OWL.unionOf)
    members = list(Collection(graph, union)) if union else []
    on = {graph.value(member, OWL.onProperty) for member in members}
    return members if members and len(on) == 1 and None not in on else []


def restrictions(graph, classes_up):
    """The restrictions every instance of one of these classes must satisfy.

    They are read where they are stated as a superclass or an equivalent class,
    alone or inside an intersection. Each comes as (class it is stated on, node).
    A choice between restrictions on one property comes as the choice itself.
    """
    def walk(node, seen):
        if not isinstance(node, BNode) or node in seen:
            return
        seen.add(node)
        if (node, OWL.onProperty, None) in graph:
            yield node
        if choice(graph, node):
            yield node
        both = graph.value(node, OWL.intersectionOf)
        for member in Collection(graph, both) if both else ():
            yield from walk(member, seen)

    for cls in sorted(classes_up, key=str):
        for predicate in (RDFS.subClassOf, OWL.equivalentClass):
            for node in graph.objects(cls, predicate):
                for found in walk(node, set()):
                    yield cls, found


COUNTS = {OWL.cardinality: "exactly", OWL.minCardinality: "at least", OWL.maxCardinality: "at most"}


def superclasses(graph, cls):
    """The named classes every instance of cls belongs to, one step up."""
    def members(node, seen):
        both = graph.value(node, OWL.intersectionOf)
        for member in Collection(graph, both) if both and node not in seen else ():
            if isinstance(member, BNode):
                yield from members(member, {*seen, node})
            else:
                yield member

    for predicate in (RDFS.subClassOf, OWL.equivalentClass):
        for node in graph.objects(cls, predicate):
            if isinstance(node, BNode):
                yield from members(node, set())
            elif predicate == RDFS.subClassOf:
                yield node


def build(source, config):
    g, s = source.graph, source.shapes
    stated_in = source.stated = g + source.extra  # Superclasses, axioms, domains and ranges count wherever they are written.
    class_types = (OWL.Class, RDFS.Class)
    classes = {c for graph in (g, s) for kind in class_types for c in graph.subjects(RDF.type, kind)
               if source.local(c) and c in source.module and not source.deprecated(c)}
    # Some sources write classes without declaring them. Either end of a subclass link is a class in RDF,
    # and a source may name types whose members are classes. Properties and datatypes never are.
    def usable(terms):
        return {c for c in terms - not_classes
                if isinstance(c, URIRef) and source.local(c) and c in source.module and not source.deprecated(c)}

    not_classes = {p for kind in PROPERTY_TYPES for p in stated_in.subjects(RDF.type, kind)}
    not_classes |= {p for link in stated_in.subject_objects(RDFS.subPropertyOf) for p in link}
    datatypes = {RDFS.Literal, *stated_in.subjects(RDF.type, RDFS.Datatype)}
    datatypes |= {o for o in stated_in.objects(None, RDFS.subClassOf) if str(o).startswith(str(XSD))}
    todo = list(datatypes)
    while todo:
        for kind in stated_in.subjects(RDFS.subClassOf, todo.pop()):
            if kind not in datatypes:
                datatypes.add(kind)
                todo.append(kind)
    not_classes |= datatypes
    classes |= usable({term for link in stated_in.subject_objects(RDFS.subClassOf) for term in link})
    named = config.get("class_types", [])
    if not isinstance(named, list) or not all(isinstance(kind, str) for kind in named):
        raise ValueError("class_types must be a list of full IRIs")
    named_members = set()  # Those that cannot be classes are listed as not carried.
    for kind in named:
        named_members |= set(stated_in.subjects(RDF.type, URIRef(kind)))
        members = usable(set(stated_in.subjects(RDF.type, URIRef(kind))))
        if not members:
            raise ValueError(f"class_types names {kind}, but nothing of that type can be a class. Write the full IRI.")
        classes |= members

    def all_ancestors(cls):
        """Every named superclass, whether or not it is a class of this source."""
        found, todo = {cls}, [cls]
        while todo:
            for parent in superclasses(stated_in, todo.pop()):
                if parent not in found:
                    found.add(parent)
                    todo.append(parent)
        return found

    up = {c: all_ancestors(c) for c in classes}
    properties = {}
    for kind in (OWL.ObjectProperty, OWL.DatatypeProperty):
        for p in g.subjects(RDF.type, kind):
            if source.local(p) and p in source.module and not source.deprecated(p):
                properties[p] = kind
    unkinded = set()  # rdf:Property terms whose range does not say whether they hold a value or a link
    for p in g.subjects(RDF.type, RDF.Property):
        if source.local(p) and p in source.module and p not in properties and not source.deprecated(p):
            ranges = list(stated_in.objects(p, RDFS.range))
            if ranges and all(str(r).startswith(str(XSD)) for r in ranges):
                properties[p] = OWL.DatatypeProperty
            elif ranges and all(r in classes for r in ranges):
                properties[p] = OWL.ObjectProperty
            else:
                unkinded.add(p)

    both = sorted(source.local(p) for p in properties
                  if (p, RDF.type, OWL.ObjectProperty) in g and (p, RDF.type, OWL.DatatypeProperty) in g)
    if both:
        raise ValueError("A property cannot be both an object and a datatype property: " + ", ".join(both))

    for terms in (classes, set(properties)):
        by_name = {}
        for term in terms:
            by_name.setdefault(source.local(term), []).append(str(term))
        clashes = sorted(f"{name}: {', '.join(sorted(iris))}" for name, iris in by_name.items() if len(iris) > 1)
        if clashes:
            raise ValueError("Two terms would share a name in the pack: " + "; ".join(clashes))

    def targets_of(shape):
        """sh:targetClass, and the class itself when a node shape is also a class."""
        found = list(s.objects(shape, SH.targetClass))
        if (shape, RDF.type, SH.NodeShape) in s and (shape in classes or any(
                (shape, RDF.type, kind) in graph for kind in class_types for graph in (s, g))):
            found.append(shape)
        return found

    def range_of(prop):
        """Its range when it has exactly one. Picking one of several would change from run to run."""
        ranges = list(stated_in.objects(prop, RDFS.range))
        return ranges[0] if len(ranges) == 1 else None

    def short_hash(values):
        return hashlib.sha256("\n".join(sorted(values)).encode()).hexdigest()[:12]

    # Axioms whose subject is not a term of this source belong to no module, so every pack lists them.
    elsewhere = set()
    for subject, predicate, value in stated_in:
        if not str(predicate).startswith((str(OWL), str(RDFS))) or predicate in AXIOMS_HANDLED \
                or predicate in (OWL.imports, OWL.members, OWL.unionOf, OWL.versionInfo):
            continue
        if isinstance(subject, BNode):
            general_axiom = predicate in (RDFS.subClassOf, OWL.equivalentClass, OWL.disjointWith) \
                and next(stated_in.subjects(None, subject), None) is None
            if general_axiom:
                elsewhere.add(f"unnamed class {predicate.rsplit('#', 1)[-1]} {source.describe(stated_in, value)}")
        elif subject not in classes and subject not in properties and (subject, RDF.type, OWL.Ontology) not in stated_in \
                and not source.deprecated(subject):
            elsewhere.add(f"{subject} {predicate.rsplit('#', 1)[-1]} {source.describe(stated_in, value)}")
    for shape in s.subjects(RDF.type, SH.PropertyShape):
        if shape in classes or (shape, SH.targetClass, None) in s:
            elsewhere.add(f"property shape {shape} has its own target, which is not carried")
    loaded = set(stated_in.subjects(RDF.type, OWL.Ontology))
    for value in stated_in.objects(None, OWL.imports):
        if value not in loaded:
            elsewhere.add(f"import of {value} not loaded")
    for node in g.subjects(RDF.type, OWL.NegativePropertyAssertion):
        elsewhere.add(f"negative property assertion {source.describe(stated_in, node)}")

    def active(node):
        return str(s.value(node, SH.deactivated)) != "true"

    def severity(shape, constraint):
        return s.value(constraint, SH.severity) or s.value(shape, SH.severity) or SH.Violation

    def notations(values):
        codes_of = []
        for m in Collection(s, values):
            if isinstance(m, Literal) and isinstance(m.toPython(), (bool, int, float)):
                codes_of.append(m.toPython())  # Kognos compares values as they are.
            elif isinstance(m, Literal) and m.datatype == XSD.decimal:
                codes_of.append(float(m))
            else:
                codes_of.append(str(g.value(m, SKOS.notation) or source.local(m) or m))
        return sorted(codes_of, key=lambda v: (type(v).__name__, v))

    def shared_notations(values):
        members = [m for m in Collection(s, values) if not isinstance(m, Literal)]
        texts = [str(g.value(m, SKOS.notation) or source.local(m) or m) for m in members]
        return sorted({t for t in texts if texts.count(t) > 1})

    def usable(pattern):
        try:
            re.compile(pattern)
        except re.error:
            return False
        return True

    # Rules for any subject of a property, about that property, travel with the property.
    coded = set()  # properties whose values are codes, whether or not the list is enforced
    codes, patterns, general = {}, {}, set()
    for shape in s.subjects(RDF.type, SH.NodeShape):
        subjects = set(s.objects(shape, SH.targetSubjectsOf))
        for constraint in s.objects(shape, SH.property):
            prop, values = s.value(constraint, SH.path), s.value(constraint, SH["in"])
            if prop in subjects and values is not None and active(shape) and active(constraint):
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
            bad_pattern = SH.pattern in terms and not (usable(str(s.value(constraint, SH.pattern)))
                          and DATATYPES.get(range_of(prop)) == "string")
            if not bad_pattern:
                general.add(constraint)  # One that cannot be enforced is reported below.
            if SH["in"] in terms:
                allowed = notations(s.value(constraint, SH["in"]))
                known = {(type(c), c) for c in codes.get(prop, allowed)}  # True == 1 in Python, not in SHACL.
                codes[prop] = [c for c in allowed if (type(c), c) in known]
            if SH.pattern in terms and usable(str(s.value(constraint, SH.pattern))) \
                    and DATATYPES.get(range_of(prop)) == "string":
                patterns.setdefault(prop, set()).add(str(s.value(constraint, SH.pattern)))

    as_restricted = config.get("links_only_as_restricted", False)
    value_rules = {}  # (class, property) -> rule fields, from its own and inherited restrictions
    link_uses = {}  # property -> class -> the classes its restrictions allow as a target
    link_notes = {}  # class it is stated on -> texts about links that are not checked
    link_targets = {}  # class it is stated on -> (property, text), unless the pack narrows the link to them
    carried_nodes = set()  # restrictions a pack states in full
    read = set()  # restrictions that say where their property is used

    def value_kind(node):
        """The pack datatype of a data range, or None when a pack cannot state it."""
        union = stated_in.value(node, OWL.unionOf) if isinstance(node, BNode) else None
        kinds = {DATATYPES.get(m) for m in (Collection(stated_in, union) if union else [node])}
        return kinds.pop() if len(kinds) == 1 else None

    for c in classes:
        for stated_on, node in restrictions(stated_in, up[c]):
            options = choice(stated_in, node)
            prop = stated_in.value(options[0] if options else node, OWL.onProperty)
            if prop not in properties:
                continue  # Reported as a restriction that is not carried.
            if options:  # Any one of them may hold, so only the targets they allow between them are known.
                if properties[prop] == OWL.ObjectProperty:
                    # "Some value is an X" as one of the choices allows other targets beside it.
                    open_choice = any((option, term, None) in stated_in
                                      for option in options for term in (OWL.someValuesFrom, OWL.hasValue))
                    found = set() if open_choice else {
                        m for option in options for value in stated_in.objects(option, OWL.allValuesFrom)
                        for m in source.members(value) or [value]}
                    link_uses.setdefault(prop, {}).setdefault(c, set()).update(found)
                    read.update(options)
                continue  # The choice itself stays listed.
            read.add(node)
            said = {predicate: value for predicate, value in stated_in.predicate_objects(node)
                    if predicate not in (RDF.type, OWL.onProperty)}
            count = next((word for term, word in COUNTS.items() if term in said), None)
            values = said.get(OWL.allValuesFrom)
            some = said.get(OWL.someValuesFrom)
            if properties[prop] == OWL.ObjectProperty:
                uses = link_uses.setdefault(prop, {}).setdefault(c, set())
                if values is not None:
                    uses |= set(source.members(values)) or {values}
                    link_targets.setdefault(stated_on, set()).add(
                        (prop, f"{source.local(prop)} to {source.describe(stated_in, values)}"))
                if count:
                    number = next(said[term] for term in COUNTS if term in said)
                    link_notes.setdefault(stated_on, set()).add(f"{source.local(prop)} {count} {number}")
                if some is not None:
                    link_notes.setdefault(stated_on, set()).add(
                        f"{source.local(prop)} at least 1 {source.describe(stated_in, some)}")
                if set(said) <= set(COUNTS) | {OWL.allValuesFrom, OWL.someValuesFrom}:
                    carried_nodes.add(node)  # Listed with the class's link rules, or narrowed.
                continue
            rule = value_rules.setdefault((c, prop), {})
            whole = set(said) <= set(COUNTS) | {OWL.allValuesFrom, OWL.someValuesFrom}
            if values is not None:
                kind = value_kind(values)
                if kind is None or rule.get("datatype", kind) != kind:
                    whole = False
                else:
                    rule["datatype"] = kind
                    if values in FORMATS:
                        rule.setdefault("patterns", set()).add(FORMATS[values])
                    whole = whole and (values in EXACT or values in FORMATS)
            low = max([int(said[term]) for term in (OWL.cardinality, OWL.minCardinality) if term in said]
                      + ([1] if some is not None else []), default=0)
            high = min([int(said[term]) for term in (OWL.cardinality, OWL.maxCardinality) if term in said], default=None)
            if low and (None, RDFS.subPropertyOf, prop) in stated_in:
                low, whole = 0, False  # A value of a subproperty counts in OWL, and Kognos would not see it.
            if low:
                rule["min_count"], rule["required"] = max(low, rule.get("min_count", 0)), True
            if high is not None:
                rule["max_count"] = min(high, rule.get("max_count", high))
            if some is not None and some != RDFS.Literal:
                whole = False  # Only that a value exists is checked, not that it has this type.
            if whole and (low or high is not None or values is not None):
                carried_nodes.add(node)
    impossible = {}  # class -> texts about restrictions that cannot all be met
    for (c, prop), rule in value_rules.items():
        if rule.get("max_count", rule.get("min_count", 0)) < rule.get("min_count", 0):
            for field in ("min_count", "max_count", "required"):
                rule.pop(field, None)
            impossible.setdefault(c, set()).add(f"the counts on {source.local(prop)} allow no value")
        if len(rule.get("patterns", ())) > 1:
            rule.pop("patterns")
            impossible.setdefault(c, set()).add(f"{source.local(prop)} must have two forms at once")

    packs, lost, listed = {}, {}, {}

    def note(pack, where, what, term=None):
        lost.setdefault(pack, set()).add(f"{where}: {what}")
        if term is not None:  # The term is accounted for, so it is not reported again as left out.
            listed.setdefault(pack, set()).add(term)

    for pack_name, spec in config["packs"].items():
        names = {c for c in classes if source.module[c] in spec["modules"]}
        floors = config["classification_floors"]
        entity_types = [{"name": source.local(c), "classification_floor": floors.get(source.module[c], floors["default"])}
                        for c in sorted(names, key=source.local)]
        relations, shapes = [], []
        declared = {c: {"name": {"path": "name", "datatype": "string"}} for c in names}
        forms = {c: {} for c in names}  # class -> extra pattern rules, one shape each
        used = set()  # properties some class of this pack has
        held = set()  # links narrowed to what their restrictions allow
        unlinked = set()  # object properties whose values are codes

        def fully_carried(node):
            if node in carried_nodes:
                return True
            both = stated_in.value(node, OWL.intersectionOf)
            members = list(Collection(stated_in, both)) if both else []
            return bool(members) and all(not isinstance(m, BNode) or fully_carried(m) for m in members)

        def axioms(term):
            """Report every axiom on a term that nothing here handles."""
            for predicate, value in stated_in.predicate_objects(term):
                if not str(predicate).startswith((str(OWL), str(RDFS))) or predicate in AXIOMS_HANDLED:
                    continue
                if predicate == OWL.imports:
                    continue
                if predicate == RDFS.subClassOf and not isinstance(value, BNode):
                    continue  # Named superclasses are flattened into the pack.
                if isinstance(value, BNode) and fully_carried(value):
                    continue
                kind = "class restriction" if predicate == RDFS.subClassOf else predicate.rsplit("#", 1)[-1]
                note(pack_name, source.local(term), f"OWL {kind} not carried: {source.describe(stated_in, value)}", term)

        for c in names:
            axioms(c)
        for c in names & set(impossible):
            note(pack_name, source.local(c), f"restrictions not checked: {', '.join(sorted(impossible[c]))}", c)
        outside = {}
        for c in names:
            for parent in superclasses(stated_in, c):
                if parent != OWL.Thing and parent not in names:
                    outside.setdefault(source.describe(stated_in, parent), set()).add(source.local(c))
        for parent, children in outside.items():
            note(pack_name, "superclass", f"{parent} is not a class of this pack, named by {', '.join(sorted(children))}")
        for text in elsewhere:
            note(pack_name, "source", text)
        for p in unkinded:
            if source.module[p] in spec["modules"]:
                note(pack_name, source.local(p), "property of no stated kind left out", p)
        for group in (OWL.AllDisjointClasses, OWL.AllDisjointProperties, OWL.AllDifferent):
            for node in stated_in.subjects(RDF.type, group):
                members = [m for head in stated_in.objects(node, OWL.members) for m in Collection(stated_in, head)]
                here = sorted(source.local(m) for m in members
                              if source.local(m) and source.module.get(m) in spec["modules"])
                if here:
                    note(pack_name, here[0], f"OWL {group.rsplit('#', 1)[-1]} not carried: {source.describe(stated_in, node)}")

        for term in {*g.subjects(OWL.deprecated, None), *g.subjects(RDF.type, OWL.DeprecatedClass)}:
            if source.local(term) and source.deprecated(term) and source.module.get(term) in spec["modules"]:
                note(pack_name, source.local(term), "deprecated term left out", term)

        for p, kind in sorted(properties.items(), key=lambda item: source.local(item[0])):
            name = source.local(p)

            def about(what, pack=pack_name, label=name, term=p):
                note(pack, label, what, term)
            for predicate in (RDFS.domain, RDFS.range):
                for node in stated_in.objects(p, predicate):
                    if not source.members(node):  # Only a union is read. Anything else restricts nothing.
                        about(f"OWL {predicate.rsplit('#', 1)[-1]} not carried: {source.describe(stated_in, node)}")
            domain = [m for node in stated_in.objects(p, RDFS.domain) for m in source.members(node)]
            stated = list(stated_in.objects(p, RDFS.domain))
            open_domain = any(source.local(m) is None for m in domain)  # An external term does not restrict.
            if open_domain:
                domain = []
            holders = {c for c in names if up[c] & set(domain)}
            if not domain:
                holders = set(names)  # A property with no domain is general, wherever it is defined.
            if not holders and source.module[p] in spec["modules"] and (kind == OWL.DatatypeProperty or p in coded):
                about("property left out: no class of this pack is in its domain")
            if holders:
                used.add(p)
                for predicate, word in ((RDFS.domain, "domain"), (RDFS.range, "range")):
                    for member in (m for node in stated_in.objects(p, predicate) for m in source.members(node)):
                        if kind == OWL.ObjectProperty or predicate == RDFS.domain:
                            if source.local(member) and member not in classes:
                                about(f"{word} names {source.local(member)}, not a class of this source")
                for predicate, word in ((RDFS.domain, "domains"), (RDFS.range, "ranges")):
                    if len(list(stated_in.objects(p, predicate))) > 1:
                        about(f"several {word} are read as any of them, which is looser than OWL")
                if (kind == OWL.DatatypeProperty or p in coded) and (
                        open_domain or any(not source.members(node) for node in stated)):
                    about("domain is external or unreadable, so every class may hold it")
                axioms(p)
                for flag in g.objects(p, RDF.type):
                    if flag not in (OWL.ObjectProperty, OWL.DatatypeProperty, RDF.Property):
                        about(f"OWL {str(flag).rsplit('#', 1)[-1]} not carried")
            if kind == OWL.DatatypeProperty or p in coded:
                if kind == OWL.ObjectProperty and holders:
                    unlinked.add(name)
                ranges = list(stated_in.objects(p, RDFS.range))
                ranged = ranges[0] if len(ranges) == 1 else None
                entry = {"path": name}
                if p in coded:  # Codes are text, unless the list holds numbers or booleans.
                    kinds = frozenset(type(v) for v in codes.get(p, []))
                    held = {frozenset({str}): "string", frozenset({int}): "integer", frozenset({bool}): "boolean",
                            frozenset({float}): "number", frozenset({int, float}): "number"}.get(kinds)
                    if not kinds:  # The list is not enforced, so only the range says what the values are.
                        held = DATATYPES.get(ranged)
                    if held:
                        entry["datatype"] = held
                elif ranged in DATATYPES:
                    entry["datatype"] = DATATYPES[ranged]
                if p in codes:
                    entry["allowed_values"] = codes[p]
                if ranged is not None and ranged not in EXACT and p not in coded:
                    about(f"range {source.describe(stated_in, ranged)} only partly carried")
                for c in holders:
                    declared[c][name] = dict(entry)
                    for i, pattern in enumerate(sorted(patterns.get(p, set()) | ({FORMATS[ranged]} if ranged in FORMATS else set()))):
                        forms[c][f"{name}:{i}"] = {"path": name, "pattern": pattern}
                continue
            if source.module[p] not in spec["modules"] and not holders:
                continue  # Belongs to another pack and is used by no class here.
            target = [m for node in stated_in.objects(p, RDFS.range) for m in source.members(node)]
            uses = {c: found for c, found in link_uses.get(p, {}).items() if c in names}
            # A use written in a way that is not read here would be refused, so then the link stays open.
            unread = any(node not in read for node in stated_in.subjects(OWL.onProperty, p))
            if as_restricted and uses and not unread and not stated and not (p, RDFS.range, None) in stated_in:
                domain = list(uses)
                holders = set(uses)
                # A class that restricts only the count says nothing about the target.
                target = [] if any(not found for found in uses.values()) else sorted(set().union(*uses.values()), key=str)
                if target and all(source.local(m) is not None for m in target):
                    held.add(p)
                if len({frozenset(found) for found in uses.values()}) > 1:
                    about("its target is checked across all classes that use it, not per class")
            open_target = any(source.local(m) is None for m in target)
            if open_target:
                target = []
            targets = {c for c in names if up[c] & set(target)}
            # An empty list means "any class" to Kognos, so a restriction that left the pack drops the relation.
            if (domain and not holders) or (target and not targets):
                about("relation dropped: its source or target classes are not in this pack")
                continue
            if open_domain or open_target:
                about("relation not restricted: its source or target is an external term")
            relations.append({"name": name, "source_classes": sorted(source.local(c) for c in holders) if domain else [],
                              "target_classes": sorted(source.local(c) for c in targets) if target else []})

        if unlinked:
            note(pack_name, "codes", f"these hold a code from a list, so they are not links and no range is checked: {', '.join(sorted(unlinked))}")
        # A link rule shows for the class it is stated on, or for the class that inherits it from outside the pack.
        narrowed = {p for p in link_uses if any(r["name"] == source.local(p) and r["target_classes"] for r in relations)
                    and p in held}
        link_lines = {}
        for stated_on in set(link_notes) | set(link_targets):
            texts = set(link_notes.get(stated_on, ())) \
                | {text for prop, text in link_targets.get(stated_on, ()) if prop not in narrowed}
            if texts and (stated_on in names or any(stated_on in up[c] for c in names)):
                link_lines[stated_on] = texts
        for stated_on, texts in link_lines.items():
            note(pack_name, source.local(stated_on) or str(stated_on),
                 f"link rules not checked: {', '.join(sorted(texts))}", stated_on)

        every_shape = set(s.subjects(RDF.type, SH.NodeShape)) | set(s.subjects(SH.targetClass, None)) \
            | set(s.subjects(SH.targetSubjectsOf, None)) | set(s.subjects(SH.targetObjectsOf, None)) \
            | set(s.subjects(SH.targetNode, None)) | set(s.subjects(SH.target, None))

        def exact(node, seen=()):
            if not isinstance(node, BNode):
                return node.n3()
            if node in seen:
                return "..."
            return "[" + ";".join(sorted(f"{p.n3()} {exact(o, (*seen, node))}" for p, o in s.predicate_objects(node))) + "]"

        def base_label(shape):
            if isinstance(shape, BNode):  # Its id changes on every run, so name it by what it says.
                return "shape-" + hashlib.sha256(exact(shape).encode()).hexdigest()[:12]
            return source.local(shape) or str(shape).rsplit("#", 1)[-1]

        labels = [base_label(shape) for shape in every_shape]
        labelled = {}
        for shape in every_shape:
            label = base_label(shape)
            if labels.count(label) > 1 and not isinstance(shape, BNode):
                label = f"{label}-{hashlib.sha256(str(shape).encode()).hexdigest()[:8]}"
            labelled[shape] = label
        done = set()
        for shape in sorted(every_shape, key=labelled.get):
            label = labelled[shape]
            if not active(shape) or label in done:  # Unnamed shapes that say the same thing are one.
                continue
            done.add(label)
            classes_targeted = targets_of(shape)
            subjects = list(s.objects(shape, SH.targetSubjectsOf))
            # SHACL targets include subclass instances, however the chain of superclasses runs.
            targets = [c for c in names if up[c] & set(classes_targeted)]
            # Left out only when every target is known to be absent from this pack.
            others = set(s.predicates(shape)) & {SH.targetNode, SH.targetObjectsOf, SH.target}
            if (classes_targeted or subjects) and not targets and not others and not set(subjects) & used:
                # A target that is a term of this source belongs to another pack. Any other is a lost rule.
                if any(t not in classes for t in classes_targeted) or any(t not in properties for t in subjects):
                    note(pack_name, label, "shape not carried: its target is not a term of this source")
                continue
            # One kind of target can be carried while another is lost.
            for target_class in classes_targeted:
                if target_class not in classes and not any(target_class in up[c] for c in classes):
                    note(pack_name, label, f"target class {source.describe(s, target_class)} not carried")
            for prop in subjects:
                if prop not in properties:
                    note(pack_name, label, f"target sh:targetSubjectsOf {source.describe(s, prop)} not carried")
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
                    # A named shape can keep its query while changing who it applies to.
                    applicability = sorted({(str(SH.targetClass), exact(c)) for c in classes_targeted}
                                           | {(str(SH.targetSubjectsOf), exact(p)) for p in subjects}
                                           | {(str(p), exact(o)) for p in others for o in s.objects(shape, p)})
                    identity = json.dumps([query, prefixes, applicability], separators=(",", ":"))
                    digest = hashlib.sha256(identity.encode()).hexdigest()[:12]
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
                if path not in properties and path not in coded:
                    note(pack_name, label, f"constraint on an undeclared property not carried: {source.describe(s, constraint)}")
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
                effective = DATATYPES.get(datatype if datatype is not None else range_of(path))
                if pattern is not None and (effective != "string" or not usable(str(pattern))):
                    note(pack_name, label, f"{name}: sh:pattern {source.describe(s, pattern)} not carried")
                    pattern = None
                if properties.get(path) == OWL.ObjectProperty and path not in coded:
                    for term, value in (("minCount", minimum), ("maxCount", maximum), ("in", values), ("datatype", datatype), ("pattern", pattern)):
                        if value is not None:
                            note(pack_name, label, f"{name}: relation sh:{term} {source.describe(s, value)} not carried")
                    continue
                rule = {"path": name}
                if datatype is not None:
                    if datatype in DATATYPES:
                        rule["datatype"] = DATATYPES[datatype]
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
                    for text in shared_notations(values):
                        note(pack_name, label, f"{name}: several codes share the value {text}")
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
            # Kognos matches one class, so repeat the shape.
            for cls in sorted(targets, key=source.local):
                if rules:
                    shapes.append({"shape_id": f"{label}:{source.local(cls)}", "target_class": source.local(cls), "properties": rules})
                for rule in rules:
                    declared[cls].setdefault(rule["path"], {"path": rule["path"]})

        for cls in sorted(names, key=source.local):
            rules = []
            for (c, prop), rule in sorted(value_rules.items(), key=lambda item: source.local(item[0][1])):
                if c != cls or not rule:
                    continue
                name = source.local(prop)
                patterns_of = sorted(rule.get("patterns", ()))
                entry = {"path": name, **{k: v for k, v in rule.items() if k != "patterns"}}
                if len(patterns_of) == 1:
                    entry["pattern"] = patterns_of[0]
                rules.append(entry)
                declared[cls].setdefault(name, {"path": name})
            if rules:
                shapes.append({"shape_id": f"restriction:{source.local(cls)}", "target_class": source.local(cls),
                               "properties": rules})
        for cls in sorted(names, key=source.local):
            if forms[cls]:
                shapes.append({"shape_id": f"format:{source.local(cls)}", "target_class": source.local(cls),
                               "properties": [rule for _, rule in sorted(forms[cls].items())]})
        for cls in sorted(names, key=source.local):
            shapes.append({"shape_id": f"declared:{source.local(cls)}", "target_class": source.local(cls),
                           "properties": [declared[cls][k] for k in sorted(declared[cls])]})
        terms = {t for kind in TERM_TYPES for graph in (g, s) for t in graph.subjects(RDF.type, kind)} \
            | {t for predicate in TERM_AXIOMS for t in stated_in.subjects(predicate, None)} | named_members
        annotations = set(stated_in.subjects(RDF.type, OWL.AnnotationProperty))
        carried = {r["name"] for r in relations}
        foreign, undeclared = {}, {}  # one line for each namespace
        for term in terms | annotations:
            if isinstance(term, BNode) or term in names or term in used:
                continue
            name = source.local(term)
            if name is None and str(term).startswith(CORE):
                continue
            head = str(term).rsplit("#" if "#" in str(term) else "/", 1)[0]
            outside_source = name is None or term not in source.module
            if not outside_source and source.module[term] not in spec["modules"]:
                continue
            if term in annotations:  # It restricts nothing, but Kognos refuses a property a pack does not declare.
                undeclared.setdefault(head, set()).add(str(term)[len(head) + 1:])
            elif outside_source:
                foreign.setdefault(head, set()).add(str(term)[len(head) + 1:])
            elif term not in listed.get(pack_name, ()) and name not in carried:
                note(pack_name, name, "term not carried")
        for head, members in foreign.items():
            note(pack_name, head, f"terms outside the listed namespaces or modules, not carried: {', '.join(sorted(members))}")
        for head, members in undeclared.items():
            note(pack_name, head, f"annotation properties not declared, so a value for one is refused: {', '.join(sorted(members))}")
        shape_ids = [shape["shape_id"] for shape in shapes]
        if len(shape_ids) != len(set(shape_ids)):
            raise ValueError(f"{pack_name}: two shapes would share an id")
        packs[pack_name] = {"name": pack_name, "version": source.version(),
                            "entity_types": entity_types, "relations": relations, "shapes": shapes}
    return packs, {name: sorted(items) for name, items in sorted(lost.items())}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("source", type=Path, help="a checkout of the source repository, or a folder of source files")
    parser.add_argument("--config", type=Path, default=ROOT / "tools" / "packs.json")
    parser.add_argument("--out", type=Path, help="where to write the packs; required with another --config")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--accept", action="store_true", help="accept a changed list of what is not carried")
    mode.add_argument("--check", action="store_true", help="fail if the committed packs are out of date")
    args = parser.parse_args()
    default = args.config.resolve() == ROOT / "tools" / "packs.json"
    if not default and not args.out:
        parser.error("--out is required with another --config")
    out, baseline = args.out or PACKS, args.out / "not_carried.json" if args.out else BASELINE
    config = json.loads(args.config.read_text(encoding="utf-8"))
    folder = args.source / config.get("source_path", "")
    source = Source(folder, config)
    packs, lost = build(source, config)

    if "source_repository" in config:
        def git(*command):
            paths = [*source.files, *(["src"] if (folder / "src").is_dir() else [])]
            return subprocess.run(["git", "-C", str(folder), *command, "--", *paths],
                                  capture_output=True, text=True, check=True).stdout.strip()

        if git("status", "--porcelain"):
            sys.exit("The source has uncommitted changes, so its commit would not describe the packs.")
        origin = {"repository": config["source_repository"], "path": config.get("source_path", ""),
                  "commit": git("log", "-1", "--format=%H")}
    else:  # Downloaded files have no commit, so their hashes identify them.
        origin = {"files": {name: hashlib.sha256((folder / name).read_bytes()).hexdigest() for name in source.files}}

    old = json.loads(baseline.read_text()) if baseline.exists() else {}
    if args.check and not baseline.exists():
        sys.exit(f"{baseline} is missing, so nothing says what the packs leave out.")
    # A first conversion elsewhere has nothing to compare with.
    first = not default and not baseline.exists() and not any((out / f"{n}.json").exists() for n in packs)
    if lost != old and not args.accept and not first:
        for pack in sorted(set(lost) | set(old)):
            for line in sorted(set(lost.get(pack, [])) - set(old.get(pack, []))):
                print(f"newly not carried  {pack}  {line}")
            for line in sorted(set(old.get(pack, [])) - set(lost.get(pack, []))):
                print(f"no longer listed   {pack}  {line}")
        sys.exit("The list of what packs do not carry changed. Review it, then rerun with --accept.")
    stale = []
    if not args.check:
        out.mkdir(parents=True, exist_ok=True)
    for name, pack in packs.items():
        pack["source"] = origin
        text = json.dumps(pack, indent=1, sort_keys=True) + "\n"
        path = out / f"{name}.json"
        if args.check:
            if not path.exists() or path.read_text() != text:
                stale.append(name)
        else:
            path.write_text(text)
    if args.check:
        sys.exit(f"Out of date: {', '.join(stale)}" if stale else 0)
    baseline.write_text(json.dumps(lost, indent=1, sort_keys=True) + "\n")
    for name, pack in packs.items():
        print(f"{name}: {len(pack['entity_types'])} classes, {len(pack['relations'])} relations, "
              f"{len(pack['shapes'])} shapes, {len(lost.get(name, []))} not carried")


if __name__ == "__main__":
    main()
