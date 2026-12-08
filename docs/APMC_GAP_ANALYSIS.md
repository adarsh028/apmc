# APMC Yard Trade — Gap Analysis

Status legend: **Done** = already implemented · **Partial** · **Missing** = not implemented · **Modify** = existing code needs change · **Clarify** = needs a business decision.

## Existing application summary
- Stack: Flask 3.1, SQLAlchemy 2.0, Alembic (batch mode, one revision `c1d9957ba64f`), Jinja + plain JS, pytest (~130 tests), SQLite dev / PostgreSQL prod.
- 25 e-Seal modules; ~80 tables; 9 roles; 34 permissions; service layer in `app/services`; blueprints auto-registered from `app/blueprints`.
- Money `Numeric(14,2)`, quantity `Numeric(12,3)`; helpers `money()`, `qty()`.
- Transaction boundary is the caller (`utils/web.py run()/json_run()`); services never commit.
- Locking: only `IdSequence` (`next_id`) and the ledger adapter use `with_for_update`. No optimistic versioning, no idempotency table.

## Requirement-by-requirement
| Spec | Requirement | Status | Existing asset | Proposed change |
|---|---|---|---|---|
| §3 | RBAC for 8 stakeholders | Partial | `Role`, `PERMISSIONS`, `RolePermission`, `User.can` | Add 3 roles + `yard.*` permissions; agent data scoping |
| §3 | Agent isolation | Missing | — | `agents.scope()` on every query + 403 tests |
| §4 | Inward gate pass, multi-farmer / commodity | Missing | `Gate`, `MarketYard`, `next_id("gatepass")` | `inward_gate_passes`, `inward_items` |
| §4 | Bag + weight tracking, estimate ≠ verified | Missing | — | Separate estimated / verified columns |
| §5 | Commission agent entity, licence, locations | Missing | — | `commission_agents`, `yard_locations`, `agent_locations` |
| §5 | Custody / location history | Missing | — | `custody_history` |
| §6 | Lot (single owner, split, available / reserved / sold) | Modify | `ProduceLot` is seal-coupled, no split | New `yard_lots` (ProduceLot untouched) |
| §7 | Quantity-based multi-buyer auction | Missing | `Auction` = whole lot, single winner | `yard_auctions`, `yard_bids`, `yard_sales` |
| §7 | Min-rate rule, eligibility | Partial | `check_buyer_eligibility`, MSP / reserve checks | Reuse patterns; configurable rule |
| §7 | Concurrency-safe acceptance | Missing | — | Atomic conditional UPDATE + `version` |
| §8 | Inventory dimensions + ledger + reconciliation | Missing | — | `inventory_balances`, `inventory_transactions`, `reconciliation.py` |
| §9 | Unsold retention, return, outward pass | Missing | — | `farmer_returns`, `outward_gate_passes` |
| §10 | Weighment tied to sale, tolerance, approval | Partial | `Inspection`, `WeighbridgeTicket`, hardcoded 10 % | `yard_weighments`; tolerance from config |
| §11 | Multi-sale / multi-agent dispatch | Modify | `Shipment` = one order | `transport_dispatches` + items |
| §11 | Payment-clearance rule configurable | Missing | `dispatch_checks` (hard payment) | Config: NONE / FULL / PAYMENT_OR_CREDIT |
| §12 | Separate deposit / solvency / credit | Modify | `Buyer.available_limit` merges them in float | `financial_accounts`, `security_deposits`, Decimal |
| §12 | Agent limits | Missing | — | `solvency_rules` |
| §13 | Partial / multiple buyer payments | Missing | single escrow payment | `buyer_payments`, `payment_allocations` |
| §13 | Farmer settlement independent of buyer payment | Partial | `Settlement` tied to escrow | `farmer_settlements` |
| §13 | Reversals, idempotency | Missing | webhook-only idempotency | `idempotency_keys`, reversal rows |
| §14 | Configurable charge master + snapshot | Modify | `FeeConfig` fixed columns, defaults | `charge_configs`, `transaction_charges` |
| §15 | Independent statuses | Missing | single status per entity | 6 status columns + `states.py` |
| §16 | Admin dashboard KPIs + filters | Partial | `dashboard_service` (seal KPIs) | Yard dashboard |
| §17 | Farmer traceability screen | Missing | — | `trace.py` + screen |
| §18 | 19 reports | Missing | 20 seal reports, `REPORTS` registry, 6 exporters | Add 19 codes |
| §19 | Schema, constraints, indexes | — | naming convention in `extensions.py` | Additive migrations |
| §21 | Searchable dropdown, confirm dialogs | Partial | `confirm_form`, no select enhancer | Small vanilla JS enhancer |
| §22 | Tests | Partial | pytest + `flow` fixture | New test modules |

## Backward-compatibility risks
1. New roles / permissions must be merged into existing `role_permissions` (insert-only).
2. `Buyer.available_limit` float → Decimal; callers `auction_service.check_buyer_eligibility` and templates are checked.
3. Longer nav; new i18n strings.
4. Existing e-Seal data is not migrated (different flow).

## Requires business clarification
See `APMC_BUSINESS_RULES.md` §3 (16 open items).
