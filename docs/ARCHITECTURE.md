# Architecture — APMC e-Seal

## 1. Layers

| Layer | Location | Responsibility |
|---|---|---|
| Presentation | `app/blueprints/<module>/`, `app/templates/`, `app/static/` | Server-rendered Jinja UI (responsive, PWA, EN/HI/MR), form parsing, flash messages. Blueprints are auto-registered (`app/__init__.py::register_blueprints`). |
| API | `app/api/v1/` | JSON REST API with bearer API keys (`read`/`write`/`device` scopes) or session auth, per-key rate limits, an OpenAPI 3 spec, and audit of every call. |
| Service | `app/services/` | **All business rules**, validation, authorization checks and workflow. Services never commit: the caller (`utils/web.py::run`, API `_commit`, jobs) commits or rolls back the whole unit of work. Errors are typed (`services/errors.py`: `ValidationError` 422, `PermissionDenied` 403, `NotFound` 404, `LifecycleError` 409 with `failed_guards`). |
| Domain model | `app/models/` | ~80 SQLAlchemy tables: normalized, with foreign keys, unique constraints, indexes, `created_at/updated_at`, `Numeric(14,2)` money and `Numeric(12,3)` quantities. |
| Integrations | `app/integrations/` | Adapter interfaces plus simulated providers (payment, messaging, KYC, blockchain, anomaly model, GPS, devices). Selected by config through `get_adapter(kind)`. Every call is logged to `integration_logs` for health monitoring. |
| Jobs | `app/jobs/` | APScheduler (`SCHEDULER_ENABLED`) or `flask run-jobs`: auction ticks, unpaid-order expiry, delay detection, notification and settlement retries, integrity sweep, SLA breaches, ledger block sealing, reconciliation, KYC/document expiry, compliance scan, daily summary, nightly backup. Each run is recorded in `job_runs`. |

## 2. Digital seal lifecycle (state machine)

`app/services/lifecycle.py` — `transition(seal, to_status, actor, ...)` is the only writer of `Seal.status`.

```
GENERATED → VERIFIED → ACTIVE → LISTED → AUCTIONED → SOLD → PAYMENT_AUTHORIZED → DISPATCHED → IN_TRANSIT → DELIVERED → COMPLETED
                         ▲         │          │         │            │
                         └─────────┴──────────┴─────────┴────────────┘  (no sale / farmer or APMC rejection / cancellation)
any state up to DELIVERED ──► SUSPENDED ──► (previous state) | REVOKED      GENERATED…SOLD ──► REVOKED (→ reissue)
```

| Target | Guard conditions (all must hold) | Permission (interactive) |
|---|---|---|
| VERIFIED | Payload SHA-256 and Ed25519 signature valid; inspection APPROVED with result PASS; farmer APPROVED | `seal.issue` |
| ACTIVE | Physical attachment of labels/tags recorded; farmer APPROVED; source location authorised | `seal.issue` |
| LISTED | Farmer approved; an APMC auction/offer window exists (SCHEDULED/LIVE) | `auction.manage` |
| AUCTIONED | Auction closed with a winning bid ≥ reserve price | system |
| SOLD | Farmer ACCEPTED; APMC APPROVED (configurable); winning buyer APPROVED with a valid licence | system |
| PAYMENT_AUTHORIZED | Payment SUCCESS, escrow HELD, amount = buyer payable | system |
| DISPATCHED | **Conditional dispatch** — `dispatch_checks()`: order linked; buyer approved and licence valid; escrow held; transporter, driver and vehicle approved with valid DL, insurance, fitness and permit; capacity ≥ load; assignment confirmed; seal scanned VALID at pickup/gate within 12 h; gate pass valid; no open CRITICAL fraud alert on the seal | `dispatch.authorize` (gate screen) |
| IN_TRANSIT | Shipment dispatched through the gate (first GPS fix) | system |
| DELIVERED | Destination seal scan VALID; delivery OTP verified; delivered quantity recorded | system |
| COMPLETED | **Conditional settlement** — delivery VERIFIED (no open discrepancy); all settlement lines PAID | system |
| SUSPENDED / REVOKED | Reason required; revoke blocked while an auction is open | `seal.revoke` |

Each successful transition:
1. writes a `SealEvent` (from/to, actor, geo, note);
2. anchors `{seal, from, to, payload_hash, ts, meta}` on the ledger;
3. writes the audit log;
4. syncs the lot status;
5. notifies the farmer/buyer.

A failed guard raises `LifecycleError` listing every failed condition, and a `seal_transition_blocked` audit row
is written.

### Seal record
`seal_service.build_payload()` produces canonical JSON: seal id, UID code, lot, farmer code, APMC, commodity,
variety, grade, net quantity, bags, inspection report number and hash, geo, issue time and previous seal. No
personal data is included. It is hashed with SHA-256 and signed with the APMC Ed25519 key (`instance/seal_ed25519.pem`).
The QR code encodes `/verify/<seal_id>?h=<hash prefix>`. RFID/NFC seals bind a unique tag serial. Every scan
(VERIFY, PUBLIC, ATTACH, PICKUP, GATE, CHECKPOINT, DELIVERY) is stored and fed to the fraud engine.

## 3. Data model by module

| Module | Tables |
|---|---|
| Identity | `users`, `role_permissions`, `user_sessions`, `otp_challenges`, `api_keys` |
| KYC | `kyc_verifications` (mask + HMAC token only), `consent_records`, `kyc_registry_records` (simulated registry) |
| APMC admin | `apmcs`, `market_yards`, `gates`, `warehouses`, `departments`, `source_locations`, `fee_configs` (effective-dated), `market_settings`, `approval_rules`, `inspection_schedules` |
| Parties | `farmers`, `landholdings`, `crop_records`, `bank_accounts` (Fernet-encrypted number), `buyers`, `buyer_ledger`, `transporters`, `drivers`, `vehicles`, `availability_slots` |
| Produce & quality | `commodities`, `varieties`, `grades`, `quality_parameters`, `grade_specs`, `produce_lots`, `lot_status_history`, `inspections`, `inspection_readings`, `weighbridge_tickets`, `lab_tests`, `quality_appeals` |
| Seal | `seals`, `seal_events`, `seal_scans` |
| Market | `auctions`, `bids`, `proxy_bids`, `sale_orders`, `sale_status_history`, `sale_amendments`, `invoices` |
| Money | `payments`, `payment_events` (signed webhooks), `settlements`, `refunds`, `reconciliation_runs` |
| Logistics | `shipments`, `tracking_points`, `shipment_events`, `deliveries` |
| Governance | `fraud_alerts`, `risk_scores`, `ledger_entries`, `ledger_blocks`, `notifications`, `notification_templates`, `notification_preferences`, `grievances`, `grievance_notes`, `compliance_rules`, `compliance_checks`, `show_cause_notices`, `regulatory_audits` |
| Platform | `documents`, `document_access`, `audit_logs`, `report_records`, `system_settings`, `job_runs`, `backup_records`, `integration_logs`, `id_sequences` |

Human-readable identifiers (`FRM-AMT001-000001`, `SEAL-AMT001-0000001`, `SO-AMT001-26-000001` …) are allocated
atomically from `id_sequences` (`utils/ids.py`).

## 4. Money flow

* Fees (`fee_service.compute`) are calculated from a frozen **rate snapshot** stored on the sale order.
* **Buyer pays:** gross + market fee + supervision cess + GST on fee + transport (distance × rate × quantity).
* **Farmer is deducted:** handling (hamali), weighing and other deductions.
* The payment goes to escrow (`HELD`). After verified delivery, `payment_service.settle_order()` creates three
  settlement lines — **FARMER**: net; **APMC**: fees + cess + handling + weighing; **TRANSPORTER**: transport charge.
* The settlement total is checked against the escrow before payout. Lines without a verified bank account are put ON_HOLD.
* A delivery discrepancy opens a grievance and holds settlement. The resolution may re-price the order and
  partially refund the buyer before release.

## 5. Ledger & audit design

* **Ledger** (`integrations/blockchain/simulated.py`):
  * each critical event (seal transitions, auction result, payment confirmation, dispatch, delivery proof,
    settlement, inspection approval, contract, report approval) becomes a `LedgerEntry`:
    `seq, tx_ref, event_type, entity_ref, payload_hash, prev_hash, entry_hash`;
  * entries are sealed into blocks every `LEDGER_BLOCK_SIZE` entries (or hourly). Each block holds a
    **Merkle root**, the previous block hash and an **Ed25519 signature** by the ledger node key;
  * `verify()` recomputes every entry hash, chain link, Merkle root, block hash and signature;
  * the ledger stores only hashes — never personal data.
* **Audit trail** (`services/audit_service.py`):
  * every row stores user, role, action, entity, old/new value **hashes**, changed field names, IP, user agent,
    APMC and result;
  * rows are hash-chained (`prev_hash → row_hash`);
  * updates and deletes are refused by an ORM `before_update`/`before_delete` guard **and** a database trigger
    (SQLite `RAISE(ABORT)`; PostgreSQL plpgsql), installed by `flask init-db` and by the Alembic migration;
  * the hourly `fraud_sweep` re-verifies both chains and raises `UNAUTHORIZED_CHANGE` on any break.

## 6. Fraud & anomaly model

`integrations/anomaly/rules.py::RuleBasedAnomalyModel` (version recorded on every alert):

| Hook (service) | Rule | Method |
|---|---|---|
| `seal_service.scan` | duplicate seal: same seal far apart within a short window / implausible speed (scans on the same shipment are excluded — GPS covers them); hash mismatch → counterfeit; repeated delivery scans | rule |
| `auction_service.place_bid` | bid jump ≥ 50 % over the current price; shill pattern (bidder shares IP with seller, many bids but rarely wins); repeated last-second bidding | rule |
| `auction_service.close` | unusual winning price vs 90-day accepted prices (z-score + IQR) | statistical |
| `payment_service` | amount mismatch; repeated failures | rule |
| `shipment_service.add_point` | corridor deviation beyond the threshold, weighted by consecutive points | rule/geo |
| `shipment_service.complete_delivery` | delivered vs sealed quantity beyond tolerance | rule |
| `shipment_service.assign` | attempted use of expired DL / insurance / fitness / permit | rule |
| `auth_service.start_session` | many accounts from one IP; one account from many IPs | velocity |
| `fraud_service.sweep` (job) | audit chain or ledger broken | integrity |

* Alerts are deduplicated by fingerprint while open.
* Entity risk scores combine as `1 − Π(1 − rᵢ)`.
* Critical duplicate-seal alerts auto-suspend the seal (threshold configurable).
* Human review workflow: OPEN → UNDER_REVIEW → CONFIRMED/DISMISSED/ESCALATED, with notes and actions.
  Dismissal removes the factor from the risk score.

## 7. Security model

* RBAC: 9 roles × 34 permissions, stored in `role_permissions` and editable by the admin. Staff queries are scoped
  to their APMC. Maker-checker applies to inspection approval and report approval.
* Authentication:
  * Argon2 password hashes; a policy is enforced;
  * lockout after N failures (`security.*` settings);
  * TOTP or SMS-OTP MFA (optionally required for staff);
  * revocable server-side sessions (`user_sessions`, checked on every request);
  * signed, time-limited, single-use password reset tokens.
* Data protection: government IDs → mask + HMAC token; bank accounts → Fernet; the ledger holds hashes only. The
  public seal page shows produce data but no farmer or buyer identity.
* Integrity: Ed25519 signatures on seals, inspection reports, contracts, ledger blocks and reports. The public key
  is published at `/verify/keys/seal.pem`.
* Web: CSRF on all forms, security headers, rate limits (login, registration, API), upload size and type limits.

## 8. Reports

`app/reports/definitions.py` holds 20 report definitions keyed by the document's report codes: FRR, BRR, DTR,
PLR, QIR, DSR, SLR, AUR, STR, PSR, FPS, TDR, ITR, DLR, FAR, GRR, CRR, ATR, DMS, MIS.

* `report_service.generate()` freezes a snapshot (header, columns, rows, sections), stores its SHA-256 checksum,
  and signs the checksum with the APMC key.
* Versions increment for the same code, APMC, period and parameters.
* Status workflow: DRAFT → UNDER_REVIEW → VERIFIED → APPROVED/REJECTED → FINAL → ARCHIVED (+ CANCELLED), with
  maker-checker approval. Approval is anchored on the ledger.
* Exporters (`reports/exporters.py`): PDF and QR-verifiable PDF (common header/footer, page X of Y, checksum,
  signature reference, verification QR), XLSX (header block, styled table, one sheet per summary/annexure),
  CSV (UTF-8 BOM), JSON and HTML.
* File names follow `<CODE>_<APMC>_<FROM>_<TO>_V<n>.<ext>`, with the single-day, month and single-entity variants.
* Anyone can verify a report at `/reports/verify/<checksum>` (no data rows are shown).
