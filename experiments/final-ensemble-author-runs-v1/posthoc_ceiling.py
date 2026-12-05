"""Post-hoc, in-sample ceiling for guarded final ensembles on the same 15 author runs (not a test).

Guard: average the first k format-valid nodes in validation order whose validation error
(1 - AUC for AUC tasks) is at most tau times the best node's; the best node is always kept.
Also reports an unimplementable oracle: the best single node among the validation top 5.
Reuses the verified loaders and the independent metric formulas of replay.py.
"""
import argparse
import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("replay", HERE / "replay.py")
rp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rp)
KS = (2, 3, 5)
TAUS = (1.02, 1.05, 1.1, 1.2, 1.3, 1.5, 2.0, 3.0, None)  # None = no guard


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("cache", type=Path)
    ap.add_argument("out", type=Path)
    args = ap.parse_args()
    cache = args.cache
    sel = json.loads((cache / "selection.json").read_text())
    answers, boards = {}, {}
    for task in rp.TASKS:
        data = (cache / "labels" / (task + ".csv")).read_bytes()
        assert rp.sha256(data) == sel["labels"][task]["sha256"]
        answers[task] = pd.read_csv(cache / "labels" / (task + ".csv"))
        board = pd.read_csv(cache / "leaderboards" / (task + "-leaderboard.csv"))
        boards[task] = board[next(c for c in board if c.lower() == "score")].dropna().to_numpy(dtype=float)

    def beat_ratio(task, score):
        rounded, scores = round(score, 5), boards[task]
        return float(np.sum(scores < rounded if rp.HIGHER[task] else scores > rounded)) / len(scores)

    def score(task, values, ref):
        col = rp.id_col(task)
        frame = pd.DataFrame(values, index=ref.index, columns=ref.columns)
        return float(rp.independent(task, frame.loc[answers[task][col]].reset_index(), answers[task]))

    runs = []
    for run in sel["runs"]:
        task = run["task"]
        ref = rp.frame_of(rp.read_verified(cache, run["final"]), task)
        valid = [e for e in run["ranked"] if e["problem"] is None][:5]
        values = [rp.frame_of(rp.read_verified(cache, e), task).loc[ref.index, ref.columns].to_numpy(dtype=float)
                  for e in valid]
        errors = [1 - e["validation"] if rp.HIGHER[task] else e["validation"] for e in valid]
        original = score(task, ref.to_numpy(dtype=float), ref)
        runs.append(dict(run=run["run"], task=task, ref=ref, values=values, errors=errors, original=original,
                         original_beat_ratio=beat_ratio(task, original),
                         singles=[score(task, v, ref) for v in values]))

    def better(task, new, old):
        return new > old if rp.HIGHER[task] else new < old

    def summarize(scores):
        per_task, improved, worse = {}, 0, 0
        for r, s in zip(runs, scores):
            per_task.setdefault(r["task"], []).append(beat_ratio(r["task"], s) - r["original_beat_ratio"])
            improved += better(r["task"], s, r["original"])
            worse += better(r["task"], r["original"], s)
        return dict(task_macro_beat_ratio_delta=float(np.mean([np.mean(v) for v in per_task.values()])),
                    per_task={t: float(np.mean(v)) for t, v in per_task.items()},
                    runs_improved=improved, runs_worse=worse)

    grid = []
    for k in KS:
        for tau in TAUS:
            scores = []
            for r in runs:
                keep = [i for i in range(min(k, len(r["values"])))
                        if i == 0 or tau is None or (r["errors"][0] > 0 and r["errors"][i] <= tau * r["errors"][0])]
                scores.append(score(r["task"], np.mean([r["values"][i] for i in keep], axis=0), r["ref"]))
            grid.append(dict(k=k, tau=tau, **summarize(scores)))
    oracle = summarize([max(r["singles"]) if rp.HIGHER[r["task"]] else min(r["singles"]) for r in runs])
    guarded = [g for g in grid if g["tau"] is not None]
    result = dict(note="post hoc, in-sample; not a test", grid=grid,
                  best_guarded=max(guarded, key=lambda g: g["task_macro_beat_ratio_delta"]),
                  oracle_best_single_of_top5=oracle,
                  original_beat_ratio={t: [r["original_beat_ratio"] for r in runs if r["task"] == t] for t in rp.TASKS})
    args.out.write_text(json.dumps(result, indent=1))
    print(json.dumps(dict(best_guarded=result["best_guarded"], oracle=oracle), indent=1))


if __name__ == "__main__":
    main()
