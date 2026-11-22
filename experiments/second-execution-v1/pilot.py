"""Replay a frozen two-execution decision against independent archived grades."""

import argparse
import gzip
import hashlib
import itertools
import json
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "experiments/mars-history-judge-v1"))
import pilot as judge
from history import shingles

TASKS = {"stanford-covid-vaccine", "statoil-iceberg-classifier-challenge"}
PREP = ROOT / "experiments/clean-ranking-v1/prepared"


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def pools():
    rows = defaultdict(dict)
    for row in json.loads(
        (ROOT / "experiments/paired-prediction-audit/scores.json").read_text()
    ):
        if row["task"] in TASKS and row["run"].startswith(row["task"] + "_"):
            rows[row["task"], row["run"]][row["candidate"]] = row
    for (task, run), records in sorted(rows.items()):
        path = ROOT / "data/historical/source_records" / run / "journal.json.gz"
        with gzip.open(path) as f:
            journal = json.load(f)
        nodes = {n["id"]: n for n in journal["nodes"]}
        chosen, seen = {}, set()
        for i in sorted(records, key=sha):
            node = nodes[i]
            parent = nodes[journal["node2parent"][i]]
            metrics = [x["metric"] for x in (node, parent)]
            if any(x["is_buggy"] or x.get("is_skipped") for x in (node, parent)):
                continue
            if any(
                m["value"] is None
                or not math.isfinite(m["value"])
                or m["maximize"] is not False
                for m in metrics
            ):
                continue
            if sha(node["code"]) in seen:
                continue
            chosen[i] = dict(
                code=node["code"],
                val=metrics[0]["value"],
                parent=metrics[1]["value"],
                seconds=node["exec_time"],
                grade=records[i]["official_score"],
            )
            seen.add(sha(node["code"]))
            if len(chosen) == 3:
                break
        if len(chosen) != 3:
            raise ValueError(f"incomplete pool {run}: {len(chosen)}")
        yield task, run, chosen


def requests():
    calls = []
    for task, run, candidates in pools():
        res = judge.author.load_task_resources(
            task, tasks_root=str(judge.INPUT / "tasks")
        )
        assert res["task_desc"] and res["data_analysis"]
        for a, b in itertools.combinations(sorted(candidates), 2):
            ids = [a, b] if int(sha(run + a + b), 16) % 2 else [b, a]
            msg = judge.author.build_pairwise_prompt(
                res["task_desc"],
                res["data_analysis"],
                *(candidates[i]["code"] for i in ids),
                task_name=task,
            )
            payload = dict(
                model=judge.transport.MODEL,
                messages=[
                    dict(role="system", content=judge.author.BENCH_SYSTEM_PROMPT_COT),
                    dict(role="user", content=msg),
                ],
                temperature=1.0,
                enable_thinking=True,
                thinking_budget=judge.transport.THINKING_BUDGET,
                max_tokens=judge.transport.MAX_TOKENS,
                stream=True,
            )
            raw = json.dumps(
                payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode()
            calls.append(
                (
                    dict(
                        task=task,
                        run=run,
                        presented_ids=ids,
                        request_sha256=hashlib.sha256(raw).hexdigest(),
                    ),
                    raw,
                )
            )
    assert len(calls) == len({r["request_sha256"] for r, _ in calls}) == 18
    return calls


def bin_index(conf):
    return int(conf >= 0.7) + int(conf >= 0.85)


def calibrate():
    bank = json.loads((PREP / "feedback.json").read_text())
    utility = json.loads((PREP / "evaluation_labels.json").read_text())
    counts = [[0, 0] for _ in range(3)]
    for task in sorted(bank.keys() - TASKS):
        for record in bank[task].values():
            idx = record.get("predicted_best_index")
            c = record.get("confidence")
            if idx not in (0, 1) or c is None or not 0 <= c <= 1:
                continue
            vals = [utility[task][i] for i in record["order"]]
            if not all(map(math.isfinite, vals)) or vals[0] == vals[1]:
                continue
            count = counts[bin_index(c)]
            count[0] += int(vals[idx] > vals[1 - idx])
            count[1] += 1
    return counts


def second_choices(first, second, third, codes, first_validation, parent_validation):
    """The decision sees first-run feedback and code only."""
    reference = shingles(codes[first])

    def similarity(i):
        other = shingles(codes[i])
        union = reference | other
        return len(reference & other) / len(union) if union else 1

    diverse = min([second, third], key=similarity)
    trigger = first_validation > parent_validation
    return dict(A=second, B=diverse if trigger else second, C=diverse), trigger


def score(votes):
    counts = calibrate()
    rows = []
    for task, run, candidates in pools():
        wins = defaultdict(list)
        records = [r for r in votes if r["run"] == run and r["valid"]]
        if len(records) != 3:
            rows.append(dict(task=task, run=run, complete=False))
            continue
        for row in records:
            ok, n = counts[bin_index(row["confidence"])]
            p = (ok + 1) / (n + 2)
            for i in row["presented_ids"]:
                wins[i].append(p if i == row["winner"] else 1 - p)
        assert all(len(wins[i]) == 2 for i in candidates)
        first, second, third = sorted(
            candidates, key=lambda i: (-statistics.mean(wins[i]), i)
        )

        choices, trigger = second_choices(
            first,
            second,
            third,
            {i: c["code"] for i, c in candidates.items()},
            first_validation=candidates[first]["val"],
            parent_validation=candidates[first]["parent"],
        )
        result = {}
        grades = [v["grade"] for v in candidates.values()]
        for arm, other in choices.items():
            final = min([first, other], key=lambda i: candidates[i]["val"])
            g = candidates[final]["grade"]
            loss = (
                (g - min(grades)) / (max(grades) - min(grades))
                if max(grades) > min(grades)
                else 0
            )
            result[arm] = dict(
                second=other,
                submitted=final,
                grade=g,
                loss=loss,
                seconds=sum(candidates[i]["seconds"] for i in [first, other]),
            )
        rows.append(
            dict(
                task=task,
                run=run,
                complete=True,
                first=first,
                trigger=trigger,
                candidates={
                    i: {k: v for k, v in c.items() if k != "code"}
                    for i, c in candidates.items()
                },
                arms=result,
            )
        )
    tasks = {}
    for task in sorted(TASKS):
        subset = [r for r in rows if r["complete"] and r["task"] == task]
        if subset:
            tasks[task] = {
                arm: statistics.mean(r["arms"][arm]["loss"] for r in subset)
                for arm in "ABC"
            }
    macro = (
        {a: statistics.mean(v[a] for v in tasks.values()) for a in "ABC"}
        if tasks.keys() == TASKS
        else {}
    )
    return dict(calibration=counts, runs=rows, task_losses=tasks, macro_losses=macro)


def main():
    action = argparse.ArgumentParser()
    action.add_argument(
        "stage", choices=["freeze", "run", "recover", "export", "score"]
    )
    stage = action.parse_args().stage
    calls = requests()
    manifest = [r for r, _ in calls]
    if stage == "freeze":
        judge.frozen(HERE / "manifest.json", manifest)
        return
    assert manifest == json.loads((HERE / "manifest.json").read_text())
    folder = HERE / "raw"
    if stage == "run":
        folder.mkdir(exist_ok=True)
        judge.execute(calls, folder, 6)
        return
    if stage in {"export", "recover"}:
        first = judge.transport.read_rows(folder / "judgments.jsonl")
        assert len(first) == 18 and {r["request_sha256"] for r in first} == {
            r["request_sha256"] for r in manifest
        }
        missing = {
            r["request_sha256"]
            for r in first
            if not r["completion_received"] and not r["valid"]
        }
        recovery = folder / "recovery"
        if stage == "recover":
            recovery.mkdir(exist_ok=True)
            judge.execute(
                [item for item in calls if item[0]["request_sha256"] in missing],
                recovery,
                2,
            )
            return
        extra = judge.transport.read_rows(recovery / "judgments.jsonl")
        assert (
            len(extra) == len(missing)
            and {r["request_sha256"] for r in extra} == missing
        )
        attempts = []
        kept = {}
        for phase, records in [("original", first), ("transport_retry", extra)]:
            for r in records:
                c = r["parsed"].get("confidence")
                valid = bool(r["valid"] and c is not None and 0 <= c <= 1)
                v = dict(
                    request_sha256=r["request_sha256"],
                    run=r["run"],
                    presented_ids=r["presented_ids"],
                    valid=valid,
                    winner=r["predicted_id"],
                    confidence=c,
                    estimated_cost_cny=r["estimated_cost_cny"],
                )
                attempts.append(
                    dict(**v, phase=phase, error=r["error"], seconds=r["seconds"])
                )
                if phase == "original" or valid:
                    kept[r["request_sha256"]] = v
        judge.frozen(HERE / "attempts.json", attempts)
        judge.frozen(HERE / "votes.json", list(kept.values()))
    votes = json.loads((HERE / "votes.json").read_text())
    assert {r["request_sha256"] for r in votes} == {
        r["request_sha256"] for r in manifest
    }
    result = score(votes)
    judge.frozen(HERE / "summary.json", result)
    print(result["macro_losses"], result["task_losses"])


if __name__ == "__main__":
    main()
