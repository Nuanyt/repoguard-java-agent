# RepoGuard: Java/Spring Boot PR Review Agent

> Status: WIP — building MVP. Not production-ready.

Implementation: Python + HelloAgents + FastAPI + MCP. Target: Java / Spring Boot repositories.

Java/Spring Boot PR 审查 Agent：AST 切片 + 混合检索 + MCP 工具 + 多 Agent + 自建评测。

## Why
Spring/MyBatis 项目里，事务失效、N+1、Long 精度、缓存一致性、MQ 幂等等问题，
通用审查工具往往只给“可能有风险”，缺少可定位证据和项目上下文。

## MVP Scope
- Java / Spring Boot only
- 本地 git diff + CLI
- 12 条规则
- 50 条评测样本
- Markdown / JSON 报告

## Quick Start

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
python -m pip install -e ".[dev]"

repoguard --help
repoguard review --diff-file eval/diffs/d-pos-01.diff --format md,json --output .repoguard/reports/
repoguard eval --dataset eval/cases.jsonl --split val --mode rules --output .repoguard/reports/rules-val.json
repoguard serve --host 127.0.0.1 --port 8000
```

Configuration variables are listed in [`.env.example`](.env.example). The app
reads process environment variables (it does not bundle a `.env` file); for
Docker, pass `--env-file .env` after copying and editing the template. Never
commit a real `.env` or API key.

## Docker

```bash
cp .env.example .env    # edit REPOGUARD_API_KEY (and optional LLM settings)
docker build -t repoguard:0.1.0 .
docker run --rm --name repoguard -p 8000:8000 \
  --env-file .env \
  -v repoguard-data:/app/.repoguard \
  repoguard:0.1.0

curl http://127.0.0.1:8000/health
# POST /review and GET /review/{id} require the X-API-Key header.
```

The multi-stage image runs as non-root UID `10001`, has a `/health`
`HEALTHCHECK`, stores SQLite data under `/app/.repoguard` (mount a volume to
persist across restarts), and excludes `.env`, tests, docs and runtime
databases from the build context. Because the container binds `0.0.0.0`,
`REPOGUARD_API_KEY` is required; `/health` stays public while review endpoints
require `X-API-Key`.

## Architecture
PR diff → AST 索引 → 混合检索 → 规则预筛 → Planner → Reviewer → Reporter → Report

## Eval
- 50 cases, 6:2:2 split
- Metrics: severe recall, F1, false positive, P95 latency, cost/PR

## Roadmap
- [ ] M0 规则 + 评测集
- [ ] M1 diff/AST/retrieval
- [ ] M2 多 Agent + 报告
- [ ] M3 MVP freeze
- [ ] V1 GitHub Webhook

## License
RepoGuard's own code is MIT-licensed (see [LICENSE](LICENSE)).

Third-party dependencies and dataset sources are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). In particular, the agent backend uses `hello-agents==1.0.1` as a dependency only (CC-BY-NC-SA-4.0, [jjyaoao/HelloAgents](https://github.com/jjyaoao/HelloAgents)); its source is not copied into RepoGuard and it is isolated behind the adapter layer. Planned evaluation datasets reference Apache-2.0 / MIT repositories; only fixed-SHA diffs/snippets will be stored.
