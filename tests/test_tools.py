import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / 'scripts/agents_map_tools.sh'


def git(cwd: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    merged_env = os.environ.copy()
    merged_env.setdefault('GIT_AUTHOR_NAME', 'Test')
    merged_env.setdefault('GIT_AUTHOR_EMAIL', 'test@example.com')
    merged_env.setdefault('GIT_COMMITTER_NAME', 'Test')
    merged_env.setdefault('GIT_COMMITTER_EMAIL', 'test@example.com')
    if env:
        merged_env.update(env)
    return subprocess.run(
        ['git', '-C', str(cwd), *args],
        capture_output=True, text=True, check=True, env=merged_env,
    )


@unittest.skipUnless(shutil.which('git'), 'git is required for tool tests')
class ToolsTests(unittest.TestCase):
    def run_tools(self, *args) -> subprocess.CompletedProcess:
        return subprocess.run(['bash', str(TOOLS), *args], capture_output=True, text=True)

    def test_sync_plan_independent_baselines_and_routing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git(root, 'init', '-b', 'main')
            (root / 'crates/core/src').mkdir(parents=True)
            (root / 'crates/web/src').mkdir(parents=True)
            (root / 'crates/core/src/lib.rs').write_text('pub fn core_v1() {}\n')
            (root / 'crates/web/src/lib.rs').write_text('pub fn web_v1() {}\n')
            (root / 'crates/AGENTS.md').write_text('# Crates Layer\n')
            (root / 'crates/core/AGENTS.md').write_text(
                '# Core\n\n## 本地契约与同步点\n\n- **`core_v1`**: 保持稳定。\n'
            )
            (root / 'crates/web/AGENTS.md').write_text('# Web\n')
            (root / 'AGENTS.md').write_text(
                '[Crates](crates/AGENTS.md)\n[Core](crates/core/AGENTS.md)\n[Web](crates/web/AGENTS.md)\n\n'
                '| 代码改动 | 同步更新 |\n|---|---|\n'
                '| `crates/core/**` | [crates/core/AGENTS.md](crates/core/AGENTS.md) |\n'
                '| `ghost/removed/**` | [AGENTS.md](AGENTS.md) |\n'
            )
            git(root, 'add', '.')
            git(root, 'commit', '-m', 'init')

            # Commit 2: 只修改 core 代码（不更新 core/AGENTS.md），并顺便更新 web/AGENTS.md 使其基线更新到最新
            (root / 'crates/core/src/lib.rs').write_text('pub fn core_v2() {}\n')
            (root / 'crates/web/AGENTS.md').write_text('# Web\nUpdated\n')
            git(root, 'add', '.')
            git(root, 'commit', '-m', 'update core and web doc')

            res = self.run_tools('sync-plan', '--json', str(root))
            self.assertEqual(res.returncode, 0, res.stderr)
            plan = json.loads(res.stdout)

            by_doc = {t['doc']: t for t in plan['targets']}
            self.assertIn('crates/core/AGENTS.md', by_doc)
            self.assertIn('crates/AGENTS.md', by_doc)  # 公开入口 lib.rs 变更联动父层组篇
            self.assertNotIn('crates/web/AGENTS.md', by_doc)

            core_entry = by_doc['crates/core/AGENTS.md']
            self.assertIn('public_surface', core_entry['reasons'])
            self.assertIn('core_v1', core_entry['assertion_candidates'])
            self.assertTrue(any(r['pattern'] == 'ghost/removed/**' for r in plan['stale_mapping_rows']))

    def test_sync_plan_hierarchical_mapping_and_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git(root, 'init', '-b', 'main')
            (root / 'groups/auth/api').mkdir(parents=True)
            (root / 'groups/billing/api').mkdir(parents=True)
            (root / 'groups/auth/api/login.py').write_text('def login(): pass\n')
            (root / 'groups/billing/api/pay.py').write_text('def pay(): pass\n')
            (root / 'groups/auth/AGENTS.md').write_text(
                '# Auth\n\n| 代码改动 | 同步更新 |\n|---|---|\n'
                '| `api/**` | [groups/auth/AGENTS.md](AGENTS.md) |\n'
            )
            (root / 'groups/billing/AGENTS.md').write_text('# Billing\n')
            (root / 'AGENTS.md').write_text(
                '[Auth](groups/auth/AGENTS.md)\n[Billing](groups/billing/AGENTS.md)\n'
            )
            git(root, 'add', '.')
            git(root, 'commit', '-m', 'init')

            (root / 'groups/auth/api/login.py').write_text('def login_v2(): pass\n')
            (root / 'groups/billing/api/pay.py').write_text('def pay_v2(): pass\n')
            git(root, 'add', '.')
            git(root, 'commit', '-m', 'change both')

            res = self.run_tools('sync-plan', '--scope', 'groups/auth', '--json', str(root))
            self.assertEqual(res.returncode, 0, res.stderr)
            plan = json.loads(res.stdout)
            docs = {t['doc'] for t in plan['targets']}
            self.assertEqual(docs, {'groups/auth/AGENTS.md'})
            self.assertTrue(any(r.startswith('mapping:groups/auth/AGENTS.md') for r in plan['targets'][0]['reasons']))

    def test_sync_plan_non_git_degrades_gracefully(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'AGENTS.md').write_text('# Non-git\n')
            res = self.run_tools('sync-plan', '--json', str(root))
            self.assertEqual(res.returncode, 0, res.stderr)
            plan = json.loads(res.stdout)
            self.assertFalse(plan['git']['is_git_repo'])
            self.assertTrue(plan['git']['limitations'])

    def test_audit_metrics_freshness_matrix_and_weighted_loc(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git(root, 'init', '-b', 'main')
            (root / 'mod_a').mkdir()
            (root / 'data').mkdir()
            (root / 'mod_a/core.py').write_text('\n'.join(f'x_{i} = {i}' for i in range(100)) + '\n')
            (root / 'data/big.json').write_text('{\n' + ',\n'.join(f'  "k{i}": {i}' for i in range(100)) + '\n}\n')
            (root / 'mod_a/AGENTS.md').write_text('# Mod A\n')
            (root / 'AGENTS.md').write_text('[ModA](mod_a/AGENTS.md)\n')
            git(root, 'add', '.')
            git(root, 'commit', '-m', 'init', env={
                'GIT_AUTHOR_DATE': '2026-01-01T00:00:00+0000',
                'GIT_COMMITTER_DATE': '2026-01-01T00:00:00+0000',
            })

            # 10 天后只改代码不改文档
            (root / 'mod_a/core.py').write_text('\n'.join(f'y_{i} = {i}' for i in range(100)) + '\n')
            git(root, 'add', 'mod_a/core.py')
            git(root, 'commit', '-m', 'churn mod_a', env={
                'GIT_AUTHOR_DATE': '2026-01-11T00:00:00+0000',
                'GIT_COMMITTER_DATE': '2026-01-11T00:00:00+0000',
            })

            res = self.run_tools('audit-metrics', '--since', '2025-01-01', '--json', str(root))
            self.assertEqual(res.returncode, 0, res.stderr)
            metrics = json.loads(res.stdout)
            matrix = {row['doc']: row for row in metrics['freshness_matrix']}
            self.assertEqual(matrix['mod_a/AGENTS.md']['commits_after_doc'], 1)
            self.assertAlmostEqual(matrix['mod_a/AGENTS.md']['lag_days'], 10.0, places=0)

            size_by_dir = {row['dir']: row for row in metrics['size_summary']}
            # Python (W=1.0, ~100 行) 应明显高于同约 102 行 JSON (W=0.08)
            self.assertGreater(size_by_dir['mod_a']['weighted_loc'], size_by_dir['data']['weighted_loc'] * 5)

    def test_ci_check_merge_base_isolation_and_strict_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git(root, 'init', '-b', 'main')
            (root / 'a').mkdir()
            (root / 'b').mkdir()
            (root / 'a/one.py').write_text('x = 1\n')
            (root / 'b/two.py').write_text('y = 2\n')
            (root / 'a/AGENTS.md').write_text('# A\n')
            (root / 'b/AGENTS.md').write_text('# B\n')
            (root / 'AGENTS.md').write_text(
                '[A](a/AGENTS.md)\n[B](b/AGENTS.md)\n\n'
                '| 代码改动 | 同步更新 |\n|---|---|\n'
                '| `a/**` | [a/AGENTS.md](a/AGENTS.md) |\n'
                '| `b/**` | [b/AGENTS.md](b/AGENTS.md) |\n'
            )
            git(root, 'add', '.')
            git(root, 'commit', '-m', 'base')

            # 从 main 拉出 feature 分支改 a/ 但没改 a/AGENTS.md
            git(root, 'checkout', '-b', 'feat')
            (root / 'a/one.py').write_text('x = 2\n')
            git(root, 'add', '.')
            git(root, 'commit', '-m', 'feat change a')

            # 同时 main 上别人改了 b/ 且没改 b/AGENTS.md（测试 merge-base 隔离）
            git(root, 'checkout', 'main')
            (root / 'b/two.py').write_text('y = 99\n')
            git(root, 'add', '.')
            git(root, 'commit', '-m', 'main change b')

            git(root, 'checkout', 'feat')
            warn_res = self.run_tools('ci-check', '--base', 'main', '--format', 'json', str(root))
            self.assertEqual(warn_res.returncode, 0, warn_res.stderr)
            ci_data = json.loads(warn_res.stdout)
            unsynced = {item['doc'] for item in ci_data['unsynced_docs']}
            self.assertEqual(unsynced, {'a/AGENTS.md'})  # b/AGENTS.md 被 merge-base 隔离，不误伤 PR

            strict_res = self.run_tools('ci-check', '--base', 'main', '--strict-mapping', '--format', 'github', str(root))
            self.assertEqual(strict_res.returncode, 1)
            self.assertIn('::error file=a/AGENTS.md', strict_res.stdout)

    def test_large_repo_performance_benchmark(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 模拟大型 monorepo：50 模块 × 10 子目录 × 5 文件 = 2,500+ 文件，500+ 目录，51 篇 AGENTS.md
            nav_lines = ['# Root Map\n']
            for m in range(50):
                mod_dir = root / f'packages/mod_{m:02d}'
                mod_dir.mkdir(parents=True)
                nav_lines.append(f'- [mod_{m:02d}](packages/mod_{m:02d}/AGENTS.md)')
                (mod_dir / 'AGENTS.md').write_text(f'# Mod {m}\n\n`sub_00/file_0.ts`\n')
                for s in range(10):
                    sub_dir = mod_dir / f'sub_{s:02d}'
                    sub_dir.mkdir()
                    for f in range(5):
                        (sub_dir / f'file_{f}.ts').write_text(f'export const v_{f} = {f};\n')
            (root / 'AGENTS.md').write_text('\n'.join(nav_lines) + '\n')

            t0 = time.monotonic()
            chk = self.run_tools('audit-metrics', '--json', str(root))
            elapsed_metrics = time.monotonic() - t0
            self.assertEqual(chk.returncode, 0, chk.stderr)
            self.assertLess(elapsed_metrics, 5.0, f'audit-metrics too slow: {elapsed_metrics:.2f}s')

            chk_script = Path(__file__).resolve().parents[1] / 'scripts/check_agents_docs.sh'
            t1 = time.monotonic()
            res = subprocess.run(
                ['bash', str(chk_script), '--structure', '--json', str(root)],
                capture_output=True, text=True,
            )
            elapsed_check = time.monotonic() - t1
            self.assertEqual(res.returncode, 0, res.stderr)
            payload = json.loads(res.stdout)
            self.assertEqual(payload['doc_count'], 51)
            self.assertEqual(payload['errors'], [])
            self.assertLess(elapsed_check, 5.0, f'checker --structure too slow: {elapsed_check:.2f}s')


if __name__ == '__main__':
    unittest.main()
