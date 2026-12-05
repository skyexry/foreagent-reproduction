"""Install the A-3 runtime fixes into a separate author checkout that already carries C0."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def install(destination):
    destination = Path(destination).resolve()
    manifest = json.loads((HERE / 'manifest.json').read_text())
    source_map = json.loads((ROOT / 'phase1-reproduction/SOURCES.json').read_text())
    protected = [ROOT / 'phase1-reproduction', ROOT / 'vendor/foreagent_upstream',
                 Path(source_map['source_roots']['author_checkout']).resolve()]
    if any(destination == p or p in destination.parents for p in protected):
        raise ValueError('Install into a separate checkout, preserving frozen author sources')
    agent = destination / 'mle-bench/agents/aide/aide/agent.py'
    if not (destination / 'C0_MANIFEST.json').exists() or not agent.exists() \
            or sha256(agent) != manifest['base_sha256']:
        raise ValueError('Destination must carry the exact C0 overlay; run clean_ranking_v1/install.py first')
    if (destination / 'RUNTIME_FIXES_MANIFEST.json').exists():
        raise ValueError('Runtime fixes already installed; preserve them')
    if sha256(HERE / 'overlay/agent.py') != manifest['overlay_sha256']['agent.py']:
        raise ValueError('Overlay checksum mismatch: agent.py')
    shutil.copyfile(HERE / 'overlay/agent.py', agent)
    (destination / 'RUNTIME_FIXES_MANIFEST.json').write_text(json.dumps(manifest, indent=2) + '\n')


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('destination', type=Path)
    install(p.parse_args().destination)
