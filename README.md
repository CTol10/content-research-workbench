# 内容研究与舆情工作台 Content Research Workbench

> 一个集多源内容采集、AI 智能分析、人工复核、效果评测与证据问答于一体的 AI 舆情研究工作台。

[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![LangGraph](https://img.shields.io/badge/LangGraph-1C3C3C)](https://langchain-ai.github.io/langgraph/)
[![React 19](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)](https://react.dev/)
[![TypeScript](https://img.shields.io/badge/TypeScript-5.9-3178C6?logo=typescript&logoColor=white)](https://www.typescriptlang.org/)
[![PostgreSQL + pgvector](https://img.shields.io/badge/PostgreSQL_16-pgvector-4169E1?logo=postgresql&logoColor=white)](https://github.com/pgvector/pgvector)
[![SQLite](https://img.shields.io/badge/SQLite-003B57?logo=sqlite&logoColor=white)](https://www.sqlite.org/)
[![Playwright](https://img.shields.io/badge/Playwright-2EAD33?logo=playwright&logoColor=white)](https://playwright.dev/)

系统面向中文社媒内容研究：从自然语言任务或帖子链接出发，完成来源发现、采集、结构化分析、人工复核与纠偏记忆，并支持离线评测、候选规则对比以及基于 PostgreSQL/pgvector 的带引用证据问答。后端、AI 工作流、数据存储、React 工作台、采集适配器与工程质量门禁均在本仓库内实现。

> 仓库中的示例数据、评测样本与测试夹具均为**合成样本**；真实 API Key、Cookie、用户标识与业务来源未提交到仓库。

**English Summary**

> Content Research Workbench is a full-stack AI research workbench for Chinese social media. It combines multi-platform collection, LangGraph-based classification and human-feedback memory, offline evaluation with development/holdout isolation, and citation-constrained RAG over PostgreSQL/pgvector, exposed through a FastAPI backend and a React 19 + TypeScript frontend.

---

## 1. 项目背景与业务价值

### 目标用户

- 需要持续跟踪中文社媒口碑的品牌、运营与舆情研究团队；
- 需要从帖子正文、视频口播和评论中提炼体验反馈、对比评价对象与分析人员；
- 希望把大模型用于内容分析，同时保留人工纠偏、效果评估与原始证据追溯能力的技术团队。

### 原有流程的问题

中文社媒舆情分析通常不是“调一次模型”就能完成，而是由多个容易断裂的环节组成：

1. **来源分散**：帖子分布在多个平台，部分平台需要登录态，视频内容还需要先转写口播；
2. **人工成本高**：大量评论需要按方向、标签、情感和评价对象逐条打标；
3. **模型输出不可靠且难追责**：误判需要人工修正，但修正结果往往停留在表单里，无法反馈到后续分析；
4. **规则修改缺少验证**：调整提示词、标签定义或边界规则后，缺少独立留出集来比较退化与改善；
5. **结论难以回到原文**：报告中的结论与原始帖子、口播或评论之间缺少可核查的引用链路。

### 本项目解决的业务闭环

```text
自然语言需求 / 链接 / 导入 JSON / 底表检索
        ↓
任务配置（方向、标签、评价标准、评测权重）
        ↓
采集与视频口播提取 → AI 分析 → 人工复核
        ↑                                  ↓
候选规则 ← 离线评测 / 留出集对比 ← 纠偏记忆与偏差归因
        ↓
结果统计、Excel 导出、带引用证据问答
```

系统将上述流程落在同一套数据模型与工作流中：人工复核修改既进入报告统计，也会生成可检索的纠偏样例；开发集与留出集用于验证规则改动；证据问答只基于当前任务的原始材料回答并返回引用来源。

---

## 2. 核心功能

### 2.1 多源内容采集与任务管理

- **解决什么问题**：把散落在多个平台、需要登录或视频口播的帖子与评论统一收进任务，并能中断后恢复。
- **核心实现**：
  - **专用平台适配器**：`scrapers/` + `cli/` 使用 Playwright 浏览器自动化，覆盖抖音、小红书、微博、今日头条、B站；微信公众号/视频号通过 Windows PC 桌面与 OCR 采集。
  - **Scrapling 通用与自适应采集**：`scrapers/browser_mcp.py` 通过 Scrapling MCP 启动受控浏览器（本地 HTTPS CONNECT 代理校验公开域名与全局 IP），用于通用 HTTPS 页面、登录态兜底与百度 `site:` 检索；`scrapers/public_web.py` 与 `scrapers/logged_browser.py` 使用 `scrapling.parser.Selector` 提取通用 HTML 正文/评论；今日头条适配器通过 `scrapers/adaptive_dom.py` 记录并重定位 Scrapling 自适应 DOM 锚点，在页面结构变化时恢复评论入口与评论面板。
  - **模型协同**：大模型用于来源候选初筛（`analysis_agent/project.py::assess_candidates`）、内容分析与证据问答；对于没有专用适配器的平台，当前可组合“Scrapling MCP/通用网页获取 → 通用 HTML 提取 → 模型结构化分析”完成采集链路。由大模型直接生成或修复 Scrapling 抓取选择器的自动化尚未实现，已列入 Roadmap。
  - `analysis_agent/collection_graph.py` 使用 LangGraph 编排来源发现、页面采集与登录中断；`analysis_agent/collection.py` 以独立子进程执行任务，持久化错误信息，并支持断点续跑。
  - `analysis_agent/source_search.py` + `native_search.py` + `index_fallback.py` 提供底表检索：平台站内检索优先，陌生站点通过百度 `site:` 通道兜底，结果可导出 Excel 或选入任务。
  - `workbench/jobs.py` 管理任务子进程、SQLite 文件锁、状态聚合与重试；`workbench/source_batches.py` 管理底表检索批次。
- **当前状态**：专用平台适配器、Scrapling MCP/自适应 DOM 与通用网页链路均已接入（依赖 `scrapling[ai]==0.5.1`）。平台页面结构、登录态与反爬策略会随外部环境变化；通用 HTML 提取仅获取当前可见正文/评论，完整性未确认；仓库不包含真实平台采集结果；微信桌面采集依赖 Windows 本地环境，无法在 Linux 容器内运行。

### 2.2 AI 内容分析与结构化处理

- **解决什么问题**：将帖子正文、视频口播与评论转化为可统计、可复核的结构化标签与情感结果。
- **核心实现**：
  - `analysis_agent/pipeline.py` 的 `AnalysisAgent` 使用 LangGraph 编排整帖方向路由、上下文构建与逐条评论分类。
  - 支持可配置的多方向、标签体系、评价标准、整帖路由规则与评论方向规则；通过 `analysis_agent/context.py` 对长正文/口播做概览与相关段落检索。
  - 模型输出经过标签白名单、情感枚举、比较对象、评价对象和引用原句校验；模型引用必须出现在评论文本中。
  - 默认使用 MiMo，可通过 `RESEARCH_CHAT_BASE_URL` / `RESEARCH_CHAT_MODEL` / `RESEARCH_CHAT_API_KEY` 切换兼容 Chat Completions 的服务；嵌入服务可通过 `AGENT_EMBEDDING_*` 配置，未配置时回退本地字符 n-gram 向量。
- **当前状态**：已实现。需要配置模型 API Key；仓库中的模型行为验证主要使用测试夹具/Fake 模型，不包含真实模型的质量基准报告。

### 2.3 人工复核与反馈纠偏

- **解决什么问题**：让人工修正能够立即体现在统计结果中，并转化为后续分析可复用的边界规则。
- **核心实现**：
  - `analysis_agent/pipeline.py::review()` 与 `workbench/api.py` 将“保存人工结论”和“运行偏差归因”拆分为两个接口；归因失败时保留已保存的 revision，前端可单独重试。
  - `analysis_agent/store.py` 使用 `revision` 乐观锁更新复核记录；无变更或仅修改说明的保存不会清除已有的纠偏记忆。
  - 偏差归因由 `diagnose → update_memory` 反馈状态图生成可复用规则；后续分类按方向、配置 schema 版本和向量版本检索近邻样例。
  - 支持评价对象修正、整帖方向修正后的重分析，以及从整帖方向纠偏中提取路由样例。
- **当前状态**：核心能力已实现。React 工作台覆盖结果查看与评论复核；部分高级能力（如独立标注导出、记忆启停、向量重建等）仍位于 `analysis_agent/legacy/review/` 的遗留 Flask 复核页中。

### 2.4 AI 评测与实验对比

- **解决什么问题**：用可复查的指标比较模型/规则配置改动，避免只在开发集上“看起来更好”。
- **核心实现**：
  - `analysis_agent/evaluation.py` 计算整帖方向准确率、标签 F1、标签与情感联合 F1、比较准确率、评论方向准确率、帖子/评论评价对象准确率，并报告引用覆盖率与范围外统计；综合分按可配置权重计算。
  - 评测数据集经过严格校验：URL 别名链归并、同帖重复检查、模板占位拒绝、标注配置与规则来源记录；`analysis_agent/refinement.py` 拒绝开发集与留出集包含同一帖子，也拒绝留出集包含曾用于生成规则的帖子。
  - 支持记忆开/关、正文/口播/标题消融、候选配置对比、开发集误判驱动的候选规则提炼，以及 `reanalyze` 重分析；报告记录数据集、配置、流水线版本、模型、嵌入版本、记忆前后指纹等 provenance。
  - 命令行入口位于 `python -m analysis_agent`（`evaluate`、`refine`、`reanalyze`、`validate-dataset`、`export-reviewed`、`report`）。
- **当前状态**：已实现。仓库只提供合成评测样本（`analysis_agent/evaluation.example.json`、`evaluation.context.json`），尚无真实人工标注留出集、真实模型基线分数或 CI 内的真实模型评测门禁。

### 2.5 RAG 证据检索与问答

- **解决什么问题**：在原始材料范围内回答研究问题，并给出可回到原文的引用，而不是让模型自由发挥。
- **核心实现**：
  - `analysis_agent/evidence.py` 按帖子正文、口播、评论切分带重叠的片段，生成确定性证据 ID，并批量生成嵌入（失败时回退本地 n-gram 向量）。
  - `workbench/postgres.py` 使用 Psycopg 3 连接池与 pgvector；按任务 scope、嵌入版本、快照 revision、向量维度隔离数据，按维度惰性创建部分表达式 HNSW 索引。
  - `analysis_agent/research.py` 使用两节点 LangGraph 工具循环：强制首轮检索，最多 3 轮、每轮最多 2 个工具调用，参数经 Pydantic 严格校验；`read_evidence` 只能读取本轮已检索命中的 ID；最终 `citation_ids` 必须来自本轮命中且不能重复。
- **当前状态**：已实现，需要配置 PostgreSQL + `vector` 扩展。引用校验能保证来源可追溯，但**不能证明引用在语义上充分支持结论**；目前没有 rerank、混合检索或 Prompt Injection 专项测试集。

### 2.6 数据管理与结果导出

- **解决什么问题**：保存分析快照、人工结论与纠偏记忆，并把结果交付为表格或评测数据。
- **核心实现**：
  - SQLite 保存帖子快照、评论复核、纠偏记忆与整帖方向；`analysis_agent/store.py` 提供顺序迁移、升级前自动备份、WAL、`busy_timeout` 与事务回滚。
  - `analysis_agent/report.py` 合并模型预测、人工纠正与最新快照生成报告；`workbench/api.py` 支持导出分析结果 Excel 与底表批次 Excel，并防止公式注入。
  - React 前端通过 `frontend/src/api.ts::download()` 携带 Bearer 令牌下载文件并解析文件名，避免鉴权下载失效。
- **当前状态**：已实现。当前没有任务删除/归档、`/jobs` 分页与历史数据清理策略。

---

## 3. 系统架构

```mermaid
flowchart LR
    subgraph Browser["浏览器：React 19 + TypeScript + Vite"]
        UI["frontend/src/App.tsx<br/>分析任务 / 结果与复核 / 证据问答 / 评测"]
        CLIENT["frontend/src/api.ts<br/>fetch /api/v1 · Bearer · 鉴权下载"]
        UI --> CLIENT
    end

    subgraph API["workbench：FastAPI 单体服务"]
        MW["安全中间件<br/>Bearer / Origin / Content-Type / 8MB / RateLimiter / 异常映射"]
        ROUTES["api.py 路由<br/>project · source-search · jobs · reviews · evaluation · evidence · questions"]
        SB["SourceBatches<br/>BackgroundTasks 底表检索批次"]
        JOBS["Jobs<br/>worker 子进程 · SQLite 文件锁 · 状态聚合"]
        PGIDX["PgVectorIndex<br/>连接池 · 版本化迁移 · pgvector 检索"]
        TM["ToolModelClient<br/>兼容 tool_calls 的模型客户端"]
        MW --> ROUTES
        ROUTES --> JOBS
        ROUTES --> SB
        ROUTES --> PGIDX
        ROUTES --> TM
        TM --> HTTP
    end

    subgraph Worker["采集与分析子进程：analysis_agent.collection"]
        COL["collection.py<br/>run_job · checkpoint · worker-error.json"]
        CG["collection_graph.py（LangGraph）<br/>search_posts → scrape_page → human_login"]
        SCRAPE["cli/ + scrapers/<br/>Playwright 平台适配器<br/>微信 PC+OCR / 公开网页"]
        SCRAPLING["Scrapling 采集层<br/>browser_mcp.py（MCP 浏览器）<br/>adaptive_dom.py（自适应 DOM）<br/>Selector（HTML 提取）"]
        AG["pipeline.py（LangGraph）<br/>route_direction → classify / defer_review<br/>feedback: diagnose → update_memory"]
        EVAL["evaluation.py · refinement.py · replay.py<br/>离线评测 / 候选规则 / 重分析"]
        COL --> CG --> SCRAPE
        SCRAPE --> SCRAPLING
        SCRAPE --> AG
        EVAL --> AG
    end

    subgraph Discovery["来源发现与底表检索"]
        NATIVE["native_search.py<br/>平台站内检索"]
        FALLBACK["index_fallback.py<br/>百度 site: 三级通道"]
        SRC["source_search.py<br/>底表汇总与 Excel"]
        NATIVE --> SRC
        FALLBACK --> SRC
    end

    subgraph Model["模型调用层"]
        MODELS["models.py<br/>ChatModel / Embeddings<br/>默认本地字符 n-gram 向量"]
        HTTP["model_http.py::post_json<br/>超时 · 有限重试 · 退避 · ModelMetrics"]
        MODELS --> HTTP
    end

    subgraph Research["RAG 证据问答"]
        EV["evidence.py<br/>正文/口播/评论切片 · 确定性 ID · 批量嵌入"]
        RA["research.py（LangGraph）<br/>call_model ↔ execute_tools<br/>search_evidence / read_evidence"]
        EV --> PGIDX
        RA --> PGIDX
        RA --> TM
    end

    subgraph Storage["数据存储"]
        SQLITE[("SQLite<br/>posts / reviews / memory / post_directions")]
        PGDB[("PostgreSQL 16 + pgvector<br/>research_corpora / research_evidence / research_schema_migrations")]
        PGIDX --> PGDB
    end

    subgraph External["外部依赖"]
        CHAT["Chat Completions / Embeddings API"]
        PLATFORMS["平台页面 / 百度搜索 / 视频 CDN"]
    end

    CLIENT -->|HTTP JSON + Bearer| MW
    ROUTES -->|报告与复核| SQLITE
    EVAL --> SQLITE
    AG --> SQLITE
    JOBS -->|Popen + 文件信号| COL
    SB --> NATIVE
    SB --> FALLBACK
    FALLBACK --> SCRAPLING
    SCRAPE --> PLATFORMS
    HTTP --> CHAT
    AG --> MODELS
```

架构要点：

- **模块化单体 + 子进程隔离**：FastAPI 负责 API 边界与状态聚合，浏览器/采集任务通过独立 worker 子进程执行，避免阻塞 Web 进程；未引入消息队列或微服务。
- **专用适配器 + Scrapling 通用采集层**：有专用适配器的平台走 Playwright/桌面 OCR；未做专用适配的页面可通过 Scrapling MCP 浏览器获取、通用 HTML 提取，并结合模型做候选初筛与结构化分析。Scrapling `AdaptiveDOM` 还为今日头条提供 DOM 锚点记忆与结构漂移恢复能力。
- **四张 LangGraph 状态图**：采集（`search_posts → scrape_page → human_login`）、分析（`route_direction → classify / defer_review`）、反馈（`diagnose → update_memory`）与证据问答（`call_model ↔ execute_tools`），共 10 个业务节点。
- **双存储分工**：SQLite 负责任务分析、人工复核、纠偏样例与整帖方向；PostgreSQL + pgvector 负责证据向量与检索状态。
- **统一模型调用层**：新链路通过 `analysis_agent/model_http.py::post_json` 复用超时、有限重试、指数退避与 `ModelMetrics` 观测；`/api/v1/health` 暴露调用次数、重试次数、Token、耗时与（配置单价后的）估算成本。
- **入口复用**：`main.py`、`skills/social-media-scraper/src/main.py` 与 `python -m analysis_agent` 复用 `cli/`、`scrapers/`、`analysis_agent/` 的规范实现；遗留 Flask 复核页位于 `analysis_agent/legacy/review/`，不在主链路图中。

---

## 4. Engineering Highlights

### A. AI 评测与人工反馈闭环

**Problem**  
模型分类会出现方向误判、漏标、多标和情感错误；仅靠人工看几条结果无法判断提示词或规则改动是否真的变好。另一个问题是纠偏样例和评测集容易互相污染，导致评测分数虚高。

**Engineering Decision**  
把“人工复核记忆”和“离线评测”分开设计：复核产生可检索的结构化纠偏记忆；评测使用独立标注数据，并从 URL 身份、数据划分和规则来源三个层面防止泄漏。候选规则只根据开发集误判生成，留出集只用于测分。

**Implementation**

- `analysis_agent/pipeline.py`: 复核与偏差归因拆分；支持保存人工结论、记录归因待重试、从说明提炼规则；后续分类按方向/schema/向量版本检索记忆样例。
- `analysis_agent/store.py`: `revision` 乐观锁；无变更保存保留既有记忆；`memory_fingerprint()` 记录评测前后记忆状态。
- `analysis_agent/evaluation.py`: 数据集校验（`validate_dataset`）、URL 别名链归并（`evaluation_post_keys`）、完整指标与加权评分、provenance 指纹、`compare_results` 强制比较同一数据集与同一权重。
- `analysis_agent/refinement.py`: `validate_refinement_inputs` 检查开发集/留出集同帖重叠与规则来源泄漏；`refine_datasets` 只从开发集误判提炼 `criteria` / `routing_criteria` / `comment_routing_criteria`，在独立留出集上对照评分，并记录 `rule_source_urls` 与 `refinement_evaluation`。
- `analysis_agent/replay.py`: 支持用新配置重分析已采集帖子，保留历史快照与复核记录。

**Verification**

仓库中已有对应测试（本轮未重新执行）：`tests/test_analysis_agent.py` 覆盖复核无变更保留记忆、保存后归因失败重试、开发集/留出集规则提炼、URL 别名链泄漏拒绝、候选配置对比与重分析；`tests/test_research_workbench.py` 覆盖复核 API 保存先于诊断以及诊断失败后的状态保留。

**Trade-offs**

- 示例评测集是合成的，缺少真实人工标注留出集与真实模型基线分数；评测框架已实现，但不代表模型效果已达标。
- 候选规则以项目配置 JSON 形式保存并通过 `reanalyze` 应用，没有自动回滚或 A/B 在线实验。
- 纠偏记忆检索目前是 Python 侧余弦相似度（O(N×D)），样例规模增长后需要迁移到 ANN。
- 规则由模型从有限开发集样本中提炼，仍可能过拟合或缺乏统计显著性。

---

### B. RAG 证据问答与引用约束

**Problem**  
自由问答容易把模型记忆或猜测当作证据，也可能越权读取未命中的证据、伪造引用 ID 或突破工具调用预算。同一任务的数据还需要在不同嵌入模型维度下安全隔离。

**Engineering Decision**  
把证据访问限制为只读、有预算、有明确作用域的工具调用；引用 ID 必须属于本次检索命中；检索数据按任务 scope、嵌入版本、快照 revision 和向量维度隔离，并为每个观测到的维度建立部分表达式 HNSW 索引。

**Implementation**

- `analysis_agent/research.py`: 系统提示声明网页/评论为待分析数据；首轮强制 `search_evidence`；最多 3 轮、每轮最多 2 个工具；Pydantic `extra="forbid"` 校验参数；`read_evidence` 仅接受本轮 `hits` 中的 ID；最终回答必须是 JSON，`citation_ids` 去重并限定在本轮命中；无引用时返回“证据不足”。
- `analysis_agent/evidence.py`: 正文、口播、评论按 600 字窗口、100 字重叠切分，证据 ID 由快照/类型/序号/块序号确定性生成；嵌入按 32 条批量请求并校验维度一致。
- `workbench/postgres.py`: `search_sql(dimensions)` 按 scope/version/revision/dimensions/kind 过滤并计算余弦距离；`_ensure_ann_index()` 按维度创建 `WHERE dimensions = N` 的 HNSW 表达式索引，创建失败记录日志并回退顺序扫描；`replace()` 在连接上下文中先锁定/更新语料行，再替换证据行。
- `workbench/migrations/`: `0001_evidence_schema.sql` 定义语料表与证据表（含生成列 `dimensions`、外键级联和复合索引）；迁移由 `apply_migrations()` 按版本执行并使用事务级 advisory lock 防止并发迁移。

**Verification**

现有测试（本轮未执行）包括：

- `tests/test_research_workbench.py::test_tool_arguments_and_citations_are_scoped`：校验越权工具参数与非法引用 ID 被拒绝；
- `test_chunking_retains_evidence_past_first_chunk`：长文本分块保留后段证据；
- `test_workbench_api_indexes_imported_analysis_and_answers`：端到端测试索引建立、工具调用轨迹、引用返回与鉴权导出；
- `test_pgvector_search_isolated_by_corpus_model_and_dimension` 与 `test_pgvector_search_plan_uses_dimension_hnsw_index`：PostgreSQL 隔离与 `EXPLAIN` 索引计划测试，需设置 `RESEARCH_TEST_DATABASE_URL`。CI 中配置了 `pgvector/pgvector:pg16` service 并注入该环境变量。

**Trade-offs**

- 引用约束解决的是“来源可追溯”，不能证明引用语义上充分支持结论；仍需要人工阅读原文或引入更严格的蕴含校验。
- 未实现 rerank、混合检索或检索质量评测；本地字符 n-gram 向量只适合文字相近的召回。
- Prompt Injection 目前主要依赖系统提示和只读工具限制，没有对抗样本测试集。
- 权限模型是单用户共享令牌 + 任务 scope 隔离，没有用户/租户级 RBAC。

---

### C. 异步任务与业务可靠性

**Problem**  
浏览器采集与模型调用耗时较长，登录可能中断，worker 可能失败或崩溃；如果只靠内存状态管理任务，会出现状态丢失、重复执行、前端 revision 过期或错误原因不可见。

**Engineering Decision**  
将采集与分析放入独立子进程，用 SQLite 排他锁保证单机任务互斥，用原子写 JSON 保存状态，用 LangGraph checkpoint 处理登录中断与恢复；人工复核采用“先保存、后归因”的两阶段交互和乐观锁，失败可重试。

**Implementation**

- `workbench/jobs.py`: `launch_worker()` 以 `subprocess.Popen` 启动 `analysis_agent.collection`；`ensure_idle()` 同时检查进程活动状态与全局 `worker.sqlite` 排他锁；`summary()` 根据进程、任务锁、`result.json`、`login-request.json`、`worker-error.json` 推导状态。
- `analysis_agent/collection.py`: worker 持有全局锁与任务级锁；顶层异常写入 `worker-error.json`（阶段、错误类型、消息）后释放锁；导入帖子、重分析与采集任务按各自语义支持跳过已完成项。
- `analysis_agent/collection_graph.py`: 使用 `AsyncSqliteSaver` 持久化图状态；登录中断通过 `interrupt()` 等待人工操作，等待循环有 `RESEARCH_LOGIN_TIMEOUT_SECONDS` 超时（默认 300 秒），并支持 continue/cancel 信号。
- `workbench/api.py`: 复核保存调用 `agent.review(..., diagnose=False)`，归因通过独立 `/diagnose` 接口执行；SQLite 写锁冲突映射为 503 + `Retry-After`；参数/业务校验异常映射为 400、任务冲突映射为 409、模型请求或回答协议错误映射为 502、数据库或连接错误映射为 503。
- `workbench/source_batches.py`: 底表批次状态持久化为 JSON；工作台重启后残留的 running 批次返回明确失败提示；异常写入失败状态而非静默丢失。

**Verification**

现有测试（本轮未执行）覆盖：登录等待超时（`test_collection_graph_login_wait_times_out`）、worker 异常落盘与锁释放（`test_worker_main_persists_error_and_releases_locks`）、复核保存与诊断失败状态保留（`test_review_api_saves_before_diagnosis_and_retains_state_on_failure`）、SQLite 锁冲突 503（`test_sqlite_lock_conflicts_map_to_503_with_retry_after`）、断点续跑与配置文件恢复、`wait_for_login` 超时不阻塞（`test_portfolio_boundaries.py`）。

**Trade-offs**

- 目前是单机单 worker 架构：全局锁会让并发采集任务返回 409；进程内 `active`、`RateLimiter` 与 `SourceBatches` 状态在重启或多实例下失效。
- 没有持久化任务队列、优先级和通用取消接口；登录阶段可取消，但已启动的采集/分析 worker 没有强制中止语义。
- 底表检索基于 FastAPI `BackgroundTasks`，重启会中断；当前通过状态提示失败，需要用户重新发起。
- 模型 POST 重试没有幂等键，超时但服务端已处理时可能产生重复生成或重复计费。

---

### D. 数据库与后端工程

**Problem**  
系统同时处理分析快照、人工复核、纠偏记忆和多维向量检索；需要保证 Schema 可升级、并发复核不丢更新、导出内容安全，并让 pgvector 检索在数据增长后仍有可用索引。

**Engineering Decision**  
SQLite 使用版本化顺序迁移、升级前备份、WAL 与乐观锁；PostgreSQL 使用版本化 SQL 迁移、advisory lock、连接池与语料行锁；API 边界统一处理鉴权、来源校验、请求体大小、限流与异常映射。

**Implementation**

- `analysis_agent/store.py`: `SCHEMA_MIGRATIONS` 顺序迁移并记录到 `schema_migrations`；升级前生成 `.bak-<version>` 备份；开启 WAL 与 `busy_timeout=15000`；`correct()` 通过 `WHERE id=? AND revision=?` 实现乐观锁；`save_memory()` 在同一事务中更新诊断与记忆。
- `workbench/postgres.py`: `apply_migrations()` 创建迁移记录表并持有 `pg_advisory_xact_lock`；`PgVectorIndex.replace()` 使用连接上下文事务与语料行 upsert 后再删除/插入证据；`search_sql()` 使用维度限定与部分 HNSW 索引；连接池限制 `max_size=6`、超时 5 秒。
- `workbench/api.py`: Bearer 令牌（`secrets.compare_digest`）、`TrustedHostMiddleware`、Origin/Content-Type 校验、8 MB 请求体限制、滑动窗口限流、统一异常处理；Excel 导出清洗非法字符并把字符串单元格设为文本类型，避免公式注入。
- `scrapers/url_safety.py` + `logged_browser.py` + `public_web.py` + `analysis_agent/video_processor.py`: 校验公开域名、DNS 解析 IP、端口、重定向目标，阻止内网/回环/元数据地址访问。

**Verification**

现有测试（本轮未执行）：

- `tests/test_store_migrations.py`：新库迁移幂等、旧库升级回填与备份、迁移失败整批回滚；
- `tests/test_portfolio_boundaries.py`：WAL 与 busy_timeout、SSRF 地址/重定向/私有 DNS 校验、视频下载拒绝非公开 URL；
- `tests/test_research_workbench.py`：PostgreSQL 隔离与 HNSW 计划（环境变量开启）、鉴权 401、请求体 413、限流 429、SQLite 锁 503、导出公式注入；
- `tests/test_model_http.py`：有限重试、退避与指标统计。

**Trade-offs**

- SQLite 的分析快照与报告仍会全量读取并在 Python 聚合；`Store.retrieve()` 全量加载某方向记忆后做余弦计算，数据量增长会成为瓶颈。
- PostgreSQL 迁移没有 down/回滚执行器；HNSW 索引按维度惰性创建，创建失败只记录日志并回退顺序扫描；尚无分区、历史语料清理与查询性能基准。
- 单用户共享令牌适合本机/小范围使用，缺少用户、角色、资源级授权与审计日志；令牌通过 URL fragment 首次传入并保存在浏览器 `localStorage`。

---

## 5. 技术栈与架构选型

| 层次 | 技术 | 使用场景 |
| --- | --- | --- |
| Frontend | React 19、TypeScript（strict）、Vite 7、ESLint、Vitest | 任务创建、底表选择、结果与复核、证据问答、基础评测界面 |
| Backend | Python 3.12、FastAPI、Uvicorn、Pydantic v2 | `/api/v1` 业务接口、参数校验、鉴权、限流、统一异常映射 |
| AI | LangGraph、OpenAI 兼容 Chat Completions、Embeddings API、本地 n-gram 向量 | 采集/分析/反馈/问答状态图、结构化分类、偏差归因、离线评测、工具调用问答 |
| Database | SQLite 3、PostgreSQL 16 + pgvector、Psycopg 3、连接池 | SQLite 保存分析/复核/记忆；PostgreSQL 保存证据向量并支持余弦检索与 HNSW 索引 |
| Infrastructure | Playwright、Scrapling 0.5.1、Docker 多阶段构建、Docker Compose、Windows 批处理脚本 | 多平台浏览器采集、Scrapling MCP/自适应 DOM 与通用 HTML 提取、微信 PC/OCR 采集、容器化运行、PostgreSQL 编排、本地启动 |
| Quality | pytest、pytest-cov、ruff、mypy、pip-audit、npm audit、GitHub Actions、Dependabot | 后端单元/接口测试、覆盖率门禁、静态检查、依赖审计、CI 与依赖更新 |

选型说明：

- **FastAPI + 模块化单体**：当前规模下不需要拆微服务；将边界、安全、任务、证据索引与模型客户端拆分为 `workbench/` 下的独立模块，便于测试和后续拆分。
- **SQLite + PostgreSQL 分工**：SQLite 适合本地单任务快照、复盘和纠偏记忆；pgvector 提供带维度隔离的向量检索。两者分离也意味着部署证据问答时需要额外维护 PostgreSQL。
- **LangGraph 用于状态编排**：采集流程需要持久化状态与人工登录中断，分析与问答需要显式节点边界；状态图直接暴露节点和恢复点，方便调试与测试。
- **统一模型 HTTP 层**：`model_http.py` 集中处理重试、退避、超时与指标，减少各模块重复实现网络策略；视频转写路径仍保留外层尝试循环（见已知限制）。
- **React 19 + strict TypeScript**：前端采用函数式组件、AbortController 清理轮询与请求、ARIA 可访问性属性；现有类型定义仍需与后端响应保持同步。

---

## 6. Testing & Quality

### 测试与质量资产（静态核查）

- **Python 测试**：`tests/` 下 7 个测试文件（约 99 个测试函数，含参数化函数未展开计数），覆盖分析状态图、人工复核、纠偏记忆、评测/候选规则、采集图与登录恢复、今日头条 Scrapling 自适应 DOM 恢复、worker 错误处理、知识库问答与引用约束、API 鉴权/限流/异常、SQLite 迁移、模型 HTTP 重试、平台适配边界与 SSRF 防护。
- **PostgreSQL 集成测试**：`tests/test_research_workbench.py` 中隔离与 HNSW 执行计划测试通过 `RESEARCH_TEST_DATABASE_URL` 显式开启；未设置时跳过。
- **前端测试**：`frontend/src/api.test.ts` 使用 Vitest，覆盖带鉴权下载、错误透传与 token 片段读取。
- **静态检查**：`ruff check`、`ruff format --check`、`mypy`（核心包）、ESLint、`tsc --noEmit`、Vite build。
- **依赖与 CI**：`.github/workflows/ci.yml` 配置 Python 与前端两个 job；Python job 使用 `pgvector/pgvector:pg16` service，执行 lint、mypy、pytest --cov 与 pip-audit（对已知暂无修复版本的漏洞显式忽略）；前端 job 执行 npm ci、npm audit（生产依赖 high）、lint、test、build。`.github/dependabot.yml` 每周检查 pip、npm 与 GitHub Actions 依赖。

### 本地执行命令

```bash
# 后端测试与覆盖率（覆盖率门禁配置为 60%）
python -m pytest tests/ -q --cov

# 静态检查与类型检查
uvx ruff check .
uvx ruff format --check .
uvx mypy

# 前端测试、lint 与构建
npm --prefix frontend test
npm --prefix frontend run lint
npm --prefix frontend run build
```

启用 PostgreSQL 集成测试时设置（示例）：

```bash
export RESEARCH_TEST_DATABASE_URL=postgresql://research:research_test@localhost:5432/research_test
python -m pytest tests/test_research_workbench.py -q
```

### 本轮验证状态

> 本 README 编写时按要求**未执行**上述测试、静态检查或构建命令；以下区分事实与未验证项，避免把历史产物或配置写成当前通过结果。

| 状态 | 内容 |
| --- | --- |
| 已执行且通过 | 无（本轮未运行任何测试/构建命令） |
| 已执行但失败 | 无（本轮未执行） |
| 因环境原因跳过 | 未执行；说明：仓库当前环境无 Docker，且未配置 `RESEARCH_TEST_DATABASE_URL` 时 PostgreSQL 集成测试会自动跳过；CI 中已配置 pgvector service |
| 尚未执行 | `pytest --cov`、`ruff`、`mypy`、前端 `test`/`lint`/`build`、Docker 构建、真实模型分析、真实平台采集、真实 PostgreSQL 证据链路与远端 CI 结果确认 |

仓库中存在历史 `.coverage` 文件，但不代表当前代码的实时覆盖率；请以重新执行命令或 CI 输出为准。

---

## 7. Quick Start

### 环境要求

- Python 3.12（`pyproject.toml` 目标版本、CI 与 Docker 均使用 3.12）
- Node.js 20.19+ 或 22.12+
- 可选：Docker + Docker Compose（仅用于 PostgreSQL/pgvector 证据问答与容器化启动）

### 1. 安装依赖

```bash
python -m pip install -r requirements.lock -r requirements-dev.txt
python -m playwright install chromium
npm --prefix frontend ci
```

### 2. 配置模型与访问令牌

首次配置可复制示例文件（Windows PowerShell 可用 `Copy-Item config.ini.example config.ini`）：

```bash
cp config.ini.example config.ini
```

在 `config.ini` 中填写 `MIMO_API_KEY`（或通过同名环境变量配置；环境变量优先于 `config.ini`）。常用可选配置：

| 配置项 | 说明 |
| --- | --- |
| `RESEARCH_CHAT_BASE_URL` / `RESEARCH_CHAT_MODEL` / `RESEARCH_CHAT_API_KEY` | 切换兼容 Chat Completions 的分析模型，默认复用 MiMo |
| `RESEARCH_TOOL_BASE_URL` / `RESEARCH_TOOL_MODEL` / `RESEARCH_TOOL_API_KEY` | 切换证据问答工具调用模型 |
| `AGENT_EMBEDDING_BASE_URL` / `AGENT_EMBEDDING_MODEL` / `AGENT_EMBEDDING_API_KEY` | 配置语义向量服务；未配置时使用本地字符 n-gram 向量 |
| `RESEARCH_WORKBENCH_TOKEN` | 固定 API 访问令牌；留空时每次启动生成随机令牌 |
| `RESEARCH_WORKBENCH_RATE_LIMIT` | 每客户端每分钟 API 请求上限，默认 120 |
| `RESEARCH_DATABASE_URL` 或 `RESEARCH_POSTGRES_*` | PostgreSQL + pgvector 证据库连接配置 |
| `SCRAPLING_BROWSER_PATH` | 可选：指定 Scrapling MCP 使用的本机 Chrome/Chromium 路径 |

### 3. 准备 PostgreSQL 证据库（可选，用于证据问答）

```bash
export RESEARCH_POSTGRES_PASSWORD=change-me
docker compose up -d postgres
```

Compose 将 PostgreSQL 映射到本机 `127.0.0.1:5433`，数据库名与用户均为 `research`。在 `config.ini` 中配置：

```ini
RESEARCH_DATABASE_URL=postgresql://research:change-me@127.0.0.1:5433/research
```

> 若密码包含 `@`、`:`、`/` 等字符，请先进行 URL 编码。也可以在设置 `RESEARCH_POSTGRES_PASSWORD`、`RESEARCH_POSTGRES_HOST=127.0.0.1`、`RESEARCH_POSTGRES_PORT=5433` 后由程序自动拼装编码后的连接串。工作台启动时会按版本执行 `workbench/migrations/` 下的迁移并尝试启用 `vector` 扩展。

### 4. 构建前端并启动

```bash
npm --prefix frontend run build
python -m workbench
```

访问 `http://127.0.0.1:8765`，API 文档位于 `/docs`，存活探针为 `/healthz`（无需鉴权），就绪/诊断接口为 `/api/v1/health`（需要 Bearer 令牌）。

- 设置 `RESEARCH_WORKBENCH_TOKEN` 后，所有 `/api` 请求需携带 `Authorization: Bearer <token>`；
- 未设置时启动日志会打印随机访问令牌与 `/#token=...` 链接，打开后令牌保存到浏览器本地存储；
- Windows 可直接运行 `start_workbench.bat`；
- 前端开发模式：先启动工作台，再运行 `npm --prefix frontend run dev`（Vite 将 `/api` 代理到 `127.0.0.1:8765`）。

### 5. 容器化启动（可选）

```bash
RESEARCH_POSTGRES_PASSWORD=change-me \
RESEARCH_WORKBENCH_TOKEN=change-me-too \
MIMO_API_KEY=your-key \
docker compose up -d --build
```

离线部署、镜像标签与回滚说明见 [docs/deployment.md](docs/deployment.md)。

### 6. 体验合成样本

配置 `MIMO_API_KEY` 后，在工作台「分析任务」中导入 [examples/research-posts.json](examples/research-posts.json) 可跑通分析流程；建立证据索引后可在「证据问答」测试查询。合成样本的评测输入位于 `analysis_agent/evaluation.example.json` 与 `analysis_agent/evaluation.context.json`，以下命令行示例同样需要已配置模型 API Key：

```bash
python -m analysis_agent evaluate analysis_agent/evaluation.example.json --compare-memory
```

---

## 8. Demo & Screenshots

当前仓库**尚未包含真实运行截图**，因此此处不放置虚构的产品图或网络占位图。后续应使用本机真实运行界面补充以下截图清单：

| 序号 | 页面 | 建议展示内容 | 业务价值 |
| --- | --- | --- | --- |
| 1 | 分析任务页 | 自然语言草稿、方向配置、来源/导入入口、最近任务 | 展示从业务需求到任务配置的入口 |
| 2 | 底表检索结果页 | 检索批次进度、平台来源、候选列表与导出按钮 | 展示多源发现与底表交付能力 |
| 3 | 分析结果页 | 帖子/评论指标、方向标签分布、状态筛选与分页 | 展示结构化分析结果与人工结论合并 |
| 4 | 评论复核页 | 模型原句 evidence、标签/情感/评价对象编辑、归因待重试状态 | 展示人机协作与纠偏反馈闭环 |
| 5 | 证据问答页 | 研究问题、回答、工具轨迹、带类型的引用原文卡片 | 展示 RAG 检索、引用约束与证据追溯 |
| 6 | 评测页 | 评测集上传、纠偏记忆开关、综合分与报告下载 | 展示可复现的离线评测流程 |

截图应来自当前工作台真实运行界面，并使用合成样本数据；涉及 Token、API Key、Cookie 或真实业务数据的内容需遮挡。

---

## 9. Roadmap & Known Limitations

### 已完成的能力

- 多源采集编排、底表检索、登录中断与断点恢复、worker 子进程与错误持久化；
- 基于 LangGraph 的方向路由、评论分类、上下文消解、人工复核与纠偏记忆；
- 开发集/留出集校验、加权指标体系、provenance 记录、候选规则提炼与重分析；
- 证据切片、pgvector 隔离检索、维度专用 HNSW 索引、工具调用与引用约束；
- SQLite 迁移/备份/WAL/乐观锁、PostgreSQL 版本化迁移、API 鉴权/限流/边界校验与 Excel 导出；
- React 工作台基础界面、鉴权下载测试、ESLint/TypeScript 构建、CI 与容器配置。

### 待完善的能力

- 真实人工标注评测集与真实模型基线报告，以及 CI 内的模型回归验证；
- 前端组件测试/E2E 测试，以及 React 工作台与遗留 Flask 复核页的能力收敛；
- Prompt Injection 对抗测试集、引用语义充分性校验与更严格的输出校验；
- 多用户/角色权限、审计日志、令牌轮换与请求幂等键；
- 持久化任务队列、任务取消、并发控制与多实例部署；
- PostgreSQL 迁移回滚、查询性能基准、索引命中监控与历史语料清理；
- 真实平台采集稳定性与环境依赖验证；
- 大模型 + Scrapling 自适应抓取闭环：由模型针对未做专用适配的页面生成/修复提取选择器，并补充结构漂移、失败回退与提示注入测试；
- 刷新 `docs/analysis-agent.md`、`docs/research-workbench.md` 与 `config.ini.example` 中已过时的搜索提供方描述（当前实现已不再依赖 DeepSeek 公开索引，CLI `--discover` 帮助文案仍写作 Brave Search）。

### 已知技术限制

- 单用户共享 Bearer 令牌，没有租户/资源级授权；
- `Jobs`、`SourceBatches` 与 `RateLimiter` 状态存在于单个进程；单采集 worker 全局锁限制并发；
- 默认依赖外部 Chat 模型；Embedding 可配置外部服务，未配置时回退本地 n-gram 向量；没有熔断、缓存、降级模型或按任务成本预算；`video_processor.py` 仍有外层重试循环，模型指标为进程内统计，重启清零；
- SQLite 报告/快照读取与记忆检索在数据量增大后存在性能边界；PostgreSQL 集成测试依赖显式环境变量或 CI 服务；
- 引用合法性不等于语义支持；Prompt Injection 仅软约束；
- Scrapling 通用网页链路目前基于 MCP 浏览器 + 启发式 HTML 提取，尚未实现由大模型自动生成/修复抓取选择器的完整闭环；
- React 工作台仅覆盖部分高级复核/评测能力，部分能力仍需使用遗留 Flask 界面或 CLI；
- 尚无公开 Demo、真实运行截图与真实生产部署证据。

### 下一阶段工程计划

1. 补充真实标注留出集与模型评测回归，建立可追踪的版本基线；
2. 将 React 与遗留 Flask 的能力收敛到统一前端/API，并补充组件与 E2E 测试；
3. 为证据问答增加引用语义校验、检索质量评估与注入测试；
4. 将任务状态、并发控制与幂等迁移到可持久化方案，再评估多实例部署；
5. 为 PostgreSQL 迁移增加可测试升级/回滚流程，并记录查询计划与索引性能基线；
6. 更新过时文档与配置示例，补充真实界面截图。

---

## 10. 项目目录与文档索引

### 核心目录

```text
analysis_agent/         分析/反馈/采集状态图、证据切分、工具问答、评测、SQLite Store、遗留复核页
  legacy/review/        遗留 Flask 复核界面与静态资源
workbench/              FastAPI 边界、安全中间件、任务与底表批次、PostgreSQL/pgvector 索引、模型客户端
  migrations/           PostgreSQL 证据 schema 版本化 SQL
frontend/               React 19 + TypeScript + Vite 工作台
cli/                    采集 CLI 拆分模块：环境检查、登录、会话、断点、Excel 输出
scrapers/               平台采集适配器、公开网页、登录态浏览器、URL 安全校验、微信 PC/OCR
tests/                  pytest 单元、接口与集成测试
docs/                   使用、架构、部署与历史审查文档
examples/               合成示例输入
skills/                 Coding Agent Skill 定义与 harness 约束
```

### 文档入口

- [docs/README.md](docs/README.md)：全部文档索引
- [评论分析与人工复核](docs/analysis-agent.md)：方向配置、复核、评测、候选规则与重分析
- [舆情工作台与证据问答](docs/research-workbench.md)：本机启动、数据流、pgvector 与工具调用
- [部署与回滚](docs/deployment.md)：容器化、健康检查、离线部署、备份与回滚
- [评论标签配置示例](docs/comment_config.md)：酒店评论标签体系（合成示例）
- [历史技术尽调报告](docs/technical-due-diligence-review.md)：基于早期基线的问题清单与面试问题；其中部分问题已在当前分支修复，阅读时请以当前代码为准

### 开发协作约定

- [CONTRIBUTING.md](CONTRIBUTING.md)：编码规范、提交前检查与测试约定
- [WORKFLOW.md](WORKFLOW.md)：Agentic 研发流程与阶段门禁
- [AGENTS.md](AGENTS.md) / [CLAUDE.md](CLAUDE.md)：Agent 行为准则、命令速查与仓库约定
- [skills/social-media-scraper/](skills/social-media-scraper/)：面向 Agent 的采集 Skill 定义与 `harness.yaml` 约束

> 所有真实 API Key、Cookie 与运行数据请放在被 Git 忽略的 `config.ini`、环境变量或本地数据目录中，禁止提交到版本库。
