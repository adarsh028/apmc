# APMC e-Seal — Online APMC-Based Farmer Product Seal & Transaction System

> **Seal at Source · Sell Remotely · Regulate Digitally**
>
> The farmer's produce is inspected, weighed, graded and digitally sealed at the farm or warehouse under APMC
> authorization. Verified buyers anywhere then bid for it online. Payment is held in escrow, the consignment is
> dispatched and GPS-tracked, delivery is verified with the seal and an OTP, and the farmer is paid automatically.
> The APMC supervises, authorizes and audits every step.

This is a complete Flask application. It implements all 25 modules of the specification
(`docs/final Online APMC-Based Farmer Product Seal & Transaction System.docx`), the 18-step transaction workflow
and the 25 standardized report formats. Only the **external integrations are simulated** (bank/payment gateway,
SMS/email/push, UIDAI/DigiLocker KYC, blockchain network, ML model, GPS hardware, RFID/NFC, weighbridge). Each
one sits behind an adapter interface, so a real provider can be plugged in without changing business code.

* Architecture & design: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
* Requirement-by-requirement traceability: [`docs/REQUIREMENTS_TRACE.md`](docs/REQUIREMENTS_TRACE.md)
* REST API: `/api/docs` (Swagger UI) · `/api/v1/openapi.json`

---

## 1. Architecture at a glance

```
 Browser / PWA (Jinja + CSS, EN/HI/MR)      Devices & partners (REST /api/v1, API keys)
            │                                              │
            ▼                                              ▼
 ┌──────────────────────── Flask blueprints (app/blueprints/*) ─── api/v1 ─────────────────┐
 │ auth farmers buyers transporters kyc apmc commodities lots quality seals auctions orders │
 │ payments shipments fraud ledger compliance grievances notifications reports documents    │
 │ audit admin dashboard public                                                             │
 └───────────────────────────────────────┬─────────────────────────────────────────────────┘
                                         ▼
 ┌──────────────────────────── Service layer (app/services/*) ─────────────────────────────┐
 │ lifecycle (seal state machine & guards) · seal · produce · quality · auction · sale ·    │
 │ fee · payment · shipment · fraud · ledger · audit · kyc · party · grievance · compliance │
 │ notification · report · document · backup · settings · auth · apikey                     │
 └──────────────┬───────────────────────────────┬──────────────────────────────┬────────────┘
                ▼                               ▼                              ▼
     SQLAlchemy models (~80 tables)    Integration adapters (simulated)   APScheduler jobs
     SQLite (dev) / PostgreSQL (prod)  payment · sms/email/push · kyc ·   auctions, expiry,
     append-only audit (triggers)      blockchain · anomaly · gps · devices fraud sweep, backups
```

Every state change of a produce seal goes through **one function**, `app/services/lifecycle.py::transition()`. It
checks the guard conditions (for example, *conditional dispatch* and *conditional settlement*), writes a seal
event, anchors the event on the tamper-evident ledger, appends to the audit trail, syncs the lot status and
notifies stakeholders, all within one database transaction.

## 2. Modules

| # | Module | Key code |
|---|--------|----------|
| 1 | Identity & Access (login, Argon2, TOTP/SMS MFA, lockout, sessions, RBAC) | `services/auth_service.py`, `blueprints/auth`, `utils/permissions.py` |
| 2 | Government UID & KYC (masked + HMAC token, Verhoeff, GSTIN, consent) | `services/kyc_service.py`, `integrations/kyc`, `blueprints/kyc` |
| 3 | Farmer Management | `services/party_service.py`, `blueprints/farmers` |
| 4 | Buyer & Trader Management (licence, deposit/credit ledger, blacklist) | `party_service.py`, `blueprints/buyers` |
| 5 | Transporter & Driver Management | `party_service.py`, `blueprints/transporters` |
| 6 | APMC Administration (yards, gates, warehouses, fees, market settings, workflow) | `blueprints/apmc` |
| 7 | Commodity & Produce Management | `services/produce_service.py`, `blueprints/lots`, `blueprints/commodities` |
| 8 | Weighment & Quality Inspection (weighbridge, lab, re-test/appeal, signed reports) | `services/quality_service.py`, `blueprints/quality` |
| 9 | Digital Produce Seal (QR/UID/RFID/NFC, SHA-256, Ed25519, reissue, scans) | `services/seal_service.py`, `services/lifecycle.py`, `blueprints/seals`, `/verify/<seal>` |
| 10 | Auction & Online Bidding (live SSE, proxy bids, anti-sniping, approvals) | `services/auction_service.py`, `blueprints/auctions` |
| 11 | Transaction & Sale (contracts, fees, invoices, amendments) | `services/sale_service.py`, `services/fee_service.py`, `blueprints/orders` |
| 12 | Payment & Settlement (escrow, signed webhooks, reconciliation, refunds) | `services/payment_service.py`, `blueprints/payments` |
| 13 | Transport Assignment | `services/shipment_service.py`, `blueprints/shipments` |
| 14 | Dispatch & Gate Verification | `shipment_service.authorize_dispatch`, `lifecycle.dispatch_checks` |
| 15 | GPS Tracking & Logistics | `shipment_service.add_point`, `integrations/gps` |
| 16 | Delivery & Proof-of-Delivery (seal scan + OTP + signature + photo) | `shipment_service.start_delivery / complete_delivery` |
| 17 | AI-based Fraud & Anomaly Detection | `services/fraud_service.py`, `integrations/anomaly/rules.py`, `blueprints/fraud` |
| 18 | Blockchain & Tamper-Evident Audit | `services/ledger_service.py`, `integrations/blockchain`, `blueprints/ledger` |
| 19 | Notification & Communication | `services/notification_service.py`, `blueprints/notifications` |
| 20 | Grievance & Dispute | `services/grievance_service.py`, `blueprints/grievances` |
| 21 | Compliance & Regulatory | `services/compliance_service.py`, `blueprints/compliance` |
| 22 | Reports, Dashboard & Analytics (20 report codes, 6 export formats) | `services/report_service.py`, `reports/*`, `blueprints/reports`, `blueprints/dashboard` |
| 23 | Document Management | `services/document_service.py`, `blueprints/documents` |
| 24 | Audit & Logging (append-only, hash-chained) | `services/audit_service.py`, `blueprints/audit` |
| 25 | System Administration (users, roles, settings, API keys, backups, jobs, health) | `blueprints/admin`, `services/admin_service.py`, `jobs/` |

## 3. Setup

Requirements: Python 3.10+.

### Windows (PowerShell)
```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
copy .env.example .env            # then edit SECRET_KEY / UID_TOKEN_SECRET
$env:FLASK_APP = "run.py"
.\.venv\Scripts\flask init-db     # create tables + audit triggers
.\.venv\Scripts\flask seed        # masters, demo users, sample lifecycle data
.\.venv\Scripts\python run.py     # http://127.0.0.1:5000
```

### Linux / macOS
```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
export FLASK_APP=run.py
flask init-db && flask seed
python run.py
```

To open the app on a phone (for example, to scan seal QR codes), run with `HOST=0.0.0.0` and set
`PLATFORM_BASE_URL=http://<your-LAN-IP>:5000` before seeding. The URL encoded in seal QR codes is built from
`PLATFORM_BASE_URL`.

### Environment variables (`.env`)
| Variable | Purpose | Default |
|---|---|---|
| `SECRET_KEY` | Flask session signing | dev value (change!) |
| `DATABASE_URL` | SQLAlchemy URL. Empty means SQLite in `instance/` | — |
| `UID_TOKEN_SECRET` | HMAC key for tokenising government IDs | dev value (change!) |
| `FIELD_ENCRYPTION_KEY` | Fernet key for bank account numbers etc. Generated into `instance/` if empty | — |
| `PLATFORM_BASE_URL` | Base URL embedded in seal and report QR codes | `http://127.0.0.1:5000` |
| `PAYMENT_PROVIDER`, `SMS_PROVIDER`, `EMAIL_PROVIDER`, `PUSH_PROVIDER`, `KYC_PROVIDER`, `BLOCKCHAIN_PROVIDER`, `ANOMALY_PROVIDER` | Adapter selection | `simulated` / `rules` |
| `PAYMENT_WEBHOOK_SECRET` | HMAC secret for gateway callbacks | `sim-webhook-secret` |
| `PAYMENT_SIM_FAILURE_RATE` | Fraction of simulated payments that fail (0–1) | `0` |
| `SCHEDULER_ENABLED` | Run background jobs in-process | `false` |
| `SESSION_COOKIE_SECURE` | Secure cookies (always on in production config) | `false` |

### CLI
| Command | Description |
|---|---|
| `flask init-db [--drop]` | Create tables and install the append-only audit triggers |
| `flask seed [--no-samples]` | Master data, demo users and sample lots in every lifecycle stage |
| `flask run-jobs [names…]` | Run scheduled jobs once (`close_auctions`, `fraud_sweep`, `nightly_backup`, …) |
| `flask verify-ledger` | Verify the blockchain ledger and the audit hash chain |
| `flask backup` | Consistent online SQLite backup into `backups/` |
| `flask simulate-trip SHP-… [--deviate-at N]` | Replay GPS points along a dispatched shipment's route |
| `flask create-admin` | Create an administrator interactively |
| `flask db upgrade` | Apply Alembic migrations (alternative to `init-db`, recommended for PostgreSQL) |

## 4. Demo accounts & guided walkthrough

All demo users have the password **`Demo@1234`**.

| Username | Role | Username | Role |
|---|---|---|---|
| `admin` | System administrator | `farmer`, `farmer2`, `farmer3` | Farmers (Marathi / Hindi / English) |
| `officer`, `officer2` | APMC officers | `buyer`, `buyer2`, `buyer3` | Buyers / traders |
| `inspector`, `inspector2` | Quality inspectors | `transporter` | Transporter (2 trucks, 2 drivers) |
| `accounts` | Accounts officer | `driver` | Driver (linked to the transporter) |
| `auditor` | Auditor | | |

The seed leaves lots in every lifecycle stage: one completed and settled, one in a live auction, one sealed and
ready to list, one paid and awaiting transport, one submitted and one draft. To run the whole workflow yourself:

1. **farmer** → *My Produce Lots → Register produce* (choose the approved farm, capture location) → *Submit*.
2. **officer** → *Produce Lots* → open the lot → complete the verification checklist → *Verify* → *Schedule inspection* with `inspector`.
3. **inspector** → *Inspections* → *Start*. Enter the gross/tare weights (or pick a weighbridge ticket) and the quality readings; the grade is computed. Optionally request a lab test. Then *Submit & sign*.
4. **officer2** (maker-checker) → approve the inspection report.
5. **inspector** → lot → *Generate seal* (QR / UID / RFID / NFC) → *Print labels* → *Record attachment*.
6. **officer** → seal → *Verify* → *Activate* → *Create auction* (opening/reserve price, schedule).
7. **buyer**, **buyer2** → *Auctions* → bid live (SSE updates, anti-sniping, auto-bid).
8. When the auction closes, **farmer** accepts the winning bid and **officer** approves the result. The sale order, contract and fee calculation are created automatically.
9. **buyer** → *Sale Orders* → *Pay* (UPI / NEFT / RTGS) → the simulated gateway page sends a signed webhook → escrow is held → the seal becomes *Payment Authorized*.
10. **officer** → order → *Assign transport* (only valid drivers and vehicles with enough capacity are offered). **transporter** → *Confirm*.
11. **driver** / **inspector** → *Scan Seal* at pickup. **officer** → *Gate Dispatch* → the checklist turns green → *Authorize dispatch*.
12. **driver** → trip page → *Share live location* (or `flask simulate-trip SHP-…`). Follow the trip on the Leaflet map; route deviations raise fraud alerts.
13. **buyer** → shipment → *Scan seal at destination* → OTP sent by SMS (shown in the console) → enter the OTP, delivered quantity, signature and photo.
14. Settlement runs automatically: farmer, APMC fee and transporter payouts, escrow released, seal **COMPLETED**. **farmer** → *My Statements* → download the Farmer Payment Statement.
15. **officer / auditor** → *Reports* → generate any of the 20 report codes, move it through DRAFT → UNDER_REVIEW → VERIFIED → APPROVED → FINAL, export PDF/XLSX/CSV/JSON/HTML, and scan the QR on the PDF to verify it. → *Blockchain Ledger → Verify*. → *Audit Trail*.
16. Anyone can open the seal QR (`/verify/<seal-id>`) without logging in to see whether the seal is authentic, its status and its chain of custody.

## 5. Simulated integrations and how to plug in real ones

Adapters live in `app/integrations/<kind>/`. The registry is in `app/integrations/__init__.py`:

```python
REGISTRY = {
    "payment": {"simulated": "app.integrations.payment.simulated:SimulatedPaymentGateway"},
    "sms":     {"simulated": "app.integrations.messaging.simulated:SimulatedSms"},
    ...
}
```

| Integration | Interface | Simulation |
|---|---|---|
| Payment gateway / bank | `integrations/payment/base.py::PaymentGateway` (orders, signed webhooks, escrow hold/release, payouts, refunds, status, penny-drop) | HMAC-signed webhooks, IFSC/account validation, configurable failure rate |
| SMS / Email / Push | `integrations/messaging/simulated.py::MessageChannel` | Printed to the console and logged; delivery receipts simulated |
| KYC (UIDAI, NSDL, GSTN, Parivahan, ECI, DigiLocker) | `integrations/kyc/simulated.py::KycProvider` | Real format and checksum validation (Verhoeff, GSTIN check digit) plus a local registry table for name matching |
| Blockchain | `integrations/blockchain/simulated.py::LedgerProvider` | In-database permissioned ledger: hash-chained entries, Merkle-rooted blocks, Ed25519 block signatures |
| AI / ML anomaly model | `integrations/anomaly/rules.py` | Versioned rules plus statistics (z-score, IQR, velocity) |
| GPS | `/api/v1/shipments/<no>/points` | Browser geolocation, manual entry, trip simulator |
| RFID/NFC, weighbridge | `/api/v1/seals/scan`, `/api/v1/devices/weighbridge` | HMAC-signed device payloads |

To use a real provider, implement the interface (for example, `class RazorpayGateway(PaymentGateway)`), add it to
`REGISTRY["payment"]["razorpay"]` and set `PAYMENT_PROVIDER=razorpay`. No business code changes.

## 6. Production deployment (PostgreSQL)

```bash
pip install psycopg2-binary waitress        # or gunicorn on Linux
export DATABASE_URL=postgresql+psycopg2://apmc:secret@db-host/apmc
export SECRET_KEY=... UID_TOKEN_SECRET=... FIELD_ENCRYPTION_KEY=$(python -c "from cryptography.fernet import Fernet;print(Fernet.generate_key().decode())")
export FLASK_APP=run.py PLATFORM_BASE_URL=https://eseal.apmc.example
flask db upgrade                             # schema + PostgreSQL audit trigger (plpgsql)
flask seed --no-samples                      # masters + roles; then create real users
waitress-serve --port 8000 wsgi:app          # gunicorn -w 4 wsgi:app
```

* `wsgi.py` uses `ProductionConfig` (secure cookies). Put the app behind HTTPS (nginx / IIS ARR).
* Keys: `instance/seal_ed25519.pem`, `instance/ledger_ed25519.pem`, `instance/apmc_ed25519.pem` and
  `instance/field_encryption.key` are created on first use. **Back them up securely.** Losing them makes existing
  signatures unverifiable and encrypted fields unreadable.
* Scheduler: run exactly one process with `SCHEDULER_ENABLED=true`, or call `flask run-jobs` from cron / Task
  Scheduler (for example, every minute for `close_auctions` and nightly for `nightly_backup`).
* Backups: Admin → Backups (SQLite online snapshot + restore with an automatic safety copy). For PostgreSQL use
  `pg_dump --format=custom` / `pg_restore`.
* Rate limiting uses in-memory storage by default. Set `RATELIMIT_STORAGE_URI=redis://…` when running several workers.

## 7. Security notes

* Passwords use Argon2 with a policy (length, upper, lower, digit). Accounts lock after 5 failures for 15 minutes.
  MFA is available via TOTP (authenticator app) or SMS OTP. Sessions are revocable and listed by device.
* CSRF protection on every form. The API uses bearer keys (`apmc_<prefix>_<secret>`; only the SHA-256 is stored)
  with `read` / `write` / `device` scopes. Every API call is audited.
* **Raw Aadhaar and other government IDs are never stored.** Only a masked value plus an HMAC token are kept.
  Bank account numbers are Fernet-encrypted. Personal data never goes onto the ledger (hashes only).
* The audit trail is append-only (ORM guard plus database trigger) and hash-chained. Ledger entries are
  hash-chained and grouped into signed Merkle blocks. Both can be verified from the UI, the CLI and the API.
* Seals, inspection reports, contracts and reports are signed with Ed25519. Public seal key: `/verify/keys/seal.pem`.

## 8. Languages

English, Hindi and Marathi (Flask-Babel). Switch with the 🌐 menu or `?lang=hi|mr`, and set your preferred
language in your profile; notification templates are localized too. Refresh the catalogs after template changes:

```bash
python scripts/i18n.py refresh   # extract → update hi/mr → apply curated glossary → compile
python scripts/i18n.py stats
```

Compiled `.mo` files are committed. Curated translations live in `scripts/i18n_glossary.py`.

## 9. Testing

```bash
python -m pytest -q              # ~130 tests, under a minute
python -m pytest --cov=app/services --cov-report=term-missing
ruff check app tests
```

The suite builds one fully seeded database per session and copies it for every test. It covers:

* unit checks: validators, crypto, geo, fees, grading, anomaly model;
* tamper detection on the ledger and audit trail;
* lifecycle guards (dispatch blocked without payment, documents or seal scan; completion blocked by a discrepancy);
* auction rules (increment, reserve, anti-sniping, proxy bids, eligibility);
* payments (signature, idempotency, split, refund, reconciliation);
* logistics (capacity, expired documents, deviation, OTP rules, discrepancy → grievance → resolution);
* auth (lockout, TOTP, sessions, reset), every report code in every export format, the REST API;
* a full 18-step end-to-end workflow (`tests/test_e2e.py`).

## 10. Project layout

```
app/
  __init__.py  config.py  extensions.py  cli.py  seed.py
  models/        ~80 tables by domain
  services/      business logic (one per module) + lifecycle state machine
  integrations/  payment, messaging, kyc, blockchain, anomaly, gps, devices (simulated adapters)
  blueprints/    one package per module (auto-registered)
  api/v1/        REST API + OpenAPI spec
  reports/       pdf engine, report definitions, exporters
  jobs/          scheduler + job registry
  templates/ static/ translations/ utils/
migrations/      Alembic (initial schema + audit triggers)
tests/           pytest suite
scripts/         i18n tooling
docs/            specification, architecture, requirements traceability
```
