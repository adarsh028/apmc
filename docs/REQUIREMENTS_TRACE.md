# Requirements Traceability

This maps every requirement in *final Online APMC-Based Farmer Product Seal & Transaction System.docx* to its
implementation and tests.

* Paths are relative to `app/`.
* UI endpoints are written `blueprint.endpoint`; API endpoints are under `/api/v1`.
* Tests are in `tests/` (`U` = test_units, `L` = test_lifecycle, `M` = test_market, `G` = test_logistics_governance,
  `A` = test_auth, `R` = test_reports, `API` = test_api, `E2E` = test_e2e).
* **SIM** marks an external integration that is simulated behind an adapter (see README §5).

## A. Proposal sections

| Spec | Requirement | Implementation | Test |
|---|---|---|---|
| §6 | Register produce via mobile app, web portal, APMC service centre or authorised representative | `lots.new` (PWA, responsive); staff with `lot.register` can register on a farmer's behalf; `POST /api/v1/lots` | API `test_farmer_creates_lot` |
| §6 | Inspector visits or digitally verifies the source location | `apmc.index` inspection scheduling (PHYSICAL/REMOTE), `produce_service.schedule_inspection` | E2E |
| §6 | Physical QR/UID label attached; digital record stored centrally | `seals.labels`, `seals.labels_pdf`, `seal_service.attach` | L `test_activation_requires_attachment_and_permission` |
| §6 | Buyers view commodity, quantity, grade, location, images, inspection report, reserve/conditions | `auctions.detail`, `auctions.index`; the reserve price is never exposed to buyers (`auction_service.snapshot`) | M `test_bid_rules_min_increment_and_highest` |
| §7.1 | Produce registration fields (commodity, variety, quantity, harvest date, source, expected sale date, APMC, photos/documents) | `ProduceLot` model, `produce_service.create_lot`, `lots.photo` | E2E |
| §7.2 | APMC verifies identity, UID, land/source, ownership, storage, buyer rules, regulatory requirements | `produce_service.VERIFICATION_CHECKLIST` + `verify_lot` (all 7 items mandatory; checks verified KYC & authorised source) | E2E |
| §7.3 | Gross/net quantity, grade, moisture, commodity parameters, packaging, storage, date/time, geotag, photos | `Inspection`, `InspectionReading`, `quality_service.record`, `quality.inspection` | U `test_compute_grade`, E2E |
| §7.4 | Seal ID, lot ID, QR/UID, farmer ID, APMC ID, commodity & grade, quantity, location, timestamp, cryptographic hash, digital signature, seal status | `seal_service.build_payload/generate` (SHA-256 + Ed25519) | L `test_seal_integrity_tamper` |
| §7.5 | Any opening/transfer/repacking recorded and authorized | `seal_service.record_repack` (APMC permission), `seals.repack` | — |
| §8 | Buyer: search, view, bid/offer, compare locations, deposit, accept fees, sale order & invoice, transporter selection, tracking, delivery confirmation/discrepancy | `auctions.index` (filters), `auctions.bid/proxy`, buyer deposit ledger (`buyers.deposit`), `orders.detail` (fees, contract, invoices), `shipments.assign` (buyer may choose), `shipments.track_json`, `shipments.delivery_complete` | M, G |
| §9 | APMC responsibilities (15) | approvals: `farmers.set_status`, `buyers.set_status`, `farmers.decide_source`, `apmc.assign_staff`, `quality.approve`, `seals.transition`, `auctions.apmc_decide`, `apmc.index` fees, `payments.*`, `shipments.authorize`, `grievances.action`, `audit.index`, `compliance.*`, `fraud.suspend_seal/suspend_buyer` | L, M, G |
| §9 | "System will not allow critical lifecycle stages to proceed without APMC approval" | `lifecycle.GUARDS` + `REQUIRED_PERMISSION` | L |
| §11 | 18-step transaction workflow | see section D | E2E `test_full_workflow` |
| §12 | Unique features | see section E | — |
| §14 | Technology architecture | see section H | — |

## B. Module structure — function-by-function

### 1. Identity & Access Management
| Function | Implementation | Test |
|---|---|---|
| User registration & login | `auth_service.register/authenticate`, `auth.register`, `auth.login`; staff via `admin.create_user` | A `test_self_registration_roles`, `test_login_logout_and_dashboard` |
| Password encryption & reset | Argon2 (`auth_service.hash_password`), policy `validate_password`, `request_reset`/`reset_password` (signed, single-use), `auth.forgot/reset`, `admin_service.admin_reset_password` | A `test_password_policy`, `test_password_reset_token` |
| OTP & multi-factor authentication | TOTP (`pyotp`) + SMS OTP (`issue_otp/verify_otp`), `auth.mfa`, `auth.security` | A `test_totp_mfa_flow` |
| Role-based access control | 9 roles, 34 permissions (`utils/permissions.py`), editable matrix `admin.save_permissions`, `User.can` | A `test_rbac_permissions` |
| Session & device management | `UserSession` checked on every request, `auth.sessions` (revoke one/all) | A `test_session_revocation` |
| Account locking & activation | lockout (`security.*` settings), `auth_service.unlock/set_active`, `admin.update_user` | A `test_lockout_after_failures` |
| User activity logging | `audit_service.log` (AUTH/SECURITY categories) | U `test_audit_append_only` |
| Roles: Farmer, Buyer/Trader, Transporter, Driver, APMC Officer, Quality Inspector, Accounts Officer, Auditor, System Administrator | `Role` class + role dashboards (`dashboard.index`) | A `test_every_role_dashboard_renders` |

### 2. Government UID & KYC Verification
| Function | Implementation | Test |
|---|---|---|
| Government UID type selection | `KycIdType` (AADHAAR, PAN, GSTIN, DL, VOTER, FARMER_ID, RC), `kyc_service.ALLOWED` per subject | U |
| Aadhaar masked-value/token storage | `mask_value`, `uid_token` (HMAC-SHA256); raw IDs never stored | U `test_kyc_service_stores_only_mask` |
| PAN, GSTIN, DL, voter-ID verification | `integrations/kyc/simulated.py` (format, Verhoeff, GSTIN check digit, registry name match) **SIM** | U `test_format_validation`, `test_gstin_check_digit` |
| Farmer registration-ID verification | `FARMER_ID` type (AgriStack registry, **SIM**) | U |
| DigiLocker or offline KYC | `method` = DIGILOCKER / OFFLINE_XML (**SIM**) | — |
| Identity expiry & renewal monitoring | `kyc_service.expire_and_remind` (job `document_expiry`), `kyc.run_expiry` | G `test_jobs_run` |
| Verification history | `kyc_service.history`, `is_current` flag, `kyc.index`, `kyc.review` (manual review) | — |
| Consent-record management | `ConsentRecord` created on every verification; consent mandatory | U |
| Duplicate identity prevention | token uniqueness check across subjects | U `test_kyc_duplicate_identity_rejected` |

### 3. Farmer Management
| Function | Implementation |
|---|---|
| Registration, Farmer ID generation | `party_service.create_farmer`, `FRM-<APMC>-nnnnnn`; `farmers.new` (staff-assisted), `auth.onboarding` |
| APMC-wise approval | `party_service.set_party_status` (requires verified KYC + bank) → APMC registration number; `farmers.set_status` |
| Personal & contact details | `Farmer` model, `auth.onboarding`, `farmers.detail` |
| Landholding information | `Landholding`, `farmers.add_landholding`, `farmers.verify_landholding` (survey-number uniqueness) |
| Crop & seasonal details | `CropRecord`, `farmers.add_crop` (area ≤ landholding) |
| Bank-account verification | penny-drop via gateway adapter (**SIM**), Fernet-encrypted, `farmers.add_bank`, `auth.onboarding_bank` |
| Document upload | `documents.upload` (owner_type=farmer) |
| Farmer grading & status | `farmer_grade` A/B/C (`farmers.set_grade`), status workflow |
| Support & grievance requests | `grievances.new` |

### 4. Buyer & Trader Management
| Function | Implementation |
|---|---|
| Registration; individual or organization profile | `party_service.create_buyer` (`buyer_type`, `entity_type`), onboarding |
| Government UID & KYC; PAN & GSTIN | `kyc_service.verify` (PAN/GSTIN/Aadhaar), `buyers.verify_kyc` |
| APMC trader-licence verification & validity monitoring | `licence_no/valid_from/valid_to`, `Buyer.licence_valid`, `buyers.licence`; compliance rule `_buyer_licence`; bidding eligibility check |
| Bank-account registration | `party_service.add_bank_account('buyer', …)` |
| Credit-limit management | `party_service.set_credit_limit`, `BuyerLedgerEntry`, `buyers.credit`, deposit block/unblock/forfeit |
| Approval, suspension, blacklisting | `set_party_status` (BLACKLISTED), `buyers.set_status`, `fraud.suspend_buyer` |
| Purchase & transaction history | `buyers.detail`, `sale_service.visible_orders_query` |

### 5. Transporter & Driver Management
| Function | Implementation |
|---|---|
| Transporter registration | `party_service.create_transporter`, onboarding |
| Driver registration & UID verification | `party_service.add_driver`, `transporters.driver_kyc` |
| Driving-licence validation | DL format check, validity date, `transporters.driver_licence`; assignment and dispatch guards |
| Vehicle registration | `party_service.add_vehicle` (RC format, capacity) |
| Insurance & fitness validation; transport permit | `Vehicle.document_issues`, `transporters.vehicle_documents` |
| Vehicle capacity management | `capacity_kg`; `shipment_service.validate_assignment` |
| Driver & vehicle availability | `available`, `AvailabilitySlot`, `transporters.availability`, `transporters.driver_status` |
| Transporter approval by APMC | `transporters.set_status`, `vehicle_status` |
| Assignment & performance history | `trips_completed/on_time_trips/rating` (updated on delivery), `transporters.detail` |

### 6. APMC Administration
| Function | Implementation |
|---|---|
| APMC registration | `apmc.create_apmc`, `apmc.profile` |
| Market-yard, gate & warehouse management | `apmc.add_yard/add_gate/add_warehouse` |
| Department & officer management; user-role assignment | `apmc.add_department/set_head/assign_staff`, `admin.create_user` |
| Commodity-wise market settings | `MarketSetting` (increment, duration, anti-snipe, acceptance window, tolerance, deposit %), `apmc.save_market` |
| Fee & statutory-charge configuration | `FeeConfig` (effective-dated, per commodity), `apmc.add_fee`; `fee_service` |
| Approval workflow | `ApprovalRule`, `apmc.save_rule`; settings `workflow.*` |
| Inspection scheduling | `InspectionSchedule`, `lots.schedule`, `apmc.cancel_inspection` (inspector clash detection) |
| Compliance & licence management | `compliance.*` (module 21) |

### 7. Commodity & Produce Management
| Function | Implementation |
|---|---|
| Commodity master; variety & grade master | `commodities.save/add_variety/add_grade/add_parameter/save_matrix` |
| Produce-lot registration; lot-number generation | `produce_service.create_lot`, `LOT-<APMC>-<yy>-nnnnnn` |
| Harvest & arrival information | `harvest_date`, `expected_arrival_date`, `actual_arrival_date` |
| Quantity & packaging details | `declared_qty`, `unit`, `bags_count`, `packaging_type` |
| Source landholding linkage | `landholding_id`, `source_location_id`, geotag |
| Produce images & certificates | `lots.photo/photos`, documents |
| Lot status management | `LotStatus`, `LotStatusHistory`, kept in sync with the seal by `lifecycle.LOT_STATUS_FOR` |
| Lot rejection & resubmission | `produce_service.reject_lot`, `submit_lot` (resubmission counter), `lots.reject/submit/withdraw` |

### 8. Weighment & Quality Inspection
| Function | Implementation |
|---|---|
| Gross, tare & net weight entry | `quality_service.record` |
| Weighbridge integration | `quality_service.ingest_weighbridge`, `POST /api/v1/devices/weighbridge` (HMAC-signed), `quality.weighbridge` simulator (**SIM**) |
| Quality-parameter configuration | `QualityParameter`, `GradeSpec` (commodity masters) |
| Moisture & impurity testing; variety & grade verification | readings + `compute_grade`, `variety_verified`, grade override with reason |
| Laboratory test requests | `LabTest`, `quality.lab_request/lab_action` |
| Inspection report generation | `quality.inspection_pdf` (`document_pdfs.inspection_pdf`), report QIR |
| Quality certificate generation | `certificate_no` on approval, PDF |
| Re-test & appeal process | `QualityAppeal`, `quality.appeal/decide_appeal` |
| Inspector digital approval | Ed25519 signature on submit (`quality_service.submit`); maker-checker approval (`quality.approve/send_back`) |

### 9. Digital Produce Seal Management
| Function | Implementation | Test |
|---|---|---|
| Unique Seal ID generation | `SEAL-<APMC>-nnnnnnn` + human UID code | L |
| QR, UID, RFID or NFC encoding | `encoding`, `tag_id` (normalised, unique), QR PNG (`render_qr`) | L `test_rfid_seal_requires_unique_tag` |
| Cryptographic hash generation; digital-signature creation | SHA-256 of canonical payload; Ed25519 | L `test_seal_integrity_tamper` |
| Seal printing & attachment | `seals.labels`, `seals.labels_pdf`, `seals.attach` | L |
| Seal activation & validation | `lifecycle` VERIFIED/ACTIVE guards; `seal_service.scan`; public `/verify/<seal>` | A `test_public_pages` |
| Seal status lifecycle | `lifecycle.TRANSITIONS` — Generated → Verified → Active → Listed → (Auctioned) → Sold → Payment Authorized → Dispatched → In Transit → Delivered → Completed | E2E |
| Duplicate-seal detection | `fraud_service.on_seal_scan` (+ auto-suspend) | L `test_duplicate_scan_fraud_auto_suspends` |
| Seal cancellation & reissue | REVOKED + `seal_service.reissue` (version, previous_seal link) | L `test_suspend_reinstate_revoke_reissue` |
| Seal scan-history maintenance | `SealScan`, `seals.detail`, report DSR/SLR | R |

### 10. Auction & Online Bidding
| Function | Implementation | Test |
|---|---|---|
| Auction creation; reserve-price configuration; scheduling | `auction_service.create` (reserve ≥ opening, ≥ MSP, min duration), `auctions.new` | M |
| Verified-lot listing | only ACTIVE seals; seal → LISTED | M |
| Buyer eligibility validation | `check_buyer_eligibility` (approved, licence, KYC, deposit %, credit limit) | M `test_seller_cannot_bid_and_ineligible_buyers` |
| Real-time bidding | `auctions.stream` (Server-Sent Events) + `auctions.state` polling | — |
| Minimum bid-increment validation | `min_next_bid` | M `test_bid_rules_min_increment_and_highest` |
| Automatic bid option | `ProxyBid`, `set_proxy`, `_run_proxies` | M `test_proxy_bidding` |
| Bid-history recording | `Bid`, report AUR annexure | R |
| Winning-bid selection | `close()` (highest ≥ reserve), anti-sniping extension | M `test_reserve_not_met_no_sale`, `test_anti_sniping_extension` |
| Farmer acceptance | `farmer_decide` (deadline; auto-reject on expiry) | M `test_farmer_reject_returns_seal_active`, `test_farmer_deadline_expiry` |
| APMC approval | `apmc_decide` | M `test_apmc_rejects_result` |
| Auction cancellation or reopening | `cancel`, `reopen` | M `test_no_bids_no_sale_and_reopen` |
| Direct purchase / offer (doc §8) | `mode=DIRECT`, `select_offer` | — |

### 11. Transaction & Sale Management
| Function | Implementation |
|---|---|
| Sale-order generation; farmer–buyer & lot linkage | `sale_service.create_from_auction` |
| Contract generation | `_generate_contract` (hash + Ed25519, ledger anchor), `orders.contract_pdf` |
| Accepted-price recording | `unit_price` from the winning bid |
| Market-fee & statutory deduction calculation | `fee_service.compute` |
| Invoice & receipt generation | `issue_invoices` (tax invoice, farmer bill, fee receipt), `orders.invoice_pdf`, `payments.receipt_pdf` |
| Transaction status tracking | `SaleStatusHistory`, `orders.detail` timeline |
| Transaction cancellation & amendment | `cancel` (refund + relist), `request_amendment/decide_amendment` (`orders.amend/decide_amendment/cancel`) |
| Historical rate snapshot | `fee_snapshot` JSON on the order |

Tests: M `test_sale_order_fees_contract_and_buyer_block`, `test_amendment_quantity`, `test_cancel_paid_order_refunds_and_relists`; U `test_fee_compute`, `test_fee_config_effective_dating`.

### 12. Payment & Settlement
| Function | Implementation | Test |
|---|---|---|
| Payment request generation; gateway integration; UPI/NEFT/RTGS | `payment_service.initiate`, `payments.pay`, `payments.gateway` (**SIM**) | M |
| Escrow / payment-hold | escrow HELD/RELEASED/REFUNDED/PARTIAL | M |
| Payment verification | HMAC-signed webhooks, idempotent (`handle_webhook`, `/payments/webhook`, `/api/v1/payments/webhook`) | M `test_payment_webhook_signature_and_idempotency`, API |
| Payment reconciliation | `reconcile` (job + `payments.reconcile`) | M `test_reconciliation` |
| Farmer payout; APMC fee settlement; transporter payment | `build_settlements/pay_settlement/settle_order` | M `test_settlement_split_sums_to_escrow` |
| Refund management | `refund` (full/partial), `payments.refund` | M `test_partial_refund_limits` |
| Failed-payment handling | FAILED → retry with attempt count; settlement retries job | M `test_payment_failure_and_retry` |
| Digital receipt generation | `payments.receipt_pdf` | — |
| "Dispatch blocked until payment authorization" | dispatch guard | L `test_dispatch_blocked_without_payment` |

### 13. Transport Assignment
| Function | Implementation |
|---|---|
| Transporter, driver & vehicle selection | `shipment_service.eligible_options/assign`, `shipments.assign` |
| Licence & document validation; capacity validation | `validate_assignment` (+ expired-document fraud signal) |
| Route planning | `route_waypoints`, distance; Leaflet map on `shipments.detail` |
| Dispatch scheduling | `planned_dispatch_at`, `expected_delivery_at` |
| Gate-pass generation | `gate_pass_no/token/valid_until`, `shipments.gate_pass_pdf` |
| Shipment creation; produce-lot & Seal ID linkage | `Shipment` (lot_id, seal_id) |
| Assignment confirmation | `confirm/decline` |

Tests: G `test_assignment_validation`, `test_buyer_cannot_assign_others_order`.

### 14. Dispatch & Gate Verification
| Function | Implementation |
|---|---|
| Digital-seal scanning; lot & buyer verification; payment-status; driver & vehicle validation | `pickup_scan` + `lifecycle.dispatch_checks` (checklist on `shipments.gate`) |
| Gate-out timestamp & location capture | `dispatched_at`, `dispatch_lat/lng`, `gate_id` |
| Dispatch authorization | `authorize_dispatch` (`dispatch.authorize`) |
| Gate-pass verification | gate pass number check |
| Mismatch alert generation; unauthorized-dispatch prevention | blocked attempts → `SEAL_MISMATCH` alert + audit `dispatch_blocked` |

Tests: L `test_dispatch_blocked_without_seal_scan_and_with_expired_docs`, `test_dispatch_blocked_wrong_gate_pass_and_wrong_seal`.

### 15. GPS Tracking & Logistics
| Function | Implementation |
|---|---|
| GPS-based vehicle tracking; live route monitoring | `add_point` (browser geolocation, device API, simulator **SIM**), `shipments.post_point/track_json`, `/api/v1/shipments/<no>/points|track` |
| Checkpoint scans; seal revalidation | `shipment_service.checkpoint`, `shipments.checkpoint` |
| Expected delivery-time calculation | `eta_at` from remaining distance & speed |
| Route-deviation alerts | corridor distance → `ROUTE_DEVIATION` alert + notification |
| Delay detection | `check_delay`, job `shipment_delays` |
| Driver status update | `driver_status`, `shipments.driver_status` |
| Shipment-event history | `ShipmentEvent`, report ITR annexure |
| Transport performance evaluation | on-time %, rating, analytics chart |

Tests: G `test_tracking_eta_and_route_deviation`, `test_checkpoint_and_delay`, `test_tracking_rejected_before_dispatch`; API `test_device_scan_and_tracking`.

### 16. Delivery & Proof-of-Delivery
| Function | Implementation |
|---|---|
| Destination seal scanning; buyer & receiver verification | `start_delivery` (scan bound to the shipment), `shipments.delivery_scan` |
| Quantity & quality confirmation | `complete_delivery` (tolerance check) |
| OTP-based delivery verification | hashed OTP, expiry, 5 attempts, re-issue |
| Receiver digital signature; delivery photograph | signature canvas (`signature_path`), photo document |
| Location & timestamp capture; electronic POD | `Delivery.lat/lng/delivered_at`, `pod_hash` (ledger anchor), `shipments.pod_pdf` |
| Delivery discrepancy recording | `record_discrepancy` → grievance + settlement hold; `resolve_discrepancy` (`shipments.resolve`) |
| Shipment closure | DELIVERED → CLOSED after settlement |

Tests: G `test_delivery_otp_rules`, `test_delivery_wrong_seal_no_otp`, `test_discrepancy_grievance_hold_resolve_settle`; L `test_completed_blocked_with_open_discrepancy`.

### 17. AI-Based Fraud & Anomaly Detection
| Function | Implementation |
|---|---|
| Duplicate seal; suspicious bidding; unusual price pattern; multiple-login; route deviation; abnormal payment; unauthorized data change | `fraud_service.on_*` hooks + `sweep` using `RuleBasedAnomalyModel` (**SIM** for ML) |
| Risk scoring | `RiskScore` (combined), alert `risk_score`/`severity` |
| Fraud-alert generation | `raise_alert` (dedupe, notify officers, auto-suspend) |
| Human-review workflow | `review` (`fraud.review`), `fraud.suspend_seal/suspend_buyer`, `fraud.sweep` |
| Model-version & decision tracking | `model_version`, `decision`, `decision_notes`, `action_taken` |

Tests: U `test_anomaly_model_scores`; L duplicate scan; G route deviation.

### 18. Blockchain & Tamper-Evident Audit
| Function | Implementation |
|---|---|
| Seal-event, auction-result, payment, dispatch, delivery-proof, settlement anchoring | `ledger_service.anchor` from lifecycle, auction, payment, shipment and settlement services |
| Blockchain transaction-reference storage | `tx_ref` on entries, `Seal.ledger_ref`, `SealEvent.ledger_entry_id` |
| Ledger verification | `verify()` (hash chain, Merkle roots, block signatures), `ledger.verify`, `flask verify-ledger`, `GET /api/v1/ledger/verify` |
| Chain-of-custody validation | `ledger.entity`, `ledger_service.verify_seal_event`, public `/verify/<seal>` |
| Immutable audit-history generation | `ledger.index/block`, report SLR |
| No personal data on chain | payloads hashed; only identifiers and hashes |

Tests: U `test_ledger_tamper_detection`, `test_ledger_blocks_signed`, `test_merkle_root`. Implementation is a permissioned in-database ledger (**SIM** for a blockchain network).

### 19. Notification & Communication
| Function | Implementation |
|---|---|
| SMS, email, mobile push, in-app alerts | `notification_service.notify` with channel adapters (**SIM**) |
| Auction-start, winning-bid, payment-status, dispatch & delivery alerts, document expiry, fraud & compliance alerts | events listed in `DEFAULT_TEMPLATES` |
| Notification delivery tracking | `Notification.status/attempts/provider_ref`, `retry_failed` job, `notifications.retry` |
| Templates & language | `NotificationTemplate` (hi/mr seeded), `notifications.templates`; user preferences `notifications.preferences` |

Test: G `test_notifications_created_and_channels`.

### 20. Grievance & Dispute Management
| Function | Implementation |
|---|---|
| Complaint registration & classification | `grievance_service.file` (9 categories, priority, SLA), `grievances.new` |
| Quality/quantity, payment, transport & delivery disputes | categories; automatic creation from delivery discrepancies |
| Supporting-document upload | `grievances.evidence` (documents) |
| Officer assignment; investigation notes; hearing & decision records | `assign`, `add_note`, `schedule_hearing`, `decide` (`grievances.action`) |
| Resolution & closure; appeal management | `close`, `appeal`, `decide_appeal` |
| Grievance analytics | `grievance_service.analytics`, report GRR, MIS §11 |

Tests: G `test_grievance_workflow_and_sla`, `test_discrepancy_grievance_hold_resolve_settle`.

### 21. Compliance & Regulatory
| Function | Implementation |
|---|---|
| Rule & checklist configuration | `ComplianceRule` (`compliance.new_rule/update_rule`), `compliance_service.DEFAULT_RULES` |
| Farmer & trader licence validation; market-fee compliance; permit-expiry monitoring | automated checks `_buyer_licence`, `_buyer_kyc`, `_driver_dl`, `_vehicle_docs`, `_farmer_bank`, `_fee_collected`, `_seal_integrity`, `_dispatch_without_payment`, `_maker_checker`, `_settlement_delay` (`run_automated_checks`, job `compliance_scan`) |
| Inspection records; regulatory audit | `plan_audit/execute_audit/complete_audit`, `compliance.audit_pdf` |
| Violation detection; show-cause & corrective actions | `ComplianceCheck` FAIL → `issue_notice/respond_notice/act_on_notice` |
| Compliance reports; APMC authority approvals | report CRR; `ApprovalRule` |

### 22. Reports, Dashboard & Analytics
| Function | Implementation | Test |
|---|---|---|
| All report types listed (farmer registration … APMC revenue) | `reports/definitions.py` (20 codes; APMC revenue in MIS §13 and STR/PSR totals) | R `test_generate_and_export_every_report` |
| Export to PDF, Excel and CSV (+ JSON, HTML, QR-PDF) | `reports/exporters.py`, `reports.export` | R |
| Dashboards | `dashboard.index` (role-specific), `reports.analytics` (Chart.js) | A |

### 23. Document Management
| Function | Implementation |
|---|---|
| Document upload; categorization | `document_service.upload`, `documents.upload` |
| Secure object-storage reference | `storage()` backend abstraction (`storage_backend/storage_ref`) |
| File checksum generation | SHA-256, `integrity_ok` |
| Document verification | `verify` (`documents.verify`) |
| Expiry-date management | `expires_on`, `expiry_reminders` (job) |
| Version control | `new_version` (root_id, is_latest) |
| Access permission | `DocumentAccess`, `grant_access/revoke_access`, `can_view` |
| Digital signature verification | `sign_document/check_signature` (`documents.sign`) |
| Archive & retention management | `set_archived`, `apply_retention` |

### 24. Audit & Logging
| Function | Implementation |
|---|---|
| Login/logout, record-creation, approval/rejection, seal-event, payment, API-call, security-event, data-access logs | `audit_service.log` categories AUTH / RECORD / APPROVAL / SEAL / PAYMENT / API / SECURITY / DATA_ACCESS / SYSTEM |
| Old & new value hashes | `old_value_hash/new_value_hash` + changed field names |
| Immutable audit reporting | append-only (ORM guard + DB trigger), hash chain, `audit.index/detail/export`, report ATR |

Tests: U `test_audit_append_only`, `test_audit_chain_detects_tamper`; API `test_api_key_lifecycle_and_audit`.

### 25. System Administration
| Function | Implementation |
|---|---|
| User & role management | `admin.create_user/update_user`, `admin.save_permissions` |
| Master-data configuration | commodity masters, APMC settings |
| Workflow configuration; system-setting management | `settings_service` (typed), `admin.save_settings`, `ApprovalRule` |
| API-key management | `admin.create_key/revoke_key` (`admin_service`), `apikey_service`, `POST /api/v1/keys` |
| Backup & recovery | `backup_service.create_backup/restore_backup` (SQLite online backup, safety copy), `admin.create_backup/restore_backup`, `flask backup` |
| Database migration | Alembic (`migrations/`), `admin_service.migration_status` |
| Scheduled jobs | `jobs/registry.py`, `admin.run_now`, `flask run-jobs` |
| Integration & health monitoring; system-version management | `admin_service.integration_health/system_health/version_info`, `IntegrationLog`, `/api/v1/health` |

Tests: G `test_jobs_run`, `test_backup_create_and_verify`; U `test_settings_typing`.

## C. Recommended Flask project structure
Followed, with these mappings: `app/blueprints/<module>` stands in for `app/<module>`, `app/models` for
`database/models`, and `app/services` for `services/`; `seal_service`, `auction_service`, `payment_service`,
`tracking` (in `shipment_service`), `blockchain` (`ledger_service`) and `notification_service` are present.
`migrations/`, `tests/`, `uploads/`, `logs/`, `requirements.txt`, `.env(.example)`, `run.py` and `README.md`
are also present.

## D. Proposed transaction workflow (§11) — tested end to end in `tests/test_e2e.py`

| # | Step | Implementation |
|---|---|---|
| 1 | Farmer Registration | `auth_service.register`, `party_service.create_farmer` |
| 2 | Government UID & APMC Verification | `kyc_service.verify`, `party_service.set_party_status` |
| 3 | Produce Registration at Source | `produce_service.create_lot/verify_lot/schedule_inspection` |
| 4 | Inspection & Weighing | `quality_service.ingest_weighbridge/start_inspection/record` |
| 5 | Quality Grading | `compute_grade`, lab test, `submit/approve` |
| 6 | Digital Seal Generation | `seal_service.generate/attach`, VERIFIED, ACTIVE |
| 7 | Online Listing | `auction_service.create` → LISTED |
| 8 | Remote Buyer Bidding/Purchase | `place_bid`, `set_proxy`, `close` → AUCTIONED |
| 9 | Farmer Acceptance | `farmer_decide` (+ `apmc_decide`) |
| 10 | Sale Order Generation | `sale_service.create_from_auction` → SOLD |
| 11 | Buyer Payment Authorization | `payment_service.initiate/handle_webhook` → PAYMENT_AUTHORIZED |
| 12 | Transport Assignment | `shipment_service.assign/confirm` |
| 13 | Source Pickup Verification | `pickup_scan` |
| 14 | Dispatch | `authorize_dispatch` → DISPATCHED |
| 15 | In-Transit Tracking | `add_point` → IN_TRANSIT |
| 16 | Buyer Delivery Verification | `start_delivery/complete_delivery` → DELIVERED |
| 17 | Farmer Payment Settlement | `payment_service.settle_order` → COMPLETED |
| 18 | APMC Audit & Reporting | `ledger_service.verify_chain`, `audit_service.verify_chain`, `report_service.generate` (FPS, SLR) |

## E. Unique features (§12)

| Feature | Implementation |
|---|---|
| Seal at Source | lot registered with a geotag at an authorised source location; inspection with geotag; seal generated before any movement |
| Remote Purchase | online auctions / direct offers; the buyer never visits the farm or yard |
| Dynamic Digital Seal | 11-state lifecycle + SUSPENDED/REVOKED (`lifecycle.py`) |
| APMC-Controlled Transaction | lifecycle guards + permissions; APMC approvals at every critical stage |
| Single Seal-Based Traceability | `seal_id` links lot, inspection, auction, order, payment, shipment, delivery, settlement, ledger; SLR report; public verify page |
| Conditional Dispatch | `dispatch_checks` guard (§2 of ARCHITECTURE) |
| Conditional Farmer Settlement | COMPLETED guard + `settle_order` only after verified delivery; discrepancy holds |
| AI-Based Fraud Detection | `fraud_service` + anomaly model adapter |
| Tamper-Evident Records | ledger (hash chain, Merkle blocks, signatures) + append-only audit chain |
| Remote APMC Governance | staff dashboards, gate screen, live tracking, fraud and compliance consoles |

## F. Expected benefits / outcomes (§13, §16)
These follow from the features above. They are measured by the DMS and MIS reports (participation, arrivals,
price trends, settlement time, on-time delivery, disputes, fraud, compliance, revenue) and by `reports.analytics`.

## G. Standardized report formats

| Spec section | Implementation |
|---|---|
| 1. Common header (organization, title, number, APMC code, yard, period, generated date/time & by, status, page X of Y) | snapshot `header` + `reports/pdf.py` header table & canvas; XLSX header block; HTML |
| 1. Standard footer (confidentiality, digital-signature reference, QR, disclaimer, approval authority & signature, checksum) | `reports/pdf.py::_make_canvas_class`, signature block on approved reports |
| 2 FRR · 3 BRR · 4 DTR · 5 PLR · 6 QIR (+certification) · 7 DSR · 8 AUR (+bid annexure) · 9 STR · 10 PSR (+settlement summary) · 11 TDR · 12 ITR (+tracking annexure) · 13 DLR · 14 SLR (+standard lifecycle) · 15 FAR (+common anomaly types) · 16 GRR · 17 CRR · 18 ATR (append-only note) · 19 DMS (14 indicators) · 20 MIS (14 sections) · 21 Farmer Payment Statement (FPS) | `reports/definitions.py` (columns exactly as specified, "Sr. No." first) — R `test_generate_and_export_every_report`, `test_report_content_sanity` |
| 22. Status codes DRAFT, UNDER_REVIEW, VERIFIED, APPROVED, REJECTED, FINAL, CANCELLED, ARCHIVED | `report_service.FLOW` — R `test_workflow_maker_checker_and_verify` |
| 23. Export formats PDF, XLSX, CSV, JSON, HTML, QR-verifiable PDF | `reports/exporters.py` — R |
| 24. File-naming convention | `report_service.file_name` (range, single-day, month, single-entity) — R `test_versions_and_file_names` |
| 25. Recommended report codes | registry keys (FRR, BRR, DTR, PLR, QIR, DSR, AUR, STR, PSR, TDR, DLR, FAR, GRR, CRR, ATR, DMS, MIS; plus SLR, ITR, FPS for sections 12, 14, 21) |
| Report verification (QR) | public `reports.verify` (existence, integrity, signature, status — no data) |

## H. Technology architecture (§14)

| Item | Implementation |
|---|---|
| Frontend: HTML, CSS, JavaScript, responsive | Jinja templates, `static/css/app.css` design system (light/dark), `static/js/app.js` |
| Mobile: PWA | `static/manifest.webmanifest`, `static/js/sw.js` (offline shell), geolocation, camera-friendly scan pages |
| Backend: Python with Flask | Flask 3, blueprints, service layer |
| Development DB: SQLite / Production DB: PostgreSQL | `config.py` (`DATABASE_URL`), Alembic migration with dialect-specific audit triggers |
| APIs: RESTful | `/api/v1` + OpenAPI 3 (`/api/docs`) |
| Digital seal: QR/UID + hash + signature | `seal_service` (SHA-256, Ed25519, QR, UID, RFID/NFC) |
| Cloud | deployable via `wsgi.py` (waitress/gunicorn), 12-factor configuration |
| Payments: UPI, NEFT, RTGS, gateway, escrow | payment adapter (**SIM**) |
| Tracking: GPS and mobile location events | tracking API, browser geolocation, trip simulator (**SIM** for hardware) |
| Security: RBAC, encryption, MFA, audit logs | see ARCHITECTURE §7 |
| Advanced: AI anomaly detection & permissioned blockchain | anomaly model adapter (rules + statistics, **SIM** for ML); permissioned in-database ledger (**SIM** for a network) |
| Languages (rural digital participation, §17) | English, Hindi, Marathi (Flask-Babel), localized notifications |
