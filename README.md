# kognita-ontologies

Ontology packs for [Kognos](https://github.com/mze3e/kognos), generated from the OWL and SHACL sources in [Kognita](https://github.com/mze3e/kognita/tree/main/docs/ontology/pwm). Not yet published to PyPI.

| Pack | Covers |
|---|---|
| `kognita-agov-ontology` | Agent and AI governance: authority, evidence, gateways, lifecycle, assurance |
| `kognita-pwm-full-ontology` | All of the above, plus private wealth management |

Kognos keeps its own small `kognita-pwm-ontology` as the default. Installing this package changes nothing until you name a pack:

```sh
pip install -e .          # from a checkout of this repository
kognos validate --pack kognita-agov-ontology ...
```

## What a pack is, and is not

A pack checks the shape of a note: its class, properties, code values, relation endpoints and classification floor. **It is not a control.** Many PWM rules cannot be expressed in a pack, including its SPARQL constraints, relation cardinality and comparisons between values. A note that passes may still break them. Run the SHACL shapes for those rules, and enforce controls in Kognita.

The rules a pack leaves out are listed in [`tools/not_carried.json`](tools/not_carried.json). One entry can cover more than one rule. The build stops when the list changes, until someone reviews the change and accepts it, and CI checks this on every push.

**Limits in Kognos today.** Kognos reads numbers in a note's front matter as text, so a note with a numeric property fails. It refuses `validFrom`, `versionId`, `contentHash`, `approvalStatus` and `classificationCeiling` as front-matter keys, because they resemble its own fields. It also uses `classification` for its own levels, so `Fact`, `AuthorityScope`, `DocumentElement` and `DocumentSection`, which need PWM's C0 to C3 data class in that field, cannot pass as notes. All of these fail safe: the note is refused. Checking entities through the Python API is not affected by the number or key limits. It takes about 0.1 s for each entity with the full pack, because Kognos rebuilds the pack on every check.

The `agov` pack has no wealth classes, so it rejects links into wealth data, such as `aboutClient` or `withClient`. Use the full pack for data that has them.

Wealth classes have a `confidential` classification floor and governance classes `internal`, set in [`tools/packs.json`](tools/packs.json). PWM itself does not set floors.

A [proposal](docs/domain-packages.md) covers adding Kognita control packs to this package. It is not built.

## Rebuilding

The sources stay in Kognita for now. With a checkout of it:

```sh
pip install -e '.[build,test]'
python tools/convert.py ../kognita            # add --accept after reviewing a changed list
KOGNITA_CHECKOUT=../kognita python -m pytest  # also needs Kognos installed
```

Each pack records the source commit it was built from.

## Converting another ontology

`tools/convert.py` also builds a pack from any OWL or SHACL source in Turtle. You describe the source in a JSON file: its files, its main namespace, any other namespaces to include, and which packs to build. [`tools/examples/brick.json`](tools/examples/brick.json) does this for [Brick](https://brickschema.org), a public ontology of buildings (BSD-3-Clause, not included here):

```sh
pip install -e '.[build]'
python tools/convert.py /path/to/brick-files --config tools/examples/brick.json --out build
kognos validate --pack build/kognita-brick-ontology.json ...
```

- A term of the main namespace keeps its local name. A term of another listed namespace is written `prefix.name`. If two terms would share a name, the build stops.
- A term at either end of an `rdfs:subClassOf` link is a class, declared or not, unless it is a property or a datatype. Some sources also record their classes as members of a type. List the full IRI of each such type in `class_types`. Its subtypes are not included unless you list them too.
- Terms in modules are grouped by the files named in `module_files`. Without it, each namespace is a group, `main` or its prefix.
- What the pack leaves out is written to `not_carried.json` in the output folder. Read it before relying on the pack. Once it is there, a changed list stops the build until you pass `--accept`.
- The pack records the SHA-256 of each file read.
- A pack name must have the form `kognita-<domain>-ontology`, because Kognos accepts no other yet.

### Which rules have no control

`tools/coverage.py` lists the ontology terms and left-out rules that have a claimed control in Kognita, and those that have none:

```sh
python tools/coverage.py --ontology kognita-pwm-full-ontology --controls path/to/control-pack \
    --map ../kognita/docs/ontology/pwm/mapping/kognita-pwm-map.json
```

A control pack makes its claims in `[covers]` in `pack.toml`. Each left-out rule has an identifier, such as `query:a8c7aaf86c1a`, which changes when the rule changes, so an old claim stops the report. A claim is its author's word, not proof, and a claim on a term does not cover the rules on that term.

### OWL restrictions

A restriction stated on a class, as a superclass or an equivalent class, also applies to its subclasses.

- On a value, the type and the minimum and maximum count are checked. `owl:someValuesFrom` checks only that a value is there.
- On a link, nothing is counted or typed for each class, because Kognos checks one link at a time. Each such rule is listed.
- A choice (`owl:unionOf`) is listed, not checked.
- A minimum count is not checked on a property that has subproperties, because a value of one would count in OWL.

Set `"links_only_as_restricted": true` when the source means its restrictions as the complete list of where a link is used, as FHIR does. A link with no `rdfs:domain` or `rdfs:range` is then accepted only from the classes that restrict it, to the targets any of them allows, choices included. It stays open when a choice says only that some value is of a class, or when a use of it is written in a way that is not read. This is stricter than OWL, so it is off unless you set it.

A large ontology makes a large pack. Brick 1.4 gives 1,507 classes and a 9 MB file, takes a few minutes to build, and takes about 0.5 s for each entity checked.

## Other packs

Kognos also loads a pack from a plain JSON file, and from any installed package that registers a `kognos.ontology_packs` entry point. A JSON file is only data. Installing a package runs its code, so install packs only from sources you trust.

### Integration order for immutable ontology collections

Land kognita-ontologies #5 before Kognos #16. The converter tests accept
both list and tuple collections and compare every class in order. #4 also
contains those compatibility assertions so its checks can run independently.
Land #4 before #6, then #7 after #6. Each workflow checks the exact Kognos #16 revision
`b541386b8ea7e260f8c66b02adf8d79fa4e4414b`. Keep the ontology conversion
source at the commit recorded in the generated pack. The coverage inventory
has its own input revision because shipped controls evolve separately.
