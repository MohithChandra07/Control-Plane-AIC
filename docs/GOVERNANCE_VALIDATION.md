# Governance validation

| Input or condition | Implementation and evidence |
| --- | --- |
| Benign completion | ALLOW passes the governed text. Integration tests read the persisted event. |
| Contradicted clause | REMOVE acts on the claim. The request-level bucket is MODIFY. The scene 2 regression checks that the prohibited clause disappears. |
| Hard-block category or tainted consequential tool | BLOCK withholds output or drops the gated call. The retry-storm test also verifies rejection before inference. |
| Flagged completion or tool | ESCALATE follows the policy. Escalated tools are withheld. Human feedback is supported. A complete authorized approve/execute/reject lifecycle remains outstanding. |
| Model routing | Distinct cheap and escalation models are covered by deterministic fixtures. The current customer_support config selects the same model for both, so the gateway skips redundant escalation calls. |
| Token accounting | Provider counts aggregate per field over attempted inference calls. A missing component yields null. The request action and returned completion use the same totals. Non-streaming, single-choice completions are supported. |

The chain is global. Receipts scope the request lookup to the caller, verify canonical SHA-256 linkage from genesis through the request row, and return persistence and verification separately. Prefixes over 10,000 rows return verification unavailable. The check excludes subsequent rows, timestamps and primary keys from the hash payload. A writer who can rewrite all records or truncate the tail can evade detection without an independently trusted checkpoint. Historical rows retain their original representation.

Synthetic seeding is opt-in and uses demo-prefixed tenants. Playground inference uses separate demo tenant credentials. Legacy synthetic records may predate these rules. Inspect historical source fields before publishing aggregate figures. No production cleanup has been attempted.
