---
name: agents-map
description: "维护任意项目的「AGENTS.md 体系」并治理「代码目录与位置」——一张让 Agent 按需下钻、而非靠 grep 全库找信息的项目地图(分层渐进式披露文档)。支持 init(按实际约束精简生成,大仓可分批)/ sync(按 diff 路由同步漂移)/ audit(健康审计 + 代码位置体检与结构演进建议)/ restructure(经逐目录批准的代码归位与按功能重组,文档树跟随生长),均支持传入子目录限定作用域。当用户要求建立/同步/审计 AGENTS.md 文档体系、代码已变更但文档漂移、其它会话报告 AGENTS.md 过时、或代码目录/位置散乱需整理归位时使用。同一轮新增至少 2 个源文件或新子目录时,先跑 check_agents_docs.sh --structure --paths <变动路径>,没有 [ERROR]/[warn]/[struct] 则不处理。触发:/agents-map"
trigger: /agents-map
---

# /agents-map

维护**分层渐进式披露 AGENTS.md 体系**:根篇常驻上下文,层篇/目录篇与成员篇(包 / 模块 / 项目,随形态)按需下钻,系统级说明在 docs/。目标是让 Agent 按任务读到**准确的契约**,而不是靠 grep 全库拼凑可能错误的信息。文档体系之外,本 skill 同时治理**代码目录与位置**:audit 按位置清单核对代码是否住在对的地方,归位、重组与分层提案经批准后由 restructure 落地——目录结构承载细分,文档只做路由。

用法:`/agents-map [init|sync|audit|restructure] [scope_dir]` —— 模式参数可省略,由 Phase 0 自动推断(restructure 除外,永不自动推断);`scope_dir` 可选,用于在大型项目中将操作限定于特定子域目录。脚本均以本 skill 所在目录 `<skill-dir>/scripts/` 解析执行;项目级例外与阈值覆写保存在目标仓库 `.agents-map.json`。

## 自动检测 —— 新增多文件

不经 `/agents-map`。同一轮新增了至少 2 个源文件,或新增了子目录时执行。单个文件的修改、纯文档编辑、以及已经在走 init/sync/audit/restructure 的轮次不走这条路径。只跑脚本(传入本轮新增/改动路径 `--paths`,避免拉出大型存量仓历史债务),不预读 references/。

```bash
bash <skill-dir>/scripts/check_agents_docs.sh --structure --paths <path1,path2> <repo>
```

- 输出里没有 `[ERROR]`、`[warn]`、`[struct]`:立刻结束。不向用户汇报这次检查,不改 AGENTS.md,不写搬移提案。
- 有上述标记:只把这些行报出来。扇出或位置信号需要展开时,再按 audit 的只读路径读 [layout.md](references/layout.md) 与 [splitting.md](references/splitting.md)。仍然不进入 restructure,除非用户明确批准。

## 渐进加载

本 skill 的重内容在 references/,**按需读取,不要一次全载**:

| 何时读 | 文件 |
|---|---|
| init、或 sync 中需新建篇时 | [references/templates.md](references/templates.md) |
| init、audit 判形态/给拆分建议时 | [references/splitting.md](references/splitting.md) |
| audit 做代码位置体检时 | [references/layout.md](references/layout.md) |
| sync 时 | [references/sync-routing.md](references/sync-routing.md) |
| audit 产出搬移提案并获批、或显式 restructure 时 | [references/restructure.md](references/restructure.md) |

基础自检统一用 `<skill-dir>/scripts/check_agents_docs.sh`,确定性同步计划与审计指标用 `<skill-dir>/scripts/agents_map_tools.sh`。

## Phase 0 —— 所有模式共享

1. **形态扫描**:按 [splitting.md](references/splitting.md) 识别项目形态与已有规则(若给定 `scope_dir`,重点扫描该子树)。位置体检只在 audit 读取 [layout.md](references/layout.md),init 与 sync 不读。
2. **模式推断**:没有 AGENTS.md 时用 init；已有文档时用 sync；audit 需显式指定；restructure 仅在用户显式发起或其前提案被批准后进入,永不自动推断。保留已有人工规则。

## 模式:init —— 首次生成 / 补齐缺失层

1. 先检查已有规则、代码证据与 `check_agents_docs.sh --structure <repo>` 初筛信号,默认只建立简洁根篇；仅当子目录存在独立、可验证的操作约束时才建立子篇。拆分建议说明原因。
2. **大型项目分阶段建档**:当评估节点树 >20 篇或 >100k 加权代码量(且未指定 `scope_dir`)时,Phase 1 只生成根篇与一级路由骨架,Phase 2 再按子域分批下钻建叶子篇,避免单轮撑爆上下文。
3. 参考 templates.md 自底向上组织内容(大型项目可将细粒度路由下沉至组篇),保留已有正确内容；仅记录真实存在的命令、契约和必要导航(反水词),语言跟随项目。
4. 运行 `bash <skill-dir>/scripts/check_agents_docs.sh <repo>`,抽查关键断言和命令；报告未验证内容。
5. 文件扇出或目录扇出在既有项目触发、但目标分组目录尚不存在时,init **不为虚构目录建篇**,只把 restructure 提案记入报告。

## 模式:sync —— 按代码变更路由更新(先报告,后动手)

1. 优先运行确定性路由工具(按 [sync-routing.md](references/sync-routing.md) 独立基线 + 信号 1/2 + 分级映射表汇总):
   ```bash
   bash <skill-dir>/scripts/agents_map_tools.sh sync-plan [--scope <scope_dir>] <repo>
   ```
   无可靠基线(浅克隆/无 git)时完整审查并报告覆盖限制。历史基线只是启发式,不能证明文档已同步。
2. 工具自动排除构建产物及 submodule 内容并单独报告 submodule 指针变化与映射表腐烂行；对命中文档执行信号 3 断言核查。
3. 路由并逐条报告“确定需要更新 / 建议审查 / 无法判断”,列出每篇基线和覆盖范围。未命中只能说“未发现可检测的漂移”。
4. 按用户已授予的权限精确修改,保留正确内容。对每项记录已修改、确认无需修改或待处理及理由；核对报告事项并运行自检,不以原始 diff 信号消失作为收敛条件。

## 模式:audit —— 健康报告(只读)

不依赖 git diff,全量或按 `scope_dir` 局部体检:

```bash
bash <skill-dir>/scripts/check_agents_docs.sh --structure [--paths <scope_dir>] <repo>   # 链接/行数/章节/索引闭合/CLAUDE冲突 + 位置初筛
bash <skill-dir>/scripts/agents_map_tools.sh audit-metrics [--scope <scope_dir>] <repo>  # 高变更目录 × 文档新鲜度矩阵 + 加权代码量
```

输出结构演进建议与证据；audit 全程只读,不创建或压实学习文件,也不移动代码。除 splitting.md 的拆分信号外,按 [layout.md](references/layout.md) 做**代码位置体检**:先产出位置清单(大仓按 `scope_dir` 聚焦),再逐信号判定(文件扇出 / 目录扇出 / 根目录杂物 / 错位文件 / 碎目录与壳目录 / 兄弟不对称 / 测试落点漂移 / 文档位置断言脱节)。文件扇出与目录扇出不因加权代码量低或父篇提及过而取消;路由篇用少数单元格塞进大量子项,不算已经下钻。位置发现以 restructure.md §3 的**搬移提案格式**(文件或子目录→目标位置+证据+风险)写入报告,经用户批准后由 restructure 阶段执行。项目特定例外保留在目标项目 `.agents-map.json`;可泛化经验向 skill 维护者提出建议,由维护者审查后纳入。代码规模和行数仅为启发式,不构成必须拆分的理由。

## 阶段:restructure —— 代码搬移(仅经显式批准)

不由 Phase 0 推断进入;仅在 audit 提案被批准或用户显式 `/agents-map restructure` 时执行。按 [restructure.md](references/restructure.md) 的协议:取证(重组类聚类 / 分层类按现有子目录分组 / 归位类单文件举证)→ 提案等**逐目录批准** → 每簇一批纯 `git mv` 提交 + 构建测试(失败即 revert 并停止) → 文档树同轮跟随生长。sync 与 audit 本身永不移动代码。

## 硬规则(全程适用)

- 不重写仍然准确的内容;不添加推测性文档;不含真实密钥。
- 移动代码只发生在 restructure 阶段,且逐目录经用户明确批准;一个簇批次一个纯移动提交,随批构建+测试,失败即回滚该批;sync 永不移动代码。
- submodule / 镜像目录里的 AGENTS.md 永不编辑。
- 拿不准时报告待审；仅在内容确实需要更新时修改文档。
- 与 CLAUDE.md 并存且矛盾时:推荐 CLAUDE.md 退化为指向 AGENTS.md 的一行指针(或 `@AGENTS.md` 导入),此建议写入报告,不自动改 CLAUDE.md。
