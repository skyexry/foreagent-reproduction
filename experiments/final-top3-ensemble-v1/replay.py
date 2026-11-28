"""Evaluate a fixed final submission rule on two completed search trajectories."""

import argparse
import hashlib
import importlib
import io
import json
import sys
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.model_selection import train_test_split

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BENCH = ROOT / "phase1-reproduction/code/author/mle-bench"
sys.path.insert(0, str(BENCH))

CACTUS = "aerial-cactus-identification"
STANFORD = "stanford-covid-vaccine"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def evaluate(task, run, args):
    higher = task == CACTUS
    id_col = "id" if higher else "id_seqpos"
    journal = json.loads((run / "logs/exp/journal.json").read_text())
    eligible = [
        n
        for n in journal["nodes"]
        if n["is_buggy"] is False
        and not n["is_skipped"]
        and n["exec_time"] is not None
        and n["metric"]["value"] is not None
        and np.isfinite(n["metric"]["value"])
    ]
    assert all(n["metric"]["maximize"] == higher for n in eligible)
    ranked = sorted(
        eligible, key=lambda n: (-1 if higher else 1) * n["metric"]["value"]
    )
    assert len(ranked) >= 3
    ws = run / "workspaces/exp"
    original = pd.read_csv(ws / "best_submission/submission.csv").set_index(
        id_col, verify_integrity=True
    )
    assert np.isfinite(original).all().all()
    preds = []
    for n in ranked[:3]:
        path = ws / "all_nodes" / ("node_" + n["id"][:8]) / "submission.csv"
        frame = pd.read_csv(path).set_index(id_col, verify_integrity=True)
        assert set(frame.index) == set(original.index) and set(frame.columns) == set(
            original.columns
        )
        frame = frame.loc[original.index, original.columns]
        assert np.isfinite(frame).all().all()
        preds.append(frame)
    assert preds[0].equals(
        original
    ), "highest-validation node differs from archived final submission"
    ensemble = sum(preds) / len(preds)

    if higher:
        with zipfile.ZipFile(args.cactus_zip) as archive:
            labels = pd.read_csv(archive.open("train.csv"))
        _, answers = train_test_split(labels, test_size=0.19, random_state=0)
        data = answers.to_csv(index=False).encode()
    else:
        data = args.stanford_labels.read_bytes()
    expected = json.loads(
        (ROOT / "experiments/paired-prediction-audit/label_members.json").read_text()
    )
    assert digest(data) == expected[task]["sha256"]
    answers = pd.read_csv(io.BytesIO(data))
    assert answers[id_col].is_unique and set(answers[id_col]) == set(original.index)
    grade = importlib.import_module("mlebench.competitions." + task + ".grade").grade
    lb = (args.leaderboards / (task + "-leaderboard.csv")).read_bytes()
    pointer = (BENCH / "mlebench/competitions" / task / "leaderboard.csv").read_text()
    assert "oid sha256:" + digest(lb) in pointer
    board = pd.read_csv(io.BytesIO(lb))
    scores = board[next(c for c in board if c.lower() == "score")].dropna().to_numpy()
    result = {}
    for arm, frame in [("original", original), ("ensemble", ensemble)]:
        submission = frame.loc[answers[id_col]].reset_index()
        score = float(grade(submission, answers.copy()))
        if higher:
            from scipy.stats import rankdata

            y = answers["has_cactus"].to_numpy()
            pos = y.sum()
            ranks = rankdata(submission["has_cactus"])
            check = (ranks[y == 1].sum() - pos * (pos + 1) / 2) / (pos * (len(y) - pos))
        else:
            cols = ["reactivity", "deg_Mg_pH10", "deg_Mg_50C"]
            mask = answers["keep"].to_numpy()
            delta = (submission[cols].to_numpy() - answers[cols].to_numpy())[mask]
            check = np.sqrt(np.mean(delta**2, axis=0)).mean()
        assert np.isclose(score, check, rtol=0, atol=1e-11)
        rounded = round(score, 5)
        beaten = int(np.sum(scores < rounded if higher else scores > rounded))
        result[arm] = dict(
            score=score,
            rounded=rounded,
            beaten=beaten,
            teams=len(scores),
            beat_ratio=beaten / len(scores),
        )
    return dict(
        task=task,
        eligible=len(eligible),
        nodes=[(n["id"], n["metric"]["value"]) for n in ranked[:3]],
        rows=len(original),
        labels_sha256=digest(data),
        leaderboard_sha256=digest(lb),
        **result
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for key in ("cactus-run", "cactus-zip", "stanford-labels", "leaderboards"):
        p.add_argument("--" + key, type=Path, required=True)
    args = p.parse_args()
    rows = [
        evaluate(CACTUS, args.cactus_run, args),
        evaluate(
            STANFORD, ROOT / "phase1-reproduction/records/stanford-autodl-v2", args
        ),
    ]
    print(
        json.dumps(
            dict(
                tasks=rows,
                macro_beat_ratio_delta=float(
                    np.mean(
                        [
                            r["ensemble"]["beat_ratio"] - r["original"]["beat_ratio"]
                            for r in rows
                        ]
                    )
                ),
            ),
            indent=2,
        )
    )
