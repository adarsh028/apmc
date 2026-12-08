# APMC Yard Trade — Test Scenarios

Tests use pytest with the existing fixtures plus a `yard_flow` fixture. Status values: ☐ not written · ◐ written · ✅ passing.

| # | Scenario | Expected | Test (planned) | Phase | Status |
|---|---|---|---|---|---|
| 1 | One vehicle, 3 farmers, 4 items | One gate pass, 4 independent items / lots | test_yard_inward::test_scenario1_multiple_farmers_one_vehicle_one_pass | 2 | ✅ |
| 2 | Items to different agents | Correct custody + location | test_yard_inward::test_scenario2_commodities_to_different_agents_track_custody_and_location | 2 | ✅ |
| 3 | 100 Qtl, buyer takes 50 | 50 sold, 50 available | test_yard_auction::test_partial_sale | 3 | ☐ |
| 4 | 3 buyers, different rates (spec §7 example) | ₹4,40,000 total, 10 Qtl unsold | test_yard_auction::test_multi_buyer_rates | 3 | ☐ |
| 5 | Concurrent acceptance beyond stock | No oversell | test_yard_concurrency::test_no_oversell | 3 | ☐ |
| 6 | 70 sold, 50 dispatched | 20 pending dispatch | test_yard_dispatch::test_sold_not_dispatched | 4 | ☐ |
| 7 | Farmer return of unsold stock | Return txn, outward pass, inventory adjusted | test_yard_inventory::test_farmer_return | 3 | ☐ |
| 8 | Weighment differs from auction qty | Audit, recalculated value, approval | test_yard_weighment::test_difference_flow | 4 | ☐ |
| 9 | One dispatch, three agents | One outward pass, full traceability | test_yard_dispatch::test_multi_agent_dispatch | 4 | ☐ |
| 10 | Buy 100, dispatch 40 | 60 pending | test_yard_dispatch::test_partial_dispatch | 4 | ☐ |
| 11 | Purchase beyond limit | Rejected or approval route | test_yard_finance::test_insufficient_limit | 3 | ☐ |
| 12 | Concurrent purchases vs limit | Total ≤ limit | test_yard_concurrency::test_limit_race | 3/5 | ☐ |
| 13 | Partial buyer payment | Correct outstanding + status | test_yard_finance::test_partial_payment | 5 | ☐ |
| 14 | Farmer commodity bought by many buyers | Correct settlement | test_yard_finance::test_farmer_settlement | 5 | ☐ |
| 15 | Full reconciliation | Zero discrepancy; §8 example (physical 45 / total 100) | test_yard_inventory::test_scenario15_spec_example_physical_dispatched_returned (identity + §8 example ✅ in Phase 2; whole-dataset reconciliation report in Phase 4) | 2/4 | ◐ |
| 16 | Duplicate requests | No duplicate records | test_yard_inward::test_scenario16_double_submit_is_idempotent, test_yard_inventory::test_duplicate_transaction_key_is_refused, test_yard_inventory::test_split_is_idempotent, test_yard_routes::test_inward_form_end_to_end_with_double_submit (inward / receive / split / stock movement ✅; auction, dispatch, payment duplicates follow with those modules) | 2-5 | ◐ |

Additional: agent isolation (403 on another agent's lot), negative-stock guard, invalid state transitions, charge snapshot immutability,
migration upgrade/downgrade on a copy of the dev DB, full e-Seal regression run.

## Phase 2 test inventory (103 new tests: 26 + 19 + 58)
- `tests/test_yard_inward.py` (26): multi-farmer / multi-agent pass, unit and bag-based quantities, line + header validation,
  ineligible / suspended agents, duplicate lines, open-pass duplicate, idempotent register / receive, allocation flow, a
  **regression test for stale relationships after an agent change**, cancellation rules, role permissions, **agent and farmer data
  isolation**, agent registry and location authorisation rules.
- `tests/test_yard_inventory.py` (19): ledger rows, atomic moves and the zero boundary (incl. decimal-drift case), the **§8 example**,
  selling does not reduce physical stock, verification bookkeeping, split (ownership, inward reference, totals preserved, verified
  and estimated shares), custody / location transfer, maker-checker corrections, negative-stock refusal, append-only ledger,
  aggregate totals.
- `tests/test_yard_routes.py` (58): access matrix for 11 roles x pages, agent / farmer isolation on detail **and write** routes,
  navigation per role, inward form end to end with double submit, validation re-render, lot actions, weighment-operator rights,
  correction approval flow, agent registry UI.

Not yet covered (planned): real multi-threaded concurrency (Phase 3 / 7), browser behaviour of the form JavaScript (repeat rows,
searchable select, dependent dropdowns) - verified by syntax check and code review only.
