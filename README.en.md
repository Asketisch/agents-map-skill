<p align="center">
  <a href="README.md">中文</a> · <b>English</b>
</p>

# AGENTS Map

AGENTS Map is an agent skill, triggered with `/agents-map`, that maintains an "AGENTS.md system" for any project: the root file stays resident in context, while layer files, directory files and member files are read on demand as tasks drill down; system-level notes live in docs/. The goal is for the agent to read **accurate contracts** per task, instead of grepping the whole repo and stitching together information that may be wrong. Beyond the doc system it also governs **code directories and locations**: audit checks whether code lives in the right place against a location inventory, and approved placement or regrouping proposals are executed by restructure — the directory layout carries the subdivision, docs only route.

It is not a doc generator — a one-time scaffold whose output starts drifting the moment it is produced. AGENTS Map is a living map that maintains itself: when code changes, it converges along the diff (sync); periodically it runs a health check and proposes structural evolution (audit).

## Quick Start

Loading and invocation differ between agent tools; cross-tool compatibility has not yet been tested. The check script requires Bash and Python 3.

This skill is listed on [skills.sh](https://www.skills.sh/asketisch/agents-map-skill/agents-map). The recommended way to install it is the [skills CLI](https://skills.sh), which drops the skill into the right directory for your agent tool automatically:

```bash
npx skills add https://github.com/asketisch/agents-map-skill --skill agents-map
```

Re-run the same command to update. Alternatively, install manually — with Claude Code as an example, put this repo into your skills directory:

```bash
git clone https://github.com/Asketisch/agents-map-skill ~/.claude/skills/agents-map
```

Then run it inside the target project:

```
/agents-map
```

The mode argument can be omitted and is inferred from the project's state: use sync when the selected area or its ancestors have an AGENTS.md, and init when the area has yet to be documented. All stages also accept an optional `scope_dir` (`/agents-map sync packages/core`) to limit work to a subsystem in large repositories. Sync reports drift first, including effects outside a requested scope, and applies authorized edits where evidence shows drift; audit is read-only and outputs reports and proposals; code moves happen only in an explicitly approved gated phase (restructure). Apart from an explicit `/agents-map`, adding at least two source files or a new source directory in the same turn first runs `bash <skill-dir>/scripts/check_agents_docs.sh --structure --paths <changed_paths>`; if the output has no `[ERROR]`, `[warn]`, or `[struct]`, the check is skipped and nothing is edited or moved.

## Three Modes + One Gated Phase

**init — first-time build / fill in missing layers** — scans the project's shape and scale, evaluates each directory node's capacity to derive a target tree, then generates bottom-up:

```
/agents-map init [scope_dir]
```

Member/directory files are the real content sources; layer files distill overviews; the root file keeps only a navigation table and a "code change → files to update" mapping table (or delegates fine-grained rows to group files when modules >15). Large repos (>20 candidate docs or >100k weighted LOC) build in phases: root and top-level routing skeleton first, then leaf docs per domain. After generation it runs the check script and spot-reverifies assertions against code (anti-guessing).

**sync — converge drift along the diff** — runs `agents_map_tools.sh sync-plan` to collect each document's independent baseline and diff in batch, routing changes to the `{file, section}` that needs updating:

```
/agents-map sync [scope_dir]
```

Three signal layers (structural → hierarchical mapping tables → assertion comparison) locate each change; build artifacts, `.gitignore` directories, and submodule mirrors are excluded and never edited; uncertain findings and stale mapping rows are reported for review.

**audit — health report and structural evolution** — a full or scoped (`scope_dir`) check that does not depend on git diff, read-only:

```
/agents-map audit [scope_dir]
```

Checks links, line budgets, root reachability, and non-pointer `CLAUDE.md` conflicts, plus `agents_map_tools.sh audit-metrics` for a "high-churn directories × doc freshness" matrix and weighted LOC; `--structure` also runs a **code-location audit**: file fan-out, directory fan-out, root clutter, misplaced files, lonely/shell directories, sibling asymmetry, test-placement drift, stale documented paths. Outputs split-down / merge-up / relocation suggestions. Suggestions are never executed automatically; after confirmation, init or sync applies them — anything touching code location becomes a move proposal handed to restructure.

**restructure — relocate and regroup code (approval-gated)** — check the project boundaries and navigation when a directory contains around 20 flat source files, around 15 direct subdirectories, or files placed inconsistently with project conventions. Propose moves when project evidence supports them.

```
/agents-map restructure
```

Audit or this command emits a **move proposal** (file or subdirectory → target location, with per-item evidence and risk notes; file regrouping clusters, directory fan-out groups existing subdirectories, placement proposals cite evidence per file). After per-directory approval it executes: one pure `git mv` commit per cluster, build + tests run with each batch, failure reverts that batch; the AGENTS.md tree grows to mirror the new layout within the same phase. Moves that change a published import path whose consumers live outside the repo (Go is the strictest case) default to proposal-only. Sync never moves code.

## Why touch structure

Group long navigation lists by task or stable functional area and link to existing directories and documents. Line budgets and fan-out help identify navigation problems. Base code moves on project boundaries, references, or actual workflows.

## Core Features

- **Progressive disclosure** — the root file is resident, layer/member files are read on demand; every file has a line budget (root: 120–180, hard cap 200), so context is never drowned.
- **Dynamic splitting** — no fixed tree depth; weighted code volume, public-contract count, direct flat source-file count and direct subdirectory count are signals to review for a split; file and directory fan-out help assess navigation independently of line count. Line budgets were checked on one Rust workspace; other languages use the same heuristics.
- **Controlled structural evolution** — when a directory should split but has nothing to split into, when it already has too many subdirectories for a routing doc, or when files live in the wrong place, restructure proposes with evidence, executes only after per-directory approval, one commit per batch with build + tests, reverting on failure; the skill never touches code without that approval.
- **Location governance** — audit first builds a location inventory, then checks whether code lives in the right place, signal by signal (file fan-out / directory fan-out / root clutter / misplacement / lonely dirs / sibling asymmetry / test placement / stale documented paths); the project's own placement conventions are the only authority, and every signal is advisory.
- **Drift routing** — diffs route precisely to the target section through three signal layers; only the drifted part changes, each file's structure and voice stay intact.
- **Feedback** — project-specific exceptions stay in the project; maintainers review general improvements.
- **Multi-shape fit** — Rust, JS/TS, Python, Go, JVM, .NET, Swift, C/C++, PHP and Ruby are recognized from their manifests and swap in their own vocabulary; polyglot repos are recognized per subtree. Doc language follows the target project rather than defaulting to Chinese. These ecosystems share one set of file skeletons; they do not each have a separately measured line budget.
- **Hard rules** — only assert what actually exists in the code, no speculative docs; AGENTS.md inside submodule mirrors is never edited.

## Large-Repo Configuration & CI Gate

In large polyglot repositories, place an optional `.agents-map.json` at the repo root to persist project-specific exclusions and threshold overrides:

```json
{
  "exclude_dirs": ["generated", "third_party"],
  "structure_exclude_dirs": ["pages", "icons"],
  "ignore_structure_paths": ["src/legacy/flat_handlers"],
  "ignore_stale_paths": ["docs/generated/*"],
  "thresholds": {
    "root_max_lines": 200,
    "doc_max_lines": 130,
    "min_sources": 20,
    "root_max_sources": 10,
    "max_child_dirs": 15
  }
}
```

PR and CI can run a static check. Check out the commit under review, ensure the working tree is clean, and fetch the base ref and enough history to find the merge base. An explicit `--head` must resolve to the currently checked-out commit. Mapping matches are advisory by default. Add `--strict-mapping` where project policy requires changes to matched documents in the PR. A mapping match identifies a document to review. Check for an actual contract or navigation change before editing.

```yaml
- name: Check AGENTS.md map & PR drift
  run: |
    bash path/to/agents-map/scripts/agents_map_tools.sh ci-check \
      --base origin/main --format github .
```

## Documentation

| Document | Contents |
|------|------|
| [SKILL.md](SKILL.md) | Skill definition: Phase 0 inference, the three modes and the restructure phase |
| [references/templates.md](references/templates.md) | Four AGENTS.md file skeletons (hierarchical mapping & anti-bloat rules) and shape→vocabulary mapping |
| [references/splitting.md](references/splitting.md) | Shape detection, dynamic splitting rules, phased init, line budgets, threshold calibration |
| [references/layout.md](references/layout.md) | Code-location audit: location inventory, signal catalog, proposal tiers, judgment discipline |
| [references/sync-routing.md](references/sync-routing.md) | Sync's three-layer signal routing algorithm, hierarchical mapping, and noise exclusion blacklist |
| [references/restructure.md](references/restructure.md) | Code-move protocol: evidence clustering, approval gate, execution/rollback, per-language mechanics, large-team guardrails |
| [scripts/check_agents_docs.sh](scripts/check_agents_docs.sh) | System check script: links / line budgets / index closure / `CLAUDE.md` conflicts + scoped location signals (`--structure --paths --json`) |
| [scripts/agents_map_tools.sh](scripts/agents_map_tools.sh) | Deterministic engineering CLI: `sync-plan` / `audit-metrics` / `ci-check` |
| [evals/README.md](evals/README.md) | Benchmark & outcome evaluation protocol |

## Repository

- GitHub: <https://github.com/Asketisch/agents-map-skill>
- skills.sh: <https://www.skills.sh/asketisch/agents-map-skill/agents-map>

## Verification and limitations

Run `python3 -m unittest discover -s tests` for checker and tool suite fixtures. Sync baselines and semantic routing are heuristics, not proof that documentation is current. Shallow or missing history requires a full review. Cross-tool compatibility and empirical task outcomes are tracked in [evals/README.md](evals/README.md).
