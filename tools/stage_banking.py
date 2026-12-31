"""Rehearse private-banking relocation from a public Kognita checkout, offline."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import tomllib

ROOT = Path(__file__).resolve().parents[1]


def stage(checkout, destination):
    controls = ROOT / "controls"
    plan = tomllib.loads((controls / "private-banking-preview.toml").read_text())
    claims = tomllib.loads((controls / "private-banking.toml").read_text())
    source = checkout / "src/kognita/packs/data/private-banking"
    meta = tomllib.loads((source / "pack.toml").read_text())
    selected = set(plan["inputs"])
    deferred = set(plan["deferred"])
    inventory = set(claims["covers"])
    if not meta["name"] == plan["source"] == claims["name"]:
        raise ValueError("Review the source pack name")
    if selected & deferred or selected | deferred != inventory:
        raise ValueError("Account for each control exactly once")
    if set(plan["inputs"].values()) != set(plan["facts"]):
        raise ValueError("Declare every fixture input")
    files = {f"policy/{rule}{suffix}" for rule in inventory
             for suffix in (".yaml", ".scenarios.yaml")}
    actual = {p.relative_to(source).as_posix() for p in (source / "policy").rglob("*") if p.is_file()}
    if sorted(files) != sorted(meta["files"]) or actual != files:
        raise ValueError("Reconcile the preview with the shipped file inventory")
    if destination.exists():
        raise FileExistsError(destination)
    with TemporaryDirectory(dir=destination.parent) as temp:
        output = Path(temp) / "preview"
        (output / "policy").mkdir(parents=True)
        paths = []
        for rule in sorted(selected):
            for suffix in (".yaml", ".scenarios.yaml"):
                name = f"policy/{rule}{suffix}"
                (output / name).write_bytes((source / name).read_bytes())
                paths.append(name)
        manifest = dict(name=meta["name"] + "-preview", version=meta["version"],
                        purposes=meta["purposes"], ontology=claims["ontology"], files=paths)
        lines = [f"{k} = {json.dumps(v)}" for k, v in manifest.items()]
        for heading, entries in (("facts", plan["facts"]), ("covers", claims["covers"])):
            lines.append(f"\n[{heading}]")
            for key in sorted(entries):
                if heading == "facts" or key in selected:
                    lines.append(f"{key} = {json.dumps(entries[key])}")
        (output / "pack.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
        output.rename(destination)
    return {"preview": sorted(selected), "deferred": sorted(deferred)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("destination", type=Path)
    options = parser.parse_args()
    print(json.dumps(stage(options.checkout, options.destination), indent=2))
