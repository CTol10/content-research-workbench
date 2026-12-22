import argparse
import os
from pathlib import Path
from urllib.parse import quote

import uvicorn

import config
from workbench.api import create_app
from workbench.jobs import Jobs
from workbench.model_client import ToolModelClient
from workbench.postgres import PgVectorIndex
from workbench.security import DEFAULT_RATE_LIMIT, RateLimiter, resolve_api_token


def _database_url() -> str:
    configured = config._load_api_key("RESEARCH_DATABASE_URL").strip()
    if configured:
        return configured
    password = config._load_api_key("RESEARCH_POSTGRES_PASSWORD")
    if not password:
        return ""
    user = config._load_api_key("RESEARCH_POSTGRES_USER") or "research"
    host = config._load_api_key("RESEARCH_POSTGRES_HOST") or "postgres"
    port = config._load_api_key("RESEARCH_POSTGRES_PORT") or "5432"
    database = config._load_api_key("RESEARCH_POSTGRES_DB") or "research"
    return f"postgresql://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}/{quote(database, safe='')}"


def _rate_limiter_from_env() -> RateLimiter:
    raw = os.environ.get("RESEARCH_WORKBENCH_RATE_LIMIT", "").strip()
    try:
        limit = int(raw) if raw else DEFAULT_RATE_LIMIT
    except ValueError:
        limit = DEFAULT_RATE_LIMIT
    return RateLimiter(max_requests=max(1, limit))


def main():
    parser = argparse.ArgumentParser(description="Start the local research workbench")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--data", type=Path, default=config.OUTPUT_DIR / "research-workbench")
    args = parser.parse_args()
    dsn = _database_url()
    token, generated = resolve_api_token(config._load_api_key("RESEARCH_WORKBENCH_TOKEN") or None)
    if generated:
        browser_host = "127.0.0.1" if args.host in {"0.0.0.0", "::"} else args.host
        print(
            f"未配置 RESEARCH_WORKBENCH_TOKEN，已生成本次访问令牌：\n  http://{browser_host}:{args.port}/#token={token}"
        )
    app = create_app(
        Jobs(args.data),
        index=PgVectorIndex(dsn) if dsn else None,
        tool_model=ToolModelClient(),
        manage_index=True,
        api_token=token,
        rate_limit=_rate_limiter_from_env(),
        allowed_hosts=_allowed_hosts(args.host),
    )
    uvicorn.run(app, host=args.host, port=args.port)


def _allowed_hosts(host: str) -> tuple[str, ...]:
    hosts = ["localhost", "127.0.0.1", "[::1]"]
    if host not in {"127.0.0.1", "localhost", "::1"}:
        hosts.append(host)
    return tuple(hosts)


if __name__ == "__main__":
    main()
