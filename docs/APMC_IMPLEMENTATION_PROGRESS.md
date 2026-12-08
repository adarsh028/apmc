# APMC Yard Trade — Implementation Progress

Last updated: 2026-12-08 · Current phase: **2 (core foundation) complete, awaiting review**.
Regression: full suite 246 tests green (143 existing e-Seal + 103 new yard), `ruff check app tests` clean, migration up/down/up verified, no schema drift.
A requirement is marked **Done** only when implemented *and* its tests pass.

| Req | Existing status | Proposed change | Affected files | DB | API | Impl. | Tests | Depends on | Pending decision |
|---|---|---|---|---|---|---|---|---|---|
| §3 RBAC | Partial | 3 roles, `yard.*` perms, agent scoping | permissions.py, identity.py, services/yard/access.py | perm rows (r1) | — | **Done** (Ph2) | ✅ | — | — |
| §4 Inward | Missing | Gate pass + items | models/yard.py, services/yard/gate.py | r1 | /yard/inward | **UI done**; REST in Ph6; outward/print pass Ph4 | ✅ (UI/service) | §3 | — |
| §5 Agents / yard | Missing | Registry, locations, custody | agents.py | r1 | — | **Done** (agent limits Ph5) | ✅ | §3 | — |
| §6 Lots | Modify | `yard_lots`, split | lots.py | r1 | /yard/lots | **Done** (auction fields Ph3) | ✅ | §4 | #4 |
| §7 Auction | Missing | Partial multi-buyer | auction.py | r2 | /yard/auctions | Not started | ☐ | §6, §8, §12 | #1,#2,#3 |
| §8 Inventory | Missing | Balances + ledger + reconciliation | inventory.py, reconciliation.py | r1 | /yard/inventory | **Ledger core done**; reconciliation report Ph4 | ✅ (core) | — | #15 |
| §9 Unsold / return | Missing | Returns + outward pass | returns.py | r2 | /yard/returns | Not started | ☐ | §8 | #6 |
| §10 Weighment | Partial | Sale weighment | weighment.py | r3 | /yard/sales/*/weighments | Not started | ☐ | §7 | #5,#16 |
| §11 Dispatch | Modify | Multi-sale dispatch | dispatch.py | r3 | /yard/dispatches | Not started | ☐ | §10 | #9 |
| §12 Solvency | Modify | Accounts, deposits, rules | solvency.py | r2/r4 | /yard/solvency | Not started | ☐ | — | #10,#11 |
| §13 Payments | Partial | Buyer payments, farmer settlement | payments.py, settlement.py | r4 | /yard/payments | Not started | ☐ | §10, §12 | #7,#8 |
| §14 Charges | Modify | Charge master + snapshot | charges.py | r2 | /yard/charges | Not started | ☐ | — | #12,#13 |
| §15 Statuses | Missing | 6 machines | states.py | cols | — | **Machines defined**; agent/inward/lot in use, rest wired in Ph3-5 | ◐ | — | — |
| §16 Dashboard | Partial | Yard dashboard | dashboard_service.py, trace.py | — | /yard/dashboard | Not started | ☐ | §4–§13 | — |
| §17 Traceability | Missing | Farmer screen | trace.py | — | /yard/trace | Not started | ☐ | §4–§13 | — |
| §18 Reports | Partial | 19 reports | reports/definitions.py | — | — | Not started | ☐ | §4–§13 | — |
| §19–20 Data / backend | Partial | Locking, idempotency | idempotency.py | r1+ | header | **Core done** (atomic UPDATE, idempotency, append-only ledger); threaded tests Ph3/7 | ◐ | — | — |
| §21 Frontend | Partial | Screens + JS enhancer | templates, app.js | — | — | **Phase 2 screens done**; JS not browser-tested | ◐ | per module | — |
| §22 Testing | Partial | 16 scenarios | tests/test_yard_*.py | — | — | Not started | ☐ | all | — |

## Phase log
| Phase | Status | Notes |
|---|---|---|
| 1 Analysis docs | Done (docs written, not code) | 8 documents in `docs/` |
| 2 Core foundation | **Done - awaiting review** | 11 tables (migration `y1a0foundation`), 3 roles + 17 permissions, agents / locations, inward (multi-farmer, multi-commodity, multi-agent), lots + split + transfer + custody history, inventory ledger + maker-checker corrections, idempotency, seed data. Not in this phase: REST API/OpenAPI (Ph6), Hindi/Marathi strings (Ph6), outward pass print (Ph4), browser test of form JS |
| 3 Auction & inventory | Not started | |
| 4 Weighment & transport | Not started | |
| 5 Financial | Not started | |
| 6 Dashboard & reports | Not started | |
| 7 Validation | Not started | |
