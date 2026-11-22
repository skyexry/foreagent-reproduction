"""Freeze, run and score the three-arm comparison, retaining the author's prompt and parser."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import fcntl
import hashlib
import importlib.util
import json
from pathlib import Path
import random
import ssl
import statistics
import sys
import time

import certifi
from history import HERE, RAW, TASKS, shingles

ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from reproduction.clean_ranking_v1.loader import load_world

spec = importlib.util.spec_from_file_location(
    "skill_transport", ROOT / "experiments/deepseek-comparison-skill-v1/runner.py"
)
transport = importlib.util.module_from_spec(spec)
spec.loader.exec_module(transport)
author = load_world(original=True)
INPUT = ROOT / "data/reward-model/corpus-6b322cb-raw-v1"
MANIFEST = ROOT / "experiments/coverage_manifest.json"


def digest(data):
    if isinstance(data, str):
        data = data.encode()
    return hashlib.sha256(data).hexdigest()


def load(path):
    return json.loads(path.read_text())


def frozen(path, value):
    raw = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if path.exists() and path.read_text() != raw:
        raise ValueError(f"Frozen artifact mismatch: {path}")
    if not path.exists():
        path.write_text(raw)


def history_context(evidence, arm):
    numbers = [evidence["parent_validation"], evidence["child_validation"]]
    if arm == "C":
        numbers.reverse()
    return (
        "Separate prior run on this task (validation measurements, not candidate outcomes). "
        "The following excerpts show changes from the historical parent (-) to its child (+).\n"
        + evidence["change"]
        + f"\nHistorical parent validation score: {numbers[0]}; "
        f"historical child validation score: {numbers[1]}. The score change concerns the whole edit."
    )


def prepare(stage):
    calls, pairs = [], []
    result_dir = HERE / "results" / stage
    result_dir.mkdir(parents=True, exist_ok=True)
    pilot_ids = set()
    if stage == "expansion":
        pilot_ids = {r["pair_id"] for r in load(HERE / "pilot-manifest.json")["pairs"]}
    data = load(MANIFEST)["groups"]
    tasks = TASKS if stage == "pilot" else sorted({s["task"] for s in data})
    for task in tasks:
        ev = load(HERE / "evidence" / (task + ".json"))
        if "reason" in ev:
            raise ValueError(f"{task}: {ev['reason']}")
        histories = []
        for s in ev["sources"]:
            raw = (HERE / "source-cache" / digest(RAW + s["file"])).read_bytes()
            if (
                hashlib.sha1(
                    b"blob " + str(len(raw)).encode() + b"\0" + raw
                ).hexdigest()
                != s["git_blob"]
            ):
                raise ValueError("Source drift")
            histories.append(shingles(raw.decode()))
        resources = author.load_task_resources(task, tasks_root=str(INPUT / "tasks"))
        desc, report = resources["task_desc"], resources["data_analysis"]
        assert desc and report
        rows = sorted(
            (s for s in data if s["task"] == task),
            key=lambda s: digest(
                f"mars-history-judge-v1|{task}|{s['source_group_index']}"
            ),
        )
        n = 0
        for s in rows:
            pid = f"{task}/{s['source_group_index']}"
            if pid in pilot_ids:
                continue
            codes = [(INPUT / path).read_text() for path in s["paths"]]
            words = list(map(shingles, codes))
            if words[0] == words[1] or any(
                len(u & v) / max(1, len(u | v)) >= 0.80
                for u in words
                for v in histories
            ):
                continue
            base = author.build_pairwise_prompt(desc, report, *codes, task_name=task)
            hashes = {}
            batch = []
            for arm in "ABC":
                context = "" if arm == "A" else "\n\n" + history_context(ev, arm)
                user = author.build_pairwise_prompt(
                    desc, report + context, *codes, task_name=task
                )
                assert (
                    user == base if arm == "A" else user.replace(context, "", 1) == base
                )
                payload = {
                    "model": transport.MODEL,
                    "messages": [
                        {"role": "system", "content": author.BENCH_SYSTEM_PROMPT_COT},
                        {"role": "user", "content": user},
                    ],
                    "temperature": 1.0,
                    "enable_thinking": True,
                    "thinking_budget": transport.THINKING_BUDGET,
                    "max_tokens": transport.MAX_TOKENS,
                    "stream": True,
                }
                raw = json.dumps(
                    payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                ).encode()
                hashes[arm] = digest(raw)
                batch.append(
                    (
                        dict(
                            pair_id=pid,
                            task=task,
                            arm=arm,
                            order="AB",
                            presented_ids=s["paths"],
                            request_sha256=digest(raw),
                        ),
                        raw,
                    )
                )
            random.Random(pid).shuffle(batch)
            calls.extend(batch)
            pairs.append(
                dict(
                    task=task,
                    pair_id=pid,
                    paths=s["paths"],
                    request_hashes=hashes,
                    history_sha256=digest(
                        (HERE / "evidence" / (task + ".json")).read_bytes()
                    ),
                )
            )
            n += 1
            if stage == "pilot" and n == 8:
                break
    random.Random("mars-history-judge-v1|" + stage).shuffle(calls)
    frozen(
        HERE / (stage + "-manifest.json"),
        dict(
            source_sha256=digest(MANIFEST.read_bytes()),
            pairs=pairs,
            schedule=[r["request_sha256"] for r, _ in calls],
        ),
    )
    return calls, result_dir


def evaluate(item, key, tls):
    row = transport.judge(item, key, tls)
    if (
        row["completion_received"]
        and row["response_model"] == transport.MODEL
        and row["finish_reason"] == "stop"
    ):
        try:
            parsed = author.parse_pairwise_response(row["final_answer"])
            idx = parsed["predicted_best_index"]
            if idx not in (0, 1):
                raise ValueError("winner")
            row.update(
                parsed=parsed,
                valid=True,
                error=None,
                predicted_index=idx,
                predicted_id=row["presented_ids"][idx],
            )
        except (KeyError, ValueError, TypeError, AttributeError):
            row.update(
                valid=False,
                error="author_parse",
                predicted_index=None,
                predicted_id=None,
            )
    return row


def execute(calls, out, workers):
    tls = ssl.create_default_context(cafile=certifi.where())
    key = (Path.home() / ".config/foreagent/siliconflow.key").read_text().strip()
    with (out / "lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        sent = transport.read_rows(out / "dispatch.jsonl")
        records = transport.read_rows(out / "judgments.jsonl")
        done = {r["request_sha256"] for r in records}
        if (
            len(done) != len(records)
            or len(sent) != len(records)
            or done != {r["request_sha256"] for r in sent}
        ):
            raise RuntimeError("Reconcile unfinished dispatch first")
        todo = iter((r, d) for r, d in calls if r["request_sha256"] not in done)
        stop = False
        with ThreadPoolExecutor(max_workers=workers) as pool:
            active = set()
            while True:
                # Check actual endpoint once before permitting concurrent paid traffic.
                limit = workers if records else 1
                while not stop and len(active) < limit:
                    item = next(todo, None)
                    if item is None:
                        break
                    transport.append_row(
                        out / "dispatch.jsonl",
                        dict(request_sha256=item[0]["request_sha256"], at=time.time()),
                    )
                    active.add(pool.submit(evaluate, item, key, tls))
                if not active:
                    break
                ready, active = wait(active, return_when=FIRST_COMPLETED)
                for future in ready:
                    r = future.result()
                    transport.append_row(out / "judgments.jsonl", r)
                    records.append(r)
                    print(
                        len(records),
                        len(calls),
                        r["http_status"],
                        r["error"],
                        flush=True,
                    )
                    if r["error"] and (
                        len(records) == 1
                        or r["http_status"] in (400, 401, 402, 403, 404)
                        or r["error"] == "response_model_mismatch"
                    ):
                        stop = True
        if stop:
            raise SystemExit(
                "Endpoint preflight or configuration failed; remaining calls paused"
            )


def score(stage):
    items = load(HERE / (stage + "-manifest.json"))["pairs"]
    expected = {(i["pair_id"], a): i["request_hashes"][a] for i in items for a in "ABC"}
    records = transport.read_rows(HERE / "results" / stage / "judgments.jsonl")
    truth = {
        f"{s['task']}/{s['source_group_index']}": s["best_index"]
        for s in load(MANIFEST)["groups"]
    }
    outcomes = defaultdict(dict)
    for r in records:
        k = r["pair_id"], r["arm"]
        assert (
            expected[k] == r["request_sha256"]
            and r["arm"] not in outcomes[r["pair_id"]]
        )
        outcomes[r["pair_id"]][r["arm"]] = int(
            r["valid"] and r["predicted_index"] == truth[r["pair_id"]]
        )
    complete = len(records) == len(expected)
    costs = [
        r["estimated_cost_cny"] for r in records if r["estimated_cost_cny"] is not None
    ]
    summary = dict(
        expected=len(expected),
        completed=len(records),
        complete=complete,
        valid=sum(r["valid"] for r in records),
        known_estimated_cny=sum(costs),
        unknown_cost=len(records) - len(costs),
        errors=dict(Counter(str(r["error"]) for r in records if r["error"])),
        tokens={
            k: sum((r["usage"] or {}).get(k, 0) for r in records)
            for k in ("prompt_tokens", "completion_tokens")
        },
    )
    if complete:
        tasks = sorted({i["task"] for i in items})
        grouped = {
            t: [outcomes[i["pair_id"]] for i in items if i["task"] == t] for t in tasks
        }
        rates = {
            a: statistics.mean(statistics.mean(r[a] for r in grouped[t]) for t in tasks)
            for a in "ABC"
        }
        summary.update(
            task_macro=rates,
            by_task={
                t: {a: sum(r[a] for r in rows) for a in "ABC"} | {"n": len(rows)}
                for t, rows in grouped.items()
            },
            fixed=sum(r["B"] > r["A"] for r in outcomes.values()),
            broken=sum(r["B"] < r["A"] for r in outcomes.values()),
            advance=rates["B"] > rates["A"],
        )
    (HERE / (stage + "-summary.json")).write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["freeze", "run", "score"])
    p.add_argument("--stage", choices=["pilot", "expansion"], default="pilot")
    p.add_argument("--workers", type=int, default=8)
    args = p.parse_args()
    if args.action == "score":
        score(args.stage)
    else:
        calls, out = prepare(args.stage)
        print("Frozen calls:", len(calls), flush=True)
        if args.action == "run":
            execute(calls, out, args.workers)
