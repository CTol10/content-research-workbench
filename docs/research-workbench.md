# 舆情工作台

React 与 TypeScript 提供任务、结果复核、证据问答和评测界面。FastAPI 负责数据校验与 API，分析逻辑复用 Python 的采集、分类、反馈与评测模块。

## 本机启动

需要 Python 3.11+ 和 Node.js 20.19+ 或 22.12+。如果使用本机 PostgreSQL，也可以跳过 Compose。

```powershell
python -m pip install -r requirements.lock -r requirements-dev.txt
python -m playwright install chromium
npm --prefix frontend ci
npm --prefix frontend run build
Copy-Item config.ini.example config.ini  # 仅在首次配置时运行
python -m workbench
```

打开 [本机工作台](http://127.0.0.1:8765)。API 文档在 `/docs`。填写 `MIMO_API_KEY` 后可生成草稿、导入帖子或运行分析。未提供帖子链接时，公开来源搜索需要 `DEEPSEEK_API_KEY`。平台登录与微信桌面采集仍通过原 CLI 完成。通用网页需要登录时可在工作台打开登录窗口，从采集断点继续或跳过。

- 访问令牌：设置 `RESEARCH_WORKBENCH_TOKEN` 后所有 `/api` 请求都需要 `Authorization: Bearer <token>`（前端可用 `/#token=...` 打开一次并自动保存到本地）。未配置时每次启动自动生成随机令牌并打印在终端。
- API 版本：新接口路径为 `/api/v1`；`/api` 保留为旧版本机客户端兼容别名。容器探活使用无需鉴权的 `/healthz`。
- 限流：默认每客户端每分钟 120 次 API 请求，可通过 `RESEARCH_WORKBENCH_RATE_LIMIT` 调整。
- 模型观测：`/api/v1/health` 的 `model_metrics` 返回调用次数、重试次数、prompt/completion token、总耗时/平均耗时及（配置单价后的）估算成本；调用失败会做有限次指数退避重试。
- 容器化、离线部署与回滚流程见 [deployment.md](deployment.md)。

启用证据问答时，设置 `RESEARCH_POSTGRES_PASSWORD` 并运行 `docker compose up -d postgres`。选用本机 PostgreSQL 时，请让部署账号预先启用 `vector` 扩展，或授予工作台安装该扩展的权限。将工作台连接串填入 `config.ini` 的 `RESEARCH_DATABASE_URL`。Compose 的本机端口为 5433，数据库名和用户名为 `research`。FastAPI 启动时按版本执行 `workbench/migrations/` 下的证据迁移。重启工作台可以重新连接数据库。

证据问答默认复用 MiMo。使用另一兼容 Chat Completions 的模型时，配置 `RESEARCH_TOOL_BASE_URL`、`RESEARCH_TOOL_MODEL` 和 `RESEARCH_TOOL_API_KEY`。语义向量服务由 `AGENT_EMBEDDING_*` 配置，默认可用本机字符 n-gram 向量完成流程。可以在「分析任务」中导入 `examples/research-posts.json` 体验合成样本。查看分析结果后，在「证据问答」页建立索引并输入「评论者提到了哪些隔音问题？」。

## 数据流

- `workbench/api.py` 提供 FastAPI 边界。任务执行复用独立的采集子进程和现有 SQLite 进度文件，进程内连接池用于 PostgreSQL 短事务。
- `analysis_agent/evidence.py` 按来源拆分正文、口播和评论，保留快照与原文链接。快照集合或嵌入版本变化后需要重新建立索引。并发重建以事务替换同一任务和嵌入版本的索引。
- `workbench/postgres.py` 使用 Psycopg 3 与 pgvector。先按任务、快照版本、嵌入版本和维度限定数据，再执行 `<=>` 余弦距离检索；入库时按维度自动创建部分表达式 HNSW 索引（`research_evidence_hnsw_<维度>`），小语料仍可回退顺序扫描。
- `analysis_agent/research.py` 新增两节点 LangGraph。模型发出 `tool_calls`，工作流验证参数后执行 `search_evidence` 或 `read_evidence`，再用对应的 `tool_call_id` 回传结果。单个问题限制工具轮次，读取工具仅接受本次检索命中的证据 ID。最后校验引用归属。引用校验可追溯来源，语义上是否充分支持结论仍需阅读原文。
- SQLite 继续保存任务分析、复核和纠偏样例。PostgreSQL 负责证据向量与检索状态。

原有 CLI、遗留 Flask 复核入口（`analysis_agent/legacy/review/`）和历史数据可继续使用。原工作流节点为采集 3 个、分析 3 个、反馈 2 个。新增证据问答 2 个节点，共 4 张状态图、10 个业务节点；工具函数在工作流的执行节点内调用。
