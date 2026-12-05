"""A-3 runtime fixes on top of the checksum-pinned C0 overlay (reproduction/clean_ranking_v1).

Two behavioural changes to C0's agent.py and nothing else:

1. The feedback metric keeps a finite int as well as a float (as float). C0 kept only float,
   so a finished training run reported as `metric: 1` was marked buggy. bool, strings and
   NaN/inf count as missing, as a missing metric already did.
2. The hardware hint keeps "1/6 of visible cores" but caps it by the cores the process may
   use (CPU affinity, then the cgroup v2 or v1 CPU quota). C0 told a container with a
   15-core quota on a 128-core host to use 21 cores.
"""
import difflib
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
C0 = ROOT / 'reproduction/clean_ranking_v1'

HELPERS = '''

def finite_metric(value):
    """A finite int or float metric as float; bool, strings, None and NaN/inf become None."""
    import math
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def usable_cpu_cores(cgroup_root="/sys/fs/cgroup"):
    """CPUs this process may use: the affinity mask, capped by a cgroup v2 or v1 CPU quota."""
    try:
        cores = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        cores = os.cpu_count() or 1
    root = Path(cgroup_root)
    quota = None
    try:
        fields = (root / "cpu.max").read_text().split()
        if fields[0] != "max":
            quota = int(fields[0]) / int(fields[1])
    except (OSError, ValueError, IndexError, ZeroDivisionError):
        for folder in ("cpu", "cpu,cpuacct"):
            try:
                q = int((root / folder / "cpu.cfs_quota_us").read_text())
                p = int((root / folder / "cpu.cfs_period_us").read_text())
            except (OSError, ValueError):
                continue
            if q > 0 and p > 0:
                quota = q / p
            break
    if quota is not None:
        cores = min(cores, max(1, int(quota)))
    return max(1, cores)
'''

PATCHES = (
    ('logger = logging.getLogger("aide")\n',
     'logger = logging.getLogger("aide")\n' + HELPERS),
    ('        # Limit CPU core usage to 1/6 of total cores\n'
     '        total_cores = multiprocessing.cpu_count()\n'
     '        max_cores = max(1, total_cores // 6)\n',
     '        # Limit CPU core usage to 1/6 of total cores, capped by the cores this process may use\n'
     '        total_cores = multiprocessing.cpu_count()\n'
     '        max_cores = max(1, min(total_cores // 6, usable_cpu_cores()))\n'),
    ('        # if the metric isn\'t a float then fill the metric with the worst metric\n'
     '        if not isinstance(response.get("metric", None), float):\n'
     '            response["metric"] = None\n',
     '        # a finite int or float metric is kept (as float); anything else counts as missing\n'
     '        response["metric"] = finite_metric(response.get("metric", None))\n'),
)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def c0_agent():
    """C0's overlay agent.py, verified against C0's own manifest."""
    manifest = json.loads((C0 / 'manifest.json').read_text())
    raw = (C0 / 'overlay/agent.py').read_bytes()
    assert sha256(raw) == manifest['overlay_sha256']['agent.py'], 'C0 overlay agent.py changed'
    return raw.decode()


def patched(text):
    for old, new in PATCHES:
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    compile(text, 'agent.py', 'exec')
    return text


def build():
    base = c0_agent()
    text = patched(base)
    overlay = HERE / 'overlay'
    overlay.mkdir(exist_ok=True)
    (overlay / 'agent.py').write_text(text)
    diff = difflib.unified_diff(base.splitlines(True), text.splitlines(True),
                                fromfile='C0/agent.py', tofile='A3/agent.py')
    (HERE / 'A3.patch').write_text(''.join(diff))
    manifest = {
        'base': 'reproduction/clean_ranking_v1 (C0) overlay agent.py',
        'base_sha256': sha256(base.encode()),
        'c0_manifest_sha256': sha256((C0 / 'manifest.json').read_bytes()),
        'overlay_sha256': {'agent.py': sha256(text.encode())},
        'changes': ['feedback metric: keep finite int or float as float; bool, strings, NaN/inf count as missing',
                    'hardware hint: min(visible cores // 6, affinity and cgroup v2/v1 CPU quota), at least 1'],
        'scope': 'A-3 correctness fixes only; unit-tested offline, not yet exercised in an online run.',
    }
    (HERE / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    return manifest


if __name__ == '__main__':
    print(json.dumps(build(), indent=2))
