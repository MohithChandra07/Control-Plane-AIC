# Recovery verification · 10 December 2026

| Check | Actual result |
| --- | --- |
| Baseline, commit 87abe13 | 166 passed, four failed in 6.25 s. Three failures assumed old model names or routing configuration. The fourth expected only previously active tenants despite the configured-tenant contract. |
| Recovery Python suite | 172 passed in 5.01 s. One Starlette test-client deprecation warning. The two-model fixture explicitly exercises escalation and retains the original behavioural assertions. Additional tests cover hosted database requirements and authenticated gateway-to-console receipts. |
| PostgreSQL concurrency | Applied ledger/schema.sql to a disposable local PostgreSQL database. All 32 concurrent transactions appended successfully. The full chain verified. Median append latency including pool/lock waits was 57.08 ms on this host. |
| Production-mode frontend builds | Vite TypeScript and production build passed. Next.js production compile, type check and static generation passed. |
| Dependency checks | pip check passed. pip-audit found no known issues in audited installed packages and skipped the project itself. Initial npm audit counted five affected packages in showcase (two critical) and three in console/frontend (two high). |
| Lint | Repository-wide Ruff reported 50 findings, including legacy report generators and duplicate test definitions. |
| Live checks on existing release | Showcase 200 HTML. Playground POST 410 JSON from the removed gateway. /app and /healthz 404 HTML. Tenant, event, policy and summary endpoints 404. No live inference, persistence or production hash verification established. |
| Browser and accessibility | System Chromium launcher lacks its binary. Playwright's official browser download returned HTTP 403. Desktop/mobile interaction and assistive-technology checks are outstanding. |
| Production database | Original Neon connection reported zero projects. After reselection, project-discovery methods returned MCP error -32001. No production query, migration or write completed. |

Release classification: partially operational. Release blockers include stable Python-service origins, authorized Neon verification, frontend dependency remediation, an authenticated browser deployment, retry idempotency, shared rate limits, complete review execution semantics, and production smoke tests. Provider performance, production cold starts, and live-provider billing were not measured.
