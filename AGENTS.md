# AGENTS.md

本文件为在本仓库工作的 Coding Agent 提供项目上下文与执行约定。

## 项目概览

舆情工作台是一套面向中文社媒内容的采集、分析与证据检索系统：

- **采集**：`scrapers/` + `cli/` 使用 Playwright 浏览器自动化和微信 PC 桌面/OCR 采集多平台帖子与评论。
- **分析**：`analysis_agent/` 使用 LangGraph 编排方向判断、评论分类、人工复核、纠偏记忆与离线评测。
- **证据问答**：`workbench/postgres.py` + `analysis_agent/research.py` 通过 pgvector 检索原始证据，并以 `tool_calls` 形式调用检索/读取工具，回答附带可追溯引用。
- **工作台**：`workbench/api.py` 提供 FastAPI `/api/v1` 接口，`frontend/` 提供 React 19 + TypeScript + Vite 界面。

## 常用命令

```bash
# 环境准备
python -m pip install -r requirements.lock -r requirements-dev.txt
python -m playwright install chromium
npm --prefix frontend ci

# 测试
python -m pytest tests/ -q --cov
python -m pytest tests/test_research_workbench.py -q

# 代码质量
uvx ruff check .
uvx ruff format --check .
uvx mypy
npm --prefix frontend run lint
npm --prefix frontend run build

# 启动工作台
python -m workbench              # 默认 http://127.0.0.1:8765
npm --prefix frontend run dev    # 前端开发服务器，代理 /api 到 8765

# 采集 CLI
python main.py --login
python main.py --run --input path/to/input.xlsx
```

## 代码结构

| 路径 | 职责 |
| --- | --- |
| `analysis_agent/` | 采集/分析/反馈状态图、证据切分、工具问答、评测、SQLite Store；遗留 Flask 复核页位于 `analysis_agent/legacy/review/` |
| `workbench/` | FastAPI 边界、安全中间件、任务/来源批次、PostgreSQL + pgvector 索引、模型客户端 |
| `frontend/` | React 工作台页面与 API 客户端 |
| `cli/` | 采集入口拆分模块：环境检查、登录、会话、断点、Excel 输出 |
| `scrapers/` | 各平台采集适配器与微信 PC 自动化/OCR |
| `skills/` | Agent Skill 定义与 `harness.yaml` 约束 |
| `tests/` | pytest 单元/集成测试 |

## 关键约定

- 示例输入与测试数据均为合成样本；真实配置写入被忽略的 `config.ini` 或环境变量，禁止提交 API Key、Cookie、运行数据。
- API Key 读取顺序：环境变量优先，其次 `config.ini`；见 `config.py::_load_api_key`。
- 模型请求统一通过 `analysis_agent/model_http.py::post_json`，以复用重试、退避与 `ModelMetrics` 观测。
- SQLite 迁移由 `analysis_agent/store.py` 顺序执行，升级前自动生成备份；PostgreSQL 证据表由 `workbench/migrations/` 版本化 SQL 管理。
- 工作台接口统一使用 `/api/v1`；`/api` 仅作为旧客户端兼容别名。
- `main.py` 与 `skills/social-media-scraper/src/main.py` 都是薄适配器，规范实现位于 `cli/`、`scrapers/`、`analysis_agent/`。

## Agent 工作流程

1. 开始修改前先阅读 [WORKFLOW.md](WORKFLOW.md)，确认需求、spec/ticket 范围与验收标准。
2. 保持变更聚焦；遵循仓库现有的类型标注、docstring、错误处理与测试风格。
3. 修复缺陷优先补充可复现失败的回归测试；提交前运行上述质量命令。
4. 审查时同时核对 **Standards**（本文件、CLAUDE.md、CONTRIBUTING.md）与 **Spec**（对应需求/验收标准）两个维度。
