#!/usr/bin/env python3
"""AGENTS Map 确定性工程工具链（仅依赖 Python 3 标准库）。

提供三个面向大型项目与 CI 的子命令：
- sync-plan     : 收集各 AGENTS.md 独立基线与 diff，计算信号 1/2 路由及映射表腐烂
- audit-metrics : 产出高变更目录 × 文档新鲜度矩阵 + 子树加权代码量（tokei 或内置近似）
- ci-check      : 面向 PR / CI 的零 LLM 门禁（链接/可达性/失效断言 + PR 映射漂移检查）
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from bisect import bisect_left
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from agents_map_common import (  # noqa: E402
    RepoFilter,
    discover_agents_docs,
    is_source_file,
    load_config,
    matches_any_pattern,
    nearest_agents_doc,
)
from check_agents_docs import run_check  # noqa: E402

# splitting.md 语言密度系数表（以 Rust/Python = 1.0 为基线）
LANG_WEIGHTS = {
    'C': 1.1,
    'Rust': 1.0, 'Python': 1.0, 'Ruby': 1.0,
    'TypeScript': 0.9, 'Swift': 0.9,
    'Go': 0.8, 'JavaScript': 0.8, 'C++': 0.8, 'CPP': 0.8, 'PHP': 0.8,
    'C#': 0.7, 'CSharp': 0.7, 'Kotlin': 0.7, 'Java': 0.7, 'Scala': 0.7,
    'Dart': 0.8, 'Zig': 0.9, 'Vue': 0.7, 'Svelte': 0.7,
    'HTML': 0.25, 'CSS': 0.25, 'SCSS': 0.25, 'SQL': 0.3,
    'JSON': 0.08, 'YAML': 0.08, 'TOML': 0.05, 'XML': 0.08,
    'Markdown': 0.0,
}

EXT_TO_LANG = {
    '.c': 'C', '.h': 'C',
    '.rs': 'Rust', '.py': 'Python', '.rb': 'Ruby',
    '.ts': 'TypeScript', '.tsx': 'TypeScript', '.mts': 'TypeScript', '.cts': 'TypeScript',
    '.swift': 'Swift',
    '.go': 'Go',
    '.js': 'JavaScript', '.jsx': 'JavaScript', '.mjs': 'JavaScript', '.cjs': 'JavaScript',
    '.cpp': 'C++', '.cc': 'C++', '.cxx': 'C++', '.hpp': 'C++', '.hh': 'C++', '.hxx': 'C++', '.mm': 'C++', '.m': 'C',
    '.php': 'PHP',
    '.cs': 'C#', '.kt': 'Kotlin', '.kts': 'Kotlin', '.java': 'Java', '.scala': 'Scala',
    '.dart': 'Dart', '.zig': 'Zig', '.vue': 'Vue', '.svelte': 'Svelte',
    '.html': 'HTML', '.htm': 'HTML', '.css': 'CSS', '.scss': 'SCSS', '.sql': 'SQL',
    '.json': 'JSON', '.yaml': 'YAML', '.yml': 'YAML', '.toml': 'TOML', '.xml': 'XML',
    '.md': 'Markdown',
}

ENTRY_FILE_NAMES = frozenset({
    'lib.rs', 'mod.rs', 'main.rs',
    'index.ts', 'index.tsx', 'index.js', 'index.jsx', 'index.mjs', 'index.mts',
    '__init__.py', 'doc.go', 'Package.swift', 'composer.json',
})

TOP_LEVEL_WATCH_DIRS = ('scripts/', 'tests/', 'sdks/', '.github/', 'docs/')

LINK_OR_CODE_RE = re.compile(r'\[[^\]]*\]\(([^)\s]+)\)|`([^`\n]+)`')
BOLD_OR_CODE_RE = re.compile(r'\*\*([^*\n]+)\*\*|`([^`\n]+)`')


def _run_git(root: Path, args: list[str], binary: bool = False, timeout: int = 15):
    if not shutil.which('git'):
        return None
    try:
        return subprocess.run(
            ['git', '-C', str(root), *args],
            capture_output=True,
            text=not binary,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def get_git_status_info(root: Path) -> dict:
    """探测 git 仓库可用性、HEAD 与浅克隆状态。"""
    info = {
        'is_git_repo': False,
        'has_head': False,
        'is_shallow': False,
        'limitations': [],
    }
    res = _run_git(root, ['rev-parse', '--is-inside-work-tree'])
    if not res or res.returncode != 0 or res.stdout.strip() != 'true':
        info['limitations'].append('非 git 仓库或 git 不可用，缺失提交基线与历史变更集，需退化为全量审查')
        return info
    info['is_git_repo'] = True

    head_res = _run_git(root, ['rev-parse', '--verify', 'HEAD'])
    if head_res and head_res.returncode == 0:
        info['has_head'] = True
    else:
        info['limitations'].append('仓库尚无提交记录（无 HEAD），仅检查暂存区与工作区文件')

    shallow_res = _run_git(root, ['rev-parse', '--is-shallow-repository'])
    if shallow_res and shallow_res.returncode == 0 and shallow_res.stdout.strip() == 'true':
        info['is_shallow'] = True
        info['limitations'].append('浅克隆仓库（shallow clone），历史可能不完整，请勿报告全面覆盖')
    return info


def batch_doc_baselines(root: Path, doc_rels: list[str]) -> dict[str, dict | None]:
    """用单次 git log 批量获取所有已跟踪 AGENTS.md 的最近一次修改提交。"""
    result: dict[str, dict | None] = {rel: None for rel in doc_rels}
    if not doc_rels:
        return result

    ls_res = _run_git(root, ['ls-files', '-z', '--', *doc_rels], binary=True)
    if not ls_res or ls_res.returncode != 0:
        return result
    tracked = {
        p.decode('utf-8', errors='replace')
        for p in ls_res.stdout.split(b'\x00')
        if p
    }
    remaining = set(tracked)
    if not remaining:
        return result

    try:
        proc = subprocess.Popen(
            ['git', '-C', str(root), 'log', '--format=__CMT__%H\t%ct', '--name-only', '-z', '--', *sorted(tracked)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        return result

    cur_hash: str | None = None
    cur_ts: int | None = None
    buf = b''
    try:
        assert proc.stdout is not None
        while remaining:
            chunk = proc.stdout.read(65536)
            if not chunk:
                break
            buf += chunk
            parts = buf.split(b'\x00')
            buf = parts.pop()
            for raw in parts:
                token = raw.decode('utf-8', errors='replace').lstrip('\n')
                if not token:
                    continue
                if token.startswith('__CMT__'):
                    meta = token[7:].split('\t', 1)
                    cur_hash = meta[0]
                    cur_ts = int(meta[1]) if len(meta) > 1 and meta[1].isdigit() else None
                elif cur_hash and token in remaining:
                    result[token] = {'commit': cur_hash, 'timestamp': cur_ts}
                    remaining.remove(token)
                    if not remaining:
                        break
        if buf and remaining:
            token = buf.decode('utf-8', errors='replace').lstrip('\n')
            if token and not token.startswith('__CMT__') and cur_hash and token in remaining:
                result[token] = {'commit': cur_hash, 'timestamp': cur_ts}
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
        else:
            proc.wait()
    return result


def parse_git_diff_raw(raw_bytes: bytes) -> list[dict]:
    """解析 `git diff --raw -z` 输出，精确提取 mode、status、old_path、new_path。"""
    tokens = [t.decode('utf-8', errors='replace') for t in raw_bytes.split(b'\x00')]
    entries = []
    i = 0
    n = len(tokens)
    while i < n:
        meta = tokens[i]
        if not meta:
            i += 1
            continue
        if not meta.startswith(':'):
            i += 1
            continue
        cols = meta[1:].split()
        if len(cols) < 5:
            i += 1
            continue
        old_mode, new_mode, _, _, status = cols[:5]
        is_submodule = (old_mode == '160000' or new_mode == '160000')
        if status.startswith(('R', 'C')) and i + 2 < n:
            old_path, new_path = tokens[i + 1], tokens[i + 2]
            i += 3
        elif i + 1 < n:
            old_path, new_path = None, tokens[i + 1]
            i += 2
        else:
            break
        entries.append({
            'status': status,
            'old_path': old_path,
            'new_path': new_path,
            'is_submodule': is_submodule,
        })
    return entries


def is_excluded_rel_path(rel_posix: str, repo_filter: RepoFilter) -> bool:
    """判断相对仓库根的文件路径是否落在排除目录或 submodule 内部。"""
    if matches_any_pattern(rel_posix, repo_filter.cfg['exclude_paths']):
        return True
    for sm in repo_filter.submodules:
        if rel_posix == sm or rel_posix.startswith(sm + '/'):
            return True
    for ign in repo_filter.ignored_dirs:
        if rel_posix == ign or rel_posix.startswith(ign + '/'):
            return True
    parts = rel_posix.split('/')[:-1]
    if any(part in repo_filter.cfg['exclude_dirs'] for part in parts):
        return True
    return False


def glob_to_regex(pattern: str) -> re.Pattern:
    """将常见路径 glob（含 ** 与尾部 /）编译为正则。"""
    pat = pattern.strip().removeprefix('./').removeprefix('/')
    if pat.endswith('/'):
        pat += '**'
    if '*' not in pat and '?' not in pat:
        # 既匹配精确文件也匹配以此命名的目录前缀
        return re.compile('^' + re.escape(pat) + '(?:/.*)?$')
    i = 0
    out = ['^']
    n = len(pat)
    while i < n:
        if pat[i:i + 3] == '**/':
            out.append('(?:.*/)?')
            i += 3
        elif pat[i:i + 2] == '**':
            out.append('.*')
            i += 2
        elif pat[i] == '*':
            out.append('[^/]*')
            i += 1
        elif pat[i] == '?':
            out.append('[^/]')
            i += 1
        else:
            out.append(re.escape(pat[i]))
            i += 1
    out.append('$')
    return re.compile(''.join(out))


def _resolve_doc_target(raw_target: str, source_doc: Path, root: Path) -> str | None:
    """将映射表目标解析为相对仓库根的 AGENTS.md 路径。"""
    t = raw_target.strip().strip('<>').split('#')[0].split('?')[0].rstrip('/')
    if not t or '://' in t or t.startswith('mailto:'):
        return None
    cand = (root / t.lstrip('/')) if t.startswith('/') else (source_doc.parent / t)
    resolved = cand.resolve()
    if not (resolved == root or resolved.is_relative_to(root)):
        return None
    if resolved.is_dir():
        resolved = resolved / 'AGENTS.md'
    elif resolved.name != 'AGENTS.md' and not resolved.suffix:
        resolved = resolved / 'AGENTS.md'
    if resolved.name != 'AGENTS.md':
        return None
    return resolved.relative_to(root).as_posix()


def parse_mapping_tables(root: Path, docs: list[Path]) -> list[dict]:
    """从根篇及各级路由篇中解析「代码改动 → 同步更新」映射表（支持 P2 分级路由）。"""
    rules = []
    for doc in docs:
        try:
            lines = doc.read_text(encoding='utf-8').splitlines()
        except OSError:
            continue
        doc_rel = doc.relative_to(root).as_posix()
        doc_dir_rel = '' if doc.parent == root else doc.parent.relative_to(root).as_posix()
        i = 0
        while i < len(lines) - 1:
            line = lines[i].strip()
            sep = lines[i + 1].strip()
            if line.startswith('|') and sep.startswith('|') and '-' in sep and re.match(r'^\|[\s:|\-]+\|$', sep):
                headers = [h.strip().lower() for h in line.strip('|').split('|')]
                is_mapping_header = (
                    len(headers) >= 2
                    and any(k in headers[0] for k in ('代码改动', 'code change', '变更', '改动', '路径', 'path'))
                    and any(k in headers[1] for k in ('同步', '更新', 'sync', 'target', 'agents', 'doc'))
                )
                if is_mapping_header:
                    j = i + 2
                    while j < len(lines) and lines[j].strip().startswith('|'):
                        row_line = lines[j].strip()
                        cols = [c.strip() for c in row_line.strip('|').split('|')]
                        if len(cols) >= 2:
                            left, right = cols[0], cols[1]
                            patterns = [m for m in re.findall(r'`([^`\n]+)`', left) if m.strip()]
                            targets = []
                            for link_m in LINK_OR_CODE_RE.finditer(right):
                                raw_t = link_m.group(1) or link_m.group(2)
                                if not raw_t:
                                    continue
                                norm_t = _resolve_doc_target(raw_t, doc, root)
                                if norm_t and norm_t not in targets:
                                    targets.append(norm_t)
                            if patterns and targets:
                                normalized_pats = []
                                for p in patterns:
                                    p_clean = p.strip()
                                    root_relative = p_clean.startswith('/')
                                    explicit_local = p_clean.startswith('./')
                                    p_clean = p_clean.removeprefix('./').removeprefix('/')
                                    if doc_dir_rel and not root_relative and (
                                        explicit_local or (p_clean != doc_dir_rel and not p_clean.startswith(doc_dir_rel + '/'))
                                    ):
                                        p_clean = f'{doc_dir_rel}/{p_clean}'
                                    normalized_pats.append({
                                        'raw': p,
                                        'effective': p_clean,
                                        'regex': glob_to_regex(p_clean),
                                    })
                                rules.append({
                                    'source_doc': doc_rel,
                                    'line': j + 1,
                                    'left': left,
                                    'patterns': normalized_pats,
                                    'targets': targets,
                                })
                        j += 1
                    i = j
                    continue
            i += 1
    return rules


def extract_assertion_candidates(doc_path: Path, limit: int = 25) -> list[str]:
    """提取文档「契约/同步点/禁止事项」小节下的加粗断言与反引号标识符清单，供 Agent 做信号 3 核查。"""
    try:
        lines = doc_path.read_text(encoding='utf-8').splitlines()
    except OSError:
        return []
    in_section = False
    seen = set()
    candidates = []
    for ln in lines:
        stripped = ln.strip()
        if stripped.startswith('#'):
            lower = stripped.lower()
            in_section = any(k in lower for k in ('契约', '同步点', '禁止', 'contract', 'forbidden', 'prohibit', 'invariant'))
            continue
        if not in_section:
            continue
        for m in BOLD_OR_CODE_RE.finditer(ln):
            val = (m.group(1) or m.group(2) or '').strip().strip('`').strip()
            if val and len(val) >= 2 and val not in seen:
                seen.add(val)
                candidates.append(val)
                if len(candidates) >= limit:
                    return candidates
    return candidates


def is_public_entry_file(rel_posix: str) -> bool:
    name = Path(rel_posix).name
    if name in ENTRY_FILE_NAMES:
        return True
    if name.endswith(('.h', '.hpp', '.hh')) and ('include/' in rel_posix or '/src/' not in rel_posix):
        return True
    return False


def _collect_tracked_files(root: Path, repo_filter: RepoFilter) -> list[str]:
    res = _run_git(root, ['ls-files', '-z'], binary=True)
    if res and res.returncode == 0:
        files = []
        for raw in res.stdout.split(b'\x00'):
            if not raw:
                continue
            p = raw.decode('utf-8', errors='replace')
            if not is_excluded_rel_path(p, repo_filter):
                files.append(p)
        return files
    out = []
    for current, dirs, filenames in os.walk(root, followlinks=False):
        base = Path(current)
        dirs[:] = [d for d in dirs if not repo_filter.is_doc_prunable(base, d)]
        for fn in filenames:
            out.append((base / fn).relative_to(root).as_posix())
    return out


def _pattern_matches_tracked_file(pattern: dict, tracked_files: list[str]) -> bool:
    prefix = re.split(r'[*?]', pattern['effective'], maxsplit=1)[0]
    for index in range(bisect_left(tracked_files, prefix), len(tracked_files)):
        path = tracked_files[index]
        if not path.startswith(prefix):
            break
        if pattern['regex'].match(path):
            return True
    return False


def _collect_local_changes(root: Path, has_head: bool, repo_filter: RepoFilter) -> tuple[list[dict], list[dict]]:
    """收集暂存、未暂存与未跟踪的本地变更。"""
    changes = []
    submodule_changes = []
    if has_head:
        for diff_args in (['--cached', 'HEAD'], []):
            res = _run_git(root, ['diff', '--raw', '-z', '--find-renames=40%', *diff_args, '--'], binary=True)
            if res and res.returncode == 0:
                for item in parse_git_diff_raw(res.stdout):
                    if item['is_submodule']:
                        submodule_changes.append(item)
                    elif not is_excluded_rel_path(item['new_path'], repo_filter):
                        changes.append(item)
        untracked = _run_git(root, ['ls-files', '--others', '--exclude-standard', '-z'], binary=True)
        if untracked and untracked.returncode == 0:
            for raw in untracked.stdout.split(b'\x00'):
                if not raw:
                    continue
                p = raw.decode('utf-8', errors='replace')
                if not is_excluded_rel_path(p, repo_filter):
                    changes.append({'status': '?', 'old_path': None, 'new_path': p, 'is_submodule': False})
    else:
        st = _run_git(root, ['status', '--porcelain', '-z', '-uall'], binary=True)
        if st and st.returncode == 0:
            tokens = [t.decode('utf-8', errors='replace') for t in st.stdout.split(b'\x00') if t]
            for tok in tokens:
                if len(tok) < 4:
                    continue
                p = tok[3:]
                if not is_excluded_rel_path(p, repo_filter):
                    changes.append({'status': tok[:2].strip() or '?', 'old_path': None, 'new_path': p, 'is_submodule': False})
    return changes, submodule_changes


def _normalize_scope_prefix(root: Path, scope: str | None) -> str | None:
    if not scope:
        return None
    cand = Path(scope)
    resolved = (cand if cand.is_absolute() else root / cand).resolve()
    if resolved == root:
        return None
    if resolved.is_relative_to(root):
        return resolved.relative_to(root).as_posix().rstrip('/')
    return scope.strip().strip('/')


def _path_in_scope(rel_posix: str, scope_prefix: str | None) -> bool:
    if not scope_prefix:
        return True
    return rel_posix == scope_prefix or rel_posix.startswith(scope_prefix + '/')


def _doc_relevant_to_scope(doc_rel: str, scope_prefix: str | None) -> bool:
    doc_dir = Path(doc_rel).parent.as_posix()
    return _path_in_scope(doc_dir, scope_prefix) or (
        scope_prefix is not None and (doc_dir == '.' or _path_in_scope(scope_prefix, doc_dir))
    )


def _collect_doc_index(root: Path, repo_filter: RepoFilter) -> tuple[list[Path], list[str], dict[str, str]]:
    """发现全仓 AGENTS.md 并返回 (路径列表, 相对路径列表, {目录相对路径: 文档相对路径})。"""
    all_docs = discover_agents_docs(root, repo_filter)
    all_doc_rels = [d.relative_to(root).as_posix() for d in all_docs]
    doc_dirs = {
        ('.' if Path(rel).parent == Path('.') else Path(rel).parent.as_posix()): rel
        for rel in all_doc_rels
    }
    return all_docs, all_doc_rels, doc_dirs


def _route_change_signals(
    change: dict,
    root: Path,
    doc_dirs: dict[str, str],
    mapping_rules: list[dict],
    include_ancestor_signal: bool = True,
) -> list[tuple[str, str, dict]]:
    """对单条变更计算信号 1（结构性）与信号 2（映射表），返回 [(doc_rel, reason, meta)]。"""
    new_p = change['new_path']
    old_p = change['old_path']
    status = change['status']
    dir_keys = doc_dirs.keys()
    hits: list[tuple[str, str, dict]] = []

    anc_dir = nearest_agents_doc(new_p, dir_keys)
    if anc_dir is not None:
        target_doc = doc_dirs[anc_dir]
        pub = is_public_entry_file(new_p)
        if include_ancestor_signal:
            hits.append((target_doc, 'nearest_ancestor', {'path': new_p, 'public': pub}))
        if pub:
            hits.append((target_doc, 'public_surface', {'path': new_p, 'public': True}))
            # 公开入口变化联动父级路由/组篇「跨层边界」
            if anc_dir != '.':
                parent_anc = nearest_agents_doc(anc_dir, dir_keys)
                if parent_anc is not None:
                    hits.append((doc_dirs[parent_anc], 'child_public_surface', {'path': new_p, 'public': True}))

    if status.startswith('R') and old_p and Path(old_p).parent != Path(new_p).parent:
        pair = {'from': old_p, 'to': new_p, 'status': status}
        for p_side in (old_p, new_p):
            p_anc = nearest_agents_doc(p_side, dir_keys)
            if p_anc is not None:
                hits.append((doc_dirs[p_anc], 'cross_dir_rename', {'rename': pair}))
    elif status in ('A', 'D', '?'):
        for watch in TOP_LEVEL_WATCH_DIRS:
            if new_p.startswith(watch):
                watch_doc = watch.rstrip('/') + '/AGENTS.md'
                if (root / watch_doc).is_file():
                    hits.append((watch_doc, 'top_level_dir_change', {'path': new_p}))
        if not include_ancestor_signal and anc_dir is not None and is_public_entry_file(new_p):
            hits.append((doc_dirs[anc_dir], 'entry_or_structure_change', {'path': new_p}))

    for rule in mapping_rules:
        if any(pat['regex'].match(new_p) or (old_p and pat['regex'].match(old_p)) for pat in rule['patterns']):
            reason = f'mapping:{rule["source_doc"]}#L{rule["line"]}'
            for td in rule['targets']:
                hits.append((td, reason, {'path': new_p}))
    return hits


def compute_sync_plan(
    root: Path,
    scope: str | None = None,
    base_ref: str | None = None,
    config_path: Path | None = None,
) -> dict:
    """运行信号 1（结构性）与信号 2（映射表），产出按目标 AGENTS.md 分组的 sync 计划。"""
    root = root.resolve()
    cfg = load_config(root, config_path)
    repo_filter = RepoFilter(root, cfg)
    scope_prefix = _normalize_scope_prefix(root, scope)
    git_info = get_git_status_info(root)

    all_docs, all_doc_rels, doc_dirs = _collect_doc_index(root, repo_filter)
    baselines = batch_doc_baselines(root, all_doc_rels) if git_info['has_head'] else {rel: None for rel in all_doc_rels}
    local_changes, local_submodules = _collect_local_changes(root, git_info['has_head'], repo_filter)
    tracked_files = sorted(_collect_tracked_files(root, repo_filter))
    mapping_rules = parse_mapping_tables(root, all_docs)

    unique_patterns = {pat['effective']: pat for rule in mapping_rules for pat in rule['patterns']}
    pattern_matches = {
        effective: _pattern_matches_tracked_file(pattern, tracked_files)
        for effective, pattern in unique_patterns.items()
    }
    stale_mapping_rows = [
        {
            'source_doc': rule['source_doc'],
            'line': rule['line'],
            'pattern': pat_info['raw'],
            'targets': rule['targets'],
        }
        for rule in mapping_rules
        for pat_info in rule['patterns']
        if not pattern_matches[pat_info['effective']]
    ]

    routed_targets: dict[str, dict] = {}
    submodule_events: list[dict] = []
    seen_sub_keys: set[tuple[str, str]] = set()

    def record_submodule(change: dict) -> None:
        new_p, old_p = change['new_path'], change['old_path']
        if not _path_in_scope(new_p, scope_prefix) and not (old_p and _path_in_scope(old_p, scope_prefix)):
            return
        key = (new_p, change['status'])
        if key not in seen_sub_keys:
            seen_sub_keys.add(key)
            submodule_events.append(change)

    def ensure_target(doc_rel: str) -> dict:
        if doc_rel not in routed_targets:
            base_info = baselines.get(doc_rel)
            routed_targets[doc_rel] = {
                'doc': doc_rel,
                'baseline': base_ref or (base_info['commit'] if base_info else None),
                'exists': (root / doc_rel).is_file(),
                'reasons': set(),
                'matched_changes': [],
                'renames': [],
                'public_surface_touched': False,
                'assertion_candidates': extract_assertion_candidates(root / doc_rel) if (root / doc_rel).is_file() else [],
            }
        return routed_targets[doc_rel]

    def apply_change(change: dict, rules: list[dict], doc_candidates: set[str] | None = None) -> None:
        new_p, old_p = change['new_path'], change['old_path']
        if new_p == 'AGENTS.md' or new_p.endswith('/AGENTS.md'):
            return
        if scope_prefix and not _path_in_scope(new_p, scope_prefix) and not (old_p and _path_in_scope(old_p, scope_prefix)):
            return
        for doc_rel, reason, meta in _route_change_signals(change, root, doc_dirs, rules, include_ancestor_signal=True):
            if doc_candidates is not None and doc_rel not in doc_candidates:
                continue
            entry = ensure_target(doc_rel)
            entry['reasons'].add(reason)
            if meta.get('public'):
                entry['public_surface_touched'] = True
            p = meta.get('path')
            if p and p not in entry['matched_changes'] and len(entry['matched_changes']) < 40:
                entry['matched_changes'].append(p)
            rn = meta.get('rename')
            if rn and rn not in entry['renames'] and len(entry['renames']) < 20:
                entry['renames'].append(rn)

    if git_info['has_head']:
        docs_by_anchor: dict[str, set[str] | None] = {}
        no_baseline_docs = 0
        if base_ref:
            docs_by_anchor[base_ref] = None
        else:
            # 规则或跨目录重命名可把作用域内变更路由到仓库任意文档，并按其自身基线取 diff。
            for rel, info in baselines.items():
                if info and info.get('commit'):
                    docs_by_anchor.setdefault(info['commit'], set()).add(rel)
                else:
                    no_baseline_docs += 1
        if no_baseline_docs:
            git_info['limitations'].append(
                f'{no_baseline_docs} 篇文档无历史提交基线（未提交或浅克隆），需结合完整审查'
            )
        for anchor, doc_candidates in docs_by_anchor.items():
            rules = mapping_rules if doc_candidates is None else [
                rule for rule in mapping_rules if doc_candidates.intersection(rule['targets'])
            ]
            res = _run_git(root, ['diff', '--raw', '-z', '--find-renames=40%', f'{anchor}..HEAD', '--'], binary=True)
            if not res or res.returncode != 0:
                git_info['limitations'].append(f'无法读取基线 {anchor} 至 HEAD 的变更，需结合完整审查')
                continue
            for entry in parse_git_diff_raw(res.stdout):
                if entry['is_submodule']:
                    record_submodule(entry)
                elif not is_excluded_rel_path(entry['new_path'], repo_filter):
                    apply_change(entry, rules, doc_candidates)

    for ch in local_changes:
        apply_change(ch, mapping_rules)
    for ch in local_submodules:
        record_submodule(ch)

    targets_list = []
    for doc_rel in sorted(routed_targets.keys()):
        item = routed_targets[doc_rel]
        item['outside_scope'] = not _path_in_scope(doc_rel, scope_prefix)
        item['reasons'] = sorted(item['reasons'])
        targets_list.append(item)

    return {
        'root': str(root),
        'scope': scope_prefix or '.',
        'git': git_info,
        'doc_count': len(all_doc_rels),
        'baselines': baselines,
        'targets': targets_list,
        'stale_mapping_rows': stale_mapping_rows,
        'submodule_pointer_changes': submodule_events,
    }


def _scan_dir_structure_counts(root: Path, repo_filter: RepoFilter, scope_prefix: str | None) -> tuple[dict[str, int], dict[str, int]]:
    """只做目录树遍历统计直接源文件与直接子目录数（不读取文件内容，用于搭配 tokei）。"""
    dir_direct_sources: dict[str, int] = {}
    dir_child_dirs: dict[str, int] = {}
    walk_root = (root / scope_prefix) if scope_prefix else root
    if not walk_root.is_dir():
        return dir_direct_sources, dir_child_dirs
    for current, dirs, files in os.walk(walk_root, followlinks=False):
        base = Path(current)
        kept = sorted(d for d in dirs if not repo_filter.is_struct_prunable(base, d))
        dirs[:] = kept
        rel_dir = '.' if base == root else base.relative_to(root).as_posix()
        dir_direct_sources[rel_dir] = sum(1 for fn in files if is_source_file(fn))
        dir_child_dirs[rel_dir] = len(kept)
    return dir_direct_sources, dir_child_dirs


def _weighted_loc_builtin(root: Path, repo_filter: RepoFilter, scope_prefix: str | None) -> dict:
    """无 tokei 时使用的纯 Python 加权代码量近似统计（按 splitting.md 密度表）。"""
    dir_loc: dict[str, float] = {}
    dir_direct_sources: dict[str, int] = {}
    dir_child_dirs: dict[str, set[str]] = {}

    walk_root = (root / scope_prefix) if scope_prefix else root
    if not walk_root.is_dir():
        return {'engine': 'builtin-weighted', 'nodes': {}}

    for current, dirs, files in os.walk(walk_root, followlinks=False):
        base = Path(current)
        kept = sorted(d for d in dirs if not repo_filter.is_struct_prunable(base, d))
        dirs[:] = kept
        rel_dir = '.' if base == root else base.relative_to(root).as_posix()
        dir_child_dirs.setdefault(rel_dir, set()).update(kept)

        local_weighted = 0.0
        direct_src = 0
        for fn in files:
            if is_source_file(fn):
                direct_src += 1
            ext = Path(fn).suffix.lower()
            lang = EXT_TO_LANG.get(ext)
            if not lang:
                continue
            weight = LANG_WEIGHTS.get(lang, 0.5)
            if weight <= 0:
                continue
            try:
                loc = 0
                with (base / fn).open('r', encoding='utf-8', errors='ignore') as fh:
                    for raw_ln in fh:
                        s = raw_ln.strip()
                        if not s or s.startswith(('//', '#', '/*', '*')):
                            continue
                        loc += 1
                local_weighted += loc * weight
            except OSError:
                continue

        dir_direct_sources[rel_dir] = direct_src
        # 向上累加子树加权代码量直到 root
        cur = base
        while True:
            cur_rel = '.' if cur == root else cur.relative_to(root).as_posix()
            dir_loc[cur_rel] = dir_loc.get(cur_rel, 0.0) + local_weighted
            if cur == root:
                break
            cur = cur.parent

    nodes = {}
    for d in sorted(dir_loc.keys()):
        nodes[d] = {
            'weighted_loc': int(round(dir_loc[d])),
            'direct_sources': dir_direct_sources.get(d, 0),
            'direct_child_dirs': len(dir_child_dirs.get(d, set())),
        }
    return {'engine': 'builtin-weighted', 'nodes': nodes}


def _weighted_loc_tokei(root: Path, scope_prefix: str | None) -> dict | None:
    """若 PATH 中有 tokei，调用单次 `tokei --output json` 按目录树聚合。"""
    if not shutil.which('tokei'):
        return None
    target = (root / scope_prefix) if scope_prefix else root
    try:
        res = subprocess.run(
            ['tokei', '--output', 'json', str(target)],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0 or not res.stdout.strip():
        return None
    try:
        data = json.loads(res.stdout)
    except json.JSONDecodeError:
        return None

    dir_loc: dict[str, float] = {}
    for lang, info in data.items():
        if lang == 'Total' or not isinstance(info, dict):
            continue
        weight = LANG_WEIGHTS.get(lang, 0.5)
        if weight <= 0:
            continue
        for report in info.get('reports', []):
            fname = report.get('name', '')
            code = report.get('stats', {}).get('code', 0)
            if not fname or not code:
                continue
            try:
                fpath = Path(fname).resolve()
                cur = fpath.parent
                while cur == root or cur.is_relative_to(root):
                    rel = '.' if cur == root else cur.relative_to(root).as_posix()
                    dir_loc[rel] = dir_loc.get(rel, 0.0) + code * weight
                    if cur == root:
                        break
                    cur = cur.parent
            except OSError:
                continue
    return {'engine': 'tokei', 'dir_loc': {k: int(round(v)) for k, v in dir_loc.items()}}


def compute_audit_metrics(
    root: Path,
    since: str = '3.months',
    scope: str | None = None,
    top: int = 20,
    config_path: Path | None = None,
) -> dict:
    """计算高变更 × 文档新鲜度矩阵与子树加权代码量。"""
    root = root.resolve()
    cfg = load_config(root, config_path)
    repo_filter = RepoFilter(root, cfg)
    scope_prefix = _normalize_scope_prefix(root, scope)
    git_info = get_git_status_info(root)

    _, doc_rels, doc_dirs = _collect_doc_index(root, repo_filter)
    baselines = batch_doc_baselines(root, doc_rels) if git_info['has_head'] else {rel: None for rel in doc_rels}
    now_ts = int(time.time())

    # 统计高变更目录与各文档责任域滞后情况
    doc_churn: dict[str, dict] = {
        rel: {
            'doc': rel,
            'doc_timestamp': baselines[rel]['timestamp'] if baselines.get(rel) else None,
            'commits_in_window': 0,
            'commits_after_doc': 0,
            'files_touched': set(),
            'last_code_timestamp': None,
        }
        for rel in doc_rels
    }
    dir_churn: dict[str, int] = {}

    if git_info['has_head']:
        log_args = ['log', f'--since={since}', '--format=__CMT__%ct', '--name-only', '-z']
        if scope_prefix:
            log_args.extend(['--', scope_prefix])
        res = _run_git(root, log_args, binary=True, timeout=30)
        if res and res.returncode == 0:
            cur_ts = 0
            commit_docs_seen: set[str] = set()
            commit_dirs_seen: set[str] = set()
            for raw in res.stdout.split(b'\x00'):
                tok = raw.decode('utf-8', errors='replace').lstrip('\n')
                if not tok:
                    continue
                if tok.startswith('__CMT__'):
                    cur_ts = int(tok[7:]) if tok[7:].isdigit() else 0
                    commit_docs_seen.clear()
                    commit_dirs_seen.clear()
                    continue
                if tok == 'AGENTS.md' or tok.endswith('/AGENTS.md'):
                    continue
                if is_excluded_rel_path(tok, repo_filter):
                    continue
                parent_rel = '.' if Path(tok).parent == Path('.') else Path(tok).parent.as_posix()
                if parent_rel not in commit_dirs_seen:
                    dir_churn[parent_rel] = dir_churn.get(parent_rel, 0) + 1
                    commit_dirs_seen.add(parent_rel)
                anc_dir = nearest_agents_doc(tok, doc_dirs.keys())
                if anc_dir is not None:
                    drel = doc_dirs[anc_dir]
                    rec = doc_churn[drel]
                    rec['files_touched'].add(tok)
                    if rec['last_code_timestamp'] is None or cur_ts > rec['last_code_timestamp']:
                        rec['last_code_timestamp'] = cur_ts
                    if drel not in commit_docs_seen:
                        rec['commits_in_window'] += 1
                        if rec['doc_timestamp'] is None or cur_ts > rec['doc_timestamp']:
                            rec['commits_after_doc'] += 1
                        commit_docs_seen.add(drel)

    freshness_matrix = []
    for rel, rec in doc_churn.items():
        if not _doc_relevant_to_scope(rel, scope_prefix):
            continue
        lag_days = None
        if rec['last_code_timestamp'] and rec['doc_timestamp']:
            diff_sec = rec['last_code_timestamp'] - rec['doc_timestamp']
            lag_days = max(0, round(diff_sec / 86400, 1))
        elif rec['last_code_timestamp'] and rec['doc_timestamp'] is None:
            lag_days = round((now_ts - rec['last_code_timestamp']) / 86400, 1)
        freshness_matrix.append({
            'doc': rel,
            'outside_scope': not _path_in_scope(rel, scope_prefix),
            'commits_in_window': rec['commits_in_window'],
            'commits_after_doc': rec['commits_after_doc'],
            'unique_files_touched': len(rec['files_touched']),
            'lag_days': lag_days,
        })
    freshness_matrix.sort(
        key=lambda x: (x['commits_after_doc'], x['commits_in_window'], x['lag_days'] or 0),
        reverse=True,
    )

    top_churn_dirs = [
        {'dir': d, 'commits': c, 'nearest_doc': doc_dirs.get(nearest_agents_doc(d + '/x', doc_dirs.keys()) or '', None)}
        for d, c in sorted(dir_churn.items(), key=lambda kv: kv[1], reverse=True)[:top]
    ]

    # 计算子树加权代码量与结构指标（有 tokei 时不重复打开所有源文件）
    tokei_res = _weighted_loc_tokei(root, scope_prefix)
    if tokei_res:
        engine = tokei_res['engine']
        dir_srcs, dir_children = _scan_dir_structure_counts(root, repo_filter, scope_prefix)
        all_dirs = sorted(set(dir_srcs.keys()) | set(tokei_res['dir_loc'].keys()))
        nodes_map = {
            d: {
                'weighted_loc': tokei_res['dir_loc'].get(d, 0),
                'direct_sources': dir_srcs.get(d, 0),
                'direct_child_dirs': dir_children.get(d, 0),
            }
            for d in all_dirs
        }
    else:
        builtin_stats = _weighted_loc_builtin(root, repo_filter, scope_prefix)
        engine = builtin_stats['engine']
        nodes_map = builtin_stats['nodes']

    node_rows = []
    for d, metrics in nodes_map.items():
        wloc = metrics['weighted_loc']
        depth = 0 if d == '.' else d.count('/') + 1
        if depth > 3 and not scope_prefix:
            continue
        signals = []
        if wloc > 30000:
            signals.append('>30k 加权代码量')
        if metrics['direct_sources'] > cfg['thresholds']['min_sources']:
            signals.append(f'文件扇出({metrics["direct_sources"]})')
        if metrics['direct_child_dirs'] > cfg['thresholds']['max_child_dirs']:
            signals.append(f'目录扇出({metrics["direct_child_dirs"]})')
        node_rows.append({
            'dir': d,
            'weighted_loc': wloc,
            'direct_sources': metrics['direct_sources'],
            'direct_child_dirs': metrics['direct_child_dirs'],
            'has_doc': (d in doc_dirs),
            'signals': signals,
        })
    node_rows.sort(key=lambda r: r['weighted_loc'], reverse=True)

    return {
        'root': str(root),
        'scope': scope_prefix or '.',
        'since': since,
        'git': git_info,
        'loc_engine': engine,
        'doc_count': len(doc_rels),
        'freshness_matrix': freshness_matrix[:top],
        'top_churn_dirs': top_churn_dirs,
        'size_summary': node_rows[:max(top, 30)],
    }


def _resolve_commit(root: Path, ref: str) -> str | None:
    res = _run_git(root, ['rev-parse', '--verify', '--end-of-options', f'{ref}^{{commit}}'])
    return res.stdout.strip() if res and res.returncode == 0 else None


def _detect_default_base(root: Path) -> str | None:
    for ref in ('origin/main', 'origin/master', 'main', 'master', 'HEAD~1'):
        if _resolve_commit(root, ref):
            return ref
    return None


def _collect_ci_diff(root: Path, base_ref: str | None, head_ref: str) -> tuple[str | None, list[dict], str | None]:
    base_commit = _resolve_commit(root, base_ref) if base_ref else None
    if not base_commit:
        return None, [], f'无法解析 PR 基准 {base_ref or "(未找到默认基准)"}，请获取基准分支并检查 --base'
    head_commit = _resolve_commit(root, head_ref)
    if not head_commit:
        return None, [], f'无法解析 PR 目标 {head_ref}，请检查 --head'
    if head_commit != _resolve_commit(root, 'HEAD'):
        return None, [], f'PR 目标 {head_ref} 与工作树当前提交不同，请在所选提交的干净工作树中运行检查'
    status = _run_git(root, ['status', '--porcelain', '--untracked-files=normal', '--ignore-submodules=all'], binary=True)
    if not status or status.returncode != 0:
        return None, [], '无法验证 PR 工作树状态'
    if status.stdout:
        return None, [], 'PR 工作树包含本地变更，请在所选提交的干净工作树中运行检查'

    # 使用 merge-base，排除 PR 分叉后基准分支新增的提交。
    merge_base = _run_git(root, ['merge-base', base_commit, head_commit])
    if not merge_base or merge_base.returncode != 0 or not merge_base.stdout.strip():
        return None, [], f'无法找到 {base_ref} 与 {head_ref} 的共同祖先，请检查引用并获取完整历史'
    diff_base = merge_base.stdout.strip()
    diff = _run_git(root, ['diff', '--raw', '-z', '--find-renames=40%', diff_base, head_commit, '--'], binary=True)
    if not diff or diff.returncode != 0:
        return diff_base, [], f'无法读取 {base_ref} 至 {head_ref} 的 PR 变更'
    return diff_base, parse_git_diff_raw(diff.stdout), None


def compute_ci_check(
    root: Path,
    base_ref: str | None = None,
    head_ref: str = 'HEAD',
    strict_mapping: bool = False,
    strict_stale: bool = False,
    config_path: Path | None = None,
) -> dict:
    """面向 PR / CI 的零 LLM 门禁检查。"""
    root = root.resolve()
    chosen_base = base_ref or _detect_default_base(root)
    diff_base, changed_entries, git_error = _collect_ci_diff(root, chosen_base, head_ref)
    git_errors = [{'kind': 'git_diff', 'message': git_error}] if git_error else []
    check_res = {'errors': [], 'warnings': [], 'structure': []}
    if not git_error:
        check_res = run_check(root, structure=True, config_path=config_path)
        if changed_entries:
            cfg = load_config(root, config_path)
            repo_filter = RepoFilter(root, cfg)
            all_docs, _, doc_dirs = _collect_doc_index(root, repo_filter)
            mapping_rules = parse_mapping_tables(root, all_docs)
    stale_paths = [s for s in check_res['structure'] if s['kind'] == 'stale_path']

    touched_docs = {
        e['new_path'] for e in changed_entries
        if e['new_path'] == 'AGENTS.md' or e['new_path'].endswith('/AGENTS.md')
    }
    expected_sync: dict[str, set[str]] = {}

    for entry in changed_entries:
        if entry['is_submodule']:
            continue
        new_p = entry['new_path']
        if new_p in touched_docs or is_excluded_rel_path(new_p, repo_filter):
            continue
        for doc_rel, reason, _ in _route_change_signals(entry, root, doc_dirs, mapping_rules, include_ancestor_signal=False):
            expected_sync.setdefault(doc_rel, set()).add(reason)

    unsynced_docs = [
        {'doc': doc, 'reasons': sorted(reasons)}
        for doc, reasons in sorted(expected_sync.items())
        if doc not in touched_docs
    ]

    exit_errors = [*git_errors, *check_res['errors']]
    if strict_stale:
        exit_errors.extend({'doc': s['path'], 'kind': 'stale_path', 'message': s['message']} for s in stale_paths)
    if strict_mapping:
        exit_errors.extend({
            'doc': u['doc'],
            'kind': 'unsynced_mapping',
            'message': f'{u["doc"]}: 本次变更命中映射/结构规则({", ".join(u["reasons"])})但未更新该文档',
        } for u in unsynced_docs)

    return {
        'root': str(root),
        'base': chosen_base,
        'diff_base': diff_base,
        'head': head_ref,
        'strict_mapping': strict_mapping,
        'strict_stale': strict_stale,
        'doc_errors': check_res['errors'],
        'git_errors': git_errors,
        'warnings': check_res['warnings'],
        'stale_paths': stale_paths,
        'unsynced_docs': unsynced_docs,
        'failed': bool(exit_errors),
        'blocking_errors': exit_errors,
    }


def _print_sync_plan_text(plan: dict) -> None:
    print(f'=== sync-plan ({plan["root"]} | scope={plan["scope"]} | docs={plan["doc_count"]}) ===')
    for lim in plan['git']['limitations']:
        print(f'  [limit] {lim}')
    if plan['stale_mapping_rows']:
        print('\n[映射表腐烂行（匹配 0 个 tracked 文件）]')
        for row in plan['stale_mapping_rows']:
            print(f'  - {row["source_doc"]}#L{row["line"]}: `{row["pattern"]}` -> {", ".join(row["targets"])}')
    if plan['submodule_pointer_changes']:
        print('\n[Submodule 指针变更（只报告，不改镜像内容）]')
        for sub in plan['submodule_pointer_changes']:
            print(f'  - {sub["status"]} {sub["new_path"]}')
    if not plan['targets']:
        print('\n未检测到命中任何 AGENTS.md 的代码变更（未命中仅表示基于现有信号无可检测漂移）。')
        return
    print(f'\n[路由命中文档 ({len(plan["targets"])} 篇)]')
    for t in plan['targets']:
        anchor = (t['baseline'] or 'NO_BASELINE')[:10]
        pub = ' | 涉及公开入口' if t['public_surface_touched'] else ''
        exist_tag = '' if t['exists'] else ' [目标文档不存在]'
        scope_tag = ' [作用域外，仅报告]' if t['outside_scope'] else ''
        print(f'  * {t["doc"]}{exist_tag}{scope_tag} (anchor={anchor}{pub})')
        print(f'    信号: {", ".join(t["reasons"])}')
        if t['matched_changes']:
            sample = ', '.join(t['matched_changes'][:6])
            extra = f' ...(+{len(t["matched_changes"]) - 6})' if len(t['matched_changes']) > 6 else ''
            print(f'    变更: {sample}{extra}')
        if t['renames']:
            for rn in t['renames'][:4]:
                print(f'    搬移: {rn["from"]} -> {rn["to"]} ({rn["status"]})')
        if t['assertion_candidates']:
            print(f'    信号3待核对标识符: {", ".join(t["assertion_candidates"][:8])}')


def _print_audit_metrics_text(metrics: dict) -> None:
    print(f'=== audit-metrics ({metrics["root"]} | scope={metrics["scope"]} | since={metrics["since"]} | loc={metrics["loc_engine"]}) ===')
    for lim in metrics['git']['limitations']:
        print(f'  [limit] {lim}')
    print('\n[高变更 × 文档新鲜度矩阵]')
    print('| 文档 | 窗口提交 | 文档后提交 | 滞后天数 | 触及文件 |')
    print('|---|---|---|---|---|')
    for row in metrics['freshness_matrix']:
        lag = f'{row["lag_days"]}d' if row['lag_days'] is not None else '-'
        doc_label = row['doc'] + ('（作用域外）' if row['outside_scope'] else '')
        print(f'| {doc_label} | {row["commits_in_window"]} | {row["commits_after_doc"]} | {lag} | {row["unique_files_touched"]} |')
    print('\n[子树加权代码量 Top]')
    print('| 目录 | 加权代码量 | 直接源文件 | 直接子目录 | 有篇 | 信号 |')
    print('|---|---|---|---|---|---|')
    for row in metrics['size_summary'][:20]:
        sig = ', '.join(row['signals']) if row['signals'] else '-'
        has_doc = 'Y' if row['has_doc'] else 'N'
        print(f'| {row["dir"]} | {row["weighted_loc"]} | {row["direct_sources"]} | {row["direct_child_dirs"]} | {has_doc} | {sig} |')


def _print_ci_check_text(res: dict, fmt: str) -> None:
    if fmt == 'github':
        for err in res['git_errors']:
            print(f'::error title=AGENTS Map Git Error::{err["message"]}')
        for err in res['doc_errors']:
            file_arg = err.get('doc', 'AGENTS.md')
            print(f'::error file={file_arg},title=AGENTS Map Error::{err["message"]}')
        for w in res['warnings']:
            file_arg = w.get('doc', 'AGENTS.md')
            print(f'::warning file={file_arg},title=AGENTS Map Warning::{w["message"]}')
        stale_level = 'error' if res.get('strict_stale') else 'warning'
        for st in res['stale_paths']:
            print(f'::{stale_level} file={st["path"]},title=Stale Documented Path::{st["message"]}')
        map_level = 'error' if res.get('strict_mapping') else 'warning'
        for un in res['unsynced_docs']:
            print(f'::{map_level} file={un["doc"]},title=AGENTS.md Possibly Stale::{un["doc"]} 命中变更规则({", ".join(un["reasons"])})但本次未更新')
        return

    print(f'=== ci-check ({res["root"]} | {res["base"]}..{res["head"]}) ===')
    for err in [*res['git_errors'], *res['doc_errors']]:
        print(f'  [ERROR] {err["message"]}')
    for w in res['warnings']:
        print(f'  [warn] {w["message"]}')
    for st in res['stale_paths']:
        print(f'  [warn:stale] {st["message"]}')
    for un in res['unsynced_docs']:
        print(f'  [warn:sync] {un["doc"]}: 命中变更规则({", ".join(un["reasons"])})但本次未同步')
    status = 'FAILED' if res['failed'] else 'PASSED'
    print(f'结果: {status} | doc_errors={len(res["doc_errors"])} | stale={len(res["stale_paths"])} | unsynced={len(res["unsynced_docs"])}')


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='agents_map_tools.sh',
        description='AGENTS Map 确定性工程工具链（sync-plan / audit-metrics / ci-check）。',
    )
    sub = parser.add_subparsers(dest='command', required=True)

    p_sync = sub.add_parser('sync-plan', help='生成基于独立基线与三层信号 1/2 的同步计划')
    p_sync.add_argument('repo_root', nargs='?', default='.', help='目标仓库根目录')
    p_sync.add_argument('--scope', default=None, help='仅输出与该子目录相关的变更与文档')
    p_sync.add_argument('--base', default=None, help='显式覆盖所有文档基线 ref')
    p_sync.add_argument('--config', type=Path, default=None, help='显式指定 .agents-map.json 路径')
    p_sync.add_argument('--json', action='store_true', help='输出 JSON 格式')

    p_audit = sub.add_parser('audit-metrics', help='统计高变更×新鲜度矩阵与加权代码量')
    p_audit.add_argument('repo_root', nargs='?', default='.', help='目标仓库根目录')
    p_audit.add_argument('--since', default='3.months', help='git churn 统计窗口（默认 3.months）')
    p_audit.add_argument('--scope', default=None, help='仅审计指定子目录')
    p_audit.add_argument('--top', type=int, default=20, help='Top 条目数上限')
    p_audit.add_argument('--config', type=Path, default=None, help='显式指定 .agents-map.json 路径')
    p_audit.add_argument('--json', action='store_true', help='输出 JSON 格式')

    p_ci = sub.add_parser('ci-check', help='面向 PR / CI 的零 LLM 门禁检查')
    p_ci.add_argument('repo_root', nargs='?', default='.', help='目标仓库根目录')
    p_ci.add_argument('--base', default=None, help='PR 基准 ref（如 origin/main）')
    p_ci.add_argument('--head', default='HEAD', help='PR 目标 ref（必须与干净工作树的 HEAD 一致）')
    p_ci.add_argument('--strict-mapping', action='store_true', help='命中映射表但未同步文档时返回非 0')
    p_ci.add_argument('--strict-stale', action='store_true', help='存在失效路径断言时返回非 0')
    p_ci.add_argument('--format', choices=('text', 'json', 'github'), default='text', help='输出格式')
    p_ci.add_argument('--config', type=Path, default=None, help='显式指定 .agents-map.json 路径')

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    root = Path(args.repo_root).resolve()
    if not root.is_dir():
        print(f'错误: 目录不存在: {root}', file=sys.stderr)
        return 2

    if args.command == 'sync-plan':
        plan = compute_sync_plan(root, scope=args.scope, base_ref=args.base, config_path=args.config)
        if args.json:
            print(json.dumps(plan, ensure_ascii=False, indent=2))
        else:
            _print_sync_plan_text(plan)
        return 0

    if args.command == 'audit-metrics':
        metrics = compute_audit_metrics(
            root, since=args.since, scope=args.scope, top=args.top, config_path=args.config,
        )
        if args.json:
            print(json.dumps(metrics, ensure_ascii=False, indent=2))
        else:
            _print_audit_metrics_text(metrics)
        return 0

    if args.command == 'ci-check':
        res = compute_ci_check(
            root,
            base_ref=args.base,
            head_ref=args.head,
            strict_mapping=args.strict_mapping,
            strict_stale=args.strict_stale,
            config_path=args.config,
        )
        if args.format == 'json':
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            _print_ci_check_text(res, args.format)
        return 1 if res['failed'] else 0

    return 0


if __name__ == '__main__':
    sys.exit(main())
