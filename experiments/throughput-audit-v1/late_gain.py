"""Descriptive addendum: does the best-by-validation node found after hour 6 also score better on test?

For each of the 15 author runs, take the best-by-validation valid node whose result was available
at hour 6 and at the end of the run. When both nodes are among the validation top 5 downloaded by
experiments/final-ensemble-author-runs-v1/collect.py, score them on the private split with the
independent metric formulas of that experiment's replay.py.
"""
import argparse
import gzip
import hashlib
import importlib.util
import json
import math
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
spec = importlib.util.spec_from_file_location("replay", ROOT / "experiments/final-ensemble-author-runs-v1/replay.py")
rp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rp)
CUTOFF_HOURS = 6.0


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("cache", type=Path, help="cache written by final-ensemble-author-runs-v1/collect.py")
    ap.add_argument("out", type=Path)
    args = ap.parse_args()
    cache = args.cache
    sel = json.loads((cache / "selection.json").read_text())
    manifest = {(m["run"], m["file"]): m for m in
                json.loads((ROOT / "experiments/historical-v1/source_manifest.json").read_text())}
    answers = {}
    for task in rp.TASKS:
        data = (cache / "labels" / (task + ".csv")).read_bytes()
        assert hashlib.sha256(data).hexdigest() == sel["labels"][task]["sha256"]
        answers[task] = pd.read_csv(cache / "labels" / (task + ".csv"))
    rows = []
    for run in sel["runs"]:
        task, name = run["task"], run["run"]
        raw = gzip.decompress((ROOT / "data/historical/source_records" / name / "journal.json.gz").read_bytes())
        assert hashlib.sha256(raw).hexdigest() == manifest[name, "journal.json"]["sha256"]
        nodes = json.loads(raw)["nodes"]
        order = {n["id"]: i for i, n in enumerate(nodes)}
        start = min(n["ctime"] for n in nodes)
        valid = [n for n in nodes if n["is_buggy"] is False and not n["is_skipped"] and n["exec_time"] is not None
                 and n["metric"]["value"] is not None and math.isfinite(n["metric"]["value"])]
        sign = -1 if rp.HIGHER[task] else 1

        def best_by(hours):
            done = [n for n in valid if (n["ctime"] + n["exec_time"] - start) / 3600 <= hours]
            return min(done, key=lambda n: (sign * n["metric"]["value"], order[n["id"]])) if done else None

        have = {e["id"]: e for e in run["ranked"] if e["problem"] is None}

        def test(node):
            if node is None or node["id"] not in have:
                return None
            frame = rp.frame_of(rp.read_verified(cache, have[node["id"]]), task)
            return float(rp.independent(task, frame.loc[answers[task][rp.id_col(task)]].reset_index(), answers[task]))

        early, final = best_by(CUTOFF_HOURS), best_by(float("inf"))
        early_test, final_test = test(early), test(final)
        if early is not None and early["id"] == final["id"]:
            outcome = "no new best after cutoff"
        elif early_test is None or final_test is None:
            outcome = "unknown (node outside downloaded top 5)"
        else:
            outcome = "test better" if sign * (final_test - early_test) < 0 else "test worse"
        found = (final["ctime"] + final["exec_time"] - start) / 3600
        rows.append(dict(run=name, task=task, final_best_found_hours=found,
                         validation_at_cutoff=None if early is None else early["metric"]["value"],
                         validation_final=final["metric"]["value"],
                         test_at_cutoff=early_test, test_final=final_test, outcome=outcome))
    args.out.write_text(json.dumps(dict(cutoff_hours=CUTOFF_HOURS, runs=rows), indent=1))
    for r in rows:
        print(f"{r['task'][:12]:12s} {r['run'].split('_')[1][:8]} best found {r['final_best_found_hours']:5.2f}h  {r['outcome']}")


if __name__ == "__main__":
    main()
