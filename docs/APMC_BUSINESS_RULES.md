# APMC Yard Trade — Business Rules

## 1. Implemented rules (enforced in backend services)
| ID | Rule | Enforced in |
|---|---|---|
| BR-01 | One inward gate pass per vehicle arrival; one item per (farmer, commodity, variety, agent) | `gate.py`, DB unique |
| BR-02 | Estimated inward weight is never the verified weight | separate columns |
| BR-03 | Lots keep farmer, inward item and agent through splits; different farmers are never merged | `lots.py` |
| BR-04 | Accepted qty ≤ available qty; atomic conditional update | `inventory.move`, `auction.py` |
| BR-05 | Each accepted purchase keeps its own agreed rate | `yard_sales.agreed_rate` |
| BR-06 | A bid can be accepted once (UNIQUE `bid_id` on sales) | DB + service |
| BR-07 | Selling does not reduce physical stock; only exit-confirmed dispatch or return does | `inventory.py` |
| BR-08 | Net = gross − tare; 1 Qtl = 100 kg; final value = approved final qty × agreed rate | `weighment.py` |
| BR-09 | Weighment beyond tolerance needs approval; originals are never overwritten | `weighment.py` |
| BR-10 | Dispatch ≤ verified dispatchable qty; no double dispatch | `dispatch.py` |
| BR-11 | Available limit = credit limit − outstanding − active reservations | `solvency.py` |
| BR-12 | Deposit, solvency and credit limit are separate values | `financial_accounts` |
| BR-13 | Farmer is not "paid" because the buyer paid the agent | independent statuses |
| BR-14 | Money in `Decimal`; no floats | helpers |
| BR-15 | Critical POSTs are idempotent via key | `idempotency.py` |
| BR-16 | Commission agent sees only their own records | `agents.scope()` |
| BR-17 | Inventory ledger is append-only; every txn has source, qty, user, time, reason | model listener |

### 1a. Rules added in Phase 2 (assumptions - please confirm)
- A vehicle that already has an **open** inward pass (REGISTERED / ALLOCATED) cannot be registered again; receive or cancel it first.
- A commission agent is **required** on every inward line (location may be assigned later at allocation).
- A lot may only be assigned to a location the agent is authorised for; suspended / expired-licence agents cannot receive stock.
- **Splitting** must leave a remainder in the parent lot; children keep farmer, inward item and agent references.
- Yard roles are deliberately **not** part of the e-Seal "staff" group, so e-Seal screens stay closed to gate and weighment operators.
- Stock corrections use **maker-checker**: the requester cannot approve their own correction; reason code is mandatory.
- Quantity on an inward line given in bags is converted with the commodity's bag weight; an unverified base quantity marks stock PROVISIONAL.
- Commission agents see only their own lots / lines and farmers only their own produce, on lists, details and write routes.

## 2. Status machines (independent)
- Inward: REGISTERED → ALLOCATED → RECEIVED; CANCELLED from REGISTERED / ALLOCATED.
- Auction: DRAFT → OPEN → PARTIALLY_SOLD → COMPLETED; CANCELLED from DRAFT / OPEN / PARTIALLY_SOLD.
- Weighment: PENDING → PARTIAL → COMPLETED; ADJUSTMENT_PENDING ↔ PARTIAL / COMPLETED.
- Dispatch: PENDING → PARTIAL → FULL.
- Buyer payment: PENDING → PARTIAL → PAID; OVERDUE; REVERSED.
- Farmer settlement: PENDING → PARTIAL → SETTLED; REVERSED.

## 3. Open items needing business confirmation (spec §24)
Each is implemented as **configuration** with a flagged DEMO default. None is hardcoded as a statutory value.

| # | Question | Config key | Demo default (unverified) |
|---|---|---|---|
| 1 | Digital or physical auctions | `yard.auction_mode` | BOTH |
| 2 | Who sets the minimum asking rate | `yard.min_rate_setter` | AGENT |
| 3 | May bids below minimum be approved | `yard.allow_below_min` | false (approval workflow when true) |
| 4 | Combine different farmers into one lot | `yard.allow_cross_farmer_lot` | false; no merge feature |
| 5 | Weighment tolerance | `yard.weighment_tolerance_pct` | 0.5 |
| 6 | Maximum storage days | `yard.max_storage_days` | 7 |
| 7 | Buyer payment deadline | `yard.buyer_due_days` | 3 |
| 8 | Farmer settlement deadline | `yard.farmer_due_days` | 7 |
| 9 | Payment before dispatch | `yard.dispatch_clearance` | PAYMENT_OR_CREDIT |
| 10 | Solvency / deposit calculation | `solvency_rules` rows | credit-limit model |
| 11 | Agent financial and custody limits | `solvency_rules` rows | not enforced until set |
| 12 | Cess and other charge percentages | `charge_configs` | DEMO rows, `is_verified = false` |
| 13 | Who pays each charge | `charge_configs.payer` | DEMO |
| 14 | Auction cancellation rules | `yard.cancel_requires_approval` | true after first accepted sale |
| 15 | Loss / damage adjustment | `yard.adjustment_approval` | maker-checker, reason required |
| 16 | Weighing machine integration | adapter | reuse simulated weighbridge adapter |

Transaction-integrity blockers (1, 3, 9, 10, 12) will be re-confirmed before Phase 3 and Phase 5 are signed off.
