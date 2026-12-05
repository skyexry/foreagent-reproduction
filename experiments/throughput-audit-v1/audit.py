"""Post-hoc descriptive audit of where ForeAgent wall-clock goes (archived after the fact).

Part A reads the 16 verified journals (15 author runs + project Stanford run) through the
loader of experiments/memory-parent-replay-v1/run.py. Part B reads the project's Cactus
12-hour record archive directly from its tar.gz (no extraction) after checking its SHA-256.
CPU only; no API, GPU, training or download.

usage: python3 -B experiments/throughput-audit-v1/audit.py <complete-records.tar.gz> <out.json>
"""
import hashlib
import importlib.util
import json
import math
import statistics
import sys
import tarfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location('replay', ROOT / 'experiments/memory-parent-replay-v1/run.py')
replay = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(replay)
chrono = replay.chrono
CACTUS_SHA = '44b6a2a8cc37d716e1e35eff4c521e1bc0251a3c51dec96eff9abd87bf71938c'
H = 3600.0


def journals():
    rows, batches = [], []
    for name, task, journal, log, expected in replay.load_runs():
        nodes = journal['nodes']
        byid = {n['id']: n for n in nodes}
        n2p = journal['node2parent']
        prefixes = {n['id'][:8]: n for n in nodes}
        _, groups = chrono.batches(log, prefixes)
        assert len(groups) == expected
        maximize = task in chrono.MAXIMIZE
        for n in nodes:
            if n.get('is_skipped') is not False or n.get('exec_time') is None:
                continue
            parent = byid.get(n2p.get(n['id']))
            pu = chrono.utility(parent, maximize) if parent else None
            stage = 'draft' if parent is None else ('debug' if pu is None else 'improve')
            cu = chrono.utility(n, maximize)
            rows.append(dict(run=name, task=task, stage=stage, valid=cu is not None,
                             improved=(stage == 'improve' and cu is not None and cu > pu),
                             exec_time=float(n['exec_time'])))
        for _, current in groups:
            t = sorted(float(n['ctime']) for n in current)
            # ctime is stamped when each sequential generation call returns: nine gaps cover nine calls.
            batches.append(dict(run=name, task=task, gen_span_9_calls=t[-1] - t[0]))
    by_task = defaultdict(list)
    for r in rows:
        by_task[r['task']].append(r)
    table = {}
    for task, v in sorted(by_task.items()):
        bad = [r for r in v if not r['valid']]
        imp = [r for r in v if r['stage'] == 'improve']
        table[task] = dict(
            executions=len(v), failed=len(bad),
            failed_under_60s=sum(r['exec_time'] < 60 for r in bad),
            exec_hours=round(sum(r['exec_time'] for r in v) / H, 2),
            failed_exec_hours=round(sum(r['exec_time'] for r in bad) / H, 2),
            improve_executions=len(imp), improved_over_parent=sum(r['improved'] for r in imp),
            non_improving_improve_exec_hours=round(sum(r['exec_time'] for r in imp if not r['improved']) / H, 2),
            median_valid_exec_minutes=round(statistics.median([r['exec_time'] for r in v if r['valid']]) / 60, 1)
            if any(r['valid'] for r in v) else None)
    gen = defaultdict(list)
    for b in batches:
        gen[b['task']].append(b['gen_span_9_calls'] * 10 / 9)
    for task, spans in gen.items():
        table[task]['batches'] = len(spans)
        table[task]['median_serial_generation_minutes_per_batch'] = round(statistics.median(spans) / 60, 1)
        table[task]['serial_generation_hours_total'] = round(sum(spans) / H, 2)
    total = dict(executions=len(rows), failed=sum(not r['valid'] for r in rows),
                 failed_under_60s=sum((not r['valid']) and r['exec_time'] < 60 for r in rows),
                 improve_executions=sum(r['stage'] == 'improve' for r in rows),
                 improved_over_parent=sum(r['improved'] for r in rows),
                 serial_generation_hours=round(sum(b['gen_span_9_calls'] * 10 / 9 for b in batches) / H, 2),
                 batches=len(batches))
    return dict(per_task=table, total=total)


def cactus(archive):
    digest = hashlib.sha256(Path(archive).read_bytes()).hexdigest()
    assert digest == CACTUS_SHA, digest
    pre = 'records/runs/cactus-formal-v1/'
    with tarfile.open(archive) as tar:
        def read(path):
            return tar.extractfile(pre + path).read().decode()
        api = [json.loads(l) for l in read('api.jsonl').splitlines() if l.strip()]
        monitor = [json.loads(l) for l in read('monitor.jsonl').splitlines() if l.strip()]
        execs = [json.loads(tar.extractfile(m).read()) for m in tar.getmembers()
                 if m.name.startswith(pre + 'tasks/') and m.name.endswith('/execution.json')]
    t0 = monitor[0]['time']
    t1 = t0 + 43200
    starts = {e['request_id']: e['time'] for e in api if e['event'] == 'request_start'}
    calls = defaultdict(list)
    for e in api:
        if e['event'] == 'response':
            calls[e['role']].append((starts[e['request_id']], e['time']))
    ex = [(j['worker_started'], j.get('worker_ended') or t1) for j in execs if j.get('worker_started')]

    def union(iv):
        out = []
        for a, b in sorted((max(a, t0), min(b, t1)) for a, b in iv if b > t0 and a < t1):
            if out and a <= out[-1][1]:
                out[-1] = (out[-1][0], max(out[-1][1], b))
            else:
                out.append((a, b))
        return out

    def length(u):
        return sum(b - a for a, b in u)

    def overlap(u, v):
        return sum(max(0.0, min(b, d) - max(a, c)) for a, b in u for c, d in v)
    eu = union(ex)
    api_u = union([x for v in calls.values() for x in v])
    gen = sorted(calls['DeepSeek-V3.2'])
    bursts, cur = [], [gen[0]]
    for a, b in gen[1:]:
        if a - cur[-1][1] < 30:
            cur.append((a, b))
        else:
            bursts.append(cur)
            cur = [(a, b)]
    bursts.append(cur)
    big = [x for x in bursts if len(x) >= 8]
    lat = [b - a for a, b in gen]
    serial = sum(x[-1][1] - x[0][0] for x in big)
    # Parallel estimate: one extra short plan call (median latency) + the slowest of the ten calls.
    parallel = sum(statistics.median(lat) + max(b - a for a, b in x) for x in big)
    util_in, mem_in = [], []
    for s in monitor:
        dev = (s.get('gpu') or {}).get('devices') or []
        if s.get('event') != 'sample' or not dev:
            continue
        if any(a <= s['time'] <= b for a, b in ex):
            util_in.append(float(dev[0]['utilization_percent']))
            mem_in.append(float(dev[0]['memory_used_mib']) / 1024)
    ok = [j for j in execs if j.get('submission_saved')]
    bad = [j for j in execs if not j.get('submission_saved') and (j.get('worker_wall_seconds') or 0) > 0]
    return dict(
        archive_sha256=digest, execution_jobs=len(execs),
        execution_hours=round(length(eu) / H, 2), execution_share=round(length(eu) / 43200, 3),
        api_hours_union=round(length(api_u) / H, 2), api_overlap_with_execution_hours=round(overlap(api_u, eu) / H, 2),
        calls={r: dict(n=len(v), sum_hours=round(sum(b - a for a, b in v) / H, 2),
                       union_hours=round(length(union(v)) / H, 2),
                       median_seconds=round(statistics.median([b - a for a, b in v]), 1)) for r, v in calls.items()},
        generation_bursts_of_10=[dict(calls=len(x), minutes=round((x[-1][1] - x[0][0]) / 60, 1)) for x in big],
        serial_burst_hours=round(serial / H, 2), parallel_burst_hours_estimate=round(parallel / H, 2),
        gpu_util_percent_during_execution=dict(median=statistics.median(util_in),
                                               p90=sorted(util_in)[int(0.9 * (len(util_in) - 1))]),
        gpu_memory_gib_during_execution=dict(median=round(statistics.median(mem_in), 2), max=round(max(mem_in), 2)),
        successful_jobs=len(ok), successful_exec_hours=round(sum(j['worker_wall_seconds'] for j in ok) / H, 2),
        failed_jobs=len(bad), failed_under_60s=sum(j['worker_wall_seconds'] < 60 for j in bad),
        failed_exec_hours=round(sum(j['worker_wall_seconds'] for j in bad) / H, 2))


def main():
    archive, out = sys.argv[1], Path(sys.argv[2])
    if out.exists():
        raise FileExistsError(out)
    result = dict(journals_16_runs=journals(), cactus_12h=cactus(archive))
    out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n')
    print(json.dumps(result, indent=1, ensure_ascii=False))


if __name__ == '__main__':
    main()
