# APMC Yard Trade — Implementation Plan

Approach: a **parallel Yard Trade domain**. New tables, services, blueprints and templates reuse the existing masters
(farmers, buyers, commodities, yards, gates, vehicles, transporters) and infrastructure (audit, ledger, ID generator,
reports, permissions, API). The e-Seal flow is untouched.

## Architecture
```
app/models/yard.py, yard_finance.py, yard_ledger.py
app/services/yard/  states idempotency inventory agents gate lots auction weighment dispatch returns
                    charges solvency payments settlement reconciliation trace
app/blueprints/yard, yard_finance, agents
app/templates/yard, yard_finance, agents
app/api/v1/yard.py
```
Conventions: services never commit; blueprints use `run()` / `json_run()`; errors are `ServiceError` subclasses;
every critical event calls `audit_service.log()`; IDs come from `next_id()`.

## Inventory core
One row per lot in `inventory_balances` with mutually exclusive buckets:
`unsold, reserved, sold_pending_weighment, sold_pending_dispatch, dispatched, returned, net_adjustment`.

Invariant: `base + net_adjustment = unsold + reserved + sold_pending_weighment + sold_pending_dispatch + dispatched + returned`
(base = verified qty if known, otherwise estimated, which marks the row PROVISIONAL).
Physical stock = unsold + reserved + sold_pending_weighment + sold_pending_dispatch.

All movements go through `inventory.move()`, an atomic conditional `UPDATE ... WHERE bucket >= :q` that bumps `version`
and appends an `inventory_transactions` row in the same transaction. Zero rows updated → `InsufficientStock`.

## Phases
| Phase | Scope | Depends on | Exit criteria |
|---|---|---|---|
| 1 | Analysis docs (8 files) | — | Docs reviewed |
| 2 | Roles, agents, locations, inward gate pass, lots + split, inventory core, idempotency, migration 1, screens | 1 | Scenarios 1, 2 + inventory unit tests green |
| 3 | Auctions (physical / digital), partial multi-buyer accept, unsold + returns, charge snapshot, minimal solvency | 2 | Scenarios 3, 4, 5, 7, 11, 12(basic), 16 |
| 4 | Sale weighment, tolerance / approval, multi-agent dispatch, outward pass, physical reconciliation | 3 | Scenarios 6, 8, 9, 10, 15 |
| 5 | Full solvency, charge master UI, buyer payments, farmer settlements, financial reconciliation | 3, 4 | Scenarios 12, 13, 14 |
| 6 | Dashboard, traceability, 19 reports, exceptions, API + OpenAPI, i18n | 2–5 | Reports export in all formats |
| 7 | Full validation: 16 scenarios, concurrency, migration up/down, e2e, regression | all | All green |

Each phase ends with: full `pytest`, migration up/down check, `ruff`, manual walkthrough, progress doc update, then a pause.

## Files to modify in existing code
- `app/utils/permissions.py` — roles, permissions, default matrix
- `app/models/identity.py` — `User.party` for agents
- `app/models/buyer.py` — `available_limit` in Decimal
- `app/utils/ids.py`, `app/utils/nav.py`
- `app/services/dashboard_service.py`, dashboard templates
- `app/reports/definitions.py`
- `app/api/v1/openapi.py`, `app/api/v1/routes.py` registration
- `app/seed.py`, `app/jobs/*`
- `scripts/i18n_glossary.py`, translations

## Backward compatibility
Additive migrations only. `role_permissions` merge is insert-only. Downgrades drop only new objects. Existing tests are the regression gate.

## Dependencies between phases
Inventory + idempotency (2) are required by everything. Solvency reservation (minimal in 3, full in 5) is required by bid
acceptance. Weighment (4) feeds final value for payments (5). Reports and dashboard (6) read all of the above.

## Unresolved business rules
See `APMC_BUSINESS_RULES.md` §3.
