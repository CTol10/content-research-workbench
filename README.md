# 舆情工作台 Content Research Workbench

从任务目标组织采集来源与评价标准，汇总帖子和评论的结构化分析结果，并以带引用的证据问答检索原始内容。项目完整覆盖 **Python 后端 / AI Agent 工作流 / 数据存储 / React + TypeScript 前端 / 多平台采集 / 工程化交付**，可作为全栈与 AI 应用工程作品集参考。

> 仓库中的示例数据均为合成样本，所有真实 API Key、Cookie、用户标识与业务来源均已移除。

## 核心能力

| 模块 | 实现 |
| --- | --- |
| 任务与人工反馈 | Python + LangGraph 管理搜索、采集断点、内容分类、人工复核、纠偏记忆和离线评测。 |
| 证据问答 | 模型通过 Chat Completions `tool_calls` 调用 `search_evidence` / `read_evidence`；Pydantic 校验参数，工具结果按 `tool_call_id` 回传，回答引用限制在本次检索命中。 |
| 向量检索 | Psycopg 3 + PostgreSQL/pgvector，按任务、快照和嵌入版本隔离；使用余弦距离检索正文、口播与评论，并按向量维度建立部分表达式 HNSW 索引。 |
| 工作台后端 | FastAPI 提供 `/api/v1` 接口、Bearer 鉴权、Origin/Content-Type 校验、滑动窗口限流、统一异常处理和健康检查。 |
| 工作台前端 | React 19 + TypeScript + Vite，覆盖任务、分析结果、评论复核、证据问答与评测界面。 |
| 采集流水线 | Playwright 浏览器自动化 + 微信 PC 桌面/OCR 采集，支持抖音、小红书、微博、头条、B站、微信等平台。 |
| 工程化质量 | `ruff`、`mypy`、`pytest --cov`、`pip-audit`、ESLint、`tsc`、Vite build、Dependabot、GitHub Actions、Docker Compose。 |

## 架构概览

```text
frontend/ (React 19 + TypeScript + Vite)
        │  /api/v1 (Bearer token, rate limit)
        ▼
workbench/ (FastAPI)
  ├── Jobs / SourceBatches ──► cli/ + scrapers/ (Playwright / desktop OCR)
  ├── AnalysisAgent ─────────► analysis_agent/ (LangGraph + SQLite Store)
  │                              ├── 内容分类 / 人工复核 / 纠偏记忆
  │                              └── 离线评测 / 候选规则对比
  └── Evidence QA ────────────► workbench/postgres.py (pgvector + tool calling)
                                 └── analysis_agent/research.py (LangGraph)
```

- **状态图**：采集、分析、反馈与证据问答共 4 张 LangGraph 状态图，节点内调用模型、检索和工具。
- **数据分层**：SQLite 保存任务、复核与评测记忆，并在升级迁移前自动备份；PostgreSQL 负责证据向量检索。
- **模型调用**：统一 `analysis_agent/model_http.py`，包含重试、指数退避、延迟/Token/成本观测。
- **评测闭环**：开发集 / 留出集划分、逐条误判对比、权重评分、候选规则评估与记忆对照。

## 源码导航

- [采集状态图](analysis_agent/collection_graph.py) 与 [分析和反馈状态图](analysis_agent/pipeline.py)
- [证据切分与嵌入](analysis_agent/evidence.py) 与 [工具调用问答](analysis_agent/research.py)
- [模型 HTTP 与指标](analysis_agent/model_http.py)、[SQLite Store](analysis_agent/store.py)
- [证据迁移 SQL](workbench/migrations/0001_evidence_schema.sql)、[pgvector 查询](workbench/postgres.py) 与 [安全中间件](workbench/security.py)
- [FastAPI 路由](workbench/api.py) 与 [React 入口](frontend/src/App.tsx)
- [证据链路测试](tests/test_research_workbench.py) 与 [分析 Agent 测试](tests/test_analysis_agent.py)

## 快速开始

环境要求：Python 3.12、Node.js 20.19+ 或 22.12+。

```bash
python -m pip install -r requirements.lock -r requirements-dev.txt
python -m playwright install chromium
npm --prefix frontend ci
npm --prefix frontend run build
cp config.ini.example config.ini     # 首次配置，填入模型 API Key
python -m workbench
```

访问 `http://127.0.0.1:8765`。未配置 `RESEARCH_WORKBENCH_TOKEN` 时，启动日志会打印一次性随机访问令牌，通过 `/#token=...` 打开即可自动保存到浏览器本地（旧的 `/?token=...` 仍兼容）。

完整说明见 [舆情工作台文档](docs/research-workbench.md) 与 [部署、监控与回滚](docs/deployment.md)。

## 测试与质量门禁

```bash
python -m pytest tests/ -q --cov
uvx ruff check .
uvx ruff format --check .
uvx mypy
npm --prefix frontend test
npm --prefix frontend run lint
npm --prefix frontend run build
```

CI 同时执行依赖漏洞审计（`pip-audit`、`npm audit`）与锁文件安装，测试覆盖率门禁为 60%。开发约定与提交前检查见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## Coding Agent 工程化

仓库不仅使用 Coding Agent，也把协作流程沉淀为可审查的工程文件：

| 文件 | 作用 |
| --- | --- |
| [WORKFLOW.md](WORKFLOW.md) | Agentic 研发流程：需求澄清 → spec → ticket → 分支实施 → 测试 → 两轴 Code Review → PR → 人工 Merge → 归档。 |
| [AGENTS.md](AGENTS.md) / [CLAUDE.md](CLAUDE.md) | Agent 行为准则、命令速查、模块职责与仓库约定。 |
| [skills/social-media-scraper/](skills/social-media-scraper/) | 面向 Agent 的 Skill 定义：`SKILL.md` 描述能力，`harness.yaml` 固化阶段门禁、约束规则和输出格式。 |

流程强调 **spec 先于 Coding、测试与独立 Review 是门禁、最终 Merge 由人类审批**，避免 Agent 在没有范围和验收标准时直接改代码。

## 文档索引

- [docs/README.md](docs/README.md)：全部文档入口
- [评论分析与人工复核](docs/analysis-agent.md)
- [舆情工作台与证据问答](docs/research-workbench.md)
- [部署与回滚](docs/deployment.md)
- [评论标签配置](docs/comment_config.md)
