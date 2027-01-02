# Proposal: domain packages for Kognita and Kognos

**Status:** direction agreed, nothing in this document is built here yet. Written against Kognita `7a233d4` and Kognos `4a1ed36`.

## Summary

Installing one package should let both tools find a domain, such as agent governance or private wealth. This proposal recommends:

1. **One package, two parts per domain.** An ontology pack tells Kognos what the records are. A control pack tells Kognita what to refuse, escalate or send for approval.
2. **Installing only makes a domain available.** Authenticated people activate it, against an exact content hash.
3. **Fix how Kognita combines packs first.** Today, loading a second pack can weaken the first (see below).
4. **Make both tools work for any regulated industry**, and prove it with a small healthcare domain before claiming it.

## How it would work

```sh
pip install kognita-ontologies                 # both tools can now find the packs; no behaviour changes
kognita packs show <pack>                      # version, hash, rules, facts it needs
kognita packs load <pack> --expect <sha256> --by <person>
```

`--expect` and `--by` are new on `load`. The hash is Kognita's existing `content_hash`, which covers `pack.toml` as well as the policy files, computed over the same bytes that are loaded and recorded in evidence. (The `source_hash` recorded today does not cover `pack.toml`.) `--by` must be an authenticated person: a typed name is not enough, because anyone with a shell, including an agent, could type one. How to authenticate is decision 5.

**The rule applies to every path that writes policy,** or it is not a control. That includes `kognita policy load`, `packs load --overlay` and `serve --pack`. Today, `policy load` of a directory closes every rule outside it, and an overlay can replace any of a pack's rules while the output still names the original pack. The MCP proxy is different: its `policy_pack` setting names the operator's own Python code, which supplies facts and can decide that a rule does not apply. That code is trusted, but it must not be able to skip a rule from an activated pack. Turning a pack off needs at least the approval that removing its rules needs.

Kognos gets a matching step that records the chosen ontology pack and its hash in the vault.

Kognita and Kognos still do not depend on each other. Each reads only its own part, and either works alone.

## Why installing must not activate

`pip install --upgrade` is routine, often automatic, and names no approver. If it activated a pack, it could change what agents may do with nobody deciding that.

Part of this risk exists today:

- **Kognita** copies rules into its database when a pack is loaded, so an upgrade alone changes nothing. But `kognita serve --pack` loads the pack again at every start, so the next restart would pick up new rules.
- **Kognos** reads an installed pack each time it validates, so an upgrade changes validation immediately.

With a pinned hash, both would refuse a changed pack until someone activates the new version.

## What must be fixed in Kognita first

These are current behaviours, not consequences of this proposal. The six packs that ship today have no clashing rule names, so loading them does not trigger the first one.

| Today | Effect | Proposed change |
|---|---|---|
| Rule names are shared by all packs | A second pack with a rule named `mandate` replaced the private-banking `mandate` rule. The load succeeded, and evidence recorded only "modified". | A rule belongs to its pack. A name clash stops the load. |
| Loading a new version keeps rules that it dropped | Old rules stay in force and nobody is told. | Show removed rules, and close them only as part of the approved activation. |
| Every loaded rule applies to every request | The private-banking `mandate` rule would refuse an unrelated payment, because the payment has no mandate. | Each pack declares its scope (see decision 2). |
| A denylist passes when its fact is missing | If the location is unknown, the blocked-locations rule passes. | A pack declares the facts it needs. A missing fact escalates where the rule would pass today. Rules that already refuse still refuse. |
| `packs load` needs no hash and records no person | The evidence names the command, not who ran it. | Require `--expect` and an authenticated person on every path that writes policy, wherever the pack came from. |
| Adding a rule can switch off a safe default | Unverified and blocked claims reach nobody by default. Once any content policy sets `validator_audiences`, that rule's list replaces the default, and could let them reach a client. | A pack's list may only narrow the built-in one. |
| Client communication is refused when a rule it needs is missing: always for a content policy, from discussion level up for a jurisdiction rule, and when a disclosure trigger is present for a disclosure rule | Adding a permissive rule removes the refusal. | The same principle: a rule's presence is not enough, and activation shows what it changes. |

So **a new pack can loosen decisions, not only tighten them**, even with new rule names. DENY outranks every other result, but some engine code behaves differently once a rule exists. Activation must therefore show the effect of added rules as well as replaced and removed ones.

## Control pack format

Keep Kognita's existing format: a `pack.toml`, policy files and test scenarios. Add three things to `pack.toml`, which the content hash already covers:

```toml
name = "private-banking"
version = "1.0.0"
purposes = ["CLIENT_DISCUSSION"]
files = ["policy/mandate.yaml", "policy/mandate.scenarios.yaml"]

ontology = "kognita-pwm-full-ontology"

[facts]                       # what the rules read; the deployment supplies the values
within_mandate = "boolean"

[covers]                      # rule -> ontology terms it acts on
mandate = ["Mandate", "InvestmentRestriction"]
```

- **Data only.** A pack contains no code. If it uses a rule type Kognita does not know, the load is refused, as it is today. New rule types are added to Kognita and reviewed there.
- **Finding packs.** The package registers its control packs under a new `kognita.control_packs` entry point. Kognita reads the files without importing the package.
- **Facts stay with the deployment.** A pack says it needs `within_mandate`. It cannot say where a bank stores it, and it cannot supply the value. Today `pack.toml` accepts `[clients]` and `[products]` tables that Kognita uses as facts. Those are test data, and must be refused in an installed pack.
- **Undeclared facts stop the load.** If a rule reads a fact that `[facts]` does not list, the pack is refused.
- **Names do not collide.** Two installed packages that offer a control pack of the same name are refused, and so is a user directory that would hide an installed pack.

## Seeing which rules have no control

The converter already lists what an ontology pack cannot check. The full PWM pack leaves out 75 SPARQL rules, many of them about approvals, delegation and expiry. `[covers]` allows a report with three groups:

- terms with a Kognita rule acting on them
- rules Kognita enforces in its own code, such as revocation and autonomy limits
- rules with no known control

A term-level link cannot say which of several constraints on a shape a rule covers, so each omitted constraint needs a stable identifier of its own, and one that no rule names stays unknown. `[covers]` is a claim by the pack's author, not proof, so the report must say "claimed". The pack's test scenarios are the evidence. Kognita's PWM mapping already links 16 private-banking rules to PWM terms, so that is the starting point.

## Working for any regulated industry

Three layers, only one of which should know the industry:

| Layer | Example | Changes by industry? |
|---|---|---|
| Engine | Deny-first decisions, approvals, evidence, revocation | No |
| Control pack | Suitability must pass, or patient consent must be on record | Yes |
| Facts | Where an organization stores that consent | Yes, by organization |

An ontology does not create controls. It defines "consent"; someone who knows the regulation still writes the rule.

Some banking ideas are written into Kognita's engine today:

- Recommendations to a client need a suitability check and a relationship manager (`communication.py`).
- Audiences for claims are fixed as `rm` and `client` (`claims.py`, `verification.py`).
- Delegated authority is tied to a `client` (`authority.py`).
- Client, product, mandate and relationship-manager facts are built into the pack loader (`packs/catalog.py`), and there is a contact-frequency rule type (`rules.py`).

These become settings that a pack supplies, moved one at a time, with private banking as the first pack and no change to its decisions. **Moving a check into a pack must not make it optional.** The domain comes from the agent's registration or client configuration (see decision 2), and Kognita refuses the caller's requests while that domain's pack is not active. The engine keeps each of its own checks until an active pack that replaces **that specific check** applies to the caller. Declaring healthcare, for example, must not switch off the suitability check. No upgrade may remove a check silently.

## Importing other ontologies

OWL, RDFS, SKOS or SHACL file -> converter -> JSON pack and a list of gaps -> a person reviews -> Kognos

- **The converter stays outside Kognos.** Kognos has no dependencies, and reading OWL needs a library. Conversion also loses rules, so a person must see what was lost before the pack is used.
- **It must stop assuming PWM.** Today it expects PWM's file names, prefix and modules.
- **OWL alone gives few checks.** It describes meaning, and usually does not say which fields a record must have. SHACL does. The converter must say how many checks a pack ends up with.
- **Large ontologies need a selection**, such as chosen classes and everything they depend on.
- **Pack names:** Kognos accepts only `kognita-<name>-ontology`. Other authors need their own names.
- **Licenses:** record the source's license in the pack. Some healthcare terminologies restrict reuse, so check before publishing anything derived from one.

## Healthcare as the second domain

Chosen by the owner. It is a proof that the design is general, not a healthcare product, and not a claim of compliance with any health regulation.

Keep it small, with invented data and three controls:

1. No patient record is read without recorded consent for that purpose.
2. No clinical recommendation reaches a patient without a clinician's approval.
3. Only staff assigned to a patient can see that patient's record.

It passes if all three work with a pack and facts alone, and no healthcare word is added to Kognita's engine or to Kognos. Anything that needs engine code shows where the engine is not yet general.

The source ontology is still to be chosen, on license and on whether it includes SHACL or similar rules. Until then, `tests/fixtures/clinic` holds an invented one that copies no healthcare terminology, and `tests/test_clinic.py` converts it and checks notes with Kognos. The control packs are tested in Kognita.

## Packaging

`pip install kognita-ontologies[agov]` can only add other packages. It cannot select files inside one. Start with a single package and no extras. When there are enough domains to justify splitting, make `kognita-ontologies` an umbrella over one package per domain, and those extras will then work. Pack names stay the same, so nobody has to reactivate.

Other authors can publish packages in the same format. Installing any package can run its code, so install only from sources you trust. The pinned hash covers the pack's data, not the package's code.

## Steps

Each is a separate reviewed change. Releases stay with the owner.

1. **Kognita:** rules belong to their pack, name clashes stop the load, and dropped rules are shown.
2. **Converter:** accept any OWL or SHACL source, tested on a public ontology that is not about banking.
3. **Kognos:** accept other pack names, reject duplicates, and pin the ontology pack in the vault.
4. **Kognita:** pack scope, declared facts, and safe defaults that a pack can only narrow.
5. **Kognita:** find installed packs, and require a hash and an authenticated person on every path that writes policy.
6. **Kognita:** move the banking ideas out of the engine, one at a time.
7. **This repository:** add the private-banking control pack with `[covers]`, and the coverage report.
8. **Healthcare proof:** a small ontology pack and control pack.

Step 1 is worth doing even if the rest is not approved.

## Decisions

Agreed by the owner on 26 December 2026.

1. **Does activation need one person or two?** Decided: two, unless Kognita can show that the change only tightens decisions. An added rule can loosen them, so "new pack" is not by itself a safe case.
2. **What sets a pack's scope?** Decided: the agent's registration or its authenticated client configuration. It cannot be the purpose on the request or the use case, which Kognita looks up by that same purpose: a caller with two use cases could pick the one without the strict pack. A call by an agent gets the domains of the client configuration and of that agent, whose credential is verified. A call by a system trigger has no credential of its own, so it gets the domains of the client configuration and of every trigger on that configuration's list, whichever one it names. If any of these has no declared domain, every active pack applies. So choosing another trigger, or an identity with nothing declared, cannot drop a pack. Client-facing work is refused if no pack is active.
3. **Where does the private-banking pack live?** Decided: keep the copy in Kognita until this package is released, then move it once. Two live copies would drift apart.
4. **Should there be an agent governance control pack?** Decided: not yet. Kognita already enforces much of that domain in code, so run the coverage report first and write rules only for real gaps.
5. **How is the approver authenticated?** Kognita has no authenticated approver today. Its approval functions and breaker commands accept a typed name, so one person, or an agent with a shell, could supply both names for a two-person approval. Step 5 must add one. Decided: each approver signs the `content_hash` and the change they were shown, with a key only they hold. The alternative is an identity supplied by the host's own sign-in. Either way, the two people must differ.

### Review the shipped private-banking inventory

Run this from the ontology checkout beside Kognita.

```sh
python tools/coverage.py --ontology kognita-pwm-full-ontology \
  --controls ../kognita/src/kognita/packs/data/private-banking \
  --control-covers controls/private-banking.toml --json
```

The external file contains claims only. Kognita remains the sole source of
the live policy until the planned package release. The report checks the
pack name, exact rule inventory, ontology and compatibility with any
inline claims. A change to policy meaning still needs human review.

The initial inventory takes the private-banking entries from Kognita's
`docs/ontology/pwm/mapping/kognita-pwm-map.json` and keeps only converted
terms. Two links to `CrossBorderActivityScheme` remain outside the converted
vocabulary. The 16 controls name 32 terms. They claim no individual omitted
constraint, so all 868 omitted constraints remain without known coverage.
Use the original `--map` separately to review the wider, unfiltered mapping.

### Synchronize control changes

The coverage job uses Kognita revision `a2bdee4bd1ee36b0a5c75b53dcc9a47f2d5975df`.
Use a separate checkout from the older ontology conversion source. Run
`KOGNITA_CONTROLS_ROOT=../kognita python -m pytest -q tests/test_coverage.py`
with the proposed Kognita revision. The test compares the shipped inventory,
the PWM map projected onto converted terms and the external claims, then runs
the report CLI. When any input changes, review the mapping and uncovered
constraints together and update the pin and inventory in the same PR.

### Reviewing omitted query claims after a target change

The report lists terms without a claim under `unclaimed_terms` and keeps
unclaimed constraints in `no_known_control`. A named shape can change its
target without changing its SPARQL text. The converter now includes declared
targets and implicit class targets in the query identifier input, in stable
order. Rebuild external conversions before relying on this distinction.

The identifier format change regenerates all 143 query fingerprints across
the two built-in reports. No built-in private-banking claim cites a query.
When an external claims file uses an old `query:` identifier, review the
query and its applicable targets again before using the new identifier.
The generated ontology packs themselves are unchanged.

### Rehearse the banking move without activating it

The preview is a partial projection for offline comparison. Never register
or activate it. Kognita still ships and runs the sole complete pack. From
this checkout with the pinned public controls checkout alongside it, run

```sh
work=$(mktemp -d)
python tools/stage_banking.py ../kognita "$work/preview"
python tools/coverage.py --ontology kognita-pwm-full-ontology --controls "$work/preview" --json
```

The external plan in `controls/private-banking-preview.toml` names ten
portable rule inputs and their types. The tool copies each corresponding
policy and scenario unchanged into a fresh directory. It includes the
term claims and omits client and product tables. The host test supplies
fictional facts from `tests/fixtures/fictional-discussion.toml`. The staging
command checks all 32 original paths against the declared inventory.
It does not compute suitability or look up a customer's records.

Six rules stay outside this projection. Contact frequency needs its window
and count semantics. KYC onboarding, suitability reports and client
communication need the existing human workflows. Communication content
and AI disclosure need the existing checks at delivery. Every live rule
remains in force, including these six.

Before relocation, reproduce all sixteen rules and their scenarios against
the exact candidate package, compare ordinary decisions and citations with
the shipped pack, and prepare one coordinated consumer switch after the
package release is approved. Keep the complete original pack available for
rollback. Discarding the temporary directory ends this rehearsal. The
preview cannot serve as the release artifact.
