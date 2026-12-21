# 部署、监控与回滚

## 容器化启动

1. 准备环境变量（可写入 `.env`，不要提交到仓库）：

   ```bash
   RESEARCH_POSTGRES_PASSWORD=change-me
   RESEARCH_WORKBENCH_TOKEN=change-me-too
   MIMO_API_KEY=...
   ```

2. 构建并启动：

   ```bash
   docker compose up -d --build
   ```

3. 访问 `http://127.0.0.1:8765/`。若未设置 `RESEARCH_WORKBENCH_TOKEN`，工作台会在启动日志中打印一次性随机访问令牌，请从 `docker compose logs workbench` 获取并通过 `/?token=...` 打开。

- 存活探针：`GET /healthz`（无需鉴权，仅供容器/反向代理探活）。
- 就绪与诊断：`GET /api/v1/health`（需要 Bearer 令牌，返回 PostgreSQL、模型和 `model_metrics` 指标）。
- 接口版本：新集成统一使用 `/api/v1`；`/api` 仅作为本机旧版客户端兼容别名。
- 限流：默认每个客户端每分钟 120 次 API 请求，可用 `RESEARCH_WORKBENCH_RATE_LIMIT` 调整。

## 版本发布与回滚

- 发布镜像时使用不可变标签（例如 `workbench:0.4.0`），不要只依赖 `latest`。
- 回滚步骤：
  1. 将 `compose.yaml` 中的镜像标签切回上一个已验证版本并重建 `workbench` 容器；
  2. 数据卷 `workbench-data` 和 PostgreSQL 数据卷 `vector-data` 保留，不随容器重建丢失；
  3. 若数据库 Schema 迁移失败，SQLite 分析库会在升级前自动生成 `*.bak-<迁移版本>` 备份（见 `analysis_agent/store.py`），停止工作台后将其复制回原数据库文件即可恢复。

## 离线/私有化部署

- 在有网络的机器执行 `docker build -t workbench:0.4.0 .`，然后 `docker save workbench:0.4.0 -o workbench-0.4.0.tar`，拷贝到目标机器后执行 `docker load -i workbench-0.4.0.tar`。
- 数据库镜像同理可 `docker pull pgvector/pgvector:pg16 && docker save ...` 离线导入。
- 无 Docker 环境可直接使用 `start_workbench.bat` 或 `python -m workbench`。桌面采集能力（微信客户端）仍建议在 Windows 宿主机运行，而不是容器内运行。
