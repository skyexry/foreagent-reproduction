"""Execution-capacity simulation, preregistered in protocol.md (commit 2508d36).

Replays the 15 verified author ForeAgent logs step by step and scores four changes
(V1 smoke test, V2 pipelining, V3 two-way shared-GPU execution, V4 parallel generation)
as successful executions per hour over completed steps. Expectations are exact: every
random branch and every resampled execution is enumerated, so there is no seed.
CPU only; no API, GPU, training or download.
"""
import argparse
import importlib.util
import itertools
import json
import re
import statistics
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location('replay', ROOT / 'experiments/memory-parent-replay-v1/run.py')
replay = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(replay)
chrono = replay.chrono

LINE = re.compile(r'^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3})\] (\w+): (.*)$')
LIMIT = 43200.0       # author time_limit
EXEC_TIMEOUT = 32400.0  # author exec.timeout
SMOKE = 120.0
DEFAULT = dict(p=0.6, f=0.10, sigma=1.25)
GRID = dict(p=(0.4, 0.6, 0.8), f=(0.05, 0.10, 0.20), sigma=(1.0, 1.25, 1.5))
COMBOS = {
    'V1': dict(v1=True), 'V2': dict(v2=True), 'V3': dict(v3=True), 'V4': dict(v4=True),
    'V1+V2': dict(v1=True, v2=True),
    'V1+V2+V3': dict(v1=True, v2=True, v3=True),
    'V1+V2+V3+V4': dict(v1=True, v2=True, v3=True, v4=True),
    'V2+V4': dict(v2=True, v4=True),
}
EXECUTION_BOUND = ('aerial-cactus-identification', 'histopathologic-cancer-detection',
                   'ventilator-pressure-prediction')
GATE_TASK = 'ventilator-pressure-prediction'


def stamp(text):
    return datetime.strptime(text, '%Y-%m-%d %H:%M:%S,%f').replace(tzinfo=timezone.utc).timestamp()


def parse(name, task, journal, log):
    """Cut the log into steps; durations from timestamps, outcomes from the journal."""
    maximize = task in chrono.MAXIMIZE
    nodes = {n['id']: n for n in journal['nodes']}
    n2p = journal['node2parent']
    steps, cur = [], None
    for match in map(LINE.match, log.splitlines()):
        if not match:
            continue
        t, msg = stamp(match[1]), match[3]
        if msg.startswith('Step '):
            if cur is not None:
                cur['end'] = t
            cur = dict(start=t, end=None, kind=None, parent=None, gen0=None, gen1=None,
                       cands=[], cmp1=None, execs=[], open=None)
            steps.append(cur)
        elif cur is None:
            continue
        elif msg.startswith('[search policy] drafting'):
            cur['kind'] = 'draft'
        elif msg.startswith('[search policy] debugging node'):
            cur['kind'], cur['parent'] = 'debug', msg.split()[-1]
        elif msg.startswith('[search policy] greedy node selected'):
            cur['kind'], cur['parent'] = 'improve', msg.split()[-1]
        elif msg.startswith('Agent is generating code'):
            cur['gen0'] = t
        elif msg.startswith(('Drafted new node', 'Debugged node')):
            cur['gen1'] = t
        elif msg.startswith('Generated improvement candidate'):
            cur['cands'].append(t)
            cur['gen1'] = t
        elif msg.startswith('World Model prediction completed'):
            cur['cmp1'] = t
        elif msg.startswith('REPL is executing code'):
            cur['open'] = dict(start=t, infra=False)
        elif msg.startswith('REPL child process'):
            cur['open']['infra'] = True
        elif msg.startswith('Agent is parsing execution results for node'):
            e, cur['open'] = cur['open'], None
            e.update(end=t, node=msg.split()[-1], parsed=None)
            cur['execs'].append(e)
        elif msg.startswith('Parsed results'):
            cur['execs'][-1]['parsed'] = t

    executed = {n['id'] for n in nodes.values() if n.get('is_skipped') is False and n.get('exec_time') is not None}
    parsed = [e['node'] for s in steps for e in s['execs']]
    assert sorted(parsed) == sorted(executed), (name, 'executed nodes differ from journal')
    done, censored = [s for s in steps if s['end'] is not None], steps[-1]
    assert censored['end'] is None and all(s['end'] is not None for s in steps[:-1])

    out, gaps = [], []
    for s in done:
        assert s['kind'] in ('draft', 'debug', 'improve') and s['gen0'] is not None and s['gen1'] is not None, name
        gen = s['gen1'] - s['gen0']
        calls, prev = [], s['gen0']
        for t in s['cands']:
            calls.append(t - prev)
            prev = t
        cmp_ = s['cmp1'] - s['gen1'] if s['cmp1'] is not None else 0.0
        execs = []
        for e in s['execs']:
            node = nodes[e['node']]
            if s['parent'] is not None:
                assert n2p.get(e['node']) == s['parent'], (name, e['node'], 'parent mismatch')
            d = e['end'] - e['start']
            fb = e['parsed'] - e['end'] if e['parsed'] is not None else 0.0
            gap = d - float(node['exec_time'])
            if not e['infra']:
                assert 0.0 <= gap <= 60.0, (name, e['node'], gap)
            gaps.append(gap)
            u = chrono.utility(node, maximize)
            if u is not None:
                kind = 'success'
            elif e['infra']:
                kind = 'infra'
            elif node.get('exc_type') == 'TimeoutError' or d >= EXEC_TIMEOUT:
                kind = 'timeout'
            else:
                kind = 'code'
            improved = False
            if s['kind'] == 'improve' and u is not None:
                pu = chrono.utility(nodes[s['parent']], maximize)
                assert pu is not None, (name, 'improve parent without a valid score')
                improved = u > pu
            execs.append(dict(node=e['node'], d=d, fb=fb, kind=kind, success=u is not None, improved=improved))
        total = s['end'] - s['start']
        misc = total - gen - cmp_ - sum(e['d'] + e['fb'] for e in execs)
        assert min([gen, cmp_] + calls + [e['d'] for e in execs] + [e['fb'] for e in execs]) >= 0, name
        assert misc >= -1e-6, (name, 'segments overlap')
        out.append(dict(kind=s['kind'], parent=s['parent'], total=total, gen=gen, calls=calls, cmp=cmp_,
                        execs=execs, fb=sum(e['fb'] for e in execs), misc=misc))
    window = censored['start'] - steps[0]['start']
    assert abs(window - sum(s['total'] for s in out)) < 1e-6
    fbs = [e['fb'] for s in out for e in s['execs']]
    calls = [c for s in out if s['kind'] == 'improve' for c in s['calls']]
    return dict(name=name, task=task, steps=out, window=window, censored=LIMIT - window,
                censored_kind=censored['kind'], median_fb=statistics.median(fbs),
                median_call=statistics.median(calls) if calls else None,
                gap_range=(min(gaps), max(gaps)))


def branches(e, cfg):
    """(probability, cost in seconds, counted as success) for one execution."""
    if not cfg.get('v1'):
        return [(1.0, e['d'], e['success'])]
    if e['kind'] == 'success':
        return [(1 - cfg['f'], SMOKE + e['d'], True), (cfg['f'], SMOKE, False)]
    if e['kind'] == 'code':
        return [(cfg['p'], min(e['d'], SMOKE), False), (1 - cfg['p'], SMOKE + e['d'], False)]
    return [(1.0, SMOKE + e['d'], False)]


def makespan(costs, two_lanes, sigma):
    if not two_lanes:
        return sum(costs)
    lanes = [0.0, 0.0]
    for c in costs:
        lanes[0 if lanes[0] <= lanes[1] else 1] += sigma * c
    return max(lanes)


def step_moments(step, pool, cfg, overlap_cap):
    """E[execution phase], E[successes], E[V2 saving] for one step."""
    two_lanes = bool(cfg.get('v3')) and step['kind'] == 'improve'
    extra = two_lanes and len(step['execs']) == 1 and bool(pool)
    options = [(1.0 / len(pool), x) for x in pool] if extra else [(1.0, None)]
    ex = en = saving = 0.0
    for weight, x in options:
        seq = step['execs'] + ([x] if x is not None else [])
        for combo in itertools.product(*(branches(e, cfg) for e in seq)):
            prob = weight
            for b in combo:
                prob *= b[0]
            phase = makespan([b[1] for b in combo], two_lanes, cfg.get('sigma', 1.0))
            ex += prob * phase
            en += prob * sum(b[2] for b in combo)
            invalid = x is not None and combo[-1][2] and x['improved']
            if overlap_cap is not None and not invalid:
                saving += prob * min(overlap_cap, phase)
    return ex, en, saving, extra


def evaluate(run, cfg):
    steps = run['steps']
    pool = [e for s in steps if s['kind'] == 'improve' for e in s['execs']]

    def gen(s):
        if cfg.get('v4') and s['kind'] == 'improve':
            return run['median_call'] + max(s['calls'])
        return s['gen']

    time = successes = 0.0
    valid_pairs = 0
    for j, s in enumerate(steps):
        nxt = steps[j + 1] if j + 1 < len(steps) else None
        cap = None
        if cfg.get('v2') and nxt is not None and nxt['kind'] == 'improve' \
                and nxt['parent'] not in {e['node'] for e in s['execs']}:
            cap = gen(nxt) + nxt['cmp']
            valid_pairs += 1
        ex, en, saving, extra = step_moments(s, pool, cfg, cap)
        time += gen(s) + s['cmp'] + ex + s['fb'] + (run['median_fb'] if extra else 0.0) + s['misc'] - saving
        successes += en
    return dict(time=time, successes=successes, v2_valid_pairs=valid_pairs)


def describe(run):
    execs = [e for s in run['steps'] for e in s['execs']]
    h = 3600.0
    code = [e for e in execs if e['kind'] == 'code']
    return dict(
        run=run['name'].split('_')[1][:8], window_hours=round(run['window'] / h, 3),
        censored_hours=round(run['censored'] / h, 3), censored_step=run['censored_kind'],
        steps=dict(Counter(s['kind'] for s in run['steps'])), executions=len(execs),
        successes=sum(e['success'] for e in execs),
        code_failures_early=sum(e['d'] <= SMOKE for e in code),
        code_failures_late=sum(e['d'] > SMOKE for e in code),
        code_failure_late_hours=round(sum(e['d'] for e in code if e['d'] > SMOKE) / h, 3),
        infra_failures=sum(e['kind'] == 'infra' for e in execs),
        infra_hours=round(sum(e['d'] for e in execs if e['kind'] == 'infra') / h, 3),
        timeouts=sum(e['kind'] == 'timeout' for e in execs),
        success_exec_hours=round(sum(e['d'] for e in execs if e['success']) / h, 3),
        generation_hours=round(sum(s['gen'] for s in run['steps']) / h, 3),
        comparison_hours=round(sum(s['cmp'] for s in run['steps']) / h, 3),
        improve_executions=sum(len(s['execs']) for s in run['steps'] if s['kind'] == 'improve'),
        improve_executions_beating_parent=sum(e['improved'] for s in run['steps'] for e in s['execs']),
        log_minus_journal_exec_seconds=[round(x, 1) for x in run['gap_range']])


def pooled(runs, cfg):
    base_t = sum(r['window'] for r in runs)
    base_s = sum(sum(e['success'] for s in r['steps'] for e in s['execs']) for r in runs)
    res = [evaluate(r, cfg) for r in runs]
    new_t, new_s = sum(x['time'] for x in res), sum(x['successes'] for x in res)
    return dict(rate_ratio=(new_s / new_t) / (base_s / base_t), time_ratio=base_t / new_t,
                successes_per_12h_base=base_s / base_t * LIMIT, successes_per_12h_new=new_s / new_t * LIMIT,
                v2_valid_pairs=sum(x['v2_valid_pairs'] for x in res))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('out', type=Path)
    args = ap.parse_args()
    runs = [parse(*row[:4]) for row in replay.load_runs() if row[0] != 'stanford-autodl-v2']
    assert len(runs) == 15
    for r in runs:  # V0 must reproduce the logged window and successes exactly.
        v0 = evaluate(r, {})
        assert abs(v0['time'] - r['window']) < 1e-6
        assert v0['successes'] == sum(e['success'] for s in r['steps'] for e in s['execs'])
    tasks = sorted({r['task'] for r in runs})
    by_task = {t: [r for r in runs if r['task'] == t] for t in tasks}

    per_task = {}
    for t in tasks:
        per_task[t] = {}
        for label, flags in COMBOS.items():
            per_task[t][label] = {k: round(v, 4) for k, v in pooled(by_task[t], {**DEFAULT, **flags}).items()}
    per_run = []
    for r in runs:
        row = describe(r)
        row['task'] = r['task']
        base = row['successes'] / r['window']
        row['rate_ratio'] = {}
        for label, flags in COMBOS.items():
            x = evaluate(r, {**DEFAULT, **flags})
            row['rate_ratio'][label] = round((x['successes'] / x['time']) / base, 4) if base else None
        per_run.append(row)
    grid = {}
    for t in EXECUTION_BOUND:
        grid[t] = []
        for p, f, sigma in itertools.product(GRID['p'], GRID['f'], GRID['sigma']):
            cfg = dict(p=p, f=f, sigma=sigma, **COMBOS['V1+V2+V3'])
            grid[t].append(dict(p=p, f=f, sigma=sigma,
                                rate_ratio=round(pooled(by_task[t], cfg)['rate_ratio'], 4)))

    vent = per_task[GATE_TASK]
    reassess = next(g['rate_ratio'] for g in grid[GATE_TASK]
                    if (g['p'], g['f'], g['sigma']) == (DEFAULT['p'], DEFAULT['f'], 1.0))
    gates = dict(
        G1=dict(metric='Ventilator V1+V2 rate ratio', value=vent['V1+V2']['rate_ratio'], threshold=1.25,
                passed=vent['V1+V2']['rate_ratio'] >= 1.25),
        G2=dict(metric='Ventilator V1+V2+V3 rate ratio, sigma=1.25', value=vent['V1+V2+V3']['rate_ratio'],
                threshold=1.5, passed=vent['V1+V2+V3']['rate_ratio'] >= 1.5),
        reassess=dict(metric='Ventilator V1+V2+V3 rate ratio, sigma=1.0', value=reassess, threshold=1.5,
                      triggered=reassess < 1.5))
    result = dict(experiment='execution-capacity-sim-v1', protocol_commit='2508d36',
                  defaults=DEFAULT, grid_axes=GRID, smoke_seconds=SMOKE, gates=gates,
                  per_task=per_task, grid_v1_v2_v3=grid, per_run=per_run)
    args.out.write_text(json.dumps(result, indent=1, ensure_ascii=False) + '\n')
    print(json.dumps(gates, indent=1))
    for t in tasks:
        print(t, {k: v['rate_ratio'] for k, v in per_task[t].items()})


if __name__ == '__main__':
    main()
