"""Offline unit tests for the A-3 runtime fixes. No aide import, GPU, API or network.

Run: python3 -B reproduction/runtime_fixes_v1/test_runtime_fixes.py
"""
import ast
import hashlib
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
OVERLAY = HERE / 'overlay/agent.py'


def load(name):
    spec = importlib.util.spec_from_file_location(name, HERE / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def helpers(os_module=os):
    """Compile only the two new module-level functions from the built overlay."""
    tree = ast.parse(OVERLAY.read_text())
    body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ('finite_metric', 'usable_cpu_cores')]
    assert len(body) == 2
    namespace = {'os': os_module, 'Path': Path}
    exec(compile(ast.Module(body=body, type_ignores=[]), str(OVERLAY), 'exec'), namespace)
    return namespace['finite_metric'], namespace['usable_cpu_cores']


class Host128:
    """Stand-in for os on the reported host: 128 visible cores, affinity to all of them."""
    @staticmethod
    def sched_getaffinity(pid):
        return set(range(128))

    @staticmethod
    def cpu_count():
        return 128


class Host128NoAffinity:
    @staticmethod
    def cpu_count():
        return 128


finite_metric, usable_cpu_cores = helpers()
_, cores_on_128 = helpers(Host128)
_, cores_no_affinity = helpers(Host128NoAffinity)
build = load('build')
install = load('install')


class BuildTest(unittest.TestCase):
    def test_overlay_is_c0_plus_the_three_patches(self):
        self.assertEqual(build.patched(build.c0_agent()), OVERLAY.read_text())

    def test_manifest_pins_base_and_overlay(self):
        manifest = json.loads((HERE / 'manifest.json').read_text())
        c0 = json.loads((build.C0 / 'manifest.json').read_text())
        self.assertEqual(manifest['base_sha256'], c0['overlay_sha256']['agent.py'])
        self.assertEqual(manifest['overlay_sha256']['agent.py'], hashlib.sha256(OVERLAY.read_bytes()).hexdigest())

    def test_only_the_intended_lines_change(self):
        text = OVERLAY.read_text()
        self.assertIn('max_cores = max(1, min(total_cores // 6, usable_cpu_cores()))', text)
        self.assertIn('response["metric"] = finite_metric(response.get("metric", None))', text)
        self.assertNotIn('max_cores = max(1, total_cores // 6)\n', text)
        self.assertNotIn('if not isinstance(response.get("metric", None), float):', text)
        removed = [line for line in (HERE / 'A3.patch').read_text().splitlines()
                   if line.startswith('-') and not line.startswith('---')]
        self.assertEqual(len(removed), 5)


class MetricTest(unittest.TestCase):
    def test_kept(self):
        for value, expected in ((1, 1.0), (0, 0.0), (0.9731, 0.9731), (-2.5, -2.5), (10 ** 6, 1e6)):
            out = finite_metric(value)
            self.assertIs(type(out), float)
            self.assertEqual(out, expected)

    def test_missing(self):
        for value in (True, False, None, '0.97', [0.9], {'value': 1}, float('nan'), float('inf'), -float('inf')):
            self.assertIsNone(finite_metric(value), value)

    def test_integer_metric_no_longer_marks_node_buggy(self):
        # C0's rule turned an int into None, and `metric is None` alone sets is_buggy.
        c0_rule = lambda v: v if isinstance(v, float) else None
        self.assertIsNone(c0_rule(1))
        self.assertIsNotNone(finite_metric(1))


class CoresTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.visible = usable_cpu_cores(self.root / 'absent')  # no quota files: affinity or cpu_count

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def test_v2_quota_caps_on_this_machine(self):
        self.write('cpu.max', '100000 100000\n')
        self.assertEqual(usable_cpu_cores(self.root), 1)

    def test_v2_quota_on_128_core_host(self):
        self.write('cpu.max', '1500000 100000\n')
        self.assertEqual(cores_on_128(self.root), 15)

    def test_v2_fractional_quota_floors_to_one(self):
        self.write('cpu.max', '50000 100000\n')
        self.assertEqual(usable_cpu_cores(self.root), 1)

    def test_v2_unlimited(self):
        self.write('cpu.max', 'max 100000\n')
        self.assertEqual(usable_cpu_cores(self.root), self.visible)
        self.assertEqual(cores_on_128(self.root), 128)

    def test_v1_quota(self):
        self.write('cpu/cpu.cfs_quota_us', '1500000\n')
        self.write('cpu/cpu.cfs_period_us', '100000\n')
        self.assertEqual(cores_on_128(self.root), 15)
        self.assertEqual(cores_no_affinity(self.root), 15)

    def test_v1_combined_controller_folder(self):
        self.write('cpu,cpuacct/cpu.cfs_quota_us', '200000\n')
        self.write('cpu,cpuacct/cpu.cfs_period_us', '100000\n')
        self.assertEqual(cores_on_128(self.root), 2)

    def test_v1_unlimited(self):
        self.write('cpu/cpu.cfs_quota_us', '-1\n')
        self.write('cpu/cpu.cfs_period_us', '100000\n')
        self.assertEqual(cores_on_128(self.root), 128)

    def test_malformed_files_fall_back(self):
        self.write('cpu.max', 'garbage\n')
        self.assertEqual(usable_cpu_cores(self.root), self.visible)

    def test_hint_matches_the_reported_container(self):
        # The patched prompt line on a 128-core host: 15-core quota -> 15 (C0 wrote 21); no quota -> 21 as before.
        self.write('cpu.max', '1500000 100000\n')
        self.assertEqual(max(1, 128 // 6), 21)
        self.assertEqual(max(1, min(128 // 6, cores_on_128(self.root))), 15)
        self.assertEqual(max(1, min(128 // 6, cores_on_128(self.root / 'absent'))), 21)


class InstallTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dest = Path(self.tmp.name) / 'checkout'
        self.agent = self.dest / 'mle-bench/agents/aide/aide/agent.py'
        self.agent.parent.mkdir(parents=True)
        self.agent.write_text(build.c0_agent())
        (self.dest / 'C0_MANIFEST.json').write_text('{}\n')

    def tearDown(self):
        self.tmp.cleanup()

    def test_installs_once(self):
        install.install(self.dest)
        self.assertEqual(self.agent.read_bytes(), OVERLAY.read_bytes())
        self.assertTrue((self.dest / 'RUNTIME_FIXES_MANIFEST.json').exists())
        with self.assertRaises(ValueError):
            install.install(self.dest)

    def test_refuses_without_exact_c0(self):
        self.agent.write_text(self.agent.read_text() + '\n# drift\n')
        with self.assertRaises(ValueError):
            install.install(self.dest)

    def test_refuses_frozen_sources(self):
        with self.assertRaises(ValueError):
            install.install(install.ROOT / 'phase1-reproduction')


if __name__ == '__main__':
    unittest.main(verbosity=2)
