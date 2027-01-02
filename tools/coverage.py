"""List which ontology terms and rules have a claimed control, and which have none.

    python tools/coverage.py --ontology kognita-pwm-full-ontology --controls DIR... [--map FILE]

A control pack claims what its rules act on, in ``[covers]`` of its ``pack.toml``:

    [covers]
    mandate = ["Mandate", "InvestmentRestriction", "query:a8c7aaf86c1a"]

A plain name is an ontology term. ``query:ID`` or ``rule:ID`` names one rule
that the ontology pack could not carry, by the identifier this report prints. A
term claim says nothing about the rules on that term, so they stay unknown.

``--engine`` takes the same table from a file of its own, for rules that Kognita
enforces in code. Each name should say where, such as ``authority.revoke``.

Every claim is its author's word, not proof. The pack's test scenarios are the
evidence. "No known control" means that nobody has claimed one here.
"""
import argparse
import hashlib
import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
QUERY = re.compile(r"\[query ([0-9a-f]{12})\]$")
ID_LINE = re.compile(r"^\s*(?:-\s+)?id:\s*[\"']?([^\"'\s#]+)")
BLOCK_SCALAR_OPEN = re.compile(r":\s*[|>][+-]?\d*\s*(?:#.*)?$")


def rule_ids(text):
    """The ``id:`` keys of a policy file, without a YAML parser.

    Line-based, not a single regex over the whole text: a line that only looks
    like ``id: ...`` because it sits inside a block scalar (``key: |`` or
    ``key: >``, indented under the key that opened it) is skipped rather than
    counted as a rule.
    """
    ids, block_indent = set(), None
    for line in text.splitlines():
        if block_indent is not None:
            if line.strip() == "" or len(line) - len(line.lstrip(" ")) > block_indent:
                continue
            block_indent = None
        match = ID_LINE.match(line)
        if match:
            ids.add(match.group(1))
        elif BLOCK_SCALAR_OPEN.search(line):
            block_indent = len(line) - len(line.lstrip(" "))
    return ids


def constraint_id(line):
    # Two shapes can share one query, so the whole line is hashed, not only the query.
    kind = "query" if QUERY.search(line) else "rule"
    return f"{kind}:{hashlib.sha256(line.encode()).hexdigest()[:12]}"


def terms_of(pack):
    return ({e["name"] for e in pack["entity_types"]} | {r["name"] for r in pack["relations"]}
            | {p["path"] for shape in pack["shapes"] for p in shape["properties"]})


def checked(covers, where):
    if not isinstance(covers, dict) or any(
            not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names)
            for names in covers.values()):
        raise SystemExit(f"{where}: [covers] must give each rule a list of names")
    return covers


def claims_of(folder):
    """The rule -> names table of one control pack. A rule it does not contain is an error."""
    meta = tomllib.loads((folder / "pack.toml").read_text(encoding="utf-8"))
    rules = set()
    for path in sorted((folder / "policy").rglob("*.y*ml")):
        if ".scenarios." not in path.name:
            rules |= rule_ids(path.read_text(encoding="utf-8"))
    covers = checked(meta.get("covers", {}), folder)
    missing = sorted(set(covers) - rules)
    if missing:
        raise SystemExit(f"{folder}: [covers] names rules the pack does not have: {', '.join(missing)}")
    return {f"{meta['name']}/{rule}": covers.get(rule, []) for rule in sorted(rules)}


def apply_external(path, ontology, controls):
    """Require a complete inventory for exactly one supplied pack."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    name = data.get("name")
    if not isinstance(name, str) or not name or "/" in name or data.get("ontology") != ontology:
        raise SystemExit(f"{path}: expected a control pack name and ontology {ontology}")
    covers = checked(data.get("covers"), path)
    incoming = {f"{name}/{rule}": names for rule, names in covers.items()}
    existing = {r: names for r, names in controls.items() if r.startswith(name + "/")}
    if not existing or existing.keys() != incoming.keys():
        delta = ", ".join(sorted(existing.keys() ^ incoming.keys()))
        raise SystemExit(f"{path}: control inventory mismatch for {name}: {delta}")
    for rule, names in existing.items():
        if names and set(names) != set(incoming[rule]):
            raise SystemExit(f"{path}: conflicting claims for {rule}")
    return incoming


def claims_of_engine(path):
    covers = checked(tomllib.loads(path.read_text(encoding="utf-8")).get("covers"), path)
    return {f"engine/{rule}": names for rule, names in covers.items()}


def claims_of_map(path):
    """The rule -> term links that Kognita keeps in its PWM mapping."""
    source = json.loads(path.read_text(encoding="utf-8"))
    space = source["pwm_namespace"]
    return {f"{r['pack']}/{r['policy']}": [t.removeprefix(space) for t in r["pwm_terms"]]
            for r in source["policy_packs"]}


def report(pack, lines, claims, mapped=()):
    terms, known = terms_of(pack), {}
    for line in lines:
        known.setdefault(constraint_id(line), []).append(line)
    claimed_terms, claimed_rules, unknown = {}, {}, {}
    for source, strict in ((claims, True), (dict(mapped), False)):
        for rule, names in source.items():
            for name in names:
                if name in terms:
                    claimed_terms.setdefault(name, set()).add(rule)
                elif name in known:
                    claimed_rules.setdefault(name, set()).add(rule)
                elif strict:
                    raise SystemExit(f"{rule}: {name} is not in {pack['name']}. It may be misspelled or out of date.")
                else:
                    unknown.setdefault(rule, []).append(name)
    everything = {**dict(mapped), **claims}
    tidy = lambda table: {k: sorted(v) for k, v in sorted(table.items())}  # noqa: E731
    return {
        "ontology": pack["name"], "version": pack["version"],
        "claimed_terms": tidy(claimed_terms),
        "unclaimed_terms": sorted(terms - claimed_terms.keys()),
        "claimed_rules": tidy(claimed_rules),
        "no_known_control": {i: known[i] for i in sorted(set(known) - set(claimed_rules))},
        "controls_with_no_claim": sorted(r for r in everything if not any(
            r in rules for table in (claimed_terms, claimed_rules) for rules in table.values())),
        "mapped_names_not_in_pack": tidy(unknown),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ontology", required=True, help="a pack name in this repository, or a pack file")
    parser.add_argument("--not-carried", type=Path, help="default: not_carried.json beside the pack file, or in tools/")
    parser.add_argument("--controls", type=Path, nargs="*", default=[], help="control pack folders")
    parser.add_argument("--control-covers", type=Path, help="external claims for one supplied control pack")
    parser.add_argument("--engine", type=Path, help="claims for rules that Kognita enforces in code")
    parser.add_argument("--map", type=Path, help="Kognita's kognita-pwm-map.json")
    parser.add_argument("--json", action="store_true", help="print the whole report")
    args = parser.parse_args()
    built_in = ROOT / "src" / "kognita_ontologies" / "packs" / f"{args.ontology}.json"
    path = built_in if built_in.is_file() else Path(args.ontology)
    lost = args.not_carried or (ROOT / "tools" if path == built_in else path.parent) / "not_carried.json"
    pack = json.loads(path.read_text(encoding="utf-8"))
    lines = json.loads(lost.read_text(encoding="utf-8")).get(pack["name"])
    if lines is None:
        raise SystemExit(f"{lost} has no list for {pack['name']}")
    claims = {}
    for folder in args.controls:
        new = claims_of(folder)
        if claims.keys() & new.keys():
            raise SystemExit(f"{folder}: this control pack was given twice")
        claims |= new
    if args.control_covers:
        claims |= apply_external(args.control_covers, pack["name"], claims)
    if args.engine:
        engine = claims_of_engine(args.engine)
        if claims.keys() & engine.keys():
            raise SystemExit("control pack collides with engine claims")
        claims |= engine
    result = report(pack, lines, claims, claims_of_map(args.map) if args.map else ())
    if args.json:
        print(json.dumps(result, indent=1))
        return
    queries = [i for i in result["no_known_control"] if i.startswith("query:")]
    total = len({constraint_id(line) for line in lines})
    print(f"{result['ontology']} {result['version']}")
    print(f"Terms with a claimed control: {len(result['claimed_terms'])} of {len(terms_of(pack))}")
    print(f"Rules the pack leaves out with a claimed control: {len(result['claimed_rules'])} of {total}")
    print(f"Rules with no known control: {len(result['no_known_control'])}, {len(queries)} of them SPARQL rules")
    for item in queries:
        for line in result["no_known_control"][item]:
            print(f"  {item}  {QUERY.sub('', line).replace('SPARQL constraint not carried: ', '').strip()}")
    for title, key in (("Terms without a claimed control", "unclaimed_terms"),
                       ("Controls that claim nothing", "controls_with_no_claim"),
                       ("Mapped names that this pack does not have", "mapped_names_not_in_pack")):
        if result[key]:
            print(f"{title}: {len(result[key])}")
            for item in result[key]:
                names = result[key][item] if isinstance(result[key], dict) else []
                print(f"  {item}{': ' + ', '.join(names) if names else ''}")
    print("A claim is its author's word, not proof. No known control means that none is claimed here.")


if __name__ == "__main__":
    sys.exit(main())
