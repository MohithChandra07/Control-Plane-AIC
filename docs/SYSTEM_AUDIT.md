# Recovery audit · 10 December 2026

Production serves the Next.js showcase from commit `87abe130f956049425c017af0726b50c88a168c6`. Vercel associates the public alias with deployment `dpl_Ex6ftFkNV6qm7NzHE7ymTF5vs4Yp`. The root responded with HTML. Its ready state describes the frontend build.

| Priority | Evidence | Disposition |
| --- | --- | --- |
| P0 | The Next.js POST handler forwards to CONTROLPLANE_GATEWAY_URL. The production setting identifies controlplane-igmz4n8hc-tle-error.vercel.app. POST returned JSON containing the upstream GONE message with HTTP 410. Vercel lookup of that deployment returned deployment not found. | Replace with an independently verified stable gateway origin. Pointing it at the showcase would create a routing loop. |
| P0 | CONSOLE_BACKEND_URL absent from the project settings. The old Next build defaults to loopback. The public summary route returned HTTP 404 and DNS_HOSTNAME_RESOLVED_PRIVATE. | Recovery build returns JSON 503 when a backend is missing and supports separate stable origins. |
| P0 | The prior console trusted tenant parameters and allowed unauthenticated ledger reads and writes. | Hosted access requires a server-side credential bound to a tenant and role. Configure identity before exposing backend aliases. |
| P1 | Public /healthz and /app returned Next.js HTML 404. The root repository service map did not supply these live routes. | Add explicit showcase routing. /app uses the existing showcase console by default. Independent Vite hosting requires an app base path and static SPA fallback. |
| P1 | Ledger writes previously committed once per row and raced at the chain head. | Gateway commits request, claims and tool decisions together. PostgreSQL serializes the append. |
| P1 | Console automatically selected synthetic data on connection loss. Navbar displayed a constant connection claim. | Recovery console offers a separately selected synthetic view and removes the constant navbar claim. |
| P1 | npm audit reported critical findings in the deployed showcase dependency tree. | Hold release pending dependency upgrades and compatibility validation. |
| P2 | Per-process rate limiting, duplicate request handling, freshness of subsidiary dashboard panels and full approval workflows remain incomplete. | Require additional implementation and QA before release. |

The gateway loads configs/, data/corpus and data/tools.yaml, invokes its provider, and writes audit_events. The console backend uses the same schema for queries, feedback and tenant_settings. Both entry points require the repository root on the Python path. The Vite app and Next.js console are distinct clients. The old Render blueprint provisions a separate database and must not be applied to recover the existing Neon ledger.
