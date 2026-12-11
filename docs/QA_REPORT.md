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

## Receipt recovery · 11 December 2026

Production Vercel deployment `dpl_6rsLfJycaD4cEEg6ZFyQ3vrqhDMa` points to `fc4bd3f`. The gateway health endpoint served JSON and the public /app/ route served the Vite console. The Vercel storage binding identified the connected Neon project. A read-only query found 126 audit rows, including 37 request rows. One matched the owner's reported request. Its decision was ALLOW, elapsed time 27,469.71 ms and usage 5,503 prompt tokens, 41 completion tokens and 5,746 total. The stored fields leave 202 tokens unattributed. Historical rows lack the timing breakdown needed to explain the elapsed time.

The recovery branch addresses two independently traced defects. The showcase previously selected a server credential from the URL policy without checking a browser grant. It also sent the retrieved-document example entirely as a user message. The public proxy now constructs untrusted source messages itself and forwards only permitted user content. The result distinguishes skipped scans, completed scans and unavailable telemetry. Gateway processing time includes persistence, with separate provider and ledger measurements. Network transit and response serialization are outside the handler measurement.

The Python suite passed all 172 tests. Both production frontend builds passed. Two Node tests cover grant scope, missing or malformed grants and expiry. Chromium exercised a real local gateway, console backend and SQLite ledger with a deterministic provider. The retrieved-document scenario produced MODIFY with one flagged message. The submitting browser saw a persisted record and verified chain after refresh. A fresh browser received 403. Keyboard navigation to the playground and browser Back worked. A scoped reader opened the Vite detail drawer by URL and refreshed it. One fixture request measured 39.44 ms in the handler, including 15.04 ms for persistence and 0.02 ms for the fixture provider.

[Desktop receipt](evidence/receipt-desktop.png) · [Mobile receipt](evidence/receipt-mobile.png)

Classification remains PARTIALLY OPERATIONAL. Validate the new browser flow on a hosted preview with isolated credentials and storage. Check cold and warm provider calls, provider-specific usage details, authenticated console ingress, and receipt reload before release. The branch requires no database migration.
