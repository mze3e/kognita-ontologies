"""The coverage report counts only what somebody claimed, and stops on a claim that no longer fits."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("coverage_report", ROOT / "tools" / "coverage.py")
coverage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(coverage)

LINES = ["LoanShape: SPARQL constraint not carried: No loan past its limit. [query 0123456789ab]",
         "Loan: OWL disjointWith not carried: Gift"]
SPARQL, PLAIN = map(coverage.constraint_id, LINES)


@pytest.fixture
def files(tmp_path):
    (tmp_path / "library.json").write_text(json.dumps({
        "name": "kognita-library-ontology", "version": "1", "source": {},
        "entity_types": [{"name": "Loan"}, {"name": "Member"}], "relations": [{"name": "lentTo"}],
        "shapes": [{"shape_id": "s", "target_class": "Loan", "properties": [{"path": "dueDate"}]}]}))
    (tmp_path / "not_carried.json").write_text(json.dumps({"kognita-library-ontology": LINES}))
    (tmp_path / "loans" / "policy").mkdir(parents=True)
    (tmp_path / "loans" / "policy" / "limit.yaml").write_text("id: loan-limit\n")
    (tmp_path / "loans" / "policy" / "limit.scenarios.yaml").write_text("id: not-a-rule\n")
    (tmp_path / "loans" / "policy" / "late.yaml").write_text("id: late\n")

    def run(covers="", *extra):
        (tmp_path / "loans" / "pack.toml").write_text(f'name = "loans"\n{covers}')
        return subprocess.run([sys.executable, str(ROOT / "tools" / "coverage.py"), "--ontology",
                               str(tmp_path / "library.json"), "--controls", str(tmp_path / "loans"), *extra],
                              capture_output=True, text=True)
    return tmp_path, run


def test_a_claim_on_a_term_leaves_its_rules_unknown(files):
    result = json.loads(files[1]('[covers]\nloan-limit = ["Loan", "dueDate", "lentTo"]\n', "--json").stdout)
    assert result["claimed_terms"] == {n: ["loans/loan-limit"] for n in ("Loan", "dueDate", "lentTo")}
    assert result["claimed_rules"] == {}
    assert result["no_known_control"] == {SPARQL: [LINES[0]], PLAIN: [LINES[1]]}
    assert result["controls_with_no_claim"] == ["loans/late"]


def test_a_rule_is_claimed_only_by_its_identifier(files):
    result = json.loads(files[1](f'[covers]\nloan-limit = ["{SPARQL}"]\nlate = ["{PLAIN}"]\n',
                                 "--json").stdout)
    assert result["claimed_rules"] == {SPARQL: ["loans/loan-limit"], PLAIN: ["loans/late"]}
    assert result["no_known_control"] == {}


@pytest.mark.parametrize("covers, says", [
    ('[covers]\nloan-limit = ["Laon"]\n', "Laon is not in"),
    ('[covers]\nloan-limit = ["query:ffffffffffff"]\n', "query:ffffffffffff is not in"),
    ('[covers]\nnot-a-rule = ["Loan"]\n', "rules the pack does not have: not-a-rule"),
    ('[covers]\nloan-limit = "Loan"\n', "a list of names"),
    ('[covers]\nloan-limit = []\n', "a list of names"),
])
def test_a_claim_that_does_not_fit_stops_the_report(files, covers, says):
    result = files[1](covers)
    assert result.returncode != 0 and says in result.stderr and not result.stdout


def test_rules_enforced_in_code_are_claimed_from_their_own_file(files):
    (files[0] / "engine.toml").write_text(f'[covers]\n"authority.revoke" = ["{SPARQL}"]\n')
    result = json.loads(files[1]("", "--json", "--engine", str(files[0] / "engine.toml")).stdout)
    assert result["claimed_rules"] == {SPARQL: ["engine/authority.revoke"]}


def test_the_printed_report_says_what_a_claim_is_worth(files):
    text = files[1]('[covers]\nloan-limit = ["Loan"]\n').stdout
    assert "Terms with a claimed control: 1 of 4" in text
    assert "Rules with no known control: 2, 1 of them SPARQL rules" in text
    assert f"{SPARQL}  LoanShape: No loan past its limit." in text
    assert "not proof" in text


def test_two_shapes_with_one_query_need_two_claims():
    assert SPARQL.startswith("query:")
    assert coverage.constraint_id(LINES[0].replace("LoanShape", "GiftShape")) != SPARQL


def test_a_changed_rule_gets_another_identifier():
    assert coverage.constraint_id(LINES[1]) != coverage.constraint_id(LINES[1] + "s")


@pytest.mark.parametrize("name", ["kognita-agov-ontology", "kognita-pwm-full-ontology"])
def test_every_left_out_rule_of_the_published_packs_has_its_own_identifier(name):
    lines = json.loads((ROOT / "tools" / "not_carried.json").read_text())[name]
    assert len({coverage.constraint_id(line) for line in lines}) == len(set(lines))


def test_a_rule_in_an_indented_list_is_found(files):
    (files[0] / "loans" / "policy" / "more.yaml").write_text("freshness: {}\nrules:\n  - id: in-a-list\n    regime: X\n")
    result = json.loads(files[1]('[covers]\nin-a-list = ["Loan"]\n', "--json").stdout)
    assert result["claimed_terms"] == {"Loan": ["loans/in-a-list"]}


def test_an_id_inside_a_block_scalar_is_not_a_rule(files):
    (files[0] / "loans" / "policy" / "late.yaml").write_text(
        "id: late\ndescription: |\n  id: phantom\n  still indented\nseverity: high\n")
    result = files[1]('[covers]\nphantom = ["Loan"]\n')
    assert result.returncode != 0 and "rules the pack does not have: phantom" in result.stderr
    result = json.loads(files[1]('[covers]\nlate = ["Loan"]\n', "--json").stdout)
    assert result["claimed_terms"] == {"Loan": ["loans/late"]}


def test_external_inventory(files):
    root, run = files
    sidecar = root / "claims.toml"
    args = ("--control-covers", str(sidecar), "--json")
    header = 'name = "loans"\nontology = "kognita-library-ontology"\n[covers]\n'
    entries = 'late = ["Loan"]\nloan-limit = ["Member"]\n'
    sidecar.write_text(header + entries)
    result = json.loads(run("", *args).stdout)
    assert result["claimed_terms"] == {"Loan": ["loans/late"], "Member": ["loans/loan-limit"]}
    assert len(result["no_known_control"]) == 2
    assert "conflicting claims" in run('[covers]\nlate = ["Member"]', *args).stderr
    for bad in (header + 'late = ["Loan"]', header + entries + 'extra = ["Loan"]',
                header.replace("loans", "other") + entries, header.replace("library", "other") + entries):
        sidecar.write_text(bad)
        assert run("", *args).returncode != 0


def test_banking_inventory_against_ontology():
    path = ROOT / "controls/private-banking.toml"
    data = coverage.tomllib.loads(path.read_text())
    pack = json.loads((ROOT / "src/kognita_ontologies/packs/kognita-pwm-full-ontology.json").read_text())
    assert data["ontology"] == pack["name"]
    assert len(data["covers"]) == 16
    terms = set().union(*coverage.checked(data["covers"], path).values())
    assert len(terms) == 32
    assert terms <= coverage.terms_of(pack)


def test_shipped_banking_coverage():
    """Exercise the public reporting command against an independent controls checkout."""
    import os

    source = os.getenv("KOGNITA_CONTROLS_ROOT")
    if not source:
        pytest.skip("set KOGNITA_CONTROLS_ROOT to the Kognita controls checkout")
    checkout = Path(source)
    controls = checkout / "src/kognita/packs/data/private-banking"
    mapping = checkout / "docs/ontology/pwm/mapping/kognita-pwm-map.json"
    sidecar = ROOT / "controls/private-banking.toml"
    name = "kognita-pwm-full-ontology"
    pack = json.loads((ROOT / f"src/kognita_ontologies/packs/{name}.json").read_text())
    terms = coverage.terms_of(pack)
    inventory = coverage.claims_of(controls)
    declared = coverage.apply_external(sidecar, name, inventory)
    mapped = {key: set(values) for key, values in coverage.claims_of_map(mapping).items()
              if key.startswith("private-banking/")}
    assert mapped.keys() == inventory.keys()
    assert {key: set(values) for key, values in declared.items()} == {
        key: values & terms for key, values in mapped.items()}
    result = subprocess.run([sys.executable, str(ROOT / "tools/coverage.py"), "--ontology", name,
                             "--controls", str(controls), "--control-covers", str(sidecar), "--json"],
                            check=True, text=True, capture_output=True)
    report = json.loads(result.stdout)
    assert not report["controls_with_no_claim"]
    assert not report["claimed_rules"]
    assert len(report["no_known_control"]) == 868


def test_unclaimed_terms_are_listed_in_both_formats(files):
    covers = '[covers]\nloan-limit = ["Member"]\n'
    assert json.loads(files[1](covers, "--json").stdout)["unclaimed_terms"] == ["Loan", "dueDate", "lentTo"]
    assert "Terms without a claimed control: 3\n  Loan\n  dueDate\n  lentTo" in files[1](covers).stdout
