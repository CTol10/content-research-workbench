# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Content Research Workbench：面向中文社媒内容的采集、分析与证据检索平台。

- `scrapers/` + `cli/`：Playwright 多平台采集与微信 PC 桌面/OCR 自动化。
- `analysis_agent/`：LangGraph 采集/分析/反馈/证据问答状态图、人工复核、纠偏记忆与离线评测。
- `workbench/`：FastAPI `/api/v1` 工作台、Bearer 鉴权与限流、任务管理、PostgreSQL/pgvector 证据索引。
- `frontend/`：React 19 + TypeScript + Vite 工作台界面。

## Commands

```bash
# Setup
python -m pip install -r requirements.lock -r requirements-dev.txt
python -m playwright install chromium
npm --prefix frontend ci

# Tests / quality gates
python -m pytest tests/ -q --cov
uvx ruff check .
uvx ruff format --check .
uvx mypy
npm --prefix frontend test
npm --prefix frontend run lint
npm --prefix frontend run build

# Workbench
python -m workbench
npm --prefix frontend run dev

# Scraper CLI
python main.py --login
python main.py --run --input path/to/input.xlsx
```

## Architecture Notes

- **工作台入口**：`workbench/__main__.py` 解析参数并创建 app；`workbench/api.py::create_app` 注册中间件、异常处理与路由；`workbench/jobs.py` 管理采集子进程。
- **安全边界**：`workbench/security.py` 提供自动生成访问令牌与滑动窗口限流；同源校验和 Bearer 鉴权位于 `create_app` 中间件。
- **模型调用**：`analysis_agent/model_http.py::post_json` 统一处理重试、退避、超时与 `ModelMetrics`；其他模块不要直接复制重试逻辑。
- **状态图**：采集编排在 `analysis_agent/collection_graph.py`，分析/复核/反馈在 `analysis_agent/pipeline.py`，证据问答在 `analysis_agent/research.py`。
- **存储**：SQLite Store 与迁移在 `analysis_agent/store.py`；PostgreSQL 证据表/迁移在 `workbench/evidence.sql`，向量查询与 HNSW 索引在 `workbench/postgres.py`。
- **薄适配器**：`main.py` 与 `skills/social-media-scraper/src/main.py` 复用 `cli/`/`scrapers/` 规范实现，不维护重复抓取逻辑。

## Conventions

- 示例数据均为合成样本；真实配置写入被忽略的 `config.ini` 或环境变量，禁止提交 API Key、Cookie、运行数据。
- 新公共函数提供类型标注和必要 docstring；核心包已纳入 `mypy` 检查。
- 不吞异常、不写无意义的 `pass` 占位；受控降级需记录日志或返回明确结果。
- 文档统一放在 `docs/`，新增文档同步更新 `docs/README.md` 索引。
- 遵循 [WORKFLOW.md](WORKFLOW.md)：先确认需求与 spec/ticket，再实施、测试和独立审查；最终合并由人工批准。
