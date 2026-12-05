"""Fetch pinned inputs for the author-run final-ensemble replay without reading any score.

Writes into CACHE: trees/, files/<run>/ (final submission, node_info, eval_output, per-node
predictions), labels/<task>.csv, leaderboards/<task>-leaderboard.csv and selection.json.
Node selection uses journal validation metrics and label-free format checks only.
"""
import argparse
import concurrent.futures
import gzip
import hashlib
import io
import json
import math
import re
import ssl
import struct
import threading
import time
import urllib.request
import zlib
from pathlib import Path

import certifi
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BENCH = ROOT / "phase1-reproduction/code/author/mle-bench"
REV = "6b322cb88bdbcb2b2d3897ec7d0ded94a5bb2d06"
DATASET = "https://huggingface.co/datasets/zjunlp/PredictBeforeExecute"
TREE = DATASET.replace("/datasets/", "/api/datasets/") + "/tree/" + REV + "/agent_runs/ForeAgent/"
RESOLVE = DATASET + "/resolve/" + REV + "/"
ZIP = RESOLVE + "tasks/data.zip"
LB_COMMIT = "c4d52cf99bd870d830b456ac7c0684aec1aef375"
CTX = ssl.create_default_context(cafile=certifi.where())
DEPTH = 5  # format-valid nodes kept per run (largest k in the protocol)
HIST = dict(
    member="data/histopathologic-cancer-detection/prepared/private/answers.csv",
    offset=6472554858, method=8, compressed_bytes=1108101, crc32=0x396F545D,
)
TASKS = ["aerial-cactus-identification", "histopathologic-cancer-detection",
         "stanford-covid-vaccine", "statoil-iceberg-classifier-challenge",
         "ventilator-pressure-prediction"]
fetched = 0
LOCK = threading.Lock()


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def blob(data):
    return hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()


def get(url, headers=None, status=200):
    global fetched
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers=headers or {})
            with urllib.request.urlopen(req, context=CTX, timeout=180) as resp:
                assert resp.status == status, (url, resp.status)
                data, info = resp.read(), resp.headers
            with LOCK:
                fetched += len(data)
            return data, info
        except (OSError, AssertionError):
            if attempt == 3:
                raise
            time.sleep(5 * (attempt + 1))


def span(start, length):
    end = start + length - 1
    data, info = get(ZIP + f"?download=true&bytes={start}-{end}",
                     {"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"}, 206)
    assert info["Content-Range"].startswith(f"bytes {start}-{end}/") and len(data) == length
    return data


def tree(name):
    url, rows = TREE + name + "?recursive=true&limit=1000", []
    while url:
        data, info = get(url)
        rows.extend(json.loads(data))
        nxt = re.search(r'<([^>]+)>;\s*rel="next"', info.get("Link", ""))
        url = nxt[1] if nxt else None
    return rows


def download(row):
    data, _ = get(RESOLVE + row["path"])
    if "lfs" in row:
        assert len(data) == row["lfs"]["size"] and sha256(data) == row["lfs"]["oid"], row["path"]
    else:
        assert len(data) == row["size"] and blob(data) == row["oid"], row["path"]
    return data


def id_col(task):
    return "id_seqpos" if task == "stanford-covid-vaccine" else "id"


def read_frame(data, task):
    frame = pd.read_csv(io.BytesIO(data))
    return frame.set_index(id_col(task), verify_integrity=True)


def format_problem(data, task, ref):
    """Label-free check against the original submission's ids and columns."""
    try:
        frame = read_frame(data, task)
    except Exception as exc:  # unreadable or duplicated ids
        return f"unreadable: {type(exc).__name__}"
    if set(frame.columns) != set(ref.columns):
        return "columns differ"
    if len(frame) != len(ref) or set(frame.index) != set(ref.index):
        return "ids differ"
    try:
        values = frame.to_numpy(dtype=float)
    except (TypeError, ValueError):
        return "non-numeric"
    if not np.isfinite(values).all():
        return "non-finite"
    if task == "statoil-iceberg-classifier-challenge" and not ((values >= 0) & (values <= 1)).all():
        return "probability outside [0, 1]"
    return None


def journal(name, manifest):
    raw = gzip.decompress((ROOT / "data/historical/source_records" / name / "journal.json.gz").read_bytes())
    spec = manifest[name, "journal.json"]
    assert len(raw) == spec["original_bytes"] and sha256(raw) == spec["sha256"], name
    return json.loads(raw), spec["sha256"]


def collect_run(name, cache, manifest):
    task = name.split("_")[0]
    rows = tree(name)
    (cache / "trees" / (name + ".json")).write_text(json.dumps(rows))
    files = {r["path"]: r for r in rows if r["type"] == "file"}
    base = f"agent_runs/ForeAgent/{name}/"
    J, jsha = journal(name, manifest)
    nodes = {n["id"][:8]: n for n in J["nodes"]}
    assert len(nodes) == len(J["nodes"])
    order = {n["id"]: i for i, n in enumerate(J["nodes"])}
    eligible = [n for n in J["nodes"] if n["is_buggy"] is False and not n["is_skipped"]
                and n["exec_time"] is not None and n["metric"]["value"] is not None
                and math.isfinite(n["metric"]["value"])]
    directions = {n["metric"]["maximize"] for n in eligible}
    assert len(directions) == 1, name
    maximize = directions.pop()
    ranked = sorted(eligible, key=lambda n: ((-1 if maximize else 1) * n["metric"]["value"], order[n["id"]]))
    paths = {}
    for path in files:
        m = re.search(r"/all_nodes/node_([0-9a-f]{8})/submission\.csv$", path)
        if m:
            node = nodes[m[1]]
            assert files[path.rsplit("/", 1)[0] + "/code.py"]["oid"] == blob(node["code"].encode()), path
            paths.setdefault(node["id"], []).append(path)
    out_dir = cache / "files" / name
    out_dir.mkdir(parents=True, exist_ok=True)
    by_oid = {}

    def save(row, label):
        key = row.get("lfs", {}).get("oid") or row["oid"]
        if key not in by_oid:
            by_oid[key] = download(row)
        data = by_oid[key]
        (out_dir / label).write_bytes(data)
        return data, dict(path=row["path"][len(base):], file=f"files/{name}/{label}",
                          bytes=len(data), sha256=sha256(data))

    final_data, final = save(files[base + "submission/submission.csv"], "final_submission.csv")
    ref = read_frame(final_data, task)
    assert format_problem(final_data, task, ref) is None, (name, "final submission fails format check")
    extras = {}
    for rel, label in [("code/node_info.txt", "node_info.txt"), ("submission/eval_output.json", "eval_output.json")]:
        if base + rel in files:
            extras[label] = save(files[base + rel], label)[1]
    chosen, kept = [], 0
    for n in ranked:
        if kept == DEPTH:
            break
        entry = dict(id=n["id"], journal_index=order[n["id"]], validation=n["metric"]["value"])
        if n["id"] not in paths:
            entry.update(problem="missing file")
        else:
            row = files[min(paths[n["id"]], key=lambda p: ("/save_" in p, len(p), p))]
            data, meta = save(row, "node_" + n["id"][:8] + ".csv")
            entry.update(meta, problem=format_problem(data, task, ref))
            entry["same_as_final"] = meta["sha256"] == final["sha256"]
        kept += entry["problem"] is None
        chosen.append(entry)
    return dict(run=name, task=task, maximize=maximize, journal_sha256=jsha, nodes=len(J["nodes"]),
                eligible=len(eligible), final=final, extras=extras, ranked=chosen)


def labels(cache):
    out = {}
    known = json.loads((ROOT / "experiments/paired-prediction-audit/label_members.json").read_text())
    md5s = {}
    for task in TASKS:
        text = (BENCH / "mlebench/competitions" / task / "checksums.yaml").read_text()
        private = text.split("private:", 1)[1].split("public:", 1)[0]
        md5s[task] = dict(re.findall(r"^\s+([\w.\-]+):\s*([0-9a-f]{32})\s*$", private, re.M))
    specs = dict(known, **{"histopathologic-cancer-detection": HIST})
    for task in TASKS:
        spec = specs[task]
        off = spec["offset"]
        h = struct.unpack("<4s5H3L2H", span(off, 30))
        assert h[0] == b"PK\x03\x04" and h[3] == spec["method"] == 8
        prefix = span(off + 30, h[-2] + h[-1])
        assert prefix[: h[-2]].decode() == spec["member"]
        raw = zlib.decompress(span(off + 30 + len(prefix), spec["compressed_bytes"]), -15)
        crc = zlib.crc32(raw)
        assert h[2] & 8 or crc == h[6], task
        if "sha256" in spec:
            assert sha256(raw) == spec["sha256"], task
        if "crc32" in spec:
            assert crc == spec["crc32"], task
        md5 = hashlib.md5(raw).hexdigest()
        member_md5 = md5s[task].get(spec["member"].rsplit("/", 1)[1])
        (cache / "labels" / (task + ".csv")).write_bytes(raw)
        out[task] = dict(member=spec["member"], offset=off, compressed_bytes=spec["compressed_bytes"],
                         crc32=f"{crc:08x}", sha256=sha256(raw), md5=md5,
                         mlebench_checksum_md5=member_md5, mlebench_checksum_match=md5 == member_md5)
    assert out["histopathologic-cancer-detection"]["mlebench_checksum_match"]
    return out


def leaderboards(cache):
    out = {}
    for task in TASKS:
        rel = f"mle-bench/mlebench/competitions/{task}/leaderboard.csv"
        pointer = (BENCH / "mlebench/competitions" / task / "leaderboard.csv").read_text().splitlines()
        digest = pointer[1].removeprefix("oid sha256:")
        size = int(pointer[2].removeprefix("size "))
        urls = [f"https://media.githubusercontent.com/media/zjunlp/predict-before-execute/{LB_COMMIT}/{rel}",
                "https://media.githubusercontent.com/media/openai/mle-bench/main/" + rel.removeprefix("mle-bench/")]
        for url in urls:
            try:
                data, _ = get(url)
            except OSError:
                continue
            if len(data) == size and sha256(data) == digest:
                (cache / "leaderboards" / (task + "-leaderboard.csv")).write_bytes(data)
                out[task] = dict(sha256=digest, bytes=size, url=url)
                break
        assert task in out, task
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("cache", type=Path)
    cache = ap.parse_args().cache
    for sub in ("trees", "files", "labels", "leaderboards"):
        (cache / sub).mkdir(parents=True, exist_ok=True)
    manifest = {(m["run"], m["file"]): m for m in
                json.loads((ROOT / "experiments/historical-v1/source_manifest.json").read_text())}
    runs = sorted({run for run, _ in manifest})
    assert len(runs) == 15
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        selection = list(pool.map(lambda name: collect_run(name, cache, manifest), runs))
    result = dict(revision=REV, leaderboard_commit=LB_COMMIT, depth=DEPTH, runs=selection,
                  labels=labels(cache), leaderboards=leaderboards(cache))
    result["bytes_fetched"] = fetched
    (cache / "selection.json").write_text(json.dumps(result, indent=1))
    problems = [(r["run"][:40], e["id"][:8], e["problem"]) for r in selection for e in r["ranked"] if e["problem"]]
    print(json.dumps(dict(bytes_fetched=fetched, format_problems=problems,
                          kept={r["run"][:40]: sum(e["problem"] is None for e in r["ranked"]) for r in selection}),
                     indent=1))


if __name__ == "__main__":
    main()
