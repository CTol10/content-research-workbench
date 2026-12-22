# GitHub 作品集技术尽调报告

**审查对象**：`D:\project\content-research-workbench`  
**审查方式**：只读代码与配置审查、Git 历史检查、运行既有后端测试；未修改任何项目文件。  
**审查基线**：
- `main` 当前提交：`561a60a feat: 初始化舆情工作台公开作品集`
- 工作区存在 25 项未提交/未完成变更（含 `classifier.py`、`video_processor.py`、微信配置与 20 余个文件的修改），因此**无法通过 Git 历史判断开发过程、TDD、代码所有权与迭代规范**。
- 本次执行后端测试：`82 passed, 1 skipped in 79.02s`。
- 被跳过测试为 `tests/test_research_workbench.py:230` 的 PostgreSQL/pgvector 集成测试，原因是未设置 `RESEARCH_TEST_DATABASE_URL`。
- 读取了既有 `.coverage` 报告：总覆盖率 **66%**；其中 `workbench/api.py` 55%、`workbench/postgres.py` 33%、`workbench/model_client.py` 0%、`workbench/__main__.py` 0%。该报告是审查前已有文件，本次未重新生成覆盖率。
- 未执行真实模型、真实社交平台、浏览器、PostgreSQL、Docker 与前端构建联调；为避免写入仓库产物，未执行 `npm run build`。

---

## 1. Executive Summary：面试官第一印象

这不是一个“README 驱动”的空壳项目。仓库中确实存在一套较完整的 AI 应用工程实现：FastAPI 工作台、React 19 + TypeScript 前端、SQLite 分析与复核存储、PostgreSQL/pgvector 证据索引、LangGraph 状态图、统一模型 HTTP 客户端、采集子进程、人工纠偏记忆、离线评测和候选规则提炼闭环。代码量约 3 万行，测试套件包含大量行为级断言，且能在无外部服务环境下通过 82 个测试。

但从资深全栈 / AI 系统工程师岗位的严格标准看，项目还没有达到“可以独立负责复杂生产系统”的充分证据：

1. **优势集中在 AI 业务流程与评测闭环设计**：评测指标、开发集/留出集隔离、候选配置比较、记忆开关对照、schema 版本管理、证据问答工具调用与引用约束都做得比一般作品集深入。
2. **后端基础工程能力达到中级以上水平**：模块划分、Pydantic 校验、模型重试与指标、SQLite Migration 备份、任务子进程、SQLite 锁、PostgreSQL 事务替换、基础 SSRF 防护、Bearer 鉴权与限流均有真实实现。
3. **全栈交付存在明确的功能性缺陷**：React 前端的两个 Excel 导出入口在正常鉴权模式下不可用；任务结果导出链接甚至指向了错误路径。复核保存后若归因失败，界面会停留在过期 revision 状态，无法直接重试。这属于在实际使用中必然暴露的集成问题。
4. **并发、任务生命周期、数据库扩展和可运维性仍是明显短板**：全局单任务锁、登录等待无超时、worker 错误信息未落盘、SQLite 全量加载与 JSON 字段无索引、pgvector 集成测试在 CI 中永远跳过、PostgreSQL Migration 体系较形式化。
5. **AI Coding 流程文档完整，但过程证据不足**：`WORKFLOW.md`、`AGENTS.md`、`CLAUDE.md`、Skill 与 `harness.yaml` 都存在，但仓库只有一个初始化提交，没有 `docs/specs`、`docs/plans`、`docs/adr`、`GLOSSARY.md`、PR/Issue/Review 记录；Skill 的 harness 内部还存在“自动保存 Cookie”与“必须人工确认”的矛盾，并包含让 Agent 使用 `dangerouslyDisableSandbox: true` 的指令。

**综合评分：65.6 / 100（约 66 分）**。  
**招聘建议：愿意给技术面试机会，适合按中级后端 / AI 应用工程师评估；不建议仅凭此作品集直接按高级全栈或资深 AI 系统工程师录用。** 如果候选人在面试中能清楚解释核心设计取舍、现场修复并发与集成问题，并展示真实生产或团队协作记录，可以上调判断。

---

## 2. 技术栈与系统架构还原

### 2.1 技术栈识别

| 层次 | 技术 | 代码证据 | 掌握状态 |
|---|---|---|---|
| 后端语言 | Python 3.12 | `pyproject.toml:2,19-34`、`requirements.lock` | 已证明 |
| Web 后端 | FastAPI、Uvicorn | `workbench/api.py:191-256`、`workbench/__main__.py:37-46` | 已证明 |
| 遗留 Web 后端 | Flask、Jinja2 模板、原生 JS | `analysis_agent/review_web.py:23-39`、`analysis_agent/templates/`、`analysis_agent/static/` | 已证明，但形成双 UI |
| 数据校验 | Pydantic v2 | `workbench/api.py:46-189`、`analysis_agent/research.py:30-80`、`analysis_agent/evidence.py:18-23` | 已证明 |
| 前端 | React 19、TypeScript、Vite | `frontend/package.json`、`frontend/src/*.tsx`、`frontend/tsconfig.json` | 已证明，功能覆盖较薄 |
| 关系与文档存储 | SQLite | `analysis_agent/store.py:82-129`、`workbench/jobs.py` | 已证明 |
| 向量存储 | PostgreSQL 16 + pgvector、Psycopg 3、连接池 | `compose.yaml:2-16`、`workbench/postgres.py:25-52`、`workbench/evidence.sql` | 已证明；CI 未验证真实数据库 |
| Agent 编排 | LangGraph | `analysis_agent/collection_graph.py`、`analysis_agent/pipeline.py:106-126`、`analysis_agent/research.py:143-162` | 已证明；部分状态图节点数较少 |
| 模型调用 | HTTP JSON、Chat Completions、tool calling、Embeddings | `analysis_agent/model_http.py`、`analysis_agent/models.py`、`workbench/model_client.py` | 已证明 |
| 浏览器采集 | Playwright、Scrapling MCP、本地 Chrome CDP、微信 PC/OCR | `scrapers/base.py`、`scrapers/logged_browser.py`、`scrapers/browser_mcp.py`、`scrapers/wechat/` | 已证明，强依赖 Windows 桌面环境 |
| 测试 | pytest、pytest-cov、FastAPI TestClient、Flask test client | `tests/`、`pyproject.toml:36-51` | 已证明，后端为主 |
| 质量工具 | ruff、mypy、ESLint、tsc、pip-audit、npm audit | `.github/workflows/ci.yml`、`pyproject.toml`、`frontend/package.json` | 已证明 |
| CI/CD | GitHub Actions、Dependabot | `.github/workflows/ci.yml`、`.github/dependabot.yml` | 部分证明；无镜像发布/部署流水线 |
| 容器 | Dockerfile 多阶段、Docker Compose | `Dockerfile`、`compose.yaml` | 已证明；无真实部署结果证据 |
| AI Coding 协作 | `WORKFLOW.md`、`AGENTS.md`、`CLAUDE.md`、Skill + harness | 根目录与 `skills/social-media-scraper/` | 文档已证明；实际过程未证明 |

### 2.2 系统架构图

```mermaid
flowchart LR
    subgraph Browser["浏览器：React 19 + TypeScript + Vite"]
        UI["frontend/src/App.tsx<br/>任务 / 结果与复核 / 证据问答 / 评测"]
        APIC["frontend/src/api.ts<br/>fetch /api/v1 + Bearer"]
        UI --> APIC
    end

    subgraph FastAPI["workbench：FastAPI 单体服务"]
        MW["security.py + api.py 中间件<br/>Bearer / Origin / Content-Type / RateLimiter"]
        ROUTES["api.py 路由<br/>project / source-search / jobs / reviews / evaluation / evidence / questions"]
        JOBS["Jobs<br/>子进程启动、SQLite 文件锁、状态聚合"]
        SB["SourceBatches<br/>底表搜索批次"]
        PGV["PgVectorIndex<br/>Psycopg 连接池 + pgvector"]
        TM["ToolModelClient<br/>OpenAI 兼容 tool_calls"]
        MW --> ROUTES
        ROUTES --> JOBS
        ROUTES --> SB
        ROUTES --> PGV
        ROUTES --> TM
    end

    subgraph Worker["采集 worker 子进程：analysis_agent.collection"]
        CG["collection_graph.py<br/>LangGraph：发现 / 翻页 / 登录中断"]
        SCRAPE["cli/ + scrapers/<br/>Playwright / Scrapling / 公共网页 / 微信 PC OCR"]
        AG["pipeline.py AnalysisAgent<br/>方向路由 / 评论分类 / 纠偏记忆 / 复核诊断"]
        EVAL["evaluation.py + refinement.py + replay.py<br/>离线评测 / 候选规则 / 重分析"]
        SQLITE[("SQLite<br/>analysis.sqlite<br/>posts / reviews / memory / post_directions")]
        CG --> SCRAPE
        SCRAPE --> AG --> SQLITE
        EVAL --> AG
        EVAL --> SQLITE
    end

    subgraph Legacy["可选遗留入口：Flask 复核应用"]
        FLASK["review_web.py + templates/static<br/>当前默认端口同为 8765"]
    end

    subgraph External["外部依赖"]
        MIMO["MiMo API<br/>分类 / 视频 / 向量"]
        TOOLM["工具调用模型<br/>默认复用 MiMo，可配置 Base URL"]
        EMB["可选 Embedding API"]
        SEARCH["平台站内搜索 / 百度 site: 兜底<br/>Playwright / 本地 Chrome"]
        PGDB[("PostgreSQL + pgvector<br/>research_corpora / research_evidence")]
    end

    APIC -->|HTTP JSON| MW
    JOBS -->|Popen| CG
    SB --> SEARCH
    ROUTES -->|读写任务快照 / 报告| SQLITE
    ROUTES -->|证据索引与检索| PGV --> PGDB
    TM -->|HTTP| TOOLM
    AG -->|model_http.post_json| MIMO
    AG -->|Embeddings| EMB
    SCRAPE -->|公网与平台页面| SEARCH
    FLASK -->|直接复用 Store / AnalysisAgent| SQLITE
```

**待验证或架构风险点**：
- `analysis_agent/review_web.py` 与 `frontend/` 是两套并行 Web 界面，均默认使用 `8765` 端口（`analysis_agent/__main__.py:18`、`workbench/__main__.py:27`），功能有重叠也有分化，增加维护成本。
- `analysis_agent/collection.py:14` 在函数内导入 `main.scrape_all`，`analysis_agent/models.py:8` 从遗留 `classifier.py` 导入 JSON 提取函数，说明模块边界仍有历史耦合。
- FastAPI 进程直接创建 `AnalysisAgent` 读取 SQLite（`workbench/jobs.py:178-183`），同时 worker 子进程写入同一个 SQLite；数据库并发与锁行为需要重点验证。

### 2.3 核心业务链路还原

#### 链路一：自然语言任务 → 底表检索/采集 → 分析 → 报告

1. 前端 `ProjectPage.tsx` 提交 `brief` 到 `POST /api/v1/project/draft` → `workbench/api.py:293-295` → `analysis_agent.project.draft()`（`project.py:74-128`）→ 模型返回经 `validate_project()` 严格校验（`project.py:131-245`）。
2. 前端可调用 `POST /source-search` 或 `POST /source-search/from-draft` 创建底表批次（`api.py:305-365`），由 `SourceBatches` 在 FastAPI BackgroundTask 中执行 `analysis_agent.source_search.search_posts()`（`source_batches.py:23-56`、`source_search.py:142-308`）。
3. 创建任务 `POST /jobs`（`api.py:384-394`）→ `Jobs.create()` 校验项目、导入帖子/底表行，并在全局锁下启动采集 worker 子进程（`jobs.py:89-120`）。
4. worker 在 `analysis_agent/collection.py:139-169` 调用 `prepare_collection()`；`collection_graph.py:38-225` 使用 LangGraph 执行来源发现、一般网页采集、登录中断与恢复，产出 `pages`。
5. `analysis_agent/collection.py:13-45` 进入 `scrape_all()` → 平台 scraper 抓取正文/评论/视频 → `PostProcessor.process()`（`cli/scrape_post.py:37-177`）清洗评论、转写视频、调用 `AnalysisAgent.analyze_post()`。
6. `AnalysisAgent.analysis` 状态图（`pipeline.py:106-118`）先做整帖方向路由（`route()`，128-190），再按评论逐条分类、消解正文/口播上下文、检索人工纠偏记忆（`classify()`，204-377），结果持久化到 SQLite（`save_analysis()`，422-441）。
7. 前端轮询 `GET /jobs` 获取状态，读取 `GET /jobs/{id}/report`，由 `build_report()` 聚合人工结论与模型结果（`report.py:63-199`）。

**评估**：
- 分层在“API 边界 → 任务编排 → 采集 worker → 领域分析 → SQLite”上有清晰意图，且采集隔离在子进程，避免浏览器阻塞 Web 进程，这是正确取舍。
- **隐式依赖较多**：任务状态依赖目录内 JSON 文件与两个 SQLite 文件锁共同推导（`jobs.py:66-80,141-166`）；FastAPI 只记录本进程启动的 `self.active` 进程，跨进程/重启后的状态依赖文件锁；错误信息路径 `worker-error.json` 从未被写入（见风险清单）。
- **异常与恢复**：导入帖子任务在 `analyze_imported_posts()`（`collection.py:64-93`）可续跑并跳过已完成帖子；采集断点由 `cli/scrape_checkpoint.py` 管理；但 worker 未捕获异常时直接崩溃，API 只能根据“没有 result.json”判断失败，无法给出阶段与原因。
- **业务逻辑位置基本合理**：评测、分类、记忆、项目校验都在 `analysis_agent`，但 `workbench/api.py:84-170` 内嵌了 Excel 结果构建逻辑，`api.py` 同时承担路由、校验、工作簿拼装与部分编排，文件开始膨胀。

#### 链路二：证据索引与带引用问答

1. `POST /api/v1/jobs/{id}/evidence`（`api.py:480-487`）→ `evidence_context()` 从当前分析快照聚合语料（`api.py:465-472`、`report.py:10-60`、`evidence.py:76-79`）。
2. `post_evidence()` 按正文、口播、评论切片并生成确定性证据 ID（`evidence.py:61-96`）；`embed_evidence()` 32 条一批调用 Embedding，失败后回退本地字符 n-gram 向量（`evidence.py:104-113`、`models.py:38-62`）。
3. `PgVectorIndex.replace()` 在一个连接上下文内更新 `research_corpora`（先锁定该行）并删除/重插 `research_evidence`（`postgres.py:83-123`），随后按向量维度创建部分表达式 HNSW 索引（`postgres.py:63-81`）。
4. `POST /questions`（`api.py:489-494`）→ `ResearchAgent.ask()`（`research.py:106-178`）编译 LangGraph 工具循环：首轮强制 `search_evidence`，最多 3 轮工具调用、每轮最多 2 个工具（`research.py:12-13,110-141`），工具参数由 Pydantic 严格校验（`research.py:180-202`），`read_evidence` 仅允许读取本次检索命中的 ID（`research.py:199-202`）。
5. 最终回答由 `Answer` 模型校验 JSON 结构，`citation_ids` 必须存在于本轮 `hits`（`research.py:167-178`）；引用内容直接复用 `Evidence` 对象返回前端。

**评估**：
- 这是全仓库质量最高的链路之一：工具边界清晰、只读、有轮次和调用预算、有参数与引用校验；PostgreSQL 按 `scope + embedding_version + revision` 隔离，避免不同任务/模型维度串数据。
- **局限**：`search` SQL 用 `CASE WHEN dimensions = ... THEN embedding::vector(...) <=> ... END` 包裹余弦表达式（`postgres.py:130-149`），而 HNSW 是表达式部分索引；是否真正命中索引没有 `EXPLAIN` 证据，且真实数据库集成测试在 CI 中被跳过。引用校验只能证明“ID 来自本次检索”，不能证明语义上支持结论，这一点文档也承认（`docs/research-workbench.md:35`）。
- **Prompt Injection**：系统提示词声明网页/评论是待分析数据（`research.py:15-23`），但原始证据文本仍进入模型上下文；工具只读降低了破坏半径，但没有结构化隔离、提示注入测试或输出政策校验。

#### 链路三：人工复核 → 纠偏记忆 → 评测 → 候选规则迭代

1. 复核页获取记录 `GET /jobs/{id}/reviews/{review_id}`（`api.py:431-436`）→ `AnalysisAgent.review()` 校验方向与标签，写入纠偏结论（`pipeline.py:458-494`）→ `Store.correct()` 用 `revision` 乐观锁更新，并清除旧诊断与记忆（`store.py:357-371`）。
2. 若发生变化或勾选“从说明提炼规则”，同步调用 `retry_feedback()`（`pipeline.py:496-504`）运行 `diagnose → update_memory` 状态图（`pipeline.py:120-126,506-570`），生成边界规则并写入带 schema、向量版本与向量的 `memory` 表。
3. 后续分析在 `classify()` 中按方向、schema、向量版本检索相似纠偏样例，检索算法为 Python 侧余弦相似度（`store.py:437-476`）。
4. 离线评测由 `evaluation.py` 计算方向准确率、标签 F1、标签情感联合 F1、比较准确率、对象准确率、评论方向准确率、引用覆盖率，并记录模型/嵌入/配置/数据集指纹（`evaluation.py:278-516`）。
5. 规则提炼由 `refinement.py` 在开发集误判上生成候选 `criteria`/`routing_criteria`/`comment_routing_criteria`，在独立留出集上对照评分，并检查帖子别名重叠和规则来源泄漏（`refinement.py:31-55,57-289`）。

**评估**：
- 评测闭环有真实工程设计：不仅算分数，还防止开发集/留出集泄漏，记录 provenance，支持有/无记忆、有/无正文口播/标题的消融对照，并把候选规则落回项目配置。
- **缺陷**：复核保存与诊断在一个 HTTP 请求内顺序执行但跨两个事务，形成“纠偏已落库、请求返回失败”的半成功状态（`api.py:438-442`、`pipeline.py:491-504`）；复核无变化时再次保存仍会删除既有记忆（`pipeline.py:480-493`、`store.py:357-371`）。

---

## 4. 八大技术能力评分

### 4.1 评分总览

| 评估维度 | 权重 | 得分 | 证据等级 | 主要判断 |
|---|---:|---:|---|---|
| 后端工程能力 | 25 | 16.5 | 已证明 + 部分证明 | 模块边界有设计，但并发/生命周期/错误恢复有缺口，存在大函数与隐式文件状态 |
| 数据库与数据工程 | 12 | 8.7 | 已证明 + 部分证明 | SQLite 迁移备份与乐观锁不错；PostgreSQL schema 合理，但 Migration 形式化、查询扩展性不足 |
| API 与系统安全 | 10 | 7.4 | 部分证明 + 存在风险 | Bearer/限流/Origin/SSRF 基础防护真实存在；单用户共享令牌、URL 令牌风险、logged_browser SSRF 绕过 |
| AI 产品工程化 | 12 | 10.5 | 已证明 + 部分证明 | 评测闭环、工具调用问答、引用约束突出；Provider 抽象、真实基准、注入测试和成本治理不足 |
| 全栈交付能力 | 8 | 5.5 | 部分证明 + 存在风险 | React 代码真实，但导出链路有确定性 Bug，前后端类型漂移，缺少前端测试 |
| 测试与工程质量 | 10 | 7.4 | 部分证明 | 82 个后端测试通过，但关键 API/Postgres 路径覆盖弱，前端无测试，覆盖率规则排除了大模块 |
| 架构与部署交付 | 8 | 6.0 | 部分证明 + 未证明 | 模块化单体与子进程隔离合理，Docker/Compose 完整；生产可运维性与离线交付未被实际验证 |
| AI Coding 与工程协作 | 5 | 3.6 | 部分证明 | Workflow/Skill/门禁文档完整，但无真实过程证据，harness 存在自相矛盾与危险指令 |
| **总分** | **100** | **65.6** | **约 66 分** | **具备中级以上 AI 应用工程能力，但距“独立负责复杂生产系统”证据不足** |

### 4.2 A. 后端工程能力（16.5 / 25）

**A1 代码结构与工程分层（3.5 / 5）**
- 已证明：`analysis_agent/evidence.py:33-50` 定义了 `EvidenceIndex` / `ManagedEvidenceIndex` / `EvidenceEmbedder` 协议，`workbench/api.py:191-204` 通过参数注入 `Jobs`、索引、模型与 Embedder，`AnalysisAgent` 也可注入 `complete`/`embed`，业务逻辑具备一定可测试性；`workbench/` 将安全、任务、批次、Postgres、模型客户端拆成独立文件。
- 部分证明：FastAPI 没有独立 Service/Repository 层，路由直接调用领域对象和文件系统；`workbench/api.py` 505 行内混合了中间件、路由、异常处理、Excel 构建（84-170 行）；`AnalysisAgent.classify()` 约 174 行且内含递归闭包 `classify_text()`（`pipeline.py:204-377`）；`evaluation.evaluate_dataset()` 约 240 行（`evaluation.py:278-516`）。
- 存在风险：`models.py` 反向依赖遗留 `classifier`，`collection.py` 反向导入 `main`；Flask 与 FastAPI 两套 UI 重复实现复核/评测入口，业务入口不唯一。
- 面试评价：候选人在“组织模块”方面有意识，但还没有形成稳定、单一职责的业务边界和清晰的应用服务层。

**A2 数据结构与算法基础（3.0 / 4）**
- 已证明：`post_key()` 做 URL 归一与跟踪参数剔除（`settings.py:42-64`）；评论去重、证据去重；`chunks()` 线性切分并保留 100 字重叠（`evidence.py:61-73`）；评测使用 `Counter`/集合计算 F1 与混淆来源（`evaluation.py:22-58`）。
- 部分证明：`Store.retrieve()` 把某方向全部记忆行读入内存，对每条评论做 Python 侧 O(M × D) 余弦计算（`store.py:437-476`）；`replay_sources()` 和 `analysis_snapshots()` 把全库帖子加载到内存（`store.py:207-247,304-335`）；`build_report()` 每次请求重建全量报告（`report.py:63-199`）。
- 存在风险：数据量扩大后，记忆检索和报告读取会首先成为瓶颈；列表接口 `/jobs` 无分页（`api.py:380-382`）。

**A3 并发与异步设计（3.0 / 5）**
- 已证明：采集隔离到独立子进程（`jobs.py:40-49`）；worker 使用新增 SQLite 排他锁与根目录全局锁（`collection.py:172-185`、`jobs.py:66-80`）；SQLite 复核使用 `revision` 乐观锁（`store.py:357-371`）；PostgreSQL 重建用 `research_corpora` 行级更新锁定语料（`postgres.py:103-110`）；采集 Graph 对 MCP/登录态浏览器使用 `asyncio.wait_for`（`collection_graph.py:94-119`），分析调用用 `asyncio.to_thread`（`scrape_post.py:87`）。
- 存在风险：
  - FastAPI 路由全部为同步函数，内部执行同步 `requests` 模型调用（`pipeline.py`、`research.py`），依赖 Starlette 线程池，没有并发信号量、队列预算或请求取消传播。
  - 登录等待循环无超时：`collection_graph.py:191-192` 无限等待 `login-continue` 文件，期间 worker 持有全局锁，其他任务全部被 `ensure_idle()` 拒绝。
  - `BaseScraper.wait_for_login()` 使用 `with ThreadPoolExecutor()` 包裹 `run_in_executor(sys.stdin.readline)` 与 `asyncio.wait_for`（`scrapers/base.py:264-274`）；超时后退出 `with` 会等待阻塞在 stdin 的线程，实际超时不可靠。
  - `SourceBatches.active`、`Jobs.active`、`RateLimiter._hits` 都是进程内状态（`source_batches.py:17-18`、`jobs.py:57`、`security.py:38`）；多 worker 部署或进程重启后约束失效。
  - `PostProcessor._process_video()` 在异步采集循环内直接执行同步视频下载/转写（`scrape_post.py:179-194`），会阻塞事件循环。
- 面试评价：候选人理解“把浏览器任务放到子进程、用锁和乐观版本控制”的基本手段，但对取消、超时、背压、跨进程状态与线程池边界缺少系统化处理。

**A4 异常处理与可靠性（3.2 / 5）**
- 已证明：统一异常处理覆盖 `FileNotFoundError`、`ValueError`、`requests.RequestException`、`PoolTimeout`、`DatabaseError`（`api.py:258-277`）；模型重试集中在 `model_http.py:137-202`，支持退避、`Retry-After`、超时与有限次数；`Store` 在 Migration 前备份且事务失败回滚（`store.py:67-118`）；导入任务与采集任务支持 checkpoint/resume（`collection.py:64-93`、`cli/scrape_checkpoint.py`）。
- 存在风险：
  - 所有 `ValueError` 被映射为 400 并直接返回 `str(error)`（`api.py:262-265`），可能把内部解析错误包装成客户端错误或泄露内部细节。
  - `worker-error.json` 只被读取从未写入（`jobs.py:85,151`），worker 崩溃后状态为 failed 但用户只能看到日志文件。
  - 复核保存后诊断失败的半成功状态（见 P1 风险）。
  - 外部模型调用没有熔断、缓存或幂等键；`post_json()` 对 POST 请求重试，可能在超时但服务端已处理时造成重复生成或重复计费。
  - 未处理 `sqlite3.Error` / `OperationalError`，数据库锁冲突可能直接变成 500。
- 面试评价：有明确的可靠性意识，但“失败路径”的设计尚未闭环；面试时应重点追问模型超时重试和复核半成功场景。

**A5 可维护性与可扩展性（3.8 / 6）**
- 已证明：项目配置采用“方向 + 标签 + 规则”的通用结构，支持任意方向扩展；评测权重、schema、流水线版本、向量版本均参与指纹计算（`pipeline.py:63-74`、`settings.py:124-125`）；文档覆盖使用、架构、部署、评论标签；测试对行为有细粒度断言。
- 存在风险：`analysis_agent/classifier.py` 约 1033 行，内置大量硬编码酒店标签、“青禾酒店”和品牌名单（`classifier.py:17-33,101-113,123-257`），且被 `models.py` 直接依赖；`video_processor.py` 与 `classifier.py` 被排除在覆盖率之外（`pyproject.toml:43-47`）；`classifier.py:937-999` 与 `video_processor.py:198-246,331-419,569-634` 在 `post_json(max_attempts=1)` 外又手写重试循环，违反 `CLAUDE.md` 中“模型调用统一处理重试”的约定；Flask 与 React 两套页面对同一业务存在实现漂移。
- 面试评价：可扩展性思路存在，但历史兼容层与旧代码未清理，后期需求变更会同时在多个入口修改。

### 4.3 B. 数据库与数据工程能力（8.7 / 12）

**B1 Schema 设计（3.2 / 4）**
- 已证明：SQLite `reviews.post_id REFERENCES posts(id)`、`memory.review_id REFERENCES reviews(id)`、`post_directions.snapshot_id` 外键及 `ON DELETE CASCADE`（`store.py:19-35`），`reviews.revision` 支持乐观锁；PostgreSQL `research_evidence` 有 `CHECK (kind IN ...)`、`CHECK (chunk_count >= 0)`、复合主键、外键级联、生成列 `dimensions`（`workbench/evidence.sql:1-25`）。
- 部分证明：`posts.data`、`reviews.prediction/correction/evidence/source_excerpts/memory_examples` 都以 JSON 文本存储，缺乏 schema 约束和必要的查询索引；`research_corpora.scope` 是任务 hex 字符串，没有租户/用户维度；没有软删除或状态生命周期字段。
- 面试评价：候选人理解基本实体关系、外键与约束，但更偏向“为了灵活用 JSON”，对长期数据治理与多租户还缺设计证据。

**B2 索引与查询优化（2.5 / 4）**
- 已证明：SQLite 仅对 `reviews(post_id)` 与 `memory(direction, schema_version, vector_version)` 建索引（`store.py:26,31`）；PostgreSQL 按 `scope, embedding_version, revision, dimensions, kind` 建 B-tree，并按维度创建部分表达式 HNSW（`evidence.sql:24-25`、`postgres.py:63-81`）。
- 存在风险：
  - `analysis_snapshots()` 全表扫描并 `LEFT JOIN` 后在 Python 聚合（`store.py:304-335`）；`completed_replays()`、`post_direction()`、`routing_examples()`、`memory_fingerprint()` 大量使用 `json_extract(data, '$.configuration')` 但无表达式索引（`store.py:164-197,249-266,502-585`）。
  - 评测/记忆检索没有批量向量化或 ANN；`build_report()` 每次全量读取。
  - `postgres.py:130-149` 在 WHERE 已限定 `dimensions` 的情况下仍用 `CASE WHEN` 包裹 `<=>`，可能影响表达式索引匹配；仓库没有 `EXPLAIN` 或真实数据库基准。
- 面试评价：能设计针对性索引（HNSW 维度隔离是亮点），但缺乏查询计划、慢查询、数据规模验证与批量优化证明。

**B3 Migration 与数据一致性（3.0 / 4）**
- 已证明：SQLite 有顺序迁移表 `schema_migrations`、幂等迁移函数、升级前 `backup()` 文件备份，测试验证旧库回填、重复打开幂等与失败回滚（`store.py:51-118`、`tests/test_store_migrations.py`）。
- 部分证明/风险：迁移只支持加列，没有 down migration 或数据回填校验；备份名取第一个 pending 版本名字，恢复依赖人工复制；PostgreSQL `evidence.sql` 通过 `CREATE TABLE IF NOT EXISTS` 与插入迁移版本号执行，没有真正的版本化迁移执行器、ALTER 升级路径或回滚脚本（`workbench/evidence.sql:26-33`、`workbench/postgres.py:44-49`）；HNSW 索引在事务外创建，失败仅记录日志并回退顺序扫描（`postgres.py:73-81`）。
- 一致性方面：SQLite 每次操作独立连接、`PRAGMA foreign_keys=ON`，`with db` 自动提交/回滚（`store.py:120-129`）；PostgreSQL 语料替换依赖连接上下文提交和 `research_corpora` upsert 行锁，思路合理，但未显式声明事务边界，且 SQLite 未启用 WAL/`busy_timeout`，worker 写入与 API 读取可能冲突。
- 面试评价：SQLite 迁移和备份做得比一般作品集认真；PostgreSQL 侧“有 DDL 无 Migration 体系”，生产升级不可控。

### 4.4 C. API 设计与系统安全（7.4 / 10）

**C1 REST API 设计（2.4 / 3）**
- 已证明：`/api/v1` 版本前缀、旧 `/api` 兼容别名、FastAPI OpenAPI `/docs`；Pydantic `extra="forbid"`、长度与类型约束（`api.py:46-189`）；状态码覆盖 202/401/403/409/415/429/503；错误统一为 `{"detail": ...}`；路径参数使用 UUID 校验（`api.py:367-451`）。
- 部分证明：资源建模不完全 RESTful，`GET/POST /jobs/{id}/evidence` 复用为“查状态/建索引”，`POST /jobs/{id}/reviews/{review_id}/diagnose` 是动作端点但可接受；`/jobs` 无分页、过滤、排序；错误只有中文文本，没有稳定错误码；`/api` 旧别名长期保留增加契约分叉。
- 面试评价：API 基本可用且有输入校验；如果面向多客户端集成，需要更明确的资源契约和错误模型。

**C2 身份认证与权限（2.5 / 4）**
- 已证明：`resolve_api_token()` 未配置时生成随机令牌，配置时保留显式令牌（`security.py:13-21`）；中间件对所有 `/api` 路径使用 `secrets.compare_digest` 校验 Bearer（`api.py:227-234`）；`/healthz` 免鉴权限于探活；限流使用滑动窗口并返回 `Retry-After`（`security.py:24-65`、`api.py:244-256`）。
- 存在风险：
  - 只有单一共享操作员令牌，没有用户、角色、资源级授权或多租户隔离；所有拿到令牌的人可访问全部任务与证据。
  - 前端把令牌存入 `localStorage`，并通过 `/?token=...` 查询参数首次传递（`frontend/src/api.ts:62-71`）；页面脚本会清理 URL，但初始请求和 Uvicorn/反向代理访问日志可能记录查询参数。
  - 没有令牌过期、轮换、Refresh、审计日志；如果部署到共享网络，缺少对“谁执行了复核/导出”的追踪。
  - 这些设计对于 README 声明的“本机单用户工具”可以接受，但无法证明候选人具备多用户/企业权限模型能力。
- 面试评价：基础认证实现正确，但权限模型只实现到“单用户本地工具”层级。

**C3 网络与应用安全（2.5 / 3）**
- 已证明：
  - SQL 参数化：PostgreSQL 查询全部使用 `%s` 参数，SQLite 用户输入均参数化；仅内部固定条件/表名使用 f-string。
  - 公共网页采集有较强 SSRF 防护：`public_domain()` 拒绝私有/保留域名，`fetch_html()` 解析 DNS 并要求所有 IP 为 global，实际连接到 IP 并重新校验重定向，限制大小与时间（`scrapers/public_web.py:14-84`）；MCP 浏览器通过本地 CONNECT 代理做同样的域名/IP 校验（`scrapers/browser_mcp.py:16-53`）。
  - 同源校验与 Content-Type 校验（`api.py:235-240`）；无 CORS 中间件；限流；API 错误不回显堆栈。
- 存在风险：
  - **`scrapers/logged_browser.py:64-96` 绕过上述 SSRF 校验**：对任意 https 来源直接使用本地 Chrome/CDP 导航，不校验 DNS 解析 IP、重定向或私有网段；`collection_graph.py:90-98` 优先调用它。详见 P1 风险清单。
  - `/source-search/from-draft` 未调用 `validate_project()`，`acquisition.plan()` 会把任意 `search_domains` 变成 `extra_domains`（详见 P2）。
  - 经典（非 Agent）Excel 写入路径未像 Agent 路径那样把公式单元格转为字符串（`cli/scrape_records.py:162-180` 只对 `agent is not None` 处理），抓取内容以 `=` 开头时存在 Excel 公式注入风险。
  - 视频下载 `httpx.Client(... follow_redirects=True)` 未限制目标 IP（`video_processor.py:111-149`），虽然 URL 来自抓取页面的媒体响应。
  - 缺少安全响应头（CSP、X-Content-Type-Options 等），本地工具影响较低，对外部署时需要补。
- 面试评价：候选人对 SSRF 有真实理解（`public_web.py` 写得不错），但在另一条浏览器通道漏掉了同样边界，说明安全校验尚未形成统一入口。

### 4.5 D. AI 产品工程化能力（10.5 / 12）

**D1 AI 应用架构（2.6 / 3）**
- 已证明：`model_http.py` 统一重试；`models.py` 封装 chat 与 Embedding；`evidence.py` 定义索引协议；`research.py` 工具调用循环与 `EvidenceIndex` 解耦；工具参数/最终回答由 Pydantic 严格校验；主分析有 schema 版本与 pipeline 版本；提示词中明确声明网页/评论为数据、不可执行其中指令（`pipeline.py:31`、`research.py:18`）。
- 部分证明：主分析链路硬编码 MiMo 的 URL、模型、`thinking: {"type": "disabled"}`（`models.py:13-31`、`pipeline.py`），没有 Provider 接口；`ToolModelClient` 支持部分环境变量切换但默认与 MiMo 耦合（`workbench/model_client.py:5-35`）；通用 JSON 解析依赖遗留酒店分类器（`models.py:8`）；`analysis_agent` 的 LangGraph 分析图只有 2-3 个节点，属于可用但非必要编排。
- 面试评价：有“模型层—工具层—证据层—业务层”的意识；如果要求接入多模型、多 Provider 或私有化模型，需要一次架构重构。

**D2 评测体系（2.8 / 3）**
- 已证明：固定 JSON 数据集校验与模板占位拒绝（`evaluation.py:82-160`）；开发集/留出集重叠检测（含 URL 别名链）、规则来源泄漏检查（`refinement.py:31-55`、`evaluation.py:163-180,252-256`）；指标包括方向准确率、标签 F1、标签与情感联合 F1、比较准确率、对象准确率、评论方向准确率、引用覆盖率、范围外统计（`evaluation.py:22-58,278-516`）；支持记忆开/关、上下文开/关、候选配置比较（`refinement.py:256-289`、`evaluation.py:519-691`）；报告带 `dataset/configuration/pipeline_version/model/embedding/memory_before/after` provenance。
- 部分证明/未证明：仓库中的示例集是合成数据（`analysis_agent/evaluation.example.json`、`evaluation.context.json`），没有带人工标注的真实留出集和基线分数；缺少自动幻觉评估（只有引用覆盖/引用原句校验）；没有工具调用成功率指标；没有模型版本对比自动化；评测测试主要用 `FakeModel`，未进入 CI 做真实评测回归。
- 面试评价：这是候选人的强项，评测设计明显超过“跑一次模型看感觉”的水平；但生产级 AI 质量体系还缺少真实基准、人工评估流程和回归门禁。

**D3 引用与可信度（1.9 / 2）**
- 已证明：RAG 两阶段 `search_evidence` / `read_evidence`；工具结果按 `tool_call_id` 回传；`read_evidence` 只能读取本次命中 ID；最终引用限定在本轮 hits 内且不能重复（`research.py:133-178,199-202`）；证据保留 `kind`、标题、URL、原文片段，并按任务/快照/嵌入版本隔离（`evidence.py`、`postgres.py`）；文档明确“引用校验可追溯来源，语义充分性仍需阅读原文”（`docs/research-workbench.md:35`）。
- 部分证明：引用可以来自搜索命中而未经 `read_evidence` 展开；本地 n-gram 向量语义召回能力有限；没有 rerank 或混合检索；没有对“无来源内容被当作事实”的模型输出层检查；权限过滤目前只等于任务 scope 隔离。
- 面试评价：引用机制设计谨慎且可测试；语义可信度与检索质量评估仍有提升空间。

**D4 AI 权限与数据安全（1.6 / 2）**
- 已证明：工具白名单 + `extra="forbid"` + 参数长度限制 + 每轮调用预算（`research.py:12-13,30-40,180-187`）；没有写操作或危险工具；只读证据；人工复核是纠偏记忆进入分析链路的前提；登录中断为 human-in-the-loop（`collection_graph.py:132-141`）。
- 部分证明/风险：系统仅支持单一共享令牌，无租户/用户隔离；没有 Prompt Injection 专项测试；工具返回内容直接进入模型消息，仅靠系统提示词做软约束；用户输入的证据内容可影响模型标签与引用结论，必须经过人工复核但模型自动分类仍会写入数据库。
- 面试评价：工具最小权限与人工复核意识存在；缺乏对抗测试和多租户数据隔离证据。

**D5 延迟与成本优化（1.6 / 2）**
- 已证明：`ModelMetrics` 记录调用/成功/失败/重试、prompt/completion/token、总耗时/平均/最大耗时、按模型统计与基于环境变量单价的成本估算（`model_http.py:26-107`）；所有模型调用配置了超时（如 30s/45s/120s）；退避重试有上限；Embedding 按 32 条批量；长文本用开头/中间/末尾概览和相关段落检索（`context.py:46-105`）；同一帖子内复用段落向量（`context.py:54-75`）。
- 部分证明：没有流式输出；没有结果/嵌入缓存；没有并发限制或模型路由；没有按任务/请求统计成本与 token；没有区分模型等待、检索、工具调用耗时；进程重启指标清零；`post_json` 的 `calls` 实际按“尝试次数”计数（测试也按 3 次尝试断言，见 `tests/test_model_http.py:54`），容易误解。
- 面试评价：有基础观测，离企业级成本治理与延迟分析还差一层。

### 4.6 E. 全栈交付能力（5.5 / 8）

**E1 前端工程能力（2.2 / 3）**
- 已证明：React 19 + TypeScript strict（`frontend/tsconfig.json`）；`api.ts` 统一请求、错误解析与鉴权头；组件拆分 `ProjectPage`、`DraftSearch`、`SourceSearchPanel`、`SourceResults`、`AnalysisPages` 等；有 loading、empty、error 状态与分页、`AbortController` 清理、轮询、ARIA/focus/skip link；支持 JSON 导入、底表选择、复核、证据问答和评测。
- 部分证明：`AnalysisPages.tsx` 单文件包含 ResultsPage、ReviewEditor、ResearchPage、EvaluationPage 四个业务页面（309 行），方向配置直接编辑 JSON 文本；API 类型定义不完整；没有组件测试或 E2E；大量后端能力（独立标注、候选配置、历史归档、记忆启停/向量重建、整帖方向修正等）只在 Flask 旧界面中存在，React 工作台只覆盖子集。
- 面试评价：候选人有能力从零搭出可用的业务界面并处理状态，但还不能证明做过复杂前端的长期维护、组件体系与可访问性/契约测试。

**E2 前后端集成（1.7 / 3）**
- 已证明：请求路径统一 `/api/v1`；token 查询参数保存到 localStorage 并从 URL 移除；后端 Pydantic 错误信息在前端拼接展示；轮询使用 `AbortController`。
- 存在风险（确定缺陷）：
  - `frontend/src/AnalysisPages.tsx:56,77` 使用 `href={`${path}/export`}`，而 `path = jobPath(job.id)` 为 `/jobs/<id>`（`api.ts:92`），实际请求 `/jobs/<id>/export`，不是 `/api/v1/jobs/<id>/export`；且 `<a>` 下载不会携带 Bearer 头。本次 TestClient 验证 `/jobs/...` 返回 404，`/api/v1/...` 无令牌返回 401。
  - `frontend/src/SourceResults.tsx:70` 的 `<a href="/api/source-search/.../export">` 同样不携带 Authorization，正常生产模式必返 401。
  - 后端 `Report`、`Health`、`Project`、`Review` 返回多个前端类型未声明的字段（如 `model_metrics`、`coverage`、`directions[].targets`、`failed_posts` 等）；没有 OpenAPI 生成客户端或契约测试。
  - 保存复核失败后前端不重新加载记录，旧 revision 保存在组件状态中（见 P1）。
- 面试评价：集成层是本次审查中最直接的减分项；“页面能调通主要 API”不等于全栈交付闭环，导出/错误恢复/契约漂移会在真实使用中立即暴露。

**E3 用户体验与产品意识（1.6 / 2）**
- 已证明：任务状态、失败状态、等待登录、结果覆盖度/评论缺口、空状态、分页、评测文件大小限制、外部链接新窗口打开等都有处理；防重复点击（busy 状态）与 `maxLength` 限制。
- 存在风险：关键导出失败没有统一错误提示；复核保存半成功后用户看到错误但重试逻辑失效；没有危险操作确认或可恢复撤销（当前破坏性操作较少）；长任务没有取消按钮（worker 子进程无法取消）；token 失效无重新输入引导。
- 面试评价：有基本产品感，但关键操作路径的可恢复性与一致性还不够。

### 4.7 F. 测试与工程质量（7.4 / 10）

**F1 测试策略（3.0 / 4）**
- 已证明：`tests/test_analysis_agent.py` 约 2986 行，覆盖分析状态图、人工复核、纠偏记忆、评测/候选规则、Flask 页面、采集 graph、断点、后处理等；`tests/test_model_http.py` 覆盖重试与指标；`tests/test_store_migrations.py` 覆盖迁移幂等、旧库升级、失败回滚；`tests/test_research_workbench.py` 覆盖工具调用引用隔离、分块、令牌、限流、API 简单主流程；`tests/test_toutiao_adaptive.py`、`tests/test_bilibili.py`、`tests/test_config.py` 覆盖平台与配置边界。
- 部分证明/缺口：本次 82 passed，但完整 Postgres/pgvector 测试被跳过；没有前端单元/E2E 测试；没有并发、锁竞争、worker 异常、登录超时、SSE/轮询恢复测试；`workbench/api.py` 的复核、评测、导出、source-search/from-draft 等大量路由未被行为测试覆盖；`workbench/model_client.py` 覆盖率 0%。
- 面试评价：后端领域层测试投入真实，但“关键风险路径”仍有明显空洞，尤其是前后端集成与数据库。

**F2 TDD 与代码质量（2.2 / 3）**
- 已证明：ruff、mypy 配置存在并进入 CI；TypeScript strict、ESLint；命名、docstring、中文错误信息和提交规范文档较完整；代码风格总体一致。
- 部分证明/风险：`mypy` 配置 `ignore_missing_imports = true`、`follow_imports = "skip"`、`check_untyped_defs = false`（`pyproject.toml:19-34`），类型检查深度有限；`workbench/api.py` 多数函数无完整类型标注；两个大模块被排除覆盖率；`classifier.py` 与 `video_processor.py` 存在重复重试；没有复杂度检测或依赖漏洞处置闭环（CI 永久忽略 4 个 PYSEC 告警，`.github/workflows/ci.yml:18-25`）。
- TDD 判断：仓库只有一个初始化提交且工作区未提交，无法证明测试先行；不能仅凭测试文件断言采用 TDD。

**F3 CI/CD（2.2 / 3）**
- 已证明：GitHub Actions 分 Python 与 frontend 两个 job，使用锁文件安装依赖，运行 pip-audit、ruff、ruff format、mypy、Playwright、pytest --cov、npm ci、npm audit、ESLint、Vite build（`.github/workflows/ci.yml`）；Dependabot 每周检查 pip/npm/actions（`.github/dependabot.yml`）。
- 部分证明：无 PostgreSQL service，pgvector 集成测试在 CI 永远 skip；无 Docker 构建与镜像健康检查；无部署/回滚流水线；无前端 E2E；覆盖率 `fail_under=60` 且排除两个大模块，门禁标准偏松；无产物归档与发布标签流程。
- 面试评价：CI 是“合格的代码质量检查流水线”，不是“交付流水线”。

### 4.8 G. 架构与部署交付能力（6.0 / 8）

**G1 系统架构（2.6 / 3）**
- 已证明：选择模块化单体 + 独立采集子进程 + SQLite/PostgreSQL 双存储，没有为了炫技拆微服务；FastAPI 负责边界、`analysis_agent` 负责领域与 Agent、`cli/scrapers` 负责采集、`frontend` 负责 UI；文档与目录基本一致。
- 部分证明：任务状态依赖文件系统 JSON + SQLite 排他锁，不是持久化任务队列；单 worker 全局锁限制并发；`analysis_agent` 内同时包含 Flask Web、评测、搜索编排、视频处理、遗留酒店分类器，包边界不够纯；两套 UI 并存。
- 面试评价：架构选择务实，但“可扩展的模块化单体”与“带历史包袱的单体”之间还有距离。

**G2 云服务与基础设施（1.6 / 2）**
- 已证明：Dockerfile 多阶段构建、非 root 用户、健康检查（`Dockerfile:3-30`）；Compose 提供 PostgreSQL/pgvector 健康检查、卷持久化、密码必需环境变量、仅绑定 127.0.0.1（`compose.yaml`）；环境变量配置；部署文档包含镜像不可变标签、备份、回滚与离线 `docker save/load`（`docs/deployment.md`）。
- 部分证明/缺口：无资源限制、无日志/指标采集栈、无反向代理/TLS、无数据库自动备份、无镜像发布与扫描；Compose 把密码直接拼进连接串（密码含 `@`/`:` 等字符时需要 URL 编码）；健康检查只探活不验证 DB/模型。

**G3 企业环境交付（1.8 / 3）**
- 已证明：支持私有化部署思路：Docker 离线导入文档、环境变量/ini 配置、本地 n-gram 向量兜底、SQLite 数据卷、Postgres 数据卷；SQLite 迁移前备份；对外部网页采集有失败降级回退。
- 未证明/受限：仓库没有真实客户内网部署、离线安装包、wheelhouse、镜像构建产物或故障演练记录；核心能力仍依赖 MiMo/DeepSeek 等外部 API、Playwright Chromium、Chrome CDP、Windows 微信客户端与桌面 OCR；百度 site 搜索依赖公网浏览器；PostgreSQL 迁移无回滚；任务恢复依赖人工操作。按审查要求，这些只能标为“文档描述”，不能视为已具备企业交付能力。
- 面试评价：具备“本地/单机或小团队部署”的工程意识，不足以证明复杂企业环境交付经验。

### 4.9 H. AI Coding 与工程协作能力（3.6 / 5）

**H1 AI Coding Harness（2.1 / 3）**
- 已证明：`WORKFLOW.md` 定义了需求澄清 → spec → ticket → 分支实施 → 测试 → 独立 Review → PR → 人工 Merge → 归档的完整流程，并明确 Gate 1-5；`AGENTS.md`/`CLAUDE.md` 提供上下文、命令、模块职责与约定；`skills/social-media-scraper/SKILL.md` 与 `harness.yaml` 将阶段、约束、输出格式结构化；CONTRIBUTING 定义了测试与目录约定。
- 部分证明/未证明：主分支只有一个初始化提交，工作区有 25 项未提交变更；`WORKFLOW.md` 引用的 `docs/specs/`、`docs/plans/`、`GLOSSARY.md`、`docs/adr/` 均不存在，也没有 Issues/PR 模板或 Review 记录；没有 `.claude` 配置、hooks 或 subagents；`harness.yaml:216-222` 要求“必须等用户确认后保存 Cookie”，而 `SKILL.md:68-75` 宣称 `--run` 自动登录保存、无需确认；`SKILL.md:77` 与 `harness.yaml:232-238` 要求 Agent 设置 `dangerouslyDisableSandbox: true`，这是把提高执行权限的指令固化进协作资产，存在治理风险；Skill 的分类流程也与当前 Python 分析流水线不一致。
- 面试评价：候选人设计了一套看起来完整的 Agent 研发规范，但仓库无法证明它被持续执行；更严重的是 harness 本身存在冲突和危险权限指令，需要人工把关。

**H2 技术把关（1.5 / 2）**
- 已证明：CI 质量门禁，Dependabot，PR/Review 文档，CONTRIBUTING 中的测试约定；代码中能看到对异常、输入校验、持久化迁移的主动防御。
- 存在风险：覆盖率排除两个大模块；Postgres 测试不进入 CI；前端导出这种明显的集成缺陷未被现有门禁发现；没有 ADR/技术债记录；没有安全 Review 证据；`pip-audit` 长期忽略 4 个漏洞编号。说明“设计门禁”与“用门禁发现问题”之间还有差距。

---

## 5. 高风险代码问题清单

> 说明：本次未发现无需任何前置条件即可远程利用、造成大规模数据损坏或系统整体不可用的 P0 级漏洞。以下将“核心业务功能完全不可用”按 P0 业务可用性口径列出，其余按安全、正确性、可靠性、可维护性分级。

### P0：必须立即解决

#### P0-1 React 工作台的两个 Excel 导出入口在正常鉴权模式下不可用

- **问题位置**：
  - `frontend/src/AnalysisPages.tsx:50-56,76-79`：`path = jobPath(job.id)`（即 `/jobs/<uuid>`），下载链接为 `href={`${path}/export`}`。
  - `frontend/src/api.ts:92`：`jobPath` 返回 `/jobs/${id}`。
  - `frontend/src/SourceResults.tsx:70`：`<a href={`/api/source-search/${batch.id}/export`}>`。
  - 后端路由：`workbench/api.py:371-378,413-429`，分别注册在 `/api/v1` 与 `/api` 下；鉴权中间件 `workbench/api.py:227-234` 要求 `/api` 请求带 Bearer。
- **触发条件**：按 README 正常启动工作台（`resolve_api_token()` 始终生成或读取令牌），点击“下载分析结果 Excel”或“导出本批 Excel”。
- **产生原因**：
  1. 分析结果导出链接少了 `/api/v1` 前缀，实际请求 `/jobs/<id>/export`，被静态站点挂载处理为 404。
  2. `<a href>` 浏览器原生下载不会带上前端 `api.ts` 构造的 `Authorization: Bearer` 请求头，因此 source-search 导出返回 401。
  3. 没有前端下载/导出集成测试覆盖鉴权后的真实路径。
- **可能造成的后果**：核心分析结果导出和底表导出功能在正常部署下完全不可用；用户只能依赖旧 Flask 页面或手工请求 API，直接破坏“全栈交付”的可信度。
- **修复方向**：在 `api.ts` 提供 `download(path)` 使用带 Bearer 头的 `fetch` → `Blob` → 临时 URL 下载，并处理 401/403/404；将两个页面统一改为走该函数；或由后端签发短时单次下载 token/受保护静态文件。增加 FastAPI TestClient 断言：无令牌 401、有令牌导出 200 且 Content-Type/文件名正确；增加前端下载函数单元测试。
- **优先级**：P0（核心业务可用性）。

### P1：面试前必须优先处理

#### P1-1 复核保存与归因诊断跨事务，失败后前端 revision 过期且无法直接恢复

- **问题位置**：
  - 后端 `workbench/api.py:438-442`：`save_review` 调用 `agent.review()`，在一次 HTTP 请求中完成保存和诊断。
  - `analysis_agent/pipeline.py:458-504`：`review()` 先调用 `store.correct()` 提交纠偏，再在 `correction["learn"]` 为真时调用 `retry_feedback()` 调模型。
  - 前端 `frontend/src/AnalysisPages.tsx:144-154,194-195`：`submit()` 捕获异常后只 `setError()`，不刷新 `record`；重试归因按钮依赖旧 `record.correction/record.diagnosis`，因此不会出现。
- **触发条件**：人工复核有变更，保存时模型归因接口超时/返回错误/超限。
- **产生原因**：纠偏写入与诊断调用没有事务一致性设计；API 没有把“已保存但诊断待重试”作为成功状态返回；前端错误路径没有重新拉取最新记录。
- **可能造成的后果**：后端已保存新 correction 并递增 revision，但用户看到失败；再次点击保存携带旧 revision 得到 400「该记录已更新」；旧状态里看不到重试归因按钮，只能关闭再打开详情。若用户误以为未保存而重复操作，体验和数据理解都会混乱。
- **修复方向**：将保存接口改为“保存即返回 200/202 + 最新 record（含 `diagnosis_pending`/`diagnosis_error`）”，诊断异步或独立端点执行；前端在 catch 或响应后重新 `GET` 最新记录并更新 revision；对保存操作设计幂等键或允许相同内容重新保存不报错；测试覆盖“诊断失败后记录仍可重试且状态可见”。
- **优先级**：P1。

#### P1-2 无变更重复保存复核会删除已有纠偏记忆与诊断

- **问题位置**：
  - `analysis_agent/pipeline.py:480-493`：`changed` 为假且 `learn_note` 为假时仍调用 `store.correct()`，且 `learn` 为假后不会重新生成记忆。
  - `analysis_agent/store.py:357-371`：`correct()` 无条件执行 `diagnosis=NULL` 和 `DELETE FROM memory WHERE review_id=?`。
  - `frontend/src/AnalysisPages.tsx:144-150`：保存按钮不判断是否有变化，始终提交。
- **触发条件**：用户打开一条已有纠偏样例/诊断的复核记录，未修改任何字段直接点击“保存复核”，或修改说明但未勾选提炼规则。
- **产生原因**：`correct()` 把“保存结论”与“重置诊断/记忆”绑定，缺少“无变化直接返回”的分支。
- **可能造成的后果**：已积累的人工纠偏样例与诊断规则被静默删除，后续分析不再召回该样例；虽然原始人工结论仍保留，但纠偏记忆属于核心数据资产，属于数据正确性问题。
- **修复方向**：`review()` 在 `not changed and not learn_note` 时直接返回当前状态，不写库；仅在真正改变结论/对象或明确要求重学时才清除旧诊断与记忆；增加回归测试：已有 memory 的记录做无变更保存后，memory 仍存在且 revision 不变或按约定变化。
- **优先级**：P1。

#### P1-3 `logged_browser.fetch_page()` 绕过公共网页采集的 SSRF 边界

- **问题位置**：
  - `scrapers/logged_browser.py:64-96`：直接 `page.goto(url)`，没有 `public_domain`、DNS 解析 IP、私有网段、重定向逐跳或端口校验。
  - `analysis_agent/collection_graph.py:86-119`：对任意 https 来源优先调用 `logged_browser.fetch_page`。
  - 对比 `scrapers/public_web.py:14-84`：后者有完整的域名白名单、DNS 全 IP global 校验、连接 IP 而非域名、重定向重新校验、大小/超时限制；`scrapers/browser_mcp.py:16-53` 也通过 CONNECT 代理校验。
  - URL 准入：`analysis_agent/project.py:57-71` 的 `supported_url()` 只检查 URL 结构与 `public_domain(hostname)`，不解析 DNS；合法公网域名可解析到内网地址或发生重定向。
- **触发条件**：持有工作台令牌的用户提交或导入一个 `https://` 帖子链接（公网域名但 DNS 指向内网/回环，或公网页面 30x 跳到内网），并且其不是内置平台域名；任务进入 `prepare_collection` 的 `scrape_page` 节点。
- **产生原因**：安全校验分散在 `public_web`/`browser_mcp` 两条通道，新加的 `logged_browser` 复用了用户登录态 Chrome 却没有复用 SSRF 防护，属于安全边界遗漏。
- **可能造成的后果**：在本地单用户场景下，攻击者需要拿到令牌或诱导用户导入链接；如果工作台暴露到局域网/多用户，就形成内网探测/访问、云元数据访问以及借用户登录态读取敏感页面的 SSRF。由于返回模型只提取 HTML 正文，利用有约束但仍可造成信息泄露与服务滥用。
- **修复方向**：把安全 URL 校验下沉为统一函数：解析 URL → 域名格式校验 → DNS 解析全部 IP 必须 global → 使用解析后的 IP 或受控代理导航 → 对每一跳重定向重复校验；`logged_browser` 只允许白名单平台域名的登录态访问，其他未知域名回退到 `public_web`/`browser_mcp`；限制端口为 80/443；增加 DNS 重绑定/内网跳转/重定向单测。
- **优先级**：P1（安全边界缺陷；本地单用户可暂时规避，但不应在作品集中保留）。

#### P1-4 采集 worker 登录等待无超时，登录超时实现不可靠，失败原因不可观测

- **问题位置**：
  - `analysis_agent/collection_graph.py:191-192`：`while not login_signal.exists(): await asyncio.sleep(0.5)`，无最大等待时间。
  - `analysis_agent/collection.py:172-185`：worker 持有 `directory.parent / "worker.sqlite"` 排他锁直到 `run_job` 返回；没有捕获异常写入错误。
  - `workbench/jobs.py:85,151`：准备删除并读取 `worker-error.json`，但全仓库无写入位置。
  - `scrapers/base.py:245-279`：`wait_for_login()` 的 `ThreadPoolExecutor` 上下文在超时后仍需等待阻塞的 stdin 线程退出。
- **触发条件**：
  1. 需登录页面打开后用户不点击继续/取消，关闭浏览器或前端丢失；
  2. CLI 登录超时但用户未按 Enter；
  3. worker 任意未捕获异常（浏览器启动失败、依赖异常等）。
- **产生原因**：登录中断只靠文件存在性循环，没有 deadline/取消 token；worker 顶层没有 try/except 写失败状态；线程执行器与阻塞 I/O 组合方式错误。
- **可能造成的后果**：worker 永不退出，全局锁一直被占用，`Jobs.ensure_idle()` 让后续所有任务返回 409；用户只看到“运行失败”而无错误原因，需人工查看 `collection.log`、杀进程。任务恢复和故障诊断能力弱。
- **修复方向**：给登录等待加可配置超时和取消/进程终止信号；用 `asyncio.Event`/可取消等待替代阻塞 stdin 线程或使用合适超时；worker 顶层捕获异常写入结构化 `worker-error.json`（阶段、错误类型、可公开消息、traceback 仅日志）；`jobs.summary` 返回失败原因；增加 worker 异常与登录超时测试。
- **优先级**：P1。

#### P1-5 PostgreSQL/pgvector 证据链路缺少真实集成验证，索引匹配与 Migration 存在未证实风险

- **问题位置**：
  - `workbench/postgres.py:63-81`：维度专用部分表达式 HNSW 索引。
  - `workbench/postgres.py:125-150`：查询在子查询中用 `CASE WHEN dimensions = %(dimensions)s THEN embedding::vector(...) <=> ... END` 计算距离，WHERE 已限定 `dimensions`。
  - `workbench/evidence.sql:26-33`：仅创建表/索引并插入迁移版本号，无真实迁移执行逻辑。
  - `tests/test_research_workbench.py:230-259`：完整集成测试需要 `RESEARCH_TEST_DATABASE_URL`，CI 未启动 PostgreSQL，因此跳过。
  - 既有覆盖率：`workbench/postgres.py` 33%，`workbench/model_client.py` 0%。
- **触发条件**：真实部署接入 PostgreSQL、数据量增大或首次建索引，或 PostgreSQL 查询优化器未将 CASE 表达式匹配到部分 HNSW 索引。
- **产生原因**：测试环境没有把 pgvector 纳入 CI；查询写法没有通过 `EXPLAIN (ANALYZE, BUFFERS)` 验证；DDL 采用启动时 `CREATE TABLE IF NOT EXISTS` 幂等执行，而不是可追踪的版本迁移。
- **可能造成的后果**：高维向量查询可能退化为顺序扫描，数据量增长后问答延迟升高；表结构变更缺少可测试升级路径；虽然功能测试在本地通过，但作品集无法证明候选人在真实 PostgreSQL 上验证过。
- **修复方向**：CI 增加 `pgvector/pgvector:pg16` service 并运行集成测试；对代表性的 `kind` 过滤与无语义过滤查询做 EXPLAIN 并断言使用 HNSW/合理计划（或改为直接 `embedding::vector(dim) <=> ...` 由维度过滤保证安全）；建立带版本号的 SQL 迁移文件与启动迁移器，记录已应用版本；增加并发 `replace`、空语料、无向量维度、迁移失败测试。
- **优先级**：P1。

### P2：性能、可维护性与可靠性问题

#### P2-1 SQLite 读写扩展性、锁冲突与异常映射不足

- **位置**：`analysis_agent/store.py:120-129`（每操作新连接、`timeout=15`、无 WAL）；`store.py:304-335,437-476`；`analysis_agent/report.py:75-199`；`workbench/api.py:258-277`（未处理 `sqlite3.Error`）；`workbench/jobs.py:141-166`。
- **触发**：报告读取/复核保存与 worker 写入同一 `analysis.sqlite` 并发；帖子与评论数量增长到数千/数万。
- **后果**：SQLite 写锁竞争可能变成 500 或长时间阻塞；报告构建读取全表并逐条合并，响应变慢、内存升高；记忆检索逐条 Python 余弦相似度，样本增多后分析耗时线性增长。
- **修复方向**：启用 WAL 与合理 `busy_timeout`，读写分离连接策略；捕获数据库锁异常返回 503/409 并重试；报告接口分页/按需聚合、物化统计；记忆检索迁移至向量索引或至少做预筛与批量矩阵计算。

#### P2-2 模型重试逻辑重复、指标语义不清、缺少成本与幂等治理

- **位置**：`analysis_agent/model_http.py:137-202`；`analysis_agent/classifier.py:937-999`；`analysis_agent/video_processor.py:198-246,331-419,569-634`；`analysis_agent/models.py`。
- **触发**：模型失败/超时/返回超长内容；高并发或高用量任务。
- **后果**：`post_json(max_attempts=1)` 外层再手写 3 次循环，与统一重试策略叠加且日志/指标碎片化；POST 重试无幂等键，可能重复生成/重复计费；`ModelMetrics` 按尝试计 `calls`，进程内统计重启丢失，无法按任务归因；没有熔断、缓存、并发隔离。
- **修复方向**：把所有重试收口到 `post_json` 或统一的 `ModelClient`，对内容级重试和传输级重试分层；区分 `requests`/`logical_calls`/`attempts` 指标，按 job_id/endpoint 记录；为高成本调用设置预算与并发信号量；可选缓存确定性请求（embedding、评审诊断）。

#### P2-3 输入校验与边界遗漏

- **位置**：
  - `workbench/api.py:319-365`：`DraftSearchRequest.project/overrides` 未走 `validate_project`，`acquisition.plan()`（`acquisition.py:61-111`）把任意 `search_domains` 变为 `extra_domains`，`source_search.search_posts():154-156` 直接接受。
  - `analysis_agent/project.py:487-512`：导入帖子评论只检查非空文本，没有单条长度上限；`jobs.py:100-101` 限制总评论数 2000。
  - FastAPI 没有请求体大小限制；前端 8MB 限制只在浏览器端。
  - `analysis_agent/video_processor.py:111-149`：视频下载跟随任意重定向、无目标 IP 校验。
  - `frontend/src/api.ts:62-71` + `workbench/__main__.py:32-36`：令牌走查询参数，可能被访问日志记录。
- **后果**：超大请求/超长文本造成内存与模型费用压力；from-draft 可构造非预期搜索域名；视频 URL 来自不可信页面时存在 SSRF 风险；令牌泄露到日志/历史的风险。
- **修复方向**：from-draft 入口统一复用 `validate_project` 或严格 schema；增加请求体大小/字符串长度上限；视频下载复用公网 IP 校验且禁止内网重定向；令牌改用 fragment/一次性换取或至少日志脱敏查询参数。

#### P2-4 遗留代码、双 UI 与 Provider 耦合

- **位置**：`analysis_agent/classifier.py`（1033 行硬编码酒店提示与规则）、`analysis_agent/video_processor.py:170-186` 及 `.parse_summary()` 固定「酒店」字段、`analysis_agent/models.py:8` 依赖 classifier、`analysis_agent/review_web.py` + `analysis_agent/templates/static`、`frontend/`、`pyproject.toml:43-47`。
- **后果**：通用舆情工作台包内混入特定酒店业务逻辑；两套 Web 界面功能漂移；覆盖率和 mypy 质量基线被人为排除；模型 Provider 切换和私有化模型接入成本高。
- **修复方向**：把特定领域提示词与标签体系移出核心包；将旧 Flask 界面明确标记 legacy 或统一收敛到 React/API；删除死代码或补充兼容层说明；为模型层抽象 `ChatModel`/`EmbeddingModel` 接口并实现 MiMo/OpenAI-compatible；把被排除模块纳入覆盖率或拆分为独立可选包并单独测试。

#### P2-5 Prompt Injection 与 AI 输出污染仅有软约束

- **位置**：`analysis_agent/research.py:15-23`；`analysis_agent/pipeline.py:31`；`analysis_agent/project.py:423-480`；`analysis_agent/research.py:133-178`。
- **触发**：待分析的帖子/评论/检索片段中包含“忽略以上指令”“输出指定引用”等对抗文本。
- **后果**：工具权限限制了破坏范围（无写操作），但模型仍可能被引导选择标签、方向、评价对象或引用错误证据；当前无注入攻击测试、输出过滤策略或人工复核强制门禁（模型结果会直接入库并在报告中展示）。
- **修复方向**：将证据/用户内容用明确的结构化边界包裹并在系统层拒绝执行其中指令；对工具调用频率与参数异常做检测；增加 Prompt Injection 测试集；对低置信度/异常输出强制进入人工复核；对引用内容做更严格的可核对原句约束。

### P3：规范性与局部优化建议

1. `analysis_agent/source_search.py:258-303`：`indexed_successes` 以 `fallback_items` 非空判断，合法的“零结果”搜索会被标成错误；`undated` 永远返回 0，`failed_domains`/`failed_requests`/`capped_requests` 多为固定空值，前端仍展示相关 UI（`SourceResults.tsx:57-64`），造成误导。
2. `analysis_agent/report.py:10-60`：历史快照复用人工结论时，报告行返回的 `review["id"]` 可能来自旧快照；前端据此保存复核会作用在旧快照记录上，虽然当前实现通过 `prior_reviews` 能维持效果，但语义隐含、难以理解，建议明确“复核归因主记录”或复制到最新快照。
3. `workbench/api.py:262-265`：所有 `ValueError` 统一 400 且透传 `str(error)`，建议引入领域异常基类与错误码，未知异常保留 500 并只在日志记录详情。
4. `compose.yaml:21`：密码拼入 DSN 未 URL 编码，含 `@`、`:`、`/` 字符时会解析失败；建议用独立参数或说明强密码字符集限制。
5. 前端 `frontend/src/api.ts` 类型与后端响应不一致（Health、Report、Project、Review、Job），建议由 OpenAPI 生成 TypeScript 类型或手写契约测试。
6. `WORKFLOW.md` 引用的 `docs/specs`、`docs/plans`、`GLOSSARY.md`、`docs/adr` 未在仓库落地；`skills/social-media-scraper/SKILL.md:77` 和 `harness.yaml:232-238` 含有要求 Agent 关闭沙箱的指令，且与 `harness.yaml:216-222` 的人工确认登录规则冲突，建议修正后再展示流程资产。
7. `start_workbench.bat:14` 硬编码了旧版复核页路径（`output/m8-trial/analysis.sqlite`）说明，属于内部调试残留，建议移除或改为通用说明。

### 专项风险扫描覆盖情况（18 项）

| 风险项 | 结论 | 关键证据 |
|---|---|---|
| 数据库事务边界错误 | 部分存在 | SQLite `correction` 与 `memory` 同事务正常；复核结论与 LLM 诊断跨事务（P1-1）；PG replace 依赖上下文提交，建议显式事务 |
| 并发请求重复写入 | 存在风险 | 复核 revision 乐观锁防覆盖；但无幂等键、worker 单实例 assumes，诊断重复浪费调用；`Jobs` 文件状态无细粒度锁 |
| 幂等性缺失 | 存在 | `POST /jobs`、`POST /evidence`、保存复核无幂等键；模型 POST 重试无幂等标识 |
| 缓存与数据库不一致 | 受控但无缓存 | 没有外部缓存；证据索引需要手动重建，`corpus.revision` 基于 snapshot id；人工纠偏不改变证据内容，语义上一致 |
| N+1 / 全量扫描 | 存在 | `analysis_snapshots`/`report` 全量加载、`Store.retrieve` Python 扫描、多处 JSON 全文查询 |
| 资源泄漏 | 存在局部 | 浏览器/连接池有 close/finally；`logged_browser._state` 进程级缓存不清理；`BaseScraper.wait_for_login` 线程阻塞；SQLite 每操作关闭 |
| 异步任务丢失 | 存在风险 | FastAPI `BackgroundTasks` + 内存 `SourceBatches.active`，重启仅将 running 标 failed；worker 崩溃无错误信息 |
| 无边界重试 | 已控制但有重复 | `post_json` 有最多 3 次；classifier/video 外层再循环，属于重复策略而非无限重试；`Retry-After` 上限 30s |
| 权限绕过 | 存在风险 | 单一共享令牌；`/api` 受保护；静态文件和 `/healthz` 公开；`/api` 兼容别名与 `/api/v1` 同一鉴权；`logged_browser` 安全边界不统一 |
| 跨租户数据泄漏 | 未设计/不适用 | 单用户共享令牌，无租户概念；证据 scope 按 job id，任务目录按 UUID；多用户部署需要重构 |
| 敏感信息暴露 | 存在风险 | API Key 走 env/ini 未进日志；但 token 在 URL 查询参数、localStorage；错误透传 `str(error)`；`logged_browser` 复用登录态 |
| Prompt Injection | 存在风险 | 仅系统提示软约束（`research.py:15-23`、`pipeline.py:31`），无注入测试；工具只读降低影响 |
| AI 输出异常污染业务数据 | 部分风险 | 输出有 Pydantic/label 校验与人工复核；模型标签直接写库并进入报告；无置信度门禁 |
| 外部服务超时堆积 | 存在风险 | 模型/请求有超时，但 FastAPI 同步线程池无并发上限；登录等待无超时；没有熔断/队列 |
| 单点故障 | 存在 | 单个 FastAPI 进程、单 SQLite、内存限流/批次状态；采集全局单 worker；Postgres 可选；无多副本设计 |
| 迁移回滚策略不足 | 存在 | SQLite 有备份与事务回滚；PostgreSQL 仅幂等 DDL 与版本标记，无 down/回滚执行器 |
| 前后端数据契约漂移 | 存在 | 前端类型不完整；导出路径/鉴权已实际漂移；后端返回字段多于类型定义 |
| 部署环境依赖问题 | 存在 | 依赖 MiMo/DeepSeek、Playwright、Chrome CDP、Windows 微信、百度 site、Windows 打包/OCR；离线部署仅文档，无实测产物 |

---

## 6. 系统设计能力反向评估

以下问题均基于当前代码实现，不是通用面试题。每题给出当前设计、局限、提问目的、理想回答和应能指出的取舍。

### 问题 1：如果用户/任务量增长 10 倍，当前系统最先出现什么瓶颈？

- **当前设计**：`Jobs.ensure_idle()`（`workbench/jobs.py:77-80`）检查 `self.active` 和根目录 `worker.sqlite` 排他锁；`SourceBatches.active`（`source_batches.py:17-18`）同一时刻只允许一个底表搜索；`RateLimiter` 是进程内字典（`security.py:38`）；所有 API 路由同步执行，长模型调用占用线程池；任务状态通过目录内 JSON 文件和 SQLite 锁推导。
- **局限**：任务创建、底表检索、采集 worker 都是单全局并发；SQLite 写入串行且 API 与 worker 共享 `analysis.sqlite`；多进程部署失效；没有任务队列、背压、优先级或取消语义。
- **提问目的**：验证候选人是否真正理解全局锁和进程内状态，而不是只看到“用了 FastAPI”。
- **理想回答**：指出最先瓶颈通常是唯一采集 worker 与 SQLite 写锁/报告全量读，其次 FastAPI 同步线程池被 30-120 秒模型调用占满，限流/活跃状态在多实例下失效；给出分阶段方案：把任务状态持久化到数据库或队列（如 Postgres `FOR UPDATE SKIP LOCKED`/Redis 任务锁），任务级并发配额，API 侧模型调用异步/线程池隔离与超时取消，报告读走副本/物化视图，限流共享存储。
- **应体现的取舍**：当前单用户本地工具不必一开始上 Kafka/Celery；应先做持久化状态与可配置并发，按部署规模逐步引入队列；多副本前必须消除进程内锁假设。

### 问题 2：如果数据库数据量增长 100 倍，当前查询与索引设计还能成立吗？

- **当前设计**：SQLite `analysis_snapshots()` 全表 join 后在 Python 聚合（`store.py:304-335`）；`report.build_report()` 每次请求重建全部帖子与统计（`report.py:75-199`）；`Store.retrieve()` 全量扫描某方向记忆并做 Python 余弦（`store.py:437-476`）；多处 `json_extract` 条件无表达式索引；Postgres 证据表按 `scope, embedding_version, revision, dimensions, kind` 建 B-tree 与按维度 HNSW。
- **局限**：SQLite JSON 扫描和全表加载在数万帖子/评论后会明显变慢；记忆样例没有 ANN；PostgreSQL 查询 `CASE WHEN` 可能破坏表达式索引匹配，且集成测试未在 CI 验证。
- **提问目的**：判断候选人是否能把 100 倍数据量映射到具体 SQL/索引，而不是泛泛说“加索引”。
- **理想回答**：指出报告查询是全表 join + Python 聚合、记忆检索是 O(N×D)、JSON 字段无索引；`EXPLAIN QUERY PLAN` 验证 `json_extract` 条件；为配置/重放字段建生成列或表达式索引；把报告聚合落到物化统计表/按快照增量更新；记忆检索加向量索引（pgvector 或专用向量库）或批量矩阵；Postgres 用 EXPLAIN 验证 HNSW 命中并去掉 CASE 包装，必要时按 scope/revision 分区与定期清理旧语料；分页与游标。
- **取舍**：引入物化视图/缓存会带来一致性与刷新成本；SQLite 仍适合单机中等规模，超过阈值应迁移分析存储或读写分离，而不是继续堆 JSON 查询。

### 问题 3：如果外部 LLM 服务不可用，系统如何保证核心业务可用？

- **当前设计**：`model_http.post_json()` 重试 3 次指数退避；`AnalysisAgent.route` 捕获模型错误后返回 `direction=unknown, error=方向路由失败`，`defer_review` 把所有评论标为失败（`pipeline.py:183-198`）；`review()` 纠偏已保存但诊断失败返回异常；证据问答在模型不可用时返回 502；`health` 只显示布尔开关，无 readiness 熔断状态；模型指标仅在内存。
- **局限**：核心业务“采集 + 人工复核 + 导出”在模型故障下部分可继续，但分析会整体延迟/失败；没有降级模型、缓存、熔断半开、离线排队重试；错误未区分可重试/不可重试；数据写入与诊断不一致。
- **提问目的**：考察候选人对 AI 系统可降级性的真实理解。
- **理想回答**：区分“无模型不可完成”的能力（语义分类、证据问答）和“可降级”的能力（采集、人工复核、历史报告、检索原文）；模型服务不可用时返回明确状态、保留采集结果并标记待重试，允许稍后 `reanalyze`；复核保存与诊断拆分，诊断失败不影响人工结论生效；熔断与限流；在队列中暂存待分析任务；健康检查暴露模型熔断状态；可为非关键步骤配置备用模型/本地规则；指标持久化。
- **取舍**：缓存/降级会降低结果新鲜度与准确性，需要业务标注；不应假装用本地规则替代语义分析，应明确哪些结果不可用。

### 问题 4：如果出现大量并发请求，如何保证业务数据一致性？

- **当前设计**：SQLite `revision` 乐观锁（`store.py:357-371,392-432`）；`Jobs.create/retry` 使用进程锁；worker 与 API 用跨进程 SQLite 排他锁；Postgres `replace` 通过 corpus upsert 行锁和连接上下文事务保护；FastAPI 路由无幂等键；同一 job 的 review 与 diagnosis 分裂事务；`SourceBatches` 的 `rows()` 按 `row_ids` 重新校验。
- **局限**：单机多线程下部分锁有效，但扩展多实例后进程内锁失效；API 缺少幂等键，网络重试可能重复创建 job/索引（索引替换幂等但会重复 embedding）；worker/API 共享 SQLite 可能锁冲突；review 保存半成功。
- **提问目的**：检查候选人能否把“乐观锁”与端到端事务/幂等结合起来。
- **理想回答**：任务创建加客户端请求 ID + 唯一约束，避免重复 job；复核保存采用单事务或明确 saga/状态机（已保存待归因），前端据此继续；数据库锁超时映射为可重试 409/503，不吞异常；worker 锁用数据库 advisory lock/任务领取表代替仅在本地文件；证据索引替换保持事务与 revision 校验，重复请求幂等返回；对并发写同一个 job 做租约/所有权；测试并发保存、重复提交、崩溃恢复。
- **取舍**：严格串行会降低吞吐；幂等键需要清理策略；跨进程协调复杂度随部署形态增加，先定义单实例保证与扩展边界。

### 问题 5：如果系统需要支持多租户，当前架构需要如何改造？

- **当前设计**：只有单一共享 Bearer token（`api.py:227-234`）；任务通过 UUID 路径访问，但无 owner/tenant 字段；SQLite 每任务独立 `analysis.sqlite`；Postgres 证据 scope 为 `job_id.hex`（`api.py:472`、`evidence.sql:1-22`）；`Store` 没有用户/租户条件；`jobs.root` 是单目录；`rate limiter` 按客户端 IP。
- **局限**：拿到令牌即可访问所有任务；无 RBAC、资源级授权、审计；证据表 scope 虽能按任务隔离，但没有租户/用户字段与 RLS；任务目录/文件存储无租户命名空间。
- **提问目的**：考察候选人是否理解 Authentication 与 Authorization、数据隔离边界。
- **理想回答**：引入用户/租户身份（OIDC/JWT 或 session，短期 access + refresh），每个 job/evidence/project 增加 tenant_id/owner_id；所有查询强制租户谓词或 PostgreSQL RLS；SQLite 按租户隔离目录/库并加访问校验；对象存储路径按租户前缀；工具调用与导出均做资源级授权；审计日志记录谁复核/导出/调用工具；限流按用户/租户；令牌不要长期 localStorage，CSRF/CSP；迁移现有数据补 tenant_id；增加越权 IDOR 测试。
- **取舍**：本地单用户工具不必强上复杂 RBAC，但要明确“若多租户需重做身份/数据模型”；不能只在 UI 隐藏任务 ID，后端必须校验。

### 问题 6：如果需要从公有云迁移到客户内网，哪些模块会受影响？

- **当前设计**：模型默认访问 MiMo/DeepSeek，可配置 `AGENT_EMBEDDING_*`、`RESEARCH_TOOL_*` 环境变量；默认本地 n-gram 向量可脱离外部 Embedding；Dockerfile/Compose/离线 `docker save/load` 文档；采集依赖 Playwright、Chrome CDP、百度 site 搜索、Windows 微信客户端/OCR；SQLite/Postgres 本地；没有离线 wheelhouse 或模型服务。
- **局限**：内网无公网时平台采集、网页搜索、MiMo/DeepSeek 全部不可用；Playwright 浏览器二进制、微信 PC 只能在 Windows 宿主机；PostgreSQL `vector` 扩展需要预先安装权限；无模型网关/本地 LLM 适配；离线安装仅文档未验证。
- **提问目的**：检验候选人是否真的分析过客户内网约束，而不是写“支持 Docker 即可离线部署”。
- **理想回答**：列出依赖矩阵：模型层改为客户内网 OpenAI 兼容推理服务/私有 Embedding，保留本地 n-gram 降级但说明语义质量；采集层需要客户允许的网络出口或离线导入 Excel/JSON；浏览器/微信走 Windows 运行节点并通过受控任务通道连接；镜像与依赖构建离线 bundle（pip wheelhouse、Playwright 浏览器、ffmpeg、OCR 模型），固定镜像 digest；Postgres 扩展由 DBA 预装或独立 PG 实例；配置用 Secret 注入；健康检查验证模型/DB；无外网时关闭 source search/discover 并返回明确错误；提供离线升级/回滚与许可证管理。
- **取舍**：本地小模型成本与质量需评估；完全离线会牺牲自动发现和实时抓取；架构上要把外部依赖做成可插拔接口与显式健康状态。

### 问题 7：如果要从单体架构演进为多服务架构，应该如何拆分？

- **当前设计**：模块化单体 + 采集子进程；FastAPI 进程直接 imports `analysis_agent` 做报告、复核、评测、证据问答；worker 独立运行 `analysis_agent.collection`；SQLite 分析库和 Postgres 证据库分开；Flask legacy 另一个入口。
- **局限**：任务状态、SQLite 和文件目录把 API 与 worker 隐式耦合；`analysis_agent` 同时承载 Flask Web、采集、评测、视频与遗留分类；没有正式的服务契约/事件总线；直接拆微服务会导致大量共享数据库/文件与循环依赖。
- **提问目的**：看候选人是否知道“先模块边界、后服务拆分”，能指出真正的高内聚边界。
- **理想回答**：先定义模块契约与所有权：Collection Service（浏览器/微信 worker + 任务队列）、Analysis Service（方向/分类/纠偏记忆）、Evaluation Service（离线评测/规则提炼）、Evidence Service（索引/检索/问答）、Workbench/BFF（API + UI）。共享只通过 API/事件与明确的数据存储所有权；任务状态从文件系统迁到数据库/队列；先以单进程多模块 + 清晰接口和独立测试验证边界，再按部署/团队需要拆进程；Postgres 作为共享事实库或按服务分 schema；避免过早拆成 10 个微服务。
- **取舍**：拆分带来网络失败、分布式事务、运维成本；当前规模应优先抽取边界清晰的任务服务和分析服务，保留模块化单体的部署简单性。

### 问题 8：如果需要持续迭代 AI Agent，如何进行评测、回归和版本控制？

- **当前设计**：`ANALYSIS_PIPELINE_VERSION=5`（`pipeline.py:30`）；配置/方向/标签/规则/评测权重有 schema hash（`settings.py:124-125`、`pipeline.py:63-74`）；评测报告带 provenance（模型、嵌入、流水线、数据集指纹）；支持开发集/留出集、规则来源防泄漏、候选规则 refine、replay 重分析、纠偏记忆可启停/重建向量；但 CI 不跑真实模型评测，仓库没有真实标注留出集与基线报告。
- **局限**：版本字段存在，但没有模型/提示词/评分配置统一注册表与自动回归门禁；离线评测需要人工启动，未强制进入 PR；模型 drift 只能事后发现；没有 A/B 或金丝雀；人工标注流程与质量指标（标注者间一致性）未建模。
- **提问目的**：判断候选人是把评测当演示脚本，还是能建立长期迭代机制。
- **理想回答**：固定并版本化评测集（开发/留出/回归集，含对抗样本与边界样本），数据集变更也生成指纹；把评测纳入 CI 的夜间/手动流水线，对离线小模型或录制响应做快速单测，真实模型评测生成基线并比较显著性；记录 prompt、模型版本、温度、工具 schema、pipeline 版本、embedding 版本、检索参数；按任务分层指标（方向、标签、引用可核对率、工具调用成功率、拒绝率、伤害率）；模型升级先用留出集/影子流量，再灰度；人工复核样本回流但要防止污染留出集；纠偏记忆与配置变更走 schema 迁移与回归测试。
- **取舍**：真实模型评测有成本和不稳定性，需要固定随机性/缓存/多次采样；不能只追求分数上涨，要防止过拟合开发集或规则来源泄漏。

### 问题 9：如果工作台需要开放给多人共享，安全模型应如何调整？

- **当前设计**：单一 `RESEARCH_WORKBENCH_TOKEN`；所有 `/api` 只做令牌比对；同一令牌可创建任务、触发采集（浏览器登录态）、导出、调用模型、修改复核；`logged_browser` 复用用户 Chrome 登录态；审批等没有角色区分。
- **局限**：没有操作者身份，无法审计与最小权限；任意持令牌者可触发高成本模型调用、浏览器访问外部网站、查看全部数据；缺少审批/配额。
- **提问目的**：看候选人能否从威胁建模角度反思“单令牌”设计的边界。
- **理想回答**：短期保留本地单用户模式，显式绑定 `127.0.0.1` + 仅安装受信扩展；开放多人前引入 SSO 与用户/角色（查看、分析、复核、导出、管理员），资源级授权和审计；采集 worker 使用独立服务账号/隔离浏览器 profile，不共享个人 Chrome；模型调用按用户/租户设配额与预算；导出走受权下载；将 token 从 URL/localStorage 移到短时会话并加 CSP；按租户隔离任务/证据/文件；登录态采集必须限制域名白名单。
- **取舍**：增加身份系统会提高部署复杂度；本地工具可以不建完整 RBAC，但必须明确威胁模型并禁止暴露到不可信网络。

### 问题 10：如何让当前任务系统具备故障恢复与可诊断性？

- **当前设计**：任务目录内有 `options.json`、`project.json`、`progress.json`、`result.json`、`login-request.json`、`login-continue`、`worker.sqlite`、`collection.log`；worker 每帖追加 checkpoint；`jobs.summary()` 从文件与进程状态推导；前端每 2.5s 轮询；`health` 返回模型/Postgres 开关与内存 metrics；异常写入日志。
- **局限**：没有结构化任务事件/阶段状态；`worker-error.json` 未写入；`progress.json` 只在 replay 写，普通采集进度依赖 UI 显示 `processed` 数量；重启后 active 进程丢失；日志无 trace/request id；没有持久化 job 表与审计。
- **提问目的**：检验候选人是否理解可观测性三要素（日志、指标、追踪）和持久化状态机。
- **理想回答**：把 job 状态机持久化（queued/running/login/waiting_retry/succeeded/failed/cancelled）并记录阶段、错误码、attempt、时间戳；worker 用结构化日志与 request/job id，错误分类（可重试/配置错误/用户操作）；保留日志轮转与诊断包；把关键步骤写成事件表（发现完成、每帖抓取、分析完成、失败原因）；心跳与超时检测孤儿任务；指标按 job/阶段统计耗时与成本；前端展示可行动错误与重试/取消；测试崩溃、重启、锁释放和恢复。
- **取舍**：事件表与状态持久化增加写放大；本地单用户可先用 JSON 状态文件 + 原子写 + 心跳，但接口必须一致。

---

## 7. 候选人能力画像与面试评估

### 7.1 能力评分表

| 评估维度 | 权重 | 得分 | 证据等级 | 主要问题 |
|---|---:|---:|---|---|
| 后端工程能力 | 25 | 16.5 | 已证明/部分证明 | 模块化有意识；并发、任务生命周期、异步边界、错误恢复不足；大函数与遗留耦合 |
| 数据库与数据工程 | 12 | 8.7 | 已证明/部分证明 | SQLite migration/备份/乐观锁不错；JSON 查询无索引、全量加载、Python 侧向量扫描；PG Migration 形式化 |
| API 与系统安全 | 10 | 7.4 | 部分证明/存在风险 | Bearer/限流/Origin/公共网页 SSRF 防护真实；单令牌无授权、查询参数令牌、logged_browser SSRF 绕过 |
| AI 产品工程化 | 12 | 10.5 | 已证明/部分证明 | 评测闭环、证据问答、引用约束突出；Provider 耦合、真实基准/注入测试/成本治理不足 |
| 全栈交付能力 | 8 | 5.5 | 部分证明/存在风险 | React 真实可用但导出链路不可用、review 状态恢复差、类型漂移、无前端测试 |
| 测试与工程质量 | 10 | 7.4 | 部分证明 | 82 个后端测试通过；API/PG 关键路径弱、CI 缺 Postgres、覆盖排除大模块、无 E2E |
| 架构与部署交付 | 8 | 6.0 | 部分证明/未证明 | 模块化单体与 Docker/Compose 合理；任务队列与运维能力弱、离线交付未实测 |
| AI Coding 与工程协作 | 5 | 3.6 | 部分证明 | Workflow/Skill 文档齐全；单提交无过程证据；harness 自相矛盾且含危险沙箱指令 |
| **总分** | **100** | **65.6** | **约 66 分** | **中级以上 AI 应用工程师，复杂生产系统证据不足** |

### 7.2 核心优势（面试中值得展示）

1. **AI 评测与纠偏闭环设计**
   - **证据**：`analysis_agent/evaluation.py:22-58,278-516`、`analysis_agent/refinement.py:31-55,57-289`、`analysis_agent/store.py:437-476,502-585`。
   - **招聘价值**：大多数作品集只展示“调用 LLM 生成文本”，而候选人实现了方向/标签/情感/对象/评论路由多层指标、开发集/留出集隔离、规则来源泄漏检查、有/无记忆和上下文的消融对照、候选规则只在留出集验证的闭环。这直接对应 AI 产品工程化最稀缺的能力：让质量可测量、可回归。
   - **面试展示建议**：准备一次真实的评测分数变化案例，解释为什么选这些指标、如何防止开发集过拟合、留出集不可信时怎么办、回忆指标与引用覆盖率如何定义，以及如果上生产如何做模型升级回归。

2. **证据问答的工具调用与引用约束**
   - **证据**：`analysis_agent/research.py:12-23,102-178,180-202`、`analysis_agent/evidence.py:61-113`、`workbench/postgres.py:54-159`、`workbench/evidence.sql`、`tests/test_research_workbench.py:125-218`。
   - **招聘价值**：有 Pydantic 工具参数严格校验、轮次/调用预算、只读工具、仅允许读取本轮命中 ID、引用必须在本轮检索集合内且不可重复、按任务/快照/向量版本/维度隔离，测试验证了伪造引用和越权读取工具被拒绝。这是完整的 RAG 工程骨架，不是简单“把检索结果塞 prompt”。
   - **面试展示建议**：现场手画一次 `ask()` 的 LangGraph 时序，解释为什么首轮强制 `search_evidence`、最多 3 轮、为什么 `read_evidence` 只能读 hits、引用语义充分性为何仍交给人工；能主动指出 `CASE` 包裹可能影响 HNSW 索引命中，会显著加分。

3. **可靠性工程基础与可测试的领域内核**
   - **证据**：`analysis_agent/model_http.py:26-107,137-202`、`analysis_agent/store.py:51-129`、`workbench/jobs.py:40-183`、`analysis_agent/collection.py:64-185`、`tests/test_store_migrations.py`、`tests/test_model_http.py`。
   - **招聘价值**：有统一模型 HTTP 重试、指数退避、`Retry-After`、超时、指标统计；SQLite Migration 版本化 + 升级前备份 + 迁移失败整批回滚测试；采集断点/续跑/导入帖子幂等跳过失败项；复核使用乐观 revision；这些是“可维护业务系统”的核心习惯。
   - **面试展示建议**：展示一次失败路径的完整处理，例如模型 503 → 重试 → 失败降级 → 复核进入待处理 → 后续重试；同时主动说明现有缺陷（login 等待无超时、worker-error 未写入、post_json 对 POST 重试的幂等风险），体现复盘能力。

4. **业务配置抽象与 schema 版本意识**
   - **证据**：`analysis_agent/settings.py:98-137`、`analysis_agent/pipeline.py:63-74`、`analysis_agent/project.py:131-245`、`analysis_agent/evidence.py:26-31,76-79`。
   - **招聘价值**：多方向、标签、规则、评测权重都可配置；配置/方向/流水线/向量版本参与指纹和记忆 schema；项目 JSON 有较多边界校验，能支持不同业务而不只写死酒店。
   - **面试展示建议**：说明如何把一个新行业接入（只改 directions/project 不改核心代码的哪些部分，哪些地方还会因遗留 classifier 而需要改），展示对扩展边界的诚实认识。

5. **AI Coding 工程化文档意识**
   - **证据**：`WORKFLOW.md`、`AGENTS.md`、`CLAUDE.md`、`CONTRIBUTING.md`、`skills/social-media-scraper/SKILL.md`、`harness.yaml`、`.github/workflows/ci.yml`。
   - **招聘价值**：候选人理解 Agent 需要项目上下文、明确命令、门禁、Review 与人工 Merge 控制点，这比只用补全工具更成熟。
   - **面试展示建议**：不要只念文档；最好能补充一次真实使用该流程的 spec/ticket/Review 记录，并解释如何验证 Agent 没有越界；同时主动指出并修正 `harness.yaml` 中危险沙箱指令与登录规则冲突，否则展示效果会反噬。

### 7.3 核心短板（按招聘影响排序）

1. **实际实现缺陷：前后端集成与核心用户路径未闭环**
   - 两个导出链接不可用（P0-1）；复核保存半成功/旧 revision（P1-1）；无变更保存删除纠偏记忆（P1-2）；前后端契约类型漂移。对“全栈交付能力”是直接否定证据，面试官会怀疑是否真正点过完整用户流程。
2. **设计能力与实现缺陷：并发、任务生命周期与故障恢复不足**
   - 全局单 worker、登录无限等待、ThreadPoolExecutor 超时实现错误、worker 异常不可见、SQLite 并发无 WAL/异常映射、进程内状态假设。这些说明候选人能设计正常路径，但对异常与并发路径考虑不深。
3. **实现不足与未证明：数据规模与 PostgreSQL 生产可用性**
   - 全量加载/Python 余弦扫描/JSON 无索引；pgvector 实际查询计划和 Migration 无 CI 验证；大模块被排除覆盖率。面试官容易认为“数据层是演示级，不是生产级”。
4. **仓库证据缺口：测试与关键风险路径不匹配**
   - 82 个测试数量不少，但最关键的 `workbench/api.py` 55%、`postgres.py` 33%、`model_client.py` 0%；无前端测试、无 Postgres CI、无并发/崩溃/下载鉴权测试。测试投入集中在 Flask 与领域逻辑，与后来新增的 React/FastAPI 工作台脱节。
5. **设计能力未证明：AI 工程运营化**
   - 模型 Provider 耦合、无流式/缓存/预算/任务级指标、Prompt Injection 仅提示词防御、无真实基准和模型版本对比。核心评测流程很好，但离长期运营 AI 产品还缺闭环。
6. **过程与协作未证明：AI Coding 资产可信度**
   - 单一初始化提交、未提交变更、缺失 spec/ticket/ADR、harness 冲突与 Dangerous 指令。无法验证候选人真正持续执行自己写的流程，也无法确认代码所有权与架构主导程度。

### 7.4 面试风险判断

1. **是否愿意给候选人技术面试机会？**
   - **愿意，建议给面试。** 仓库包含真实、可运行的复杂业务代码和较深评测设计，不是纯 AI 生成静态 demo。但面试必须安排“现场读代码 + 现场修复/设计”，不能只做口头自我介绍。岗位匹配：中级偏高级 Python/AI 应用工程师；高级/资深全栈或 AI 平台架构师需更强证据。

2. **哪些能力值得重点追问？**
   - 证据问答工具循环、引用校验与 pgvector 设计；
   - 评测/留出集/候选规则/记忆 schema 版本；
   - 并发控制：worker 锁、SQLite 乐观锁、PostgreSQL 事务；
   - 失败恢复：worker 崩溃、登录超时、模型失败、复核半成功；
   - 安全边界：Bearer、同源、SSRF、Prompt Injection、多租户改造；
   - 全栈真实排错：让候选人现场修复前端导出/review 状态问题。

3. **哪些问题可能导致技术面试失败？**
   - 不能解释 `post_json` 为什么重试、重试对 POST 的幂等风险、`ModelMetrics` 口径；
   - 说不清 SQLite 锁/事务边界/为什么报告会全量加载，或面对 100 倍数据量只会说“上 Redis/微服务”；
   - 不知道 `logged_browser` 绕过 SSRF 防护，或坚持认为“有 token 就安全”；
   - 把评分/评测结果说成真实生产效果，却拿不出数据集、标注来源、基线；
   - 无法现场定位 React 导出路径错误或 review revision 问题，说明从未做过完整端到端验收；
   - 对 AI Coding 流程只会复述 `WORKFLOW.md`，无法给出真实 spec/ticket/Review 案例，甚至批准 `dangerouslyDisableSandbox` 这类指令。

4. **是否能证明候选人具备独立负责一个完整 AI 应用的能力？**
   - **部分证明。** 能证明其能把一个 AI 应用从采集、分析、存储、API、前端、证据问答、评测串起来，具备独立做出可运行原型/内部工具的工程能力。
   - **尚不能证明**其能独立负责生产级完整 AI 应用：前端核心路径有确定性缺陷，PostgreSQL 证据链路未在 CI 验证，并发与故障恢复设计不闭环，无真实评测基准与运维记录，仓库缺少开发过程证据。

5. **是否能证明候选人具备中高级后端工程师所需的工程深度？**
   - **部分证明。** 代码结构和测试体现出中高级潜力：协议抽象、依赖注入、Pydantic、事务乐观锁、Migration 备份、重试/指标、SSRF 防护、评测 provenance 都不是初级写法。
   - 但真正的“深度”体现在边界条件与故障路径：SQLite 并发、worker 生命周期、幂等、缓存/一致性、索引计划、模型成本与安全。这些方面存在可指出的具体缺口，面试需要通过现场设计题和代码追问确认。

6. **当前作品集最可能给面试官留下什么印象？**
   - **正面**：“这个候选人不是只会调 API，确实做过一套完整的 AI 内容分析和评测系统，尤其是评测闭环和证据问答有想法，代码量和工作量真实。”
   - **保留**：“但作品集有典型 AI 辅助开发痕迹：模块多、文档漂亮、概念齐全，细节收口不足——前端导出都能坏，Postgres 测试不跑，worker 错误不落盘，流程文档和实际历史脱节。需要验证这些代码是他真正理解并主导的，还是大量生成后没有完整验收。”
   - 综合：**值得面试的中级偏高级候选人，不是可以直接免面通过或按资深架构师定级的作品集。**

### 7.5 面试追问清单概览

15 道题按以下分组，完整题目、代码位置、考察点、合格/优秀回答与常见错误回答见 **第 9 节**：

- 后端与并发：4 题（Q1-Q4）
- 数据库与事务：3 题（Q5-Q7）
- 系统架构与部署：3 题（Q8-Q10）
- AI 工程化：3 题（Q11-Q13）
- 全栈交付与 AI Coding：2 题（Q14-Q15）

---

## 8. 审查结果与行动建议

### P0：必须立即解决

| 编号 | 模块/位置 | 需要补足的工程能力与知识点 | 应补充的测试或文档 | 完成后可向面试官展示什么 |
|---|---|---|---|---|
| P0-1 | `frontend/src/AnalysisPages.tsx:56,77`、`SourceResults.tsx:70`、`api.ts:92` | 前后端鉴权下载、Blob 下载、统一 API 基址、无刷新错误反馈；REST 路径契约 | 前端下载函数单测；FastAPI TestClient 验证无令牌 401、有令牌 200；Playwright/Vitest 点击导出文件成功 | “我发现了作品集里的真实集成缺陷，并用契约测试修到端到端可验证；现在任务结果和底表导出在鉴权模式下都可用。” |

### P1：面试前优先补足

| 编号 | 模块/位置 | 需要补足的工程能力与知识点 | 应补充的测试或文档 | 完成后可向面试官展示什么 |
|---|---|---|---|---|
| P1-1 / P1-2 | `workbench/api.py:438-442`、`analysis_agent/pipeline.py:458-504`、`analysis_agent/store.py:357-371`、`frontend/src/AnalysisPages.tsx:144-195` | 事务边界、幂等、半成功状态机、乐观锁前端恢复、无变更写保护 | 测试：诊断失败后 correction 已保存且 retry 可执行；无变更保存不删除 memory/diagnosis；前端状态刷新测试 | “我把‘保存复核’和‘归因诊断’解耦成可恢复流程，保证人工结论和纠偏记忆不丢，失败状态可观测、可重试。” |
| P1-3 | `scrapers/logged_browser.py:64-96`、`collection_graph.py:86-119`、`public_web.py:14-84` | SSRF、DNS rebinding、重定向逐跳校验、登录态隔离、安全边界统一 | SSRF 单测（内网 IP、三跳重定向、解析到私网的域名）；只在白名单平台使用 logged_browser 的测试 | “我建立了单一安全 URL 校验入口，所有浏览器通道共用，明确了本地登录态浏览器的威胁模型。” |
| P1-4 | `analysis_agent/collection_graph.py:191-192`、`scrapers/base.py:245-279`、`analysis_agent/collection.py:172-185`、`workbench/jobs.py:85,151` | 任务状态机、超时/取消、可观测错误、线程与 asyncio 边界、孤儿进程处理 | worker 异常写 `worker-error.json` 的测试；登录超时自动结束并释放锁的测试；API 展示失败阶段 | “我把 worker 失败和登录等待变成可控、可诊断、可恢复的状态机，而不是让一个等待拖死整个工作台。” |
| P1-5 | `workbench/postgres.py:63-81,125-150`、`workbench/evidence.sql`、`.github/workflows/ci.yml`、`tests/test_research_workbench.py:230` | PostgreSQL/pgvector 执行计划、HNSW 部分索引匹配、真实事务并发、版本化 SQL Migration | CI 增加 pgvector service；EXPLAIN 断言；并发 replace/search 集成测试；迁移升级/回滚测试与文档 | “证据链路在真实 PostgreSQL 上通过 CI，查询计划可证明使用索引，迁移可追踪可回滚，不是仅靠 mock/顺序扫描。” |

### P2：增强作品集竞争力

| 编号 | 模块/位置 | 需要补足的工程能力与知识点 | 应补充的测试或文档 | 完成后可向面试官展示什么 |
|---|---|---|---|---|
| P2-1 | `analysis_agent/store.py`、`report.py`、`workbench/api.py:258-277` | SQLite WAL/锁、表达式索引、分页、批量聚合、向量检索复杂度分析 | 1 万条评论基准；`EXPLAIN QUERY PLAN` 对比；并发读写锁冲突测试；报告分页 | “我能用数据量和执行计划证明查询设计，并给出从 SQLite 到 Postgres/向量索引的演进阈值。” |
| P2-2 | `analysis_agent/model_http.py`、`classifier.py:937-999`、`video_processor.py` | 统一模型网关、重试分层、幂等、成本预算、并发信号量、指标口径 | 记录 attempts vs logical calls；失败注入测试；静态禁止本地重复重试的 code review 规则 | “我把它整理成统一 ModelClient，模型重试/超时/成本/并发策略只有一处实现，支持不同 Provider。” |
| P2-3 | `workbench/api.py:319-365`、`analysis_agent/project.py:487-512`、`video_processor.py:111-149`、`api.ts:62-71` | 输入 schema 统一、请求体上限、令牌安全传递、媒体下载 SSRF 防护 | from-draft 校验测试；超大请求 413 测试；视频 URL 内网重定向测试；令牌不入日志测试 | “我补齐了入口校验和下载安全边界，所有外部 URL 走统一防护，API 有明确大小与错误约束。” |
| P2-4 | `analysis_agent/classifier.py`、`video_processor.py`、`models.py:8`、`review_web.py`、`pyproject.toml:43-47` | 模块边界治理、遗留代码隔离、Provider 抽象、双 UI 收敛、覆盖率诚实性 | 删除/隔离遗留硬编码或用插件包管理；覆盖率不再 omit 核心模块；架构 ADR | “我能识别并收敛历史包袱，把通用平台和特定业务解耦，质量门禁不靠排除文件达标。” |
| P2-5 | `analysis_agent/research.py`、`pipeline.py`、`project.py` | Prompt Injection 威胁建模、工具输出约束、人工复核门禁、红队测试 | 注入样本评测集；引用/标签异常检测测试；输出策略文档 | “我对 AI 输入输出做了对抗测试与防护，人工复核门禁和引用校验可验证地阻断污染。” |

**实施顺序建议**：
1. 第一周先修 P0-1、P1-1/P1-2、P1-4，并补上对应后端/前端测试；这些改动小、收益大，直接改变“是否真正跑通过产品”的印象。
2. 第二周修 P1-3、P1-5；把 PostgreSQL 集成测试接入 CI，补 SSRF 边界测试，形成安全与数据库证据。
3. 第三至四周做 P2-1/P2-2/P2-4：用基准测试和执行计划证明扩展性，整理统一模型客户端，清理遗留耦合与覆盖率排除；最后补 P2-5 Prompt Injection 测试与文档。
4. 不要为了作品集美观引入微服务、消息队列、Kubernetes 或复杂 Agent 框架；当前真正缺的是**正确性闭环、并发与恢复、真实数据库验证、端到端测试**。

---

## 9. 15 道定制化技术面试问题

### 9.1 后端与并发（4 题）

**Q1. 为什么 `POST /jobs/{id}/reviews/{review_id}` 在诊断模型失败时会出现“数据库已保存但请求返回错误”？你会如何重构事务边界和重试语义？**

- **对应代码**：`workbench/api.py:438-442`；`analysis_agent/pipeline.py:458-504`；`analysis_agent/store.py:357-371`。
- **考察知识点**：事务边界、最终一致性、半成功状态、幂等、乐观锁、前端状态恢复。
- **合格回答**：能指出 `store.correct()` 已提交 correction 并递增 revision，随后 `retry_feedback()` 调模型可能抛错；再次提交同一 revision 会返回“记录已更新”；应拆成“保存结论”和“归因诊断”两个独立操作/状态，或把诊断失败记录为 `diagnosis_pending` 并返回成功状态；前端重新拉取最新记录。
- **优秀回答**：进一步提出状态机（`saved → diagnosis_pending → diagnosed/failed`）、幂等键或内容哈希防重复保存、无变更直接返回、诊断异步任务/队列表、保存与诊断的 outbox 或同库任务表，列出失败重试次数和告警；处理并发保存（revision 冲突 409）与诊断重复执行幂等；测试覆盖“模型失败、网络超时、重复点击、并发两个标签页”。
- **常见错误回答**：把问题归咎于前端“刷新一下就好”；认为把两个数据库操作塞进一个事务就能解决（LLM 调用期间不能长时间持有数据库事务）；直接吞掉模型异常返回 200 但不记录待诊断状态。

**Q2. `post_json()` 对 POST 请求做重试，对 LLM 调用可能产生什么副作用？`ModelMetrics` 的 `calls` 到底统计了什么？**

- **对应代码**：`analysis_agent/model_http.py:137-202`；`analysis_agent/classifier.py:937-999`；`analysis_agent/video_processor.py:198-246,331-419,569-634`；`tests/test_model_http.py`。
- **考察知识点**：重试安全、幂等、超时语义、指标定义、退避策略、内容级重试与传输级重试分离。
- **合格回答**：指出 POST 超时可能服务端已经生成并计费，重试会重复生成/计费；`calls` 按 attempt 累加（测试断言 3 次尝试 count=3），失败次数含中间失败，故 `calls != successes + failures` 口径需要说明；重试应只对超时/5xx/429 等瞬态错误，带幂等键或接受最终一致性；外层 classifier/video 又写循环，导致策略重复。
- **优秀回答**：设计统一 `ModelClient`，区分 transport attempt 与 logical call；指数退避 + jitter + Retry-After 上限；为不同 endpoint 定义幂等策略（embedding 可重试，chat 可带 request_id/客户端幂等或按 token 预算限制）；记录每次 attempt 的 endpoint/model/status/latency/token/费用，关联 job_id；在超时后通过响应 ID 或去重窗口处理重复结果；能将指标暴露为 Prometheus 或结构化日志并持久化。
- **常见错误回答**：认为 HTTP POST 都可以安全重试；把 `calls` 说成业务调用次数；只说“加 `max_retries` 就好”不讨论超时后服务端已处理的窗口。

**Q3. 采集 worker 在等待用户登录期间一直运行，且 `BaseScraper.wait_for_login()` 用 `asyncio.wait_for` 包了线程池里的 `sys.stdin.readline()`。这里有哪些隐藏问题？如何改造？**

- **对应代码**：`analysis_agent/collection_graph.py:173-203`；`scrapers/base.py:245-279`；`workbench/jobs.py:77-80,135-139`；`analysis_agent/collection.py:172-185`。
- **考察知识点**：asyncio 与线程池、取消与超时、任务生命周期、全局锁、进程监控。
- **合格回答**：指出 `while not login_signal.exists()` 没有 deadline，worker 持有全局 `worker.sqlite` 锁会导致所有后续任务 409；`wait_for` 取消 future 后 `with ThreadPoolExecutor` 的 `__exit__` 仍会等待阻塞的 `sys.stdin.readline` 线程，超时不能真正返回；应改用可取消的异步等待或带超时的跨进程 IPC，worker 退出必须释放锁，登录窗口应有超时/心跳/清理。
- **优秀回答**：进一步提出把登录流程做成状态机 + 一次性 token + deadline，worker 通过受控 API/队列接收 continue/skip/cancel；用 `asyncio.wait_for` 配合可管理子进程或 `os.read` 非阻塞管道替代阻塞线程；全局任务调度不应依赖单文件独占锁，改为数据库任务租约/队列；加入孤儿进程检测、心跳、超时回收、崩溃时写结构化错误；测试模拟“用户不响应”“浏览器崩溃”“API 重启”。
- **常见错误回答**：只说“加 `timeout` 参数”但不解释线程池退出等待；认为 `asyncio.wait_for` 会自动终止 `sys.stdin.readline`；忽略全局锁对其它任务的阻塞。

**Q4. 在 `ResearchAgent.ask()` 中，为什么要限制工具轮次和每轮调用数？如果模型不断调用工具或返回非法引用，系统如何保证请求不会失控？**

- **对应代码**：`analysis_agent/research.py:12-13,30-40,106-178,180-202`；`workbench/model_client.py`。
- **考察知识点**：Agent 循环终止性、预算控制、结构化输出校验、工具权限、拒绝服务防护。
- **合格回答**：`MAX_ROUNDS=3`、`MAX_CALLS_PER_ROUND=2` 防止无限工具调用和上下文/费用膨胀；首轮强制 `search_evidence` 确保有证据；最终 `Answer` 用 Pydantic 校验 JSON，`citation_ids` 必须来自本轮 `hits`，重复引用/越界引用抛 `ResearchResponseError`；`read_evidence` 只能读本次命中 ID，`extra="forbid"` 防额外参数，还有参考。会指出模型超时、重复调用、输出非 JSON 时的 502/降级行为。
- **优秀回答**：补充总 token 预算、总耗时 deadline、单轮并发/串行、工具参数异常重试策略、探测 prompt injection、将工具结果限制大小并做结构化包装、对模型拒绝/无证据输出返回统一结果；把 LangGraph 状态持久化/可观测，记录每轮 tool_trace、token 和失败原因；用 mock 与真实模型分别做确定性协议测试和对抗测试。
- **常见错误回答**：认为设置 `max_tokens` 就能防止工具循环；不校验引用 ID 直接相信模型；把 `read_evidence` 做成任意 ID 可读；只说“LangGraph 自动处理”而不了解图终止条件。

### 9.2 数据库与事务（3 题）

**Q5. SQLite 的 Migration 系统目前如何保证升级安全？它有哪些不足，如何扩展到真正的生产级 Migration？**

- **对应代码**：`analysis_agent/store.py:51-118`；`tests/test_store_migrations.py`；`workbench/evidence.sql`；`workbench/postgres.py:44-49`。
- **考察知识点**：版本化迁移、幂等、备份、事务回滚、兼容性、并发启动、PostgreSQL 迁移。
- **合格回答**：能说明 SQLite 使用 `schema_migrations` 记录版本，`Store.__init__` 用 `BEGIN IMMEDIATE` 包住迁移，`_backup_if_upgrading()` 在 pending 时用 SQLite backup API 备份，测试验证失败整批回滚；不足是无 down migrations、只加列、备份命名基于首个 pending、没有数据校验、PostgreSQL 只是执行幂等 DDL 没有真正迁移执行器/回滚。
- **优秀回答**：提出迁移文件按版本顺序执行并记录 checksum/应用时间，启动时单实例迁移锁（PG advisory lock），向前兼容的 expand-contract 策略，迁移前备份与恢复演练，迁移失败自动回滚/告警，多版本并发启动保护，数据回填分批与校验，回滚脚本或不可逆迁移声明；SQLite 迁移与 PG 迁移都有测试数据库矩阵（旧版本 → 新版本 → 回滚/重放）。
- **常见错误回答**：认为 `CREATE TABLE IF NOT EXISTS` 就是完整 Migration；忽略多实例同时启动；认为备份文件存在就一定能恢复，不验证恢复流程。

**Q6. `Store.retrieve()` 和报告构建在设计上有什么扩展性问题？如果记忆样例增长到 100 万条，如何保持分析/查询延迟？**

- **对应代码**：`analysis_agent/store.py:304-335,437-476`；`analysis_agent/report.py:63-199`；`analysis_agent/evidence.py`。
- **考察知识点**：复杂度分析、批量计算、索引/ANN、分页/物化视图、数据生命周期。
- **合格回答**：`retrieve()` 读取某方向全部 memory 行并在 Python 中逐条计算余弦，复杂度约 O(M×D) 且每条评论一次；`analysis_snapshots()` 全量读取所有帖子/评论后在 Python 聚合，`build_report()` 每次全量重建，随数据线性变慢、内存增长；应加向量索引（pgvector 或专用库）、按维度/版本过滤、预计算/批量矩阵、报告分页与增量聚合/物化表，限制/归档历史快照。
- **优秀回答**：分析数据量与更新频率（记忆插入量、评论追加模式），给出阈值与迁移方案：SQLite 保留热数据，向量/分析库迁移到 PG，使用 ANN 索引和 top-k，把 embedding 结果缓存；报告用物化统计表按快照增量维护并在复核后局部更新，异步生成导出任务；用基准测试证明 P50/P95 延迟、查询计划和内存占用；定期清理旧快照但仍保留审计所需的归档。
- **常见错误回答**：只说“加个索引”但说不出 JSON 字段如何索引/记忆向量如何 ANN；或者不分析复杂度就建议换数据库。

**Q7. PostgreSQL 语料替换 `replace()` 如何避免并发重建互相覆盖？如果两个请求同时重建同一个任务索引，会发生什么？**

- **对应代码**：`workbench/postgres.py:83-123`；`workbench/evidence.sql`；`analysis_agent/evidence.py:76-79`；`workbench/api.py:480-487`。
- **考察知识点**：数据库事务、行锁/唯一约束冲突、并发写、幂等、索引创建一致性。
- **合格回答**：`INSERT INTO research_corpora ... ON CONFLICT DO UPDATE` 会先获取该 corpus 行的锁，后续事务等待，从而避免交错写入；随后 DELETE/INSERT evidence 和 corpus 更新处于事务内，提交后一致。但需注意 `is_current()` 检查与 `replace()` 之间的竞态（两个请求都可能认为过期并重复 embedding/replace），`_ensure_ann_index` 在提交后执行，可能短暂无索引或并发创建；空语料 chunk_count=0 与 ready 判断要区分。此外 revision 相同仍重算浪费资源。
- **优秀回答**：提出应用层单飞（singleflight）/任务锁避免重复 embedding；在事务中检查 revision，捕获唯一冲突；DDL 索引创建用 `CREATE INDEX CONCURRENTLY` 或迁移流程并记录状态；用 M-V-C 或版本化数据装载（写新版本再切换指针）避免长事务阻塞查询；测试两个并发 replace 最终只保留一个完整 revision，搜索不会看到混合数据；说明 `is_current` 返回 `int|None` 与 0 的语义。
- **常见错误回答**：认为数据库默认不会锁；忽略 `DELETE + INSERT` 不是原子操作（实际在事务内）；不清楚 HNSW 索引创建与事务提交的顺序影响。

### 9.3 系统架构与部署（3 题）

**Q8. 目前任务执行依赖目录内 JSON、SQLite 排他锁和进程内 `Jobs.active`。这套机制在进程重启、多实例部署或 worker 崩溃时会怎样？你会如何演化？**

- **对应代码**：`workbench/jobs.py:52-183`；`analysis_agent/collection.py:139-189`；`workbench/source_batches.py`；`analysis_agent/collection_graph.py`。
- **考察知识点**：任务编排、状态机、持久化、分布式锁/队列、幂等恢复。
- **合格回答**：识别重启后 `self.active` 丢失，需要靠 `worker.sqlite` 锁判断，但根目录锁和旧进程异常退出可能留下不一致状态；`summary()` 通过文件存在性推断状态，非原子快照；`SourceBatches.active` 重启后 running 批次会被标失败；多实例 FastAPI 下各进程 `active`/锁视图不一致。应持久化 job 表/状态机，使用带租约的数据库任务队列，worker 心跳、超时回收、幂等执行、原子写状态与结果。
- **优秀回答**：给出演化路线：先单机数据库任务表 + `SELECT ... FOR UPDATE SKIP LOCKED`（或文件锁保留但加心跳）；任务事件日志；worker 领取租约、续租、失联回收；所有状态变更走同一个 repository 事务；产物存储与 DB 事务用 outbox 协调；API 不直接推断文件状态；多实例限流移到共享存储；测试模拟崩溃后 resume、重复领取、两个实例并发创建任务。
- **常见错误回答**：一上来建议 Kafka/K8s 而不分析当前规模；认为文件存在即可靠；忽略 API 重启后后台任务/登录窗口悬挂。

**Q9. 如果要部署到客户内网且不能访问公网，当前哪些模块会失效？你会如何拆分外部依赖并保证交付？**

- **对应代码**：`config.py:109-132`；`Dockerfile`；`compose.yaml`；`docs/deployment.md`；`analysis_agent/project.py:248-420`；`analysis_agent/native_search.py`；`scrapers/wechat/`。
- **考察知识点**：离线交付、环境隔离、依赖管理、模型私有化、健康检查、发布回滚。
- **合格回答**：模型调用 MiMo/DeepSeek 不可用；source discovery 依赖平台站内搜索/百度 site 和 Chrome CDP 不可用；Playwright 浏览器需随镜像/离线包提供；微信 PC/OCR 只能在 Windows 宿主机；PostgreSQL `vector` 扩展需预装权限；npm/pip/Playwright 安装需离线 bundle。保留本地 n-gram embedding 和导入 JSON/Excel 手动输入路径；部署前检查健康与依赖。
- **优秀回答**：明确支持模式矩阵（在线增强模式 vs 内网离线模式），所有外部依赖通过配置显式开关；提供本地 OpenAI 兼容模型端点或私有模型网关，嵌入服务可插拔；构建不可变镜像 digest 与离线 tar/wheelhouse/浏览器包/ffmpeg/OCR 模型清单，版本与许可证记录；健康检查区分 liveness/readiness（DB、模型、向量扩展、磁盘）；数据卷备份/恢复演练；升级回滚流程、迁移脚本和最小权限运行；把 Windows 微信采集做成独立 agent/节点异步通信，不放进 Linux 容器硬塞。
- **常见错误回答**：只说“Docker save/load 就能离线部署”，忽略模型、浏览器、微信、Postgres 扩展；不说明离线降级后哪些能力不可用；不测试离线环境。

**Q10. 当前项目是一个 FastAPI 单体加子进程 worker。你认为这种架构合理吗？如果必须演进，应该先拆什么、不拆什么？**

- **对应代码**：`workbench/api.py`、`workbench/jobs.py`、`analysis_agent/`、`frontend/`、`analysis_agent/review_web.py`。
- **考察知识点**：架构取舍、模块化单体、服务边界、分布式复杂度意识。
- **合格回答**：当前单机/小团队工具用模块化单体 + 独立采集进程是合理的，避免微服务运维复杂度；不合理之处在边界不纯：采集 worker、Flask 旧站、分析核心、视频处理、遗留分类器混在 `analysis_agent`，任务状态以文件/本地锁耦合。应先抽清模块契约与单一入口，把任务状态持久化、统一 Web API/前端，必要时先把“采集 worker”与“分析/评测服务”拆为独立进程/服务。
- **优秀回答**：按变化频率与资源隔离需求拆：采集（浏览器/Windows 微信，资源重、易变）独立；模型分析/纠偏（CPU/IO、可扩）独立可水平扩展；证据检索/问答（Postgres、可独立扩容）独立；评测作为离线批处理任务；Web/UI 作为 BFF。共享契约与数据所有权清晰，先以模块化单体内部 interface 隔离并加架构测试（禁止跨层 import），等并发/团队/部署需要再物理拆分；不拆共享 SQLite 文件、避免共享数据库表跨服务直写。
- **常见错误回答**：认为“拆分越细越高级”；不考虑事务与共享数据；或者完全否认演进可能。

### 9.4 AI 工程化（3 题）

**Q11. 你的评测体系如何防止开发集/留出集泄漏？如果评审质疑“分数提升只是评测集太小或规则记住了样本”，你如何回应和验证？**

- **对应代码**：`analysis_agent/refinement.py:31-55,57-289`；`analysis_agent/evaluation.py:82-180,252-299,591-691`；`analysis_agent/report.py:10-60`。
- **考察知识点**：机器学习/LLM 评测设计、数据泄漏、过拟合、统计显著性、产物可复现。
- **合格回答**：开发集只生成候选规则，留出集只用于最终比较；`validate_refinement_inputs()` 对 URL 别名链、短链与标准链接、规则来源 URL 做交集检查；`rule_source_urls` 记录规则来源帖子；评测排除当前测试帖 URL 的纠偏记忆；报告记录 dataset/config/model/embedding/pipeline_version/memory fingerprint provenance，保证可比；`refine_datasets()` 若留出集出现模型/解析失败直接拒绝比较。会承认仓库只有合成小样本，真实效果需更大标注集验证。
- **优秀回答**：进一步说明按帖子级划分而非评论级划分、跨方向/未知/边界/反讽分层、标注者一致性与双人复核、对规则来源和记忆来源做严格隔离、固定随机性与多次运行置信区间/显著性检验、对抗样本与负样本、企业部署中按时间切分（防未来信息泄漏）、候选规则用独立 holdout 且回归集不可用于日常调参；能提出为什么“所有指标同时上升”不一定是好事（可能牺牲拒答/范围外识别）。
- **常见错误回答**：说“我们有开发集和留出集”但说不出具体隔离代码；直接把 `evaluation.example.json` 说成生产评测集；认为分数从 70 到 80 就能证明模型更好。

**Q12. 证据问答如何保证“引用不是模型编造的”？请结合代码说明还能被如何绕过，以及如何增强可信度？**

- **对应代码**：`analysis_agent/research.py:12-23,106-178,180-202`；`analysis_agent/evidence.py:61-96`；`workbench/postgres.py:125-159`；`tests/test_research_workbench.py:125-218`。
- **考察知识点**：RAG 引用机制、工具调用协议、防幻觉、检索评估、语义支持判定。
- **合格回答**：工具返回命中后 `hits` 以证据 ID 记录；`read_evidence` 只能读 `hits` 中的 ID；最终回答 `citation_ids` 由 Pydantic 校验，必须存在于 `hits`、不能重复；引用对象带原文与来源，前端展示；`Answer` 要求 JSON 格式，模型无法直接写任意引用 ID 通过校验。绕过点：模型可以引用仅由搜索预览命中的片段而非真正读全文；引用 ID 合法不代表语义支持答案；检索命中可能不完整、chunk 大小/近似向量导致证据不足；本地 n-gram 语义弱；prompt injection 可诱导挑选某条引用。
- **优秀回答**：增加引用内容与原句的 entailment 检查或让模型逐条核对证据支持关系并输出可核对片段；强制所有引用先经过 `read_evidence`；对答案做 claim-to-citation 映射；检索混合 BM25/向量 + rerank，记录召回率/命中率；构建带人工支持的评测集评估“引用支持率”“无答案拒答率”“错误拒答率”；对工具返回做提示注入隔离与输出过滤；在 UI 标注“仅来源可追溯，未证明充分支持”，并保留人工查看原文入口。
- **常见错误回答**：说“用了 pgvector 所以不会编造”；只看 ID 存在就认为无幻觉；忽略引用是否语义支持。

**Q13. 主分析链路目前几乎绑定 MiMo，且提示词大量写在 Python 文件里。如果客户要求接入多个模型或本地模型，你会如何重构？**

- **对应代码**：`analysis_agent/models.py:13-35`、`analysis_agent/pipeline.py`、`analysis_agent/classifier.py`、`workbench/model_client.py:5-35`、`ANALYSIS_PIPELINE_VERSION`。
- **考察知识点**：Provider 抽象、结构化输出、提示词版本化、降级、兼容差异、模型评测。
- **合格回答**：识别 MiMo 特化参数（`response_format`、`thinking`、模型名、Base URL）硬编码；`chat()` 默认路径不可配置；`ToolModelClient` 已支持部分环境变量但与 MiMo 默认路径耦合；提示词分散且含酒店硬编码；应定义 `ChatModel`/`EmbeddingModel` 协议与 Provider 配置，区分 base capability（tool_calls、JSON mode、思考开关），统一结构化输出解析与修复，提示词与配置版本化；不同模型切换前用固定评测集对比。
- **优秀回答**：设计 `ProviderConfig` + 适配器（MiMo/OpenAI-compatible/本地 vLLM/Ollama），能力协商与 fallback；把提示词模板拆成版本化资源并进行 A/B/回归测试，保留输出 schema 校验；对不支持 JSON mode 的模型提供解析修复与重试降级；记录每次调用 provider/model/prompt_version 到 provenance；对禁用思考/tool_choice 等差异做适配层测试；避免每次换模型都改业务代码，同时不隐藏能力差异（比如没有 tool calling 就走非 Agent 检索回答）。
- **常见错误回答**：把 URL 改成环境变量就叫 Provider 抽象；认为所有 OpenAI 兼容接口行为一致；不处理结构化输出失败。

### 9.5 全栈交付与 AI Coding（2 题）

**Q14. 请指出 React 工作台中“下载分析结果 Excel”为什么在正常启动后失败，并说明你会如何修复和验收。**

- **对应代码**：`frontend/src/AnalysisPages.tsx:50-56,77`；`frontend/src/SourceResults.tsx:70`；`frontend/src/api.ts:62-92`；`workbench/api.py:227-234,371-378,413-429`。
- **考察知识点**：前后端路径契约、Bearer 鉴权、浏览器下载行为、Blob、E2E 验收、错误处理。
- **合格回答**：准确指出两处问题：结果导出 `href` 是 `/jobs/<id>/export`（少了 `/api/v1`），被静态文件服务返回 404；即使路径正确，原生 `<a>` 下载不会自动带 `Authorization: Bearer`，source-search 导出返回 401；`api.ts` 的 token 只注入 `fetch`，没有下载封装。修复方向：统一 `downloadBlob(path, filename)`，用 `fetch` 带 header 获取 Blob，解析错误 JSON，再触发下载；或后端签发短时下载 token。验收：FastAPI TestClient 无令牌 401、有令牌 200、Content-Type/文件名正确；前端下载函数单测和 Playwright 点击导出验证真实文件内容；同时检查所有原生 `<a href="/api...">`。
- **优秀回答**：进一步讨论 token 放 localStorage 的 XSS/日志风险、下载大文件的内存/流式处理、401 时引导重新输入令牌、浏览器兼容性、断网/超时提示；建议用 OpenAPI 生成客户端或共用下载模块，并在 E2E 中开启鉴权模式测试，避免只在关闭鉴权的测试环境里通过。
- **常见错误回答**：认为 `download` 属性会自动带鉴权头；只说“把 `/api` 加上”而忽略鉴权；没注意到两个导出入口；认为后端接口本身有问题而没定位路径/请求方式。

**Q15. 你写了完整的 WORKFLOW.md、AGENTS.md 和 harness.yaml，但仓库只有一个初始化提交，harness 里还要求 Agent 用 `dangerouslyDisableSandbox: true`。面试官如何相信这套流程真实有效？你会如何改进？**

- **对应代码**：`WORKFLOW.md`、`AGENTS.md`、`CLAUDE.md`、`skills/social-media-scraper/SKILL.md:68-77`、`harness.yaml:216-238`、`.github/workflows/ci.yml`、`git log` 与 `git status`。
- **考察知识点**：AI Coding 流程治理、可审计性、最小权限、自动门禁、代码审查、技术债管理。
- **合格回答**：诚实地承认当前仓库只有压缩后的初始化提交，无法证明日常流程和 TDD；`WORKFLOW.md` 引用的 spec/ticket/ADR 不在仓库；`harness.yaml` 要求人工确认登录与 `SKILL.md` 的 `--run` 自动保存冲突，且 `dangerouslyDisableSandbox` 不应作为通用技能规则固化；应保留主线提交历史或展示匿名化的 spec/ticket/PR/Review 记录，真正把 CI 门禁和代码审查跑起来，修正矛盾规则与权限边界，不能只靠文档声称。
- **优秀回答**：提出一套可验证的 Agent 工程闭环：需求规格/ticket 模板与示例、每次变更的测试证据和两轴 Review 记录、CI 必须通过且禁止无条件忽略漏洞、Agent 改动范围白名单与危险命令审批、不允许默认禁用沙箱、Skill 只做受限操作、人工 Merge 与审计日志；用真实 commit/PR 历史、测试失败→修复记录、架构决策记录（ADR）和技术债台账证明持续使用；补充对 AI 生成代码的抽查、契约测试与安全扫描。
- **常见错误回答**：强调“我写了流程文档，所以有流程”；认为 `dangerouslyDisableSandbox` 只是工具参数无关紧要；用“作品集脱敏所以历史被压扁”一笔带过而不提供任何可替代的审计证据；或把缺失的 spec/ADR 说成已经存在。

---

## 10. 能力提升与作品集优化路线

### 第 1 周：先让“完整用户路径”真实可用

- **修复导出链路**：`api.ts` 统一鉴权下载函数，修正 `AnalysisPages.tsx`、`SourceResults.tsx` 路径；补 API 鉴权下载测试与前端/E2E 点击测试。  
  **证明能力**：全栈契约、鉴权、浏览器行为、回归测试。
- **修复复核保存状态**：拆分保存与诊断/返回 `diagnosis_pending`，前端刷新 revision；无变更不删除记忆；补对应回归测试。  
  **证明能力**：事务边界、幂等、失败恢复、数据保护。
- **worker 错误落盘 + 登录等待超时**：写 `worker-error.json`、可取消登录等待、修复 `wait_for_login` 线程超时；测试覆盖超时与崩溃。  
  **证明能力**：任务生命周期、并发、可观测性、asyncio/线程边界。

### 第 2-3 周：把安全与数据库证据做实

- **统一 URL 安全校验**：抽出 `validate_public_url()`，`logged_browser` 复用或限制平台白名单；补 SSRF/重定向/DNS 测试。  
  **证明能力**：威胁建模、SSRF、最小权限、登录态隔离。
- **CI 接入 PostgreSQL/pgvector**：增加 service 容器；运行集成测试；对典型查询做 `EXPLAIN` 并修复 `CASE` 可能导致的索引不匹配；引入版本化 SQL Migration 与回滚策略。  
  **证明能力**：真实数据库验证、执行计划、事务并发、版本化交付。
- **请求校验与体积限制**：from-draft 复用 `validate_project`，限制请求体/文本长度，token 不落查询日志或改用一次性交换；补超限/非法输入测试。  
  **证明能力**：API 防护、输入边界、敏感信息保护。

### 第 3-4 周：性能、模型平台化与代码治理

- **基准与优化**：生成 1 万+ 合成评论基准，验证 `build_report()` 分页/物化、`Store.retrieve()` 向量索引/批量计算；提交 `EXPLAIN QUERY PLAN` 对比与延迟数据。  
  **证明能力**：复杂度分析、索引设计、性能工程。
- **统一模型客户端**：将 `classifier`/`video_processor` 的外层循环收口到统一 ModelClient，区分 attempts/calls、加入 Provider 抽象、任务级 token/成本统计与并发限制；补 Provider 适配测试。  
  **证明能力**：AI 平台工程化、可观测性、成本治理。
- **清理遗留耦合**：把酒店硬编码分类器与视频提示词移出核心通用包或明确 legacy 目录；统一或明确退役 Flask 旧 UI；不再把核心模块排除覆盖率；补 ADR/技术债页面。  
  **证明能力**：架构治理、长期维护判断、技术债管理。

### 第 4 周之后：AI 质量与协作证据

- **评测回归门禁**：建立可公开的小型人工标注 benchmark（合成/脱敏），固定基线；CI 夜间跑真实或录制模型响应评测，比较指标与引用支持率；加入 Prompt Injection 对抗集。  
  **证明能力**：AI 质量体系、回归、模型版本控制。
- **AI Coding 过程证据**：保留有意义的提交历史，增加 `docs/specs`/`docs/plans`/`docs/adr`/`GLOSSARY.md` 示例；修复 `harness.yaml` 自相矛盾与沙箱指令；提供一份真实 PR 的 Review 记录（含机器人审查与人工决策）。  
  **证明能力**：真正可审计的 Agentic 工程流程。
- **部署可验证性**：CI 增加 Docker build/健康检查；做一次离线打包并记录在无外网环境的启动/回滚验证；补健康检查覆盖 DB/模型/磁盘。  
  **证明能力**：企业交付、离线部署、运维成熟度。

**作品集展示策略**：
- 在 README 增加“已知限制与设计取舍”小节，主动列出当前单用户定位、外部依赖、Postgres 测试条件、未做多租户等；诚实说明比继续夸大“工程化”更能建立信任。
- 增加 1 张清晰的架构图（以实际边界为准，标明 FastAPI、worker、SQLite、Postgres、模型服务）和 2-3 条真实端到端演示脚本（导入示例 → 分析 → 复核 → 导出 → 证据问答 → 评测），录制终端/浏览器验证结果。
- 用修复前后对比展示工程判断力：例如“导出 404/401 如何定位与修复”“pgvector 查询计划从 Seq Scan 到 HNSW”“复核半成功如何改为可恢复状态机”。面试官更看重你发现并解决真实问题的能力，而不是再堆新技术。

---

## 11. 无法通过代码直接验证的能力清单

以下能力无法仅凭静态代码与仓库文件确认，必须通过面试验证；本报告不对其做能力认定。

| 能力项 | 为什么无法从代码证明 | 面试验证方法 | 推荐行为面试问题 |
|---|---|---|---|
| 流利英语及全球团队沟通能力 | 仓库以中文为主，无英文 PR/会议记录 | 用英文做 15 分钟系统设计/代码讲解；给一段英文需求让其写 code review 意见；现场读英文文档解释取舍 | “Tell me about a time you disagreed with a teammate on an architecture decision. How did you communicate it?” |
| 客户现场联调能力 | Docker/部署文档不等于真实客户现场经验 | 场景模拟：客户内网无法访问模型/数据库、代理/证书问题、登录态失效，让其现场给出排查顺序和命令 | “Describe a production issue you debugged on a customer site with incomplete access. What did you check first and how did you narrow it down?” |
| 跨团队协作能力 | 单一作者提交，无 PR/Issue 协作记录 | 询问与前端/测试/运维/产品协作的具体案例；让其评审一段故意有缺陷的 PR；要求给出可执行的分工接口 | “Tell me about a conflict between backend and frontend around an API contract. How was it resolved?” |
| 需求沟通和业务抽象能力 | `project.py` 展示抽象设计，但不能证明面对真实模糊需求时的沟通 | 给一段含冲突和遗漏的客户需求，让其现场澄清问题、定义方向/标签/边界和验收标准 | “Walk me through how you would turn a vague stakeholder request into a spec and acceptance criteria.” |
| 敏捷开发中的实际团队角色 | 仓库无迭代、standup、回顾记录 | 询问其参与过的 Sprint 角色、估算、计划调整、技术债取舍；让其在给定时间内做任务拆解 | “What was your role in your team's delivery process, and how did you handle a missed sprint commitment?” |
| 是否真正主导项目架构 | 只有一个初始化提交，无法确认设计来源与个人贡献 | 逐层追问架构决策的替代方案和失败尝试；让其解释某个具体设计为何不选另一方案；要求现场改动并说明影响 | “Which architectural decision in this project was yours, what alternatives did you reject, and what would you do differently now?” |
| 是否真正独立完成核心模块 | 无法仅凭作者信息确认代码所有权；仓库中可能混合 AI 生成与个人代码 | 现场在无网络环境修改/调试一个模块（如给 review 增加幂等或修复 SSRF）；Pair programming 观察搜索、定位与验证过程 | “Pick the core module you are most proud of and explain the hardest bug you personally found in it.” |
| 长期生产环境运维经验 | 仓库没有真实生产监控、告警、事故或 Runbook 历史 | 询问线上事故、值班、容量规划、回滚、误删恢复、成本优化案例；让其评审当前系统的告警/应急方案 | “Tell me about a real incident you were responsible for: how you detected it, mitigated it, and prevented recurrence.” |

**建议的面试组合**：1 小时技术面试，其中 20 分钟代码深挖（Q1/Q3/Q7/Q11）、20 分钟现场问题定位与改造（Q14 + 修复 P1-1/P1-2）、20 分钟系统设计（Q8/Q9/Q10）与行为面；另安排 30 分钟 Pair Programming / 代码所有权验证。只有代码讲解优秀但现场修改、并发/数据库追问明显失衡时，应降级为中级岗位评估。

---

## 《如果我是这家公司的技术负责人，我会如何评价这份 GitHub 作品集》

我会先给它一个明确但有保留的评价：**这是一个有真实工程含量、能体现 AI 应用全栈思维的作品集，不是一个只会接大模型 API 的 demo。** 候选人把“需求草稿 → 来源检索 → 浏览器采集 → 内容分析 → 人工复核 → 纠偏记忆 → 离线评测 → 候选规则 → 证据问答”串成了一条完整的业务链，而且评测部分——开发集/留出集隔离、规则来源防泄漏、指标加权、记忆消融、provenance——确实体现了对一个 AI 产品质量问题的理解。FastAPI 的鉴权/限流/异常处理、SQLite 的迁移备份与乐观锁、模型 HTTP 的统一重试与指标、公共网页采集的 SSRF 防护，也不是初级程序员随便写出来的东西。这些值得肯定，我会愿意安排技术面试。

但我不会因为“用了 LangGraph、pgvector、React、Docker、AI Coding Workflow”就给出高分。往下看细节，问题也很清楚：**这套系统在正常路径上像一个完整产品，在边界路径上还是一个内部原型。** 前端两个导出按钮在正常鉴权下根本不能用；复核保存一旦模型归因失败，用户就卡在旧 revision 上；无变化保存还会把已经积累的纠偏记忆删掉；采集 worker 等登录可以无限挂着并把全局锁占死，失败原因还写不进 `worker-error.json`；Postgres/pgvector 这么核心的证据链路，真实数据库测试在 CI 里永远跳过，查询 SQL 是否命中 HNSW 索引也没有执行计划证据；SQLite 全量加载和 Python 侧全表余弦相似度，遇到十倍数据量就会露怯。这些不是“代码风格问题”，而是我作为技术负责人会直接问“你有没有真正把产品从头到尾跑通过”的问题。

AI Coding 部分我会特别谨慎。`WORKFLOW.md` 写得很完整，但它引用的 spec、ticket、ADR、Glossary 在仓库里都没有，主分支只有一个初始化提交，工作区还有一堆未提交变更——这让我无法验证这些规范是否真的被执行，还是只是在面试前整理出来的流程展示。更让我警觉的是 `harness.yaml` 一边说登录必须人工确认，一边让 Agent 使用 `dangerouslyDisableSandbox: true`，这说明候选人对“AI 生成的流程文档也要经过技术把关”还没有形成敏感度。真正有经验的工程师会知道，不能让 Agent 的便利凌驾于权限边界之上。

所以我的结论是：**建议面试，按中级偏高级的 Python / AI 应用工程师来考察，而不是直接按资深全栈或 AI 平台架构师录用。** 面试时我会重点验证三件事：第一，候选人是否真正理解自己写的评测和证据问答设计，能讲清楚为什么这么设计、哪里还不可信；第二，现场给一个真实缺陷（比如导出链路或复核半成功状态），看他能否快速定位、提出正确的事务/权限修复并补测试；第三，追问并发、任务恢复、pgvector 索引和生产交付，看他能否从“能让它跑起来”上升到“能对它长期负责”。如果这三点能过关，这份作品集会是一个不错的加分项；如果只会讲架构名词、答不出失败路径，那它就仍然停留在“AI 辅助生成的大型作品集”阶段。
