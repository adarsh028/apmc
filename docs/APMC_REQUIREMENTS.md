# APMC Yard Trade — Requirements

Source: "APMC Management System — Functional Enhancement" specification (sections 1–26).
This is the physical market-yard lifecycle, built as a **parallel "Yard Trade" domain** next to the existing e-Seal flow.

## 1. Objective
End-to-end commodity traceability from the farmer's arrival at the APMC gate to auction, weighment, transport, exit,
payment settlement and inventory reconciliation. Goals:

- Farmer-wise ownership tracking and commission-agent-wise inventory.
- Partial, multi-buyer auctions with a separate agreed rate per buyer.
- Accurate inward / outward reconciliation (no unexplained discrepancy).
- Buyer and commission-agent financial accountability, and solvency-based eligibility.
- APMC revenue and market-charge management.
- Real-time operational visibility for the APMC admin.

## 2. Roles (spec §3)
| Role | Responsibility | Role code |
|---|---|---|
| APMC Admin | Administration and monitoring | `admin`, `apmc_officer` (existing) |
| Gate Operator | Inward / outward registration | `gate_operator` (new) |
| Farmer | Ownership and payment tracking | `farmer` (existing) |
| Commission Agent | Custody, auction, farmer settlement | `commission_agent` (new) |
| Buyer / Trader | Bidding, purchase, payment | `buyer` (existing) |
| Weighment Operator | Weight verification | `weighment_operator` (new) |
| Transporter | Transportation | `transporter` (existing) |
| Accounts Operator | Charges, payments, reconciliation | `accounts` (existing) |

A commission agent must never read or modify another agent's private transactions.

## 3. Functional requirements
| # | Area | Requirement summary |
|---|---|---|
| R4 | Gate inward | One vehicle → one inward gate pass → many items (farmer × commodity × agent). Bags + estimated qty (never final). Unique gate pass per arrival. |
| R5 | Agents & yard | Agent registry (licence, validity, contact, yard locations, stock, eligibility, settlements). Custody and location history. |
| R6 | Lots | Unique lot, split by quality / variety, preserve farmer + inward reference, no cross-farmer merge by default. |
| R7 | Auction | Quantity-based bids; many buyers per lot; per-buyer rate; min asking rate (configurable); eligibility check; no duplicate acceptance; multi-day; history kept. |
| R8 | Inventory | 11 quantity dimensions, mutually exclusive buckets, reconciliation identity, append-only ledger, no negative stock. |
| R9 | Unsold | Retain, re-auction, partial / full farmer return with outward pass. Days in storage. |
| R10 | Weighment | Gross − tare = net, 1 Qtl = 100 kg, tolerance, approval over tolerance, recalculate value, multiple weighments per sale, never overwrite history. |
| R11 | Transport / exit | One dispatch → many sales and agents. Partial dispatch. Outward gate pass. Configurable payment clearance. |
| R12 | Solvency | Deposit ≠ solvency ≠ credit limit. Available = limit − outstanding − reservations. Configurable agent limits. |
| R13 | Payments | Buyer → agent → farmer. Partial / multiple payments, reversals, independent statuses, idempotent. |
| R14 | Charges | Configurable charge master, effective-dated, snapshot per transaction, revenue split by receiver. |
| R15 | Statuses | Six independent status machines enforced in the backend. |
| R16 | Dashboard | Operational + financial KPIs, 9 filters, drill-down. |
| R17 | Traceability | Farmer-wise screen; answers "whose commodity is in APMC, how much, whose custody". |
| R18 | Reports | 19 reports, pagination / filter / sort / access control, reuse of exporters. |
| R19–R20 | Data & backend | Additive migrations, decimal money, locking, idempotency, transactional acceptance. |
| R21 | Frontend | Existing design system, searchable dropdowns, confirmations, empty / error / loading states, responsive, accessible. |
| R22 | Testing | 16 acceptance scenarios. |

## 4. Non-functional
- Additive migrations only; nothing existing is dropped or altered destructively.
- Decimal arithmetic for money and quantity (no floats).
- No overselling, no negative stock, no duplicate sale / dispatch / payment under concurrency.
- Server-side authorization; frontend validation is advisory only.
- The existing e-Seal flow and its tests must remain green.

## 5. Decisions taken
1. Parallel Yard Trade module (not a retrofit of the seal state machine).
2. Auction mode configurable: PHYSICAL (agent records result) and DIGITAL (buyer bids).
3. Phase-by-phase delivery, pausing for review after each phase.
4. Unconfirmed statutory values seeded as DEMO rows flagged `is_verified = false`.
