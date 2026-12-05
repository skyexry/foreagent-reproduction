"""Score original final submissions against validation top-k ensembles on 15 author ForeAgent runs.

Reads the cache written by collect.py (selection fixed before scoring), re-verifies every input,
grades each arm with the frozen MLE-bench grader plus an independent formula, and maps scores to
Beat Ratio on the fixed Kaggle leaderboards.
"""
import argparse
import hashlib
import importlib
import io
import json
import platform
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import scipy
import sklearn
from scipy.stats import binomtest, rankdata

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BENCH = ROOT / "phase1-reproduction/code/author/mle-bench"
sys.path.insert(0, str(BENCH))

CACTUS, HIST = "aerial-cactus-identification", "histopathologic-cancer-detection"
STANFORD, STATOIL = "stanford-covid-vaccine", "statoil-iceberg-classifier-challenge"
VENT = "ventilator-pressure-prediction"
TASKS = [CACTUS, HIST, STANFORD, STATOIL, VENT]
HIGHER = {CACTUS: True, HIST: True, STANFORD: False, STATOIL: False, VENT: False}
TARGET = {CACTUS: "has_cactus", HIST: "label", STATOIL: "is_iceberg", VENT: "pressure"}
PRIMARY = "k3"
ARMS = ["k1", "k2", "k3", "k5", "median3", "rank3"]


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def id_col(task):
    return "id_seqpos" if task == STANFORD else "id"


def read_verified(cache, meta):
    data = (cache / meta["file"]).read_bytes()
    assert len(data) == meta["bytes"] and sha256(data) == meta["sha256"], meta["file"]
    return data


def frame_of(data, task):
    return pd.read_csv(io.BytesIO(data)).set_index(id_col(task), verify_integrity=True)


def build_arms(task, ref, frames):
    values = [f.loc[ref.index, ref.columns].to_numpy(dtype=float) for f in frames]
    wrap = lambda arr: pd.DataFrame(arr, index=ref.index, columns=ref.columns)
    arms = {"original": wrap(ref.to_numpy(dtype=float))}
    for k in (1, 2, 3, 5):
        arms[f"k{k}"] = wrap(np.mean(values[:k], axis=0))
    if task == VENT:
        arms["median3"] = wrap(np.median(values[:3], axis=0))
    if task in (CACTUS, HIST):
        ranks = [np.column_stack([rankdata(v[:, j]) / len(v) for j in range(v.shape[1])]) for v in values[:3]]
        arms["rank3"] = wrap(np.mean(ranks, axis=0))
    used = {arm: min(int(arm[-1]), len(values)) for arm in arms if arm != "original"}
    return arms, used


def independent(task, sub, answers):
    if task in (CACTUS, HIST):
        y = answers[TARGET[task]].to_numpy().astype(int)
        pos = y.sum()
        ranks = rankdata(sub[TARGET[task]].to_numpy())
        return (ranks[y == 1].sum() - pos * (pos + 1) / 2) / (pos * (len(y) - pos))
    if task == STANFORD:
        cols = ["reactivity", "deg_Mg_pH10", "deg_Mg_50C"]
        keep = answers["keep"].to_numpy().astype(bool)
        delta = (sub[cols].to_numpy() - answers[cols].to_numpy())[keep]
        return np.sqrt(np.mean(delta**2, axis=0)).mean()
    if task == STATOIL:
        y = answers["is_iceberg"].to_numpy().astype(int)
        p = sub["is_iceberg"].to_numpy(dtype=float)
        eps = np.finfo(p.dtype).eps
        proba = np.clip(np.column_stack([1 - p, p]), eps, 1 - eps)
        return -np.mean(np.log(proba[np.arange(len(y)), y]))
    keep = answers["u_out"].to_numpy() == 0
    return np.abs(sub["pressure"].to_numpy()[keep] - answers["pressure"].to_numpy()[keep]).mean()


def better(task, new, old):
    return new > old if HIGHER[task] else new < old


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("cache", type=Path)
    ap.add_argument("out", type=Path)
    args = ap.parse_args()
    cache = args.cache
    sel = json.loads((cache / "selection.json").read_text())
    known = json.loads((ROOT / "experiments/paired-prediction-audit/label_members.json").read_text())

    answers_of, board_of = {}, {}
    for task in TASKS:
        spec = sel["labels"][task]
        data = (cache / "labels" / (task + ".csv")).read_bytes()
        assert sha256(data) == spec["sha256"]
        if task in known:
            assert spec["sha256"] == known[task]["sha256"], task
        else:
            assert spec["crc32"] == "396f545d" and spec["md5"] == "949d1acc553f3a04b89262f6e24e9fc7"
        answers_of[task] = pd.read_csv(io.BytesIO(data))
        lb = (cache / "leaderboards" / (task + "-leaderboard.csv")).read_bytes()
        pointer = (BENCH / "mlebench/competitions" / task / "leaderboard.csv").read_text()
        assert "oid sha256:" + sha256(lb) in pointer, task
        board = pd.read_csv(io.BytesIO(lb))
        board_of[task] = board[next(c for c in board if c.lower() == "score")].dropna().to_numpy(dtype=float)

    runs = []
    for run in sel["runs"]:
        task = run["task"]
        assert run["maximize"] == HIGHER[task], run["run"]
        ref = frame_of(read_verified(cache, run["final"]), task)
        valid = [e for e in run["ranked"] if e["problem"] is None]
        assert valid, run["run"]
        frames = [frame_of(read_verified(cache, e), task) for e in valid[:5]]
        arms, used = build_arms(task, ref, frames)
        answers = answers_of[task]
        col = id_col(task)
        assert answers[col].is_unique and set(answers[col]) == set(ref.index), run["run"]
        grade = importlib.import_module("mlebench.competitions." + task + ".grade").grade
        scored = {}
        for arm, frame in arms.items():
            sub = frame.loc[answers[col]].reset_index()
            score = float(grade(sub, answers.copy()))
            check = float(independent(task, sub, answers))
            assert abs(score - check) <= 1e-9, (run["run"], arm, score, check)
            rounded = round(score, 5)
            scores = board_of[task]
            beaten = int(np.sum(scores < rounded if HIGHER[task] else scores > rounded))
            scored[arm] = dict(score=score, independent=check, rounded=rounded, beaten=beaten,
                               teams=len(scores), beat_ratio=beaten / len(scores), nodes_used=used.get(arm))
        author = None
        if "eval_output.json" in run["extras"]:
            report = json.loads(read_verified(cache, run["extras"]["eval_output.json"]))
            author = {key: report.get(key) for key in ("score", "beat_ratio", "valid_submission")}
            original = scored["original"]
            author["score_matches_rounded"] = author["score"] is not None and abs(author["score"] - original["rounded"]) <= 1e-9
            author["beat_ratio_matches"] = author["beat_ratio"] is not None and abs(author["beat_ratio"] - original["beat_ratio"]) <= 1e-12
        runs.append(dict(
            run=run["run"], task=task, eligible=run["eligible"],
            format_excluded=[(e["id"], e["problem"]) for e in run["ranked"] if e["problem"]],
            nodes=[(e["id"], e["validation"]) for e in valid[:5]],
            final_is_top1=valid[0]["same_as_final"],
            author_report=author,
            arms=scored,
        ))

    per_task, summary = {}, {}
    for arm in ARMS:
        rows = [r for r in runs if arm in r["arms"]]
        if not rows:
            continue
        tasks = sorted({r["task"] for r in rows})
        task_rows = {}
        for task in tasks:
            sub = [r for r in rows if r["task"] == task]
            task_rows[task] = dict(
                mean_beat_ratio_delta=float(np.mean([r["arms"][arm]["beat_ratio"] - r["arms"]["original"]["beat_ratio"] for r in sub])),
                runs_improved=sum(better(task, r["arms"][arm]["score"], r["arms"]["original"]["score"]) for r in sub),
                runs_worse=sum(better(task, r["arms"]["original"]["score"], r["arms"][arm]["score"]) for r in sub),
                runs=len(sub),
            )
        improved = sum(better(r["task"], r["arms"][arm]["score"], r["arms"]["original"]["score"]) for r in rows)
        worse = sum(better(r["task"], r["arms"]["original"]["score"], r["arms"][arm]["score"]) for r in rows)
        per_task[arm] = task_rows
        summary[arm] = dict(
            tasks=len(tasks),
            task_macro_beat_ratio_delta=float(np.mean([v["mean_beat_ratio_delta"] for v in task_rows.values()])),
            runs_improved=improved, runs_worse=worse, runs_tied=len(rows) - improved - worse,
            sign_test_p=float(binomtest(improved, improved + worse, 0.5).pvalue) if improved + worse else None,
        )
    primary = summary[PRIMARY]
    passed = primary["task_macro_beat_ratio_delta"] > 0 and all(v["runs_worse"] < 2 for v in per_task[PRIMARY].values())
    result = dict(
        experiment="final-ensemble-author-runs-v1", revision=sel["revision"], primary_arm=PRIMARY,
        primary_task_macro_beat_ratio_delta=primary["task_macro_beat_ratio_delta"], advance_to_c3=passed,
        summary=summary, per_task=per_task, runs=runs,
        labels=sel["labels"], leaderboards=sel["leaderboards"],
        environment=dict(python=platform.python_version(), numpy=np.__version__, pandas=pd.__version__,
                         sklearn=sklearn.__version__, scipy=scipy.__version__),
    )
    args.out.write_text(json.dumps(result, indent=1))
    print(json.dumps(dict(primary=primary, advance_to_c3=passed, summary=summary), indent=1))


if __name__ == "__main__":
    main()
