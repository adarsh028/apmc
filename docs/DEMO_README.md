# APMC e-Seal: End-to-End Client Demo Guide

> **Seal at Source · Sell Remotely · Regulate Digitally**

## 1. Overview and demo storyline

APMC e-Seal lets a farmer's produce be inspected, sealed digitally at source, sold online to verified buyers, paid through escrow, tracked in transit and settled automatically, with the APMC supervising every step.

**The problem it solves.** Today, buyers must travel to the yard to see and trust produce. Farmers wait days for payment, weights and grades are disputed, and regulators have little visibility into what moves where. The platform replaces that trust gap with a tamper-proof digital seal, escrowed payment and a complete audit trail.

**What is built.** All 25 modules of the specification, the 18-step transaction workflow and 20 report codes in 6 export formats, in English, Hindi and Marathi. External systems (bank, SMS, KYC, blockchain, GPS and devices) are simulated behind adapters, so real providers plug in without changing business logic.

**Suggested storyline for a 60–75 minute demo:**

1. Farmer registers produce at the farm (5 min)
2. APMC verifies, weighs, grades and seals it (10 min)
3. Buyers bid live in an online auction (10 min)
4. Sale, escrow payment and fees (8 min)
5. Transport, gate dispatch and GPS tracking (10 min)
6. Delivery proof and automatic settlement (7 min)
7. Governance: fraud, ledger, audit, compliance, grievances, reports (12 min)
8. Public verification, API, languages and administration (8 min)

## 2. Roles, logins and demo setup

The platform has 9 roles and 34 permissions, editable by the administrator. Every demo user has the password `Demo@1234`. Start the app with `flask init-db`, `flask seed` and `python run.py`, then open http://127.0.0.1:5000.

| Role | Username(s) | What they do in the demo |
| --- | --- | --- |
| Farmer | farmer (Marathi), farmer2 (Hindi), farmer3 (English) | Registers produce, accepts bids, receives payment statements |
| APMC Officer | officer, officer2 | Verifies lots, lists auctions, approves results, authorizes dispatch (officer2 acts as maker-checker) |
| Quality Inspector | inspector, inspector2 | Weighs, grades, signs reports, generates and attaches seals |
| Buyer / Trader | buyer, buyer2, buyer3 | Bids, pays into escrow, confirms delivery |
| Transporter | transporter | Confirms assignments (2 trucks, 2 drivers) |
| Driver | driver | Scans seal at pickup, shares live location |
| Accounts Officer | accounts | Settlements, payouts, reconciliation, refunds |
| Auditor | auditor | Read-only audit, ledger and report verification |
| System Administrator | admin | Users, roles, settings, API keys, backups, jobs, health |

The seed data leaves lots at every stage so any scene can be shown on its own: one completed and settled, one in a live auction, one sealed and ready to list, one paid and awaiting transport, one submitted and one draft.

**Tip for the room:** open two browsers (one per role) so the audience sees an action on one side and the live effect on the other. For phone scanning of QR codes, run with `HOST=0.0.0.0` and set `PLATFORM_BASE_URL` to the laptop's LAN address before seeding.

## 3. Demo walkthrough: the 18-step transaction, scene by scene

Each scene names who is logged in, what to click, what the client should notice, and the business value to state aloud. Every state change of the produce seal passes through one rule engine, so the guards shown below cannot be bypassed.

### Scene 1. Farmer registers produce

**Login:** farmer → My Produce Lots → Register produce → Submit.

- The farmer picks an approved farm and captures the GPS location; the lot is tied to a KYC-verified farmer record (farmer ID format FRM-APMC-nnnnnn).
- Government IDs are never stored: only a masked value plus an HMAC token. Bank account numbers are encrypted.
- Switch the language to Marathi with the globe menu to show the farmer's own view.

**Value:** no yard visit needed to start a sale; identity and source location are captured at the first step.

### Scene 2. APMC verifies and schedules inspection

**Login:** officer → Produce Lots → open lot → complete the verification checklist → Verify → Schedule inspection with inspector.

**Value:** the APMC authorizes every lot before it can be sold; the checklist is configurable by the market.

### Scene 3. Weighment, quality grading and report approval

**Login:** inspector → Inspections → Start; then officer2 for approval.

1. Enter gross and tare weights, or pick a weighbridge ticket from the device feed.
2. Enter quality readings (for example moisture and foreign matter); the grade is computed automatically from the commodity's grade specification.
3. Optionally request a lab test, then Submit & sign (Ed25519 digital signature).
4. Switch to officer2: approve the report. The maker and checker are always different people.
5. Show the appeal path: a farmer can request a re-test, and an officer decides.

**Value:** weight and grade become objective, signed records, removing the most common source of disputes.

### Scene 4. The digital seal is created

**Login:** inspector → lot → Generate seal → Print labels → Record attachment; then officer → seal → Verify → Activate.

- The seal carries a QR code, a unique UID, and optionally an RFID or NFC tag. Its content (commodity, grade, net quantity, report hash, location, time) is hashed with SHA-256 and signed by the APMC key.
- It contains no personal data.
- Try to activate a seal before recording physical attachment: the system refuses and lists the failed condition.

**Value:** the seal is the buyer's proof that the produce was inspected and is genuine. Anyone can later scan the QR to confirm it.

### Scene 5. Listing and live auction

**Login:** officer → seal → Create auction (opening price, reserve price, schedule); then buyer and buyer2 in two browsers.

- Both buyers bid live; updates stream in real time without refresh.
- Show a bid below the minimum increment being rejected, an auto-bid (proxy bid), and anti-sniping (a last-minute bid extends the auction).
- Only approved buyers with a valid licence and sufficient deposit or credit can bid.

**Value:** price discovery across many remote buyers, not just those present at the yard.

### Scene 6. Auction close, acceptance and sale order

**Login:** farmer accepts the winning bid; officer approves the result.

- Reserve price is enforced; the farmer and the APMC both get a say.
- A sale order, contract and fee calculation are created automatically. Default configuration is a 1.05% market fee and 0.05% supervision cess, with handling, weighing and per-km transport rates, all effective-dated and overridable per commodity (onion, for example, uses 0.8%).

**Value:** transparent, rule-based fees and no manual calculation.

### Scene 7. Payment into escrow

**Login:** buyer → Sale Orders → Pay (UPI, NEFT or RTGS).

- The simulated gateway page returns a signed webhook; the platform verifies the signature and ignores duplicates.
- Funds are held in escrow and the seal moves to *Payment Authorized*.

**Value:** the farmer is protected from non-payment and the buyer from non-delivery.

### Scene 8. Transport assignment

**Login:** officer → order → Assign transport; then transporter → Confirm.

- Only drivers and vehicles with valid licence, insurance, fitness and permit, and enough capacity, are offered.

**Value:** compliant logistics by design.

### Scene 9. Seal scan and gate dispatch

**Login:** driver or inspector → Scan Seal at pickup; officer → Gate Dispatch.

- The gate screen shows a live checklist: payment held, buyer licence valid, documents valid, capacity ok, seal scanned valid within 12 hours, gate pass valid, no critical fraud alert.
- Demonstrate a blocked dispatch (for example, skip the seal scan) so the client sees each failed condition listed, then turn it all green and click Authorize dispatch.

**Value:** the APMC controls what leaves the yard, with evidence.

### Scene 10. GPS tracking

**Login:** driver → trip page → Share live location; or run `flask simulate-trip SHP-...` (add `--deviate-at N` to force a deviation).

- Follow the truck on the map. A route deviation raises a fraud alert and notifies stakeholders.

**Value:** live visibility for buyer, farmer and regulator.

### Scene 11. Delivery with proof

**Login:** buyer → shipment → Scan seal at destination.

- An OTP is sent by SMS (shown in the console in the demo). Enter the OTP, delivered quantity, signature and a photo.
- Show the discrepancy case: a short delivery blocks settlement and opens a grievance.

**Value:** delivery is verified by the seal, the OTP and the receiver's signature together.

### Scene 12. Automatic settlement

**Login:** farmer → My Statements; accounts → Settlements.

- Escrow is released automatically to the farmer, the APMC (fees) and the transporter, and the seal becomes **COMPLETED**.
- The farmer downloads a Payment Statement PDF.
- Accounts can show reconciliation and a partial refund.

**Value:** the farmer is paid without chasing anyone; the audit trail closes the loop.

### Scene 13. Governance and oversight

**Login:** officer, auditor.

| Capability | What to show |
| --- | --- |
| Fraud and anomaly detection | Alerts with risk scores from versioned rules and statistics (price outliers, bid velocity, route deviation, repeated scan failures) |
| Blockchain ledger | Every transition is a hash-chained entry in a signed Merkle block; click Verify to prove integrity |
| Audit trail | Append-only and hash-chained, enforced by a database trigger; filter by user, object or action |
| Compliance | Configurable rules and checklists with automatic scans for expiring licences and documents |
| Grievances and disputes | Raise, assign, resolve, close and appeal, with SLA breach tracking |
| Notifications | In-app, SMS, email and push in the user's language, with retries |
| Document management | Versioned documents with expiry tracking |

**Value:** regulation is built into the workflow, not added afterwards.

## 4. Reports, public verification, API and languages

### Reports

**Login:** officer or auditor → Reports.

The platform generates 20 report types, each with a controlled lifecycle (Draft → Under review → Verified → Approved → Final) and export to PDF, XLSX, CSV, JSON and HTML. Final PDFs carry a QR code anyone can scan to confirm the report is genuine, without exposing its data.

| Group | Reports |
| --- | --- |
| People | Farmer registration, Buyer registration, Driver and transporter |
| Produce and seal | Produce lot, Quality inspection, Digital seal, Seal lifecycle (per seal) |
| Market | Auction, Sale transaction |
| Money | Payment and settlement, Farmer payment statement |
| Logistics | Transport and dispatch, In-transit, Delivery |
| Governance | Fraud alert, Grievance, Compliance, Audit trail |
| Management | Daily market summary, Monthly MIS |

Demo: generate the Seal Lifecycle report for the completed lot, move it to Final, export the PDF, and scan its QR.

### Dashboards

Each role lands on its own dashboard: farmers see lots and payments, buyers see auctions and orders, officers see queues and alerts, and administrators see system health.

### Public seal verification

**No login needed:** open the seal's QR link (`/verify/<seal-id>`) on a phone.

- It shows whether the seal is authentic, its current status and the chain of custody, and no personal data.
- The public key for independent signature checking is published at `/verify/keys/seal.pem`.

**Value:** buyers, truck drivers, gate staff and even the final retailer can check authenticity in seconds.

### REST API

- Browse the interactive documentation at `/api/docs` (Swagger UI); the OpenAPI 3 file is at `/api/v1/openapi.json`.
- Access uses API keys with `read`, `write` and `device` scopes, per-key rate limits, and every call audited. Admin creates keys under System Administration.
- Device endpoints accept signed payloads from weighbridges and RFID/NFC readers; GPS points can be posted per shipment.

**Value:** the APMC can connect existing weighbridges, tag readers and partner systems.

### Languages

English, Hindi and Marathi across screens, notifications and documents. Switch with the globe menu or `?lang=hi|mr`; each user also has a preferred language in their profile.

## 5. Administration, security, integrations and what is simulated

### System administration

**Login:** admin.

- Users, roles and the editable permission matrix; market settings, yards, gates, warehouses, fee configuration and approval rules (APMC Administration).
- API keys, background jobs (auction closing, fraud sweep, reconciliation, expiry checks, nightly backup), integration health and backups with restore.

### Security and data protection

| Area | Control |
| --- | --- |
| Sign-in | Argon2 passwords with policy, lockout after 5 failures for 15 minutes, TOTP or SMS multi-factor, revocable sessions listed by device |
| Personal data | Government IDs never stored (mask plus HMAC token); bank accounts encrypted; only hashes go on the ledger |
| Integrity | Append-only, hash-chained audit trail enforced by a database trigger; signed, Merkle-rooted ledger blocks; Ed25519 signatures on seals, inspection reports, contracts and reports |
| Web and API | CSRF protection, bearer API keys stored only as SHA-256, rate limiting, every API call audited |

### Real versus simulated

The business logic, workflows, rules, reports and UI are fully built and running. Only external systems are simulated, each behind an adapter, so going live means implementing one interface per provider and changing one setting.

| Integration | In this demo | Production option |
| --- | --- | --- |
| Payment gateway and bank | Simulated gateway with signed webhooks, escrow, payouts, refunds | Bank or gateway such as Razorpay |
| SMS, email, push | Printed to console and logged | Real SMS and email providers |
| KYC (UIDAI, GSTN, DigiLocker and others) | Real format and checksum checks against a local registry | Government KYC APIs |
| Blockchain | In-database permissioned ledger | External ledger network |
| AI anomaly model | Versioned rules plus statistics | Trained ML model |
| GPS, RFID/NFC, weighbridge | Browser location, trip simulator, signed device payloads | Physical devices via the API |

### Deployment

Runs on SQLite for the demo and PostgreSQL in production behind HTTPS, with migrations, scheduled jobs, backups and an installable mobile-friendly interface. About 143 automated tests, including a full end-to-end run of the transaction workflow, pass before each release.

## 6. Likely client questions and next steps

| Question | Answer |
| --- | --- |
| Can a seal be forged or reused? | Each seal is signed by the APMC key and bound to its lot, quantity and inspection hash; any change fails verification on the public page. Revoked seals are reissued, not edited. |
| What if payment fails or a buyer defaults? | Dispatch is blocked until escrow is held; unpaid orders expire automatically and refunds (full or partial) are supported. |
| What if delivered quantity differs? | Settlement is blocked, a grievance opens, and it resolves through the dispute process before funds are released. |
| Can we change fees and rules? | Yes. Fees are effective-dated and per commodity; approval rules, checklists, grade specs and compliance rules are configurable by admin. |
| Is farmer data safe? | Government IDs are never stored, bank numbers are encrypted, and the ledger holds hashes only. |
| Does it work for low-literacy users? | English, Hindi and Marathi, with a mobile-friendly installable interface. More languages can be added through the translation catalogs. |
| How do we go live? | Select real providers for payment, SMS, KYC and devices, move to PostgreSQL, and configure the market's masters and users. |

### Proposed next steps

- [ ] Client confirms the providers to integrate first (payment, SMS, KYC)
- [ ] Workshop to review fee rules, grade specifications and approval rules per commodity
- [ ] User acceptance testing with real officers, inspectors and a pilot group of farmers and buyers
- [ ] Pilot at one yard, then scale to other markets
