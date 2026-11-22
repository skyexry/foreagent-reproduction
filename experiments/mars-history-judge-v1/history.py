"""Fetch independent, pinned validation evidence. Never execute downloaded code."""

import argparse
import difflib
import hashlib
import json
import math
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
REV = "7231983fff226a4d661b6fbbc2b98538924eda52"
PREFIX = "exp-logs/mars_gemini-3-pro-preview_run_1/"
RAW = f"https://raw.githubusercontent.com/jfc43/MARS/{REV}/"
API = "https://api.github.com/repos/jfc43/MARS/"
TASKS = """aptos2019-blindness-detection plant-pathology-2020-fgvc7 spooky-author-identification detecting-insults-in-social-commentary jigsaw-toxic-comment-classification-challenge leaf-classification tabular-playground-series-dec-2021 new-york-city-taxi-fare-prediction""".split()
CACHE = HERE / "source-cache"


def fetch(url):
    CACHE.mkdir(exist_ok=True)
    path = CACHE / hashlib.sha256(url.encode()).hexdigest()
    if not path.exists():
        data = subprocess.check_output(
            ["curl", "-fsSL", "--retry", "2", "--max-time", "45", url]
        )
        temp = path.with_suffix(".tmp")
        temp.write_bytes(data)
        temp.replace(path)
    return path.read_bytes()


def tokens(code):
    return re.findall(r"\w+", code.lower())


def shingles(code):
    words = tokens(code)
    return {tuple(words[i : i + 5]) for i in range(len(words) - 4)}


def collect(task, tree_sha):
    base = PREFIX + task + "/"
    tree = fetch(RAW + base + "tree.txt").decode()
    files = json.loads(fetch(API + "git/trees/" + tree_sha + "?recursive=1"))
    if files["truncated"]:
        raise RuntimeError("Incomplete tree: " + task)
    dirs = {}
    for item in files["tree"]:
        m = re.fullmatch(r"(idea_\d+/standard_nodes/(node_\d+))/(.+\.py)", item["path"])
        if m:
            dirs.setdefault(m[2], {})[m[3]] = (m[1] + "/" + m[3], item["sha"])
    stack, edges = {}, []
    for line in tree.splitlines():
        m = re.fullmatch(r"( *)(?:●|◍) (\S+)(?: \(best\))? \(ID: (node_\d+)\)", line)
        if not m:
            if "ID:" in line:
                raise ValueError(line)
            continue
        depth = len(m[1]) // 4
        parent = stack.get(depth - 1)
        try:
            score = float(m[2])
        except ValueError:
            score = math.nan
        stack[depth] = (m[3], score)
        if (
            parent
            and parent[0] in dirs
            and m[3] in dirs
            and all(map(math.isfinite, (parent[1], score)))
            and parent[1] != score
        ):
            edges.append((m[3], parent[0], parent[1], score))
    for child, parent, old, new in sorted(edges):
        lhs, rhs = dirs[parent], dirs[child]
        names = [
            n
            for n in sorted(lhs.keys() | rhs.keys())
            if lhs.get(n, ("", ""))[1] != rhs.get(n, ("", ""))[1]
        ]
        if not names:
            continue
        fragments, sources = [], []
        for name in names:
            texts = []
            for side in (lhs, rhs):
                if name not in side:
                    texts.append("")
                    continue
                rel, sha = side[name]
                data = fetch(RAW + base + rel)
                if (
                    hashlib.sha1(
                        b"blob " + str(len(data)).encode() + b"\0" + data
                    ).hexdigest()
                    != sha
                ):
                    raise ValueError("Source hash mismatch")
                sources.append({"file": base + rel, "git_blob": sha})
                texts.append(data.decode())
            delta = [
                s
                for s in difflib.unified_diff(*(t.splitlines() for t in texts), n=0)
                if s.startswith(("+", "-"))
                and not s.startswith(("+++", "---"))
                and s[1:].strip()
                and not s[1:].strip().startswith("#")
            ]
            if delta:
                fragments.append(name + "\n" + "\n".join(delta[:20]))
        if fragments:
            return dict(
                task=task,
                parent=parent,
                child=child,
                parent_validation=old,
                child_validation=new,
                tree_path=base + "tree.txt",
                tree_sha256=hashlib.sha256(tree.encode()).hexdigest(),
                sources=sources,
                change="\n".join(fragments)[:3500],
            )
    return dict(task=task, reason="No scored parent/child with changed Python sources")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("tasks", nargs="*")
    args = p.parse_args()
    index = json.loads(fetch(API + "contents/" + PREFIX.rstrip("/") + "?ref=" + REV))
    lookup = {x["name"]: x["sha"] for x in index}
    tasks = args.tasks or TASKS
    with ThreadPoolExecutor(max_workers=4) as ex:
        rows = list(ex.map(lambda t: collect(t, lookup[t]), tasks))
    for row in rows:
        (HERE / "evidence").mkdir(exist_ok=True)
        (HERE / "evidence" / (row["task"] + ".json")).write_text(
            json.dumps(row, indent=2) + "\n"
        )
        print(row["task"], row.get("parent"), row.get("child"), row.get("reason", ""))


if __name__ == "__main__":
    main()
