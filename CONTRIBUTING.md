# 开发与贡献指南

## 环境准备

```bash
python -m pip install -r requirements.lock -r requirements-dev.txt
python -m playwright install chromium
npm --prefix frontend ci
```

## 编码规范

- Python 目标版本 3.12，使用 `ruff format` 统一格式，`ruff check` 检查规则见 `pyproject.toml`。
- 核心包（`analysis_agent/`、`cli/`、`workbench/`、`config.py`、`main.py`、`classifier.py`、`video_processor.py`）纳入 `mypy` 检查；新增公共函数应提供类型标注和必要的 docstring。
- 前端使用 TypeScript 严格模式（`tsc --noEmit`）和 ESLint 检查；组件保持函数式写法。
- 不在代码或文档中提交 API Key、Cookie、运行数据等敏感信息；本地配置放在被忽略的 `config.ini` 或环境变量中。
- 文档统一放在 `docs/`，新增文档请同步更新 `docs/README.md` 索引。

## 提交前检查

```bash
uvx ruff check .
uvx ruff format --check .
uvx mypy
python -m pytest tests/ -q --cov
npm --prefix frontend run lint
npm --prefix frontend run build
```

## 测试约定

- 单元测试放在 `tests/test_*.py`，测试名称描述行为而非实现细节。
- 涉及数据库或外部服务的测试使用临时目录或环境变量显式开启（例如 `RESEARCH_TEST_DATABASE_URL`），不得依赖本机运行状态。
- 修复缺陷时优先补充可在修复前复现失败的回归测试。

## 目录约定

| 目录 | 职责 |
| --- | --- |
| `analysis_agent/` | 采集状态图、分析流水线、评估、证据检索与复核 Web |
| `cli/` | 命令行入口拆分模块：环境检查、登录、抓取会话、断点与 Excel 输出 |
| `scrapers/` | 各平台采集适配器与微信 PC 自动化 |
| `workbench/` | FastAPI 工作台、PostgreSQL/pgvector 证据索引与任务管理 |
| `frontend/` | React + Vite + TypeScript 工作台前端 |
| `tests/` | pytest 测试套件 |
| `docs/` | 使用与部署文档 |
| `skills/` | Coding Agent Skill 定义与 harness 约束 |
