<p align="center">
  <b>中文</b> · <a href="README.en.md">English</a>
</p>

# AGENTS Map 文档地图

AGENTS Map 是一个 Agent skill,用 `/agents-map` 触发,为任意项目维护「AGENTS.md 体系」:根篇常驻上下文,层篇、目录篇、成员篇按任务下钻,系统级说明放 docs/。目标是让 Agent 按任务读到**准确的契约**,而不是靠 grep 全库拼凑可能错误的信息。文档体系之外,它同时治理**代码目录与位置**:audit 按位置清单核对代码是否住在对的地方,归位与重组提案经批准后由 restructure 落地——目录结构承载细分,文档只做路由。

它不是文档生成器那种一次性脚手架——生成完那一刻就开始漂移。AGENTS Map 是一张会自己维护的活地图:代码变了它跟着 diff 收敛(sync),隔段时间它体检并提议结构演进(audit)。

## 快速开始

它不绑定某个特定 harness——产出物 AGENTS.md 是各家 Agent 运行环境(Claude Code、Codex、Cursor 等)都会读的标准;不同工具的加载和触发方式可能不同，尚未进行跨工具兼容性实测。自检脚本需要 bash 和 Python 3。

本 skill 已上架 [skills.sh](https://www.skills.sh/asketisch/agents-map-skill/agents-map),推荐用 [skills CLI](https://skills.sh) 安装,它会按你的 agent 工具自动落到正确的 skills 目录:

```bash
npx skills add https://github.com/asketisch/agents-map-skill --skill agents-map
```

需要更新时重跑这条命令即可。也可以手动安装,以 Claude Code 为例,把本仓库放进 skills 目录:

```bash
git clone https://github.com/Asketisch/agents-map-skill ~/.claude/skills/agents-map
```

再到目标项目里运行:

```
/agents-map
```

模式参数可省略,由项目现状自动推断:所选范围及其祖先没有相关 AGENTS.md 时走 init，已有篇目时走 sync。四个阶段均支持传入可选 `scope_dir`(`/agents-map sync packages/core`)将工作限定在大型仓库的特定子域。sync 会先输出漂移报告，再按用户授权更新实际漂移。局部同步会报告作用域外影响;audit 只读,输出报告与提案;代码搬移只发生在显式批准的门禁阶段(restructure)。主动 `/agents-map` 之外,同一轮新增至少 2 个源文件或包含源码的新目录时,先跑 `bash <skill-dir>/scripts/check_agents_docs.sh --structure --paths <变动路径>`;输出里没有 `[ERROR]`、`[warn]`、`[struct]` 则跳过,不改文档、不搬代码。

## 三种模式 + 一个门禁阶段

**init —— 首次建档 / 补齐缺失层** —— 扫描项目形态与量级,逐节点评估容量得出目标树形,再自底向上生成:

```
/agents-map init [scope_dir]
```

成员篇/目录篇是真正的内容源,层篇提炼速览,根篇只留导航表和「代码改动 → 同步更新」映射表(模块 >15 时可将细粒度映射下沉至组篇)。大型项目(>20 候选篇或 >100k 加权代码量)采用分阶段建档:先落根与一级路由骨架,再按子域分批下钻。生成后跑自检脚本,再随机抽篇逐断言回查代码(反猜测)。

**sync —— 按 diff 同步漂移** —— 优先通过 `agents_map_tools.sh sync-plan` 以各篇最近一次提交为独立基线批量收集 diff,将变更路由到该更新的篇与节:

```
/agents-map sync [scope_dir]
```

三层信号(结构性 → 分级映射表 → 断言比对)逐条定位;构建产物、`.gitignore` 忽略目录与 submodule 镜像目录在排除名单里,绝不代改;不确定的漂移与映射表腐烂行会列为待审。

**audit —— 健康体检与结构演进** —— 不依赖 git diff 的全量或局部(`scope_dir`)检查,只读:

```
/agents-map audit [scope_dir]
```

查链接、行数提示、根篇可达性、`CLAUDE.md` 非指针冲突,外加 `agents_map_tools.sh audit-metrics` 产出的「高变更目录 × 文档新鲜度」矩阵与加权代码量;`--structure` 还做**代码位置体检**:文件扇出、目录扇出、根目录杂物、错位文件、碎目录/壳目录、兄弟不对称、测试落点漂移、文档位置断言脱节。输出下拆/上合/归位建议。建议不自动执行,经确认后由 init 或 sync 落地;涉及代码位置的是搬移提案,交给 restructure。

**restructure —— 代码归位与重组（需批准）** —— 平铺源文件约超过 20 个、直接子目录约超过 15 个，或代码放置与项目约定不符时，先检查实际定位困难和模块边界。有证据支持搬移时再提案。

```
/agents-map restructure
```

audit 或此命令产出**搬移提案**(文件或子目录→目标位置,逐项带证据与风险标注;重组类聚类、分层类按现有子目录分组、归位类单文件举证),逐目录批准后执行:每簇一批纯 `git mv` 提交,随批跑构建+测试,失败即回滚该批;文档树在同一阶段跟随新结构生长。会改掉已发布导入路径、且仓外消费者不可见的搬移(Go 最典型)默认仅提案。sync 永不移动代码。

## 为什么动结构

导航条目较多时，先按任务或稳定的功能域整理入口，链接已有目录和文档。行数和扇出用于发现定位困难；代码搬移应有项目边界、引用关系或工作流的证据。

## 核心特性

- **渐进式披露** —— 根篇常驻、层篇/成员篇按需读,每篇有行数预算(根篇 120–180,硬上限 200),不拿全文喂上下文。
- **动态拆分** —— 树不设固定层数,子树规模、公开契约数、目录直接平铺源文件数、直接子目录数等信号提示是否需要下拆;文件扇出与目录扇出独立于代码量，用于评估导航。行数预算只在一个 Rust workspace 上对过,其它语言用同一套启发式。
- **结构演进落地(受控)** —— 目录该拆而没得拆、子目录已经多到路由篇装不下、或文件住错位置时,restructure 阶段带证据提案、逐目录批准、每批一提交随批验证、失败即回滚;skill 从不在无人批准时动代码。
- **位置治理** —— audit 先产出位置清单,再逐信号核对代码是否住在对的地方(文件扇出 / 目录扇出 / 根目录杂物 / 错位 / 碎目录 / 兄弟不对称 / 测试落点 / 文档位置断言脱节);项目既有落点约定是唯一权威,信号全部 advisory。
- **漂移路由** —— diff 经三层信号精确落到目标篇节,只改漂移处,保持各篇章节序与文风。
- **经验回流** —— 项目例外留在项目中，通用经验由维护者审查。
- **多形态适配** —— Rust、JS/TS、Python、Go、JVM、.NET、Swift、C/C++、PHP、Ruby 按 manifest 识别形态并替换词汇;多语言仓库按子树分别识别。文档语言跟随目标项目,不默认套中文。这些生态共用同一套篇型骨架,没有各自独立的实测行数。
- **硬规则** —— 只断言代码中实际存在的内容,不写推测性文档;submodule 镜像里的 AGENTS.md 永不编辑。

## 大型项目工程配置与 CI 门禁

在大型多语言仓库中,可在仓库根放置可选的 `.agents-map.json` 持久化项目级例外与阈值覆写:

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

PR / CI 可运行静态检查。先检出要检查的提交，确保工作树干净，并拉取 `origin/main` 及可计算共同祖先所需的历史。显式传入的 `--head` 须解析为当前检出的提交。默认将映射命中列为待审，可加 `--strict-mapping` 要求命中的文档在 PR 中有更新。映射命中提示核查，是否需要编辑仍取决于实际契约或导航有无变化。

```yaml
- name: Check AGENTS.md map & PR drift
  run: |
    bash path/to/agents-map/scripts/agents_map_tools.sh ci-check \
      --base origin/main --format github .
```

## 文档

| 文档 | 内容 |
|------|------|
| [SKILL.md](SKILL.md) | skill 主定义:Phase 0 推断、三个模式与 restructure 阶段的完整流程 |
| [references/templates.md](references/templates.md) | 四种 AGENTS.md 篇型骨架(含分级映射与反水词规则)、形态→词汇映射 |
| [references/splitting.md](references/splitting.md) | 形态识别与动态拆分规则、分阶段建档、行数预算、阈值标定 |
| [references/layout.md](references/layout.md) | 代码位置体检:位置清单、信号目录、提案分级与判定纪律 |
| [references/sync-routing.md](references/sync-routing.md) | sync 的三层信号路由算法、分级路由表与噪声排除黑名单 |
| [references/restructure.md](references/restructure.md) | 代码搬移协议:聚类取证、批准门、执行与回滚、语言机制、大团队禁移清单 |
| [scripts/check_agents_docs.sh](scripts/check_agents_docs.sh) | 体系自检脚本:链接/行数/章节/索引闭合/`CLAUDE.md` 冲突 + 增量位置信号(`--structure --paths --json`) |
| [scripts/agents_map_tools.sh](scripts/agents_map_tools.sh) | 确定性工具链:`sync-plan` / `audit-metrics` / `ci-check` |
| [evals/README.md](evals/README.md) | 任务效果与路由准确率基准评测方案设计 |

## 仓库

- GitHub: <https://github.com/Asketisch/agents-map-skill>
- skills.sh: <https://www.skills.sh/asketisch/agents-map-skill/agents-map>

## 验证与局限

运行 `python3 -m unittest discover -s tests` 检查校验器与工具链夹具。同步锚点和语义路由均为启发式，不能证明文档没有漂移；浅克隆或缺少历史时需要完整审查。跨工具兼容性仍在持续验证，任务收益评测见 [evals/README.md](evals/README.md)。
