# Agentic Engineering Workflow

> 定义所有 Coding Agent 必须遵守的研发流程。核心原则：先确认需求，再创建 spec 与 ticket，最后才能 Coding；未通过门槛不得进入下一阶段。
>
> 本文是脱敏后的通用流程模板；命令名称可替换为团队实际使用的 agent skill 或人工流程。

## 1. Coding 前置基线（强制）

Coding 前必须同时满足，任一缺失即禁止 Coding：对应 spec 已创建；对应 ticket 已创建并关联 spec，且有明确范围与验收标准；依赖已确认；当前分支与 ticket 对应；已读开发规范、文档索引与相关代码；无未确认的关键需求、架构/数据结构/核心规则/权限变更。**只有全部满足才能进入 Coding。**

**文档变更：** 流程与协作文档（`WORKFLOW.md`、`AGENTS.md`、`CLAUDE.md`、`docs/` 下的规范与索引）修改不需要 spec/ticket，由人类指令直接发起，走分支 + PR 合并；`AGENTS.md`（Agent 行为宪法）修改必须先有 ticket（动机、影响范围、回滚方式），经人类确认后实施并按 Phase 3/7 更新 ticket 与 PR。

## 2. 标准研发流程

**总流程：** 需求澄清 -> spec -> 拆分 ticket -> 分支与 Coding -> 测试 -> 独立审查 -> 更新文档 -> PR（关联 ticket/issue）-> 人工 Merge -> 归档

### Phase 1：需求澄清

读 `docs/README.md` 或项目文档索引，按「按任务找上下文」定位受影响的功能文档，开始讨论前把上下文范围同步给人类 -> 通过需求澄清（如 `/grill-with-docs` 或等价评审）确认业务目标与场景、范围与非目标、业务规则、异常边界、验收标准 -> 用户确认。新术语沉到 `GLOSSARY.md`，不可逆决策记 `docs/adr/`（按需创建）。

**Gate 1：需求确认** — 目标、范围、业务规则、验收标准明确，上下文范围已同步，无关键歧义。

### Phase 2：创建 spec

`/to-spec` 生成结构化 spec（背景与目标、范围、规则、关键流程、验收标准、非功能要求），写入 `docs/specs/<feature>/spec.md`（或项目约定位置）作为权威文档维护，并在需要时关联 GitHub Issue；把链接返回用户确认。

**Gate 2：spec 确认** — 与需求一致、验收标准可验证，已落盘并被确认。

### Phase 3：任务拆解

`/to-tickets` 按 spec 拆分 tickets（目标、范围、涉及模块、前置依赖、验收标准、测试要求），关联 spec，记录到 GitHub Issues 或本地 `docs/plans/<feature>/tickets.md`（`Blocked by: NN` 保持稳定的 ticket 编号），并确认可独立开发验证。

**Gate 3：计划确认** — tickets 已创建并关联 spec，边界/依赖/验收明确；未通过禁止 Coding。

### Phase 4：分支与 Coding

切 ticket 对应分支（例如 `<type>/<ticket>-<slug>`）-> 按受影响模块加载最小上下文（只读命中的文档与相关代码，不整仓通读）-> 再执行准入检查 -> `/implement`、`/tdd` 前先以 Plan Mode 出计划并人工确认 -> 按 ticket 范围实施。

- 核心数值计算 / 交易 / 资金安全 / 评分拦截代码必须 `/tdd` 测试先行，不得 `/implement` 跳过。
- 提交信息使用中文 Conventional Commits（`<type>(<scope>): <中文摘要>`），UTF-8 编码写入文件后用 `git commit -F`。
- 多 ticket 按 `Blocked by:` 顺序一次只做一个；命名遵循 `GLOSSARY.md`；违反 ADR 必须标注 `Contradicts ADR-xxx`；不处理范围外需求、不擅改未授权接口/规则；歧义或冲突即停止反馈；新任务先建/更新 ticket。
- 功能入口、契约、表结构、状态机、配置或测试变化时，同步更新对应文档与索引。

### Phase 5：测试验证

按验收标准执行 Lint / Type Check / Unit Test；接口变更跑 API / Integration Test；前后端协作核对契约联调 -> 输出结果（已执行、通过/失败、未覆盖、遗留）。失败回 Coding 修复重测，并核对文档引用的路径与命令仍有效。

**Gate 4：测试通过** — 测试真实完成、无阻断失败、结果可追溯。

### Phase 6：独立代码审查

提交实际 Git Diff -> `/mattpocock-skills:code-review`（或等价流程）以当前分支相对固定点（`main` 或上一 ticket 分支）两轴并行审查：**Standards**（`AGENTS.md`/`CLAUDE.md` 规范 + Fowler 味道基线）与 **Spec**（对应 spec/ticket 的缺失、越界、实现错误），参考验收标准、文档、测试结果与 PR 评论讨论 -> 输出两轴并肩报告（不合并、不重排），有问题修复后重测重审。

**Gate 5：Review 通过** — Standards 硬违反与判断性味道已处理，Spec 缺失/越界/错误已修复，结论与变更一致并重新验证。

### Phase 7：推送、PR 与交付

Review 通过后必须交付「可审查的远端分支 + PR」：

1. 提交实现与 ticket/文档更新到 feature 分支并推送：`git push -u origin <feature-branch>`；推送失败停止并反馈。
2. 创建 PR：base 首个 ticket 为 `main`，其余为上一 ticket 分支（stacked，上游合并后 rebase 并调整 base）。PR 标题用 `<type>(<scope>): <中文摘要>`；正文由 `/mattpocock-skills:pr` 或模板定义（Summary / Evidence / Merge Danger），固定小节：`关联`、`摘要（Summary）`、`实现内容`、`测试与 Review（Evidence）`、`文档与遗留`、`合并风险（Merge Danger）`、`回滚方式`。可用 `gh pr create` 或 GitHub 界面创建，确保 UTF-8 中文标题与正文。
3. PR 链接回填 ticket/issue。
4. 同步 CI 结果；功能文档与文档索引随 PR 提交（无需变更时在 PR 注明）。
5. 人类审查批准后 Merge -> 更新 ticket 交付 -> 归档文档索引 -> `/handoff` 总结，下个需求开新会话（一需求一窗口）。

**最终 Merge 必须由人类审批；强推、改写已推送历史、直接推 `main` 等危险操作默认先请求批准。**

### Phase 8：归档文档索引

人类 merge 后：确认受影响模块文档已更新（增删功能更新 `docs/README.md` 索引）-> 在「最近变更」与索引「归档记录」登记日期、feature、ticket/PR -> 核对 ticket 状态、交付记录与 PR 链接 -> 不另存快照，文档保持一屏内、细节链接代码与 spec；纯重构/文档交付在 PR 注明「文档无需变更」。

## 3. 多 Agent 协作

前后端协作：后端先按 spec/ticket 输出 API Schema / OpenAPI -> 契约确认后前端开发 -> 联调 -> 分别审查 -> 进 PR。
通用要求：每个 Agent 有明确 ticket；禁止未协调同时改同一范围；以可验证交付物代替口头描述；范围冲突由主 Agent 协调。

## 4. 安全与权限（生产数据与核心规则）

禁止：① 生产敏感数据进模型上下文 ② 访问未授权库/服务/系统 ③ 擅改核心风险判定/评分/拦截规则 ④ 未经审批的生产数据写/删/迁移 ⑤ 违反脱敏与最小权限 ⑥ 未经人工确认改动安全边界与核心业务规则。测试使用 Mock 或脱敏数据。

## 5. 全局禁止（MUST NOT）

- 无 spec/ticket、不在对应分支、无明确验收标准，不得 Coding。
- 未确认关键业务规则，不得自行假设实现。
- 未完成测试或独立 Review，不得申请合并。
- 核心数值/交易/资金安全/评分拦截代码未走 TDD，不得进入最终 Review。
- 未经人工批准，不得最终 Merge。
- 不得伪造测试/Review/CI 结果或绕过门禁。

## 6. 异常处理与停止

遇需求歧义、ticket 信息缺失/冲突、分支不匹配、未经批准的变更、契约冲突、测试失败或环境不可用、安全/数据/权限风险：停止受影响操作并反馈（当前阶段、已完成内容、阻断原因、需确认问题、建议处理）。问题解决前不得跳过门禁。

## 7. 最终约束

spec 与 ticket 是 Coding 的任务依据，分支是执行边界，测试与 Review 是交付门禁，人工审批是最终控制点。链条：需求 → `/grill-with-docs` → 人类确认 → `/to-spec` 落盘 spec → `/to-tickets` 落盘 tickets → 分支 → 加载最小上下文 → 实施 → 测试 → `/mattpocock-skills:code-review` → 更新文档 → PR（关联 ticket）/ CI → 人工 Merge → 归档。

## 8. 定期架构审查

每迭代/每季度调用 `/improve-codebase-architecture` 或等价架构评审做架构健康审查（报告写系统临时目录、不入库），发现的问题或拆分建议须人工确认后落地。
