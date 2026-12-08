# APMC Yard Trade — Database Changes

All changes are **additive**. Alembic revisions are chained from `c1d9957ba64f`, use batch mode, and follow the naming
convention in `app/extensions.py`. `downgrade()` drops only the objects created by that revision.
Types: Money `Numeric(14,2)`, Quantity `Numeric(12,3)` (quintals), Percent `Numeric(7,3)`. All tables carry `created_at/updated_at`.

## Revision 1 (Phase 2) — foundation  ✅ built · revision id `y1a0foundation` (down_revision `c1d9957ba64f`)

Verified: `flask db upgrade` → `downgrade` → `upgrade` on a database that already held permission rows; `flask db check`
reports no drift between models and migration; the same schema is produced by `init-db` (create_all) and by the migration.
Differences from the original plan: **`stock_adjustments` was added** (needed for maker-checker corrections), and the
inventory ledger is protected by **database triggers** (SQLite + PostgreSQL) in addition to the ORM guard.
Money/quantity columns are `Numeric`; on SQLite that is stored as float, so bucket arithmetic uses `ROUND(x, 3)` inside the
conditional UPDATE and in the CHECK constraints (`round(unsold, 3) >= 0`) to make float drift unable to break the zero boundary.
| Table | Key columns | Constraints / indexes |
|---|---|---|
| `commission_agents` | user_id, code, licence_no, licence_valid_from/to, contact, status | UNIQUE code, UNIQUE user_id |
| `yard_locations` | yard_id, code, type, capacity_qty, active | UNIQUE (yard_id, code) |
| `agent_locations` | agent_id, location_id, valid_from/to | UNIQUE (agent_id, location_id, valid_from) |
| `inward_gate_passes` | pass_no, gate_id, vehicle_reg_no, vehicle_id?, driver_name/phone, arrived_at, status, remarks | UNIQUE pass_no; idx status, arrived_at |
| `inward_items` | gate_pass_id, farmer_id, commodity_id, variety_id, agent_id, location_id, bags, estimated_qty, unit, status | UNIQUE (gate_pass_id, farmer_id, commodity_id, variety_id, agent_id); CHECK bags ≥ 0, qty > 0 |
| `yard_lots` | lot_no, inward_item_id, parent_lot_id, farmer_id, agent_id, commodity_id, variety_id, grade_id, bags, estimated_qty, verified_qty, location_id, status | UNIQUE lot_no; idx farmer, agent, location |
| `custody_history` | lot_id, from/to agent, from/to location, reason, user_id, at | idx lot_id |
| `inventory_balances` | lot_id, unsold, reserved, sold_pending_weighment, sold_pending_dispatch, dispatched, returned, net_adjustment, base_qty, base_is_verified, version | UNIQUE lot_id; CHECK each bucket ≥ 0; `version_id_col` |
| `inventory_transactions` | txn_type, lot_id, from_bucket, to_bucket, qty, source_type, source_id, user_id, reason, idempotency_key, at | UNIQUE idempotency_key; append-only listener |
| `idempotency_keys` | scope, key, user_id, request_hash, result_ref, created_at | UNIQUE (scope, key) |

Tables created (11): `commission_agents`, `yard_locations`, `agent_locations`, `inward_gate_passes`, `inward_items`, `yard_lots`,
`custody_history`, `inventory_balances`, `inventory_transactions`, `stock_adjustments`, `idempotency_keys`.
No existing table or column is altered or dropped.

Data migration: default yard permissions are inserted into `role_permissions` (insert-only), and **only when the permission
matrix has already been seeded** and the role has no yard/agent rows yet. On a never-seeded database nothing is inserted,
because pre-inserting rows would make the application's own seed skip the other roles' defaults. Downgrade removes exactly the
yard/agent permission rows and the three new roles' rows. `inventory_balances.version` is a plain counter bumped by the
conditional UPDATE (not an ORM `version_id_col`, which would fight with the raw atomic updates).

## Revision 2 (Phase 3) — auction, sales, returns
`yard_auctions` (lot, agent, mode, offered_qty, min_rate, rate_unit, start/end, status, version),
`yard_bids` (auction, buyer, requested_qty, rate, accepted_qty, status, accepted_value, at),
`yard_sales` (UNIQUE bid_id; lot, auction, buyer, farmer, agent, accepted_qty, agreed_rate, final_qty, provisional_value, final_value, weighment_status, dispatch_status, payment_status, version),
`farmer_returns` (lot, farmer, qty, reason, outward_pass_id, status),
`outward_gate_passes` (pass_no UNIQUE, kind DISPATCH/RETURN, exit_status, exit_by, exit_at),
`financial_accounts` (party_type, party_id, approved_solvency, credit_limit, annual_limit, utilized, reserved, outstanding, status, version; UNIQUE party),
`exposure_ledger` (account, type, amount, source, at),
`charge_configs`, `transaction_charges` (snapshot JSON).

## Revision 3 (Phase 4) — weighment and dispatch
`yard_weighments` (sale, bags, gross_kg, tare_kg, net_kg, net_qtl, diff_qty, tolerance_pct, status, approved_by, slip_no, bundling),
`transport_dispatches` (buyer, transporter, vehicle, driver, loading JSON, status, dispatched_at, outward_pass_id),
`transport_dispatch_items` (dispatch, sale, lot, farmer, agent, qty; UNIQUE (dispatch, sale)).

## Revision 4 (Phase 5) — finance
`security_deposits`, `solvency_rules`, `limit_approvals`, `buyer_payments` (UNIQUE (party, reference)), `payment_allocations`,
`farmer_settlements`, `farmer_settlement_lines`.
Backfill: one `financial_accounts` row per existing buyer from `credit_limit`, `security_deposit`, `blocked_amount`
(+ opening `security_deposits` record).

## Concurrency design
- Atomic conditional UPDATE on `inventory_balances`, `financial_accounts` and `yard_auctions` (`WHERE bucket >= :q`).
- `version` columns for optimistic checks on auctions, sales and accounts.
- UNIQUE constraints are the final guard for duplicate bid acceptance, dispatch items and payments.
- All of acceptance, inventory move and exposure change run in a single transaction.

## Rollback
`flask db downgrade -1` per revision; nothing in pre-existing tables is altered except insert-only permission rows.
