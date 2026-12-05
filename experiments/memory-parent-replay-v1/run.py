"""Parent-referenced replay: does execution memory's ranking of ten sibling candidates
predict whether the judge-picked, executed candidate beats its parent?

Batches, input verification and the utility rule are imported unchanged from the frozen
experiments/chronological-memory-v1/run.py. CPU only; no API, GPU, training or download.
"""
import argparse
import difflib
import importlib.util
import json
import math
import re
from collections import defaultdict
from pathlib import Path
from statistics import fmean

import numpy as np
from scipy.stats import rankdata
from sklearn.feature_extraction.text import TfidfVectorizer

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    'chrono', ROOT / 'experiments/chronological-memory-v1/run.py')
chrono = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chrono)

SEED = 20261205
PERMS = 1000
BOOT = 2000
TOKEN = r'[A-Za-z_][A-Za-z0-9_]*|\d+\.?\d*'
IDENT = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
ARMS = ('M1', 'M3', 'M2')


def load_runs():
    """Same 16 runs and SHA-256 checks as chronological-memory-v1."""
    hist = ROOT / 'experiments/historical-v1'
    inputs = {(r['run'], r['file']): r for r in json.loads((hist / 'source_manifest.json').read_text())}
    for run in json.loads((hist / 'summary.json').read_text())['per_run']:
        name = run['run']

        def read(file, name=name):
            spec = inputs[name, file]
            return chrono.read_verified(ROOT / 'data/historical' / spec['compressed_file'], spec['sha256'])
        yield (name, name.split('_')[0], json.loads(read('journal.json')),
               read('aide.log').decode(), run['verified_batches'])
    folder = ROOT / 'phase1-reproduction/records/stanford-autodl-v2/logs/exp'
    source = json.loads((ROOT / 'phase1-reproduction/SOURCES.json').read_text())
    hashes = {r['path']: r['sha256'] for r in source['files'] if 'sha256' in r}

    def local(file):
        path = folder / file
        return chrono.read_verified(path, hashes[str(path.relative_to(ROOT / 'phase1-reproduction'))])
    yield ('stanford-autodl-v2', 'stanford-covid-vaccine', json.loads(local('journal.json')),
           local('aide.log').decode(), 7)


def diff_doc(parent_code, child_code):
    out = []
    for line in difflib.unified_diff(parent_code.splitlines(), child_code.splitlines(), lineterm='', n=0):
        if line.startswith(('+++', '---', '@@')):
            continue
        if line.startswith('+'):
            out.append(line[1:])
        elif line.startswith('-'):
            out.append(IDENT.sub(lambda m: 'rm_' + m.group(0), line[1:]))
    return '\n'.join(out) or 'nochange'


def neighbours(history_docs, current_docs, stop_words):
    matrix = TfidfVectorizer(token_pattern=TOKEN, ngram_range=(1, 2), sublinear_tf=True,
                             stop_words=stop_words).fit_transform(history_docs + current_docs)
    n = len(history_docs)
    sims = (matrix[n:] @ matrix[:n].T).toarray()
    # History is ordered most recent first, so equal similarities fall back to recency.
    ix = np.argsort(-sims, axis=1, kind='stable')[:, :3]
    w = np.take_along_axis(sims, ix, axis=1) + 1e-9
    return ix, w / w.sum(axis=1, keepdims=True)


def norm_ranks(values):
    return (rankdata(np.asarray(values, dtype=float)) - 1) / (len(values) - 1)


def sibling_rank(values, i):
    me = values[:, i:i + 1]
    lower = (values < me).sum(axis=1)
    ties = (values == me).sum(axis=1) - 1
    return (lower + 0.5 * ties) / (values.shape[1] - 1)


def auc(r, y):
    pos, neg = r[y == 1], r[y == 0]
    if len(pos) == 0 or len(neg) == 0:
        return None
    d = pos[:, None] - neg[None, :]
    return float(((d > 0) + 0.5 * (d == 0)).mean())


def summarize(obs):
    by = defaultdict(list)
    for o in obs:
        by[o['task']].append(o)
    arrays = {t: (np.array([o['r'] for o in v]), np.array([o['y'] for o in v]),
                  np.array([o['perm'] for o in v])) for t, v in by.items()}
    macro_tasks = sorted(t for t, (r, y, _) in arrays.items() if len(y) >= 5 and 0 < y.sum() < len(y))
    per_task = {t: dict(n=int(len(y)), improved=int(y.sum()), improve_rate=float(y.mean()),
                        auc=auc(r, y) if t in macro_tasks else None,
                        memory_top_improve_rate=float(y[r == 1].mean()) if (r == 1).any() else None,
                        memory_lower_half_improve_rate=float(y[r < 0.5].mean()) if (r < 0.5).any() else None)
                for t, (r, y, _) in sorted(arrays.items())}
    out = dict(per_task=per_task, tasks_in_macro=macro_tasks,
               n_obs_in_macro=int(sum(len(arrays[t][1]) for t in macro_tasks)))
    if not macro_tasks:
        return out | dict(macro_auc=None)
    macro = fmean(per_task[t]['auc'] for t in macro_tasks)
    null = np.array([fmean(auc(arrays[t][2][:, p], arrays[t][1]) for t in macro_tasks)
                     for p in range(PERMS)])
    brng = np.random.default_rng(SEED + 1)
    boots = []
    for _ in range(BOOT):
        vals = []
        for t in macro_tasks:
            r, y, _ = arrays[t]
            pos, neg = r[y == 1], r[y == 0]
            vals.append(auc(np.concatenate([brng.choice(pos, len(pos)), brng.choice(neg, len(neg))]),
                            np.array([1] * len(pos) + [0] * len(neg))))
        boots.append(fmean(vals))
    return out | dict(macro_auc=macro, perm_p=float((1 + (null >= macro - 1e-12).sum()) / (1 + PERMS)),
                      null_mean=float(null.mean()), null_p95=float(np.percentile(null, 95)),
                      ci95=[float(x) for x in np.percentile(boots, [2.5, 97.5])])


def main():
    arg = argparse.ArgumentParser()
    arg.add_argument('out', type=Path, help='new output directory')
    out = arg.parse_args().out
    if out.exists():
        raise FileExistsError(out)
    rng = np.random.default_rng(SEED)
    rows, obs = [], {a: [] for a in ARMS}
    for name, task, journal, log, expected in load_runs():
        nodes = journal['nodes']
        byid = {n['id']: n for n in nodes}
        prefixes = {n['id'][:8]: n for n in nodes}
        assert len(prefixes) == len(nodes)
        parsed, groups = chrono.batches(log, prefixes)
        assert len(groups) == expected, (name, len(groups), expected)
        maximize = task in chrono.MAXIMIZE
        n2p = journal['node2parent']

        def util(n):
            return chrono.utility(n, maximize)
        for start, current in groups:
            parent_ids = {n2p[n['id']] for n in current}
            assert len(parent_ids) == 1
            parent = byid[parent_ids.pop()]
            first = min(n['step'] for n in current)

            def visible(n):
                return n['step'] < first and parsed.get(n['id'], math.inf) < start
            executed = [i for i, n in enumerate(current) if n.get('is_skipped') is False]
            pu = util(parent)
            row = dict(run=name, task=task, first_log_line=start, parent=parent['id'],
                       parent_valid=pu is not None, executed=[current[i]['id'] for i in executed])
            rows.append(row)
            if pu is None or not executed:
                continue
            ys = [int(util(current[i]) is not None and util(current[i]) > pu) for i in executed]
            row['y'] = ys
            hist1 = sorted((n for n in nodes if visible(n) and util(n) is not None),
                           key=lambda n: parsed[n['id']], reverse=True)[:10]
            deltas = []
            for n in nodes:
                if not visible(n) or n.get('is_skipped') is not False or n.get('exec_time') is None:
                    continue
                q = byid.get(n2p.get(n['id']))
                if q is None or util(q) is None or not visible(q):
                    continue
                cu = util(n)
                deltas.append((parsed[n['id']], n, q, cu - util(q) if cu is not None else -math.inf))
            deltas = sorted(deltas, key=lambda t: t[0], reverse=True)[:10]
            arms = {}
            if len(hist1) >= 3:
                arms['M1'] = ([n['code'] for n in hist1], [util(n) for n in hist1],
                              [n['code'] for n in current], None)
            if len(deltas) >= 3:
                labels = [d for *_, d in deltas]
                arms['M3'] = ([n.get('plan') or '' for _, n, _, _ in deltas], labels,
                              [n.get('plan') or '' for n in current], 'english')
                arms['M2'] = ([diff_doc(q['code'], n['code']) for _, n, q, _ in deltas], labels,
                              [diff_doc(parent['code'], n['code']) for n in current], None)
            for arm in ARMS:
                if arm not in arms:
                    continue
                hdocs, hlab, cdocs, stop = arms[arm]
                ix, w = neighbours(hdocs, cdocs, stop)
                base = norm_ranks(hlab)
                labels = np.vstack([base] + [rng.permutation(base) for _ in range(PERMS)])
                values = np.round(np.sum(labels[:, ix] * w, axis=2), 12)
                ranks = np.stack([sibling_rank(values, i) for i in executed], axis=1)
                row[arm] = dict(history=len(hlab), r=ranks[0].tolist(), values=values[0].tolist())
                for k, i in enumerate(executed):
                    obs[arm].append(dict(task=task, run=name, batch=start, r=float(ranks[0, k]),
                                         y=ys[k], perm=ranks[1:, k]))
    assert len(rows) == 136
    m3_batches = {(o['run'], o['batch']) for o in obs['M3']}
    summary = dict(
        batches=len(rows), batches_with_valid_parent=sum(r['parent_valid'] for r in rows),
        observations={a: len(v) for a, v in obs.items()},
        arms={a: summarize(v) for a, v in obs.items()},
        M1_on_M3_subset=summarize([o for o in obs['M1'] if (o['run'], o['batch']) in m3_batches]),
    )
    for a in ('M1', 'M3'):
        s = summary['arms'][a]
        summary['arms'][a]['gate_pass'] = bool(s.get('macro_auc') is not None and s['macro_auc'] >= 0.55
                                               and s['perm_p'] < 0.05)
    out.mkdir(parents=True)
    (out / 'rows.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
    (out / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps({a: {k: summary['arms'][a].get(k) for k in
                          ('macro_auc', 'perm_p', 'ci95', 'n_obs_in_macro', 'tasks_in_macro', 'gate_pass')}
                      for a in ARMS}, indent=1))
    print('M1 on M3 subset:', summary['M1_on_M3_subset'].get('macro_auc'),
          summary['M1_on_M3_subset'].get('perm_p'))


if __name__ == '__main__':
    main()
