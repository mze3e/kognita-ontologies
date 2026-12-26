# Proposal: domain packages for Kognita and Kognos

**Status:** proposed, nothing built. Written against Kognita `7a233d4` and Kognos `4a1ed36`.

## Summary

Installing one package should let both tools find a domain, such as agent governance or private wealth. This proposal recommends:

1. **One package, two parts per domain.** An ontology pack tells Kognos what the records are. A control pack tells Kognita what to refuse, escalate or send for approval.
2. **Installing only makes a domain available.** A named person activates it, against an exact content hash.
3. **Fix how Kognita combines packs first.** Today, loading a second pack can weaken the first (see below).
4. **Make both tools work for any regulated industry**, and prove it with a small healthcare domain before claiming it.

## How it would work

```sh
pip install kognita-ontologies                 # both tools can now find the packs; no behaviour changes
kognita packs show <pack>                      # version, hash, rules, facts it needs
kognita packs load <pack> --expect <sha256> --by <person>
```

`--expect` and `--by` are new on `load`. Kognos gets a matching step that records the chosen ontology pack and its hash in the vault.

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
| A denylist passes when its fact is missing | If the location is unknown, the blocked-locations rule passes. | A pack declares the facts it needs. A missing fact escalates. |
| `packs load` needs no hash and records no person | The evidence names the command, not who ran it. | Require `--expect` and `--by` for installed packs. |

A new rule on its own can only make decisions stricter, because DENY outranks everything and no rule can grant permission. The danger is **replacing or removing** a rule, which is why the first two rows matter most.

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
- **Facts stay with the deployment.** A pack says it needs `within_mandate`. It cannot say where a bank stores it.

## Seeing which rules have no control

The converter already lists what an ontology pack cannot check. The full PWM pack leaves out 75 SPARQL rules, many of them about approvals, delegation and expiry. `[covers]` allows a report with three groups:

- terms with a Kognita rule acting on them
- rules Kognita enforces in its own code, such as revocation and autonomy limits
- rules with no known control

`[covers]` is a claim by the pack's author, not proof, so the report must say "claimed". The pack's test scenarios are the evidence. Kognita's PWM mapping already links 16 private-banking rules to PWM terms, so that is the starting point.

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

These become settings that a pack supplies, moved one at a time, with private banking as the first pack and no change to its decisions. **Moving a check into a pack must not make it optional.** A use case names the domain it needs, and Kognita refuses its requests while that domain's pack is not active.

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

The source ontology is still to be chosen, on license and on whether it includes SHACL or similar rules.

## Packaging

`pip install kognita-ontologies[agov]` can only add other packages. It cannot select files inside one. Start with a single package and no extras. When there are enough domains to justify splitting, make `kognita-ontologies` an umbrella over one package per domain, and those extras will then work. Pack names stay the same, so nobody has to reactivate.

Other authors can publish packages in the same format. Installing any package can run its code, so install only from sources you trust. The pinned hash covers the pack's data, not the package's code.

## Steps

Each is a separate reviewed change. Releases stay with the owner.

1. **Kognita:** rules belong to their pack, name clashes stop the load, and dropped rules are shown.
2. **Converter:** accept any OWL or SHACL source, tested on a public ontology that is not about banking.
3. **Kognos:** accept other pack names, reject duplicates, and pin the ontology pack in the vault.
4. **Kognita:** pack scope and declared facts.
5. **Kognita:** find installed packs, and require a hash and a named person to load them.
6. **Kognita:** move the banking ideas out of the engine, one at a time.
7. **This repository:** add the private-banking control pack with `[covers]`, and the coverage report.
8. **Healthcare proof:** a small ontology pack and control pack.

Step 1 is worth doing even if the rest is not approved.

## Decisions needed

1. **Does activation need one person or two?** Recommended: one to activate a new pack, and two when an update removes or replaces a rule.
2. **What sets a pack's scope?** Recommended: the registered use case. The purpose on a request is supplied by the caller, so an agent could avoid a pack by naming a different purpose. A use case with no declared domain should get every active pack, so a gap makes decisions stricter.
3. **Where does the private-banking pack live?** Recommended: keep the copy in Kognita until this package is released, then move it once. Two live copies would drift apart.
4. **Should there be an agent governance control pack?** Recommended: not yet. Kognita already enforces much of that domain in code, so run the coverage report first and write rules only for real gaps.
