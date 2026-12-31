import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_preview_projects_only_declared_data(tmp_path):
    checkout = os.getenv("KOGNITA_CONTROLS_ROOT")
    if not checkout:
        pytest.skip("requires the pinned public Kognita controls")
    plan = tomllib.loads((ROOT / "controls/private-banking-preview.toml").read_text())
    source = Path(checkout) / "src/kognita/packs/data/private-banking"
    target = tmp_path / "preview"
    command = [sys.executable, str(ROOT / "tools/stage_banking.py"), checkout, str(target)]
    summary = json.loads(subprocess.check_output(command))
    assert len(summary["preview"]) == 10 and len(summary["deferred"]) == 6
    meta = tomllib.loads((target / "pack.toml").read_text())
    assert set(meta["covers"]) == set(summary["preview"])
    assert meta["facts"] == plan["facts"]
    assert not {"clients", "products"} & meta.keys()
    assert len(meta["files"]) == 20
    for path in meta["files"]:
        assert (target / path).read_bytes() == (source / path).read_bytes()
    assert subprocess.run(command, capture_output=True).returncode != 0
