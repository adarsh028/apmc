# APMC Yard Trade — API Changes

Added to the existing `/api/v1` blueprint (`app/api/v1/yard.py`). Auth, scopes, pagination (`{items,page,per_page,total,pages}`)
and error format (`{error,message,details}`) follow the existing API. Documented in `openapi.py`.
All **write** endpoints accept an `Idempotency-Key` header; a replay returns the original result.

| Method | Path | Permission | Purpose |
|---|---|---|---|
| POST | /yard/inward | yard.inward | Register vehicle + items |
| GET | /yard/inward, /yard/inward/{pass_no} | yard.view | List / detail |
| POST | /yard/inward/{pass_no}/receive | yard.inward | Mark received at yard |
| GET | /yard/lots, /yard/lots/{lot_no} | yard.view | Lots (agent-scoped) |
| POST | /yard/lots/{lot_no}/split | yard.lot | Split lot |
| POST | /yard/lots/{lot_no}/transfer | yard.lot | Change location / agent |
| POST | /yard/auctions | yard.auction | Create auction |
| POST | /yard/auctions/{id}/open, /close, /cancel | yard.auction | Lifecycle |
| POST | /yard/auctions/{id}/bids | yard.bid | Digital bid |
| POST | /yard/auctions/{id}/sales | yard.auction | Record / accept sale (partial) |
| POST | /yard/sales/{id}/weighments | yard.weigh | Record weighment |
| POST | /yard/weighments/{id}/approve | yard.weigh_approve | Approve difference |
| POST | /yard/dispatches | yard.dispatch | Multi-sale dispatch |
| POST | /yard/dispatches/{id}/exit | yard.exit_verify | Exit verification |
| POST | /yard/returns | yard.return | Farmer return |
| POST | /yard/payments | yard.payment | Buyer payment |
| POST | /yard/payments/{id}/reverse | yard.payment | Reversal |
| POST | /yard/settlements | yard.settle | Farmer settlement |
| GET | /yard/inventory, /yard/inventory/reconciliation | yard.view | Stock + reconciliation |
| GET | /yard/trace/farmers/{code} | yard.view | Traceability |
| GET | /yard/dashboard | yard.view | KPIs (9 filters) |
| GET/PUT | /yard/charges, /yard/solvency | yard.charges / yard.solvency | Config |

Backward compatibility: no existing endpoint changes.

**Status (Phase 2):** no REST endpoint is implemented yet - the REST layer and its OpenAPI entries are scheduled for Phase 6, after
the services they wrap are complete. Phase 2 delivered the server-rendered screens (`/yard/*`, `/agents/*`), which call the same
services the API will use. The idempotency mechanism (`services/yard/idempotency.py`) is already in place; the HTML forms use it
via a hidden `idem_key`, and the API will map it from the `Idempotency-Key` header.
