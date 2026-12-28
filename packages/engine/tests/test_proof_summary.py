"""Every proof has its line in the CI summary and in status.json.

Both are written from proofs/summary.py, which names each proof by hand: in 1.1.8
the new `mcpaccess` proof ran in CI and was missing from both.
"""
import sys
from pathlib import Path

PROOFS = Path(__file__).resolve().parents[3] / "proofs"
sys.path.insert(0, str(PROOFS))

import run_proofs  # noqa: E402
import summary  # noqa: E402


def test_every_proof_has_a_summary_line():
    results = {name: {"ok": True} for name in run_proofs.ORDER}
    assert sorted(row[0] for row in summary.rows(results, {})) == sorted(run_proofs.ORDER)
