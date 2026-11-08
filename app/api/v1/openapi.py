"""Hand-written OpenAPI 3.0 specification for /api/v1."""


def _err(desc):
    return {"description": desc, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}}}


def _ok(desc, schema=None):
    return {"description": desc,
            "content": {"application/json": {"schema": schema or {"type": "object"}}}}


PAGINATION = [
    {"name": "page", "in": "query", "schema": {"type": "integer", "minimum": 1, "default": 1}},
    {"name": "per_page", "in": "query", "schema": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20}},
]
STD = {"401": _err("Missing / invalid credentials"), "403": _err("Scope, role or permission denied"),
       "429": _err("Rate limit exceeded")}


def _path(name, desc="Identifier"):
    return {"name": name, "in": "path", "required": True, "description": desc, "schema": {"type": "string"}}


def spec(version="1.0.0"):
    return {
        "openapi": "3.0.3",
        "info": {
            "title": "APMC e-Seal REST API",
            "version": version,
            "description": (
                "Online APMC-Based Farmer Product Seal & Transaction System.\n\n"
                "**Authentication**: `Authorization: Bearer apmc_<prefix>_<secret>` (API key, scopes `read`, "
                "`write`, `device`) or a logged-in browser session. Every call is written to the audit trail.\n\n"
                "**Errors** are returned as `{error, message, details}`; lifecycle guard failures add "
                "`failed_guards`.\n\nThe payment webhook is authenticated by an HMAC-SHA256 signature in "
                "`X-Gateway-Signature` (simulated gateway)."),
        },
        "servers": [{"url": "/api/v1"}],
        "security": [{"bearerAuth": []}, {"cookieAuth": []}],
        "tags": [{"name": n} for n in ("System", "Masters", "Produce", "Seals", "Auctions", "Orders", "Payments",
                                       "Logistics", "Devices", "Ledger", "Reports", "Keys")],
        "components": {
            "securitySchemes": {
                "bearerAuth": {"type": "http", "scheme": "bearer", "bearerFormat": "apmc_<prefix>_<secret>"},
                "cookieAuth": {"type": "apiKey", "in": "cookie", "name": "session"},
            },
            "schemas": {
                "Error": {"type": "object", "properties": {
                    "error": {"type": "string"}, "message": {"type": "string"}, "details": {"type": "object"},
                    "failed_guards": {"type": "array", "items": {"type": "string"}}}},
                "Page": {"type": "object", "properties": {
                    "items": {"type": "array", "items": {"type": "object"}}, "page": {"type": "integer"},
                    "per_page": {"type": "integer"}, "total": {"type": "integer"}, "pages": {"type": "integer"}}},
                "Lot": {"type": "object", "properties": {
                    "lot_no": {"type": "string"}, "status": {"type": "string"}, "farmer_code": {"type": "string"},
                    "commodity": {"type": "string"}, "declared_qty": {"type": "number"}, "net_qty": {"type": "number"},
                    "unit": {"type": "string"}, "grade": {"type": "string"}, "seal_id": {"type": "string"}}},
                "LotCreate": {"type": "object", "required": ["commodity", "declared_qty"], "properties": {
                    "commodity": {"type": "string", "example": "SOY"}, "variety_id": {"type": "integer"},
                    "declared_qty": {"type": "number", "example": 20}, "bags_count": {"type": "integer"},
                    "packaging_type": {"type": "string"}, "harvest_date": {"type": "string", "format": "date"},
                    "expected_sale_date": {"type": "string", "format": "date"},
                    "source_location_id": {"type": "integer"}, "lat": {"type": "number"}, "lng": {"type": "number"},
                    "storage_condition": {"type": "string"}, "submit": {"type": "boolean"}}},
                "Seal": {"type": "object", "properties": {
                    "seal_id": {"type": "string"}, "uid": {"type": "string"}, "encoding": {"type": "string"},
                    "status": {"type": "string"}, "payload_hash": {"type": "string"}, "signature": {"type": "string"},
                    "integrity": {"type": "object"}, "events": {"type": "array", "items": {"type": "object"}}}},
                "ScanRequest": {"type": "object", "required": ["code"], "properties": {
                    "code": {"type": "string", "description": "Seal ID, UID code, RFID/NFC tag or verify URL"},
                    "scan_type": {"type": "string", "enum": ["VERIFY", "ATTACH", "PICKUP", "GATE", "CHECKPOINT",
                                                             "DELIVERY"]},
                    "method": {"type": "string", "enum": ["QR", "UID", "RFID", "NFC", "MANUAL"]},
                    "hash": {"type": "string"}, "lat": {"type": "number"}, "lng": {"type": "number"},
                    "location": {"type": "string"}, "shipment_no": {"type": "string"}}},
                "AuctionSnapshot": {"type": "object", "properties": {
                    "auction_no": {"type": "string"}, "status": {"type": "string"},
                    "current_price": {"type": "number"}, "min_next_bid": {"type": "number"},
                    "end_at": {"type": "string", "format": "date-time"}, "reserve_met": {"type": "boolean"},
                    "leading": {"type": "boolean"}, "bids": {"type": "array", "items": {"type": "object"}}}},
                "Order": {"type": "object", "properties": {
                    "order_no": {"type": "string"}, "status": {"type": "string"}, "quantity": {"type": "number"},
                    "unit_price": {"type": "number"}, "gross_amount": {"type": "number"},
                    "buyer_payable": {"type": "number"}, "farmer_net": {"type": "number"}}},
                "Webhook": {"type": "object", "properties": {
                    "event": {"type": "string", "enum": ["payment.captured", "payment.failed"]},
                    "gateway_order_id": {"type": "string"}, "txn_no": {"type": "string"},
                    "amount": {"type": "number"}, "utr": {"type": "string"}, "reason": {"type": "string"},
                    "ts": {"type": "string"}}},
                "TrackPoint": {"type": "object", "required": ["lat", "lng"], "properties": {
                    "lat": {"type": "number"}, "lng": {"type": "number"}, "speed": {"type": "number"},
                    "accuracy": {"type": "number"}, "source": {"type": "string", "enum": ["DEVICE", "BROWSER",
                                                                                          "SIMULATOR", "MANUAL"]},
                    "recorded_at": {"type": "string", "format": "date-time"}}},
                "WeighbridgeReading": {"type": "object",
                                       "required": ["device_id", "gross_kg", "tare_kg", "captured_at", "signature"],
                                       "properties": {
                                           "device_id": {"type": "string"}, "gross_kg": {"type": "number"},
                                           "tare_kg": {"type": "number"},
                                           "captured_at": {"type": "string", "format": "date-time"},
                                           "vehicle": {"type": "string"}, "lot_no": {"type": "string"},
                                           "signature": {"type": "string", "description":
                                                         "HMAC-SHA256 hex of 'device|gross(2dp)|tare(2dp)|captured_at|"
                                                         "vehicle' keyed with the full API key"}}},
            },
        },
        "paths": {
            "/health": {"get": {"tags": ["System"], "summary": "Service health", "security": [],
                                "responses": {"200": _ok("Healthy"), "503": _ok("Degraded")}}},
            "/me": {"get": {"tags": ["System"], "summary": "Current principal, scopes and permissions",
                            "responses": {"200": _ok("Principal"), **STD}}},
            "/commodities": {"get": {"tags": ["Masters"], "summary": "Commodity, variety, grade & parameter masters",
                                     "responses": {"200": _ok("Commodities"), **STD}}},
            "/lots": {
                "get": {"tags": ["Produce"], "summary": "List produce lots visible to the caller",
                        "parameters": PAGINATION + [{"name": "status", "in": "query", "schema": {"type": "string"}},
                                                    {"name": "commodity", "in": "query", "schema": {"type": "string"}}],
                        "responses": {"200": _ok("Page of lots", {"$ref": "#/components/schemas/Page"}), **STD}},
                "post": {"tags": ["Produce"], "summary": "Register a produce lot at source (farmer, write scope)",
                         "requestBody": {"required": True, "content": {"application/json": {
                             "schema": {"$ref": "#/components/schemas/LotCreate"}}}},
                         "responses": {"201": _ok("Created", {"$ref": "#/components/schemas/Lot"}),
                                       "422": _err("Validation error"), **STD}}},
            "/lots/{lot_no}": {"get": {"tags": ["Produce"], "summary": "Lot detail with status history",
                                       "parameters": [_path("lot_no")],
                                       "responses": {"200": _ok("Lot", {"$ref": "#/components/schemas/Lot"}),
                                                     "404": _err("Not found"), **STD}}},
            "/seals/{seal_id}": {"get": {"tags": ["Seals"], "summary": "Seal with signed payload, integrity & events",
                                         "parameters": [_path("seal_id", "Seal ID / UID / tag")],
                                         "responses": {"200": _ok("Seal", {"$ref": "#/components/schemas/Seal"}),
                                                       "404": _err("Not found"), **STD}}},
            "/seals/scan": {"post": {"tags": ["Seals"], "summary": "Record a seal scan (device scope)",
                                     "requestBody": {"required": True, "content": {"application/json": {
                                         "schema": {"$ref": "#/components/schemas/ScanRequest"}}}},
                                     "responses": {"200": _ok("Scan result: VALID / INVALID / MISMATCH / REVOKED / "
                                                              "SUSPENDED / NOT_FOUND"), **STD}}},
            "/auctions": {"get": {"tags": ["Auctions"], "summary": "List auctions (reserve price never exposed)",
                                  "parameters": PAGINATION + [{"name": "status", "in": "query",
                                                               "schema": {"type": "string", "example": "LIVE"}}],
                                  "responses": {"200": _ok("Page", {"$ref": "#/components/schemas/Page"}), **STD}}},
            "/auctions/{auction_id}": {"get": {"tags": ["Auctions"], "summary": "Live auction snapshot",
                                               "parameters": [_path("auction_id")],
                                               "responses": {"200": _ok("Snapshot", {
                                                   "$ref": "#/components/schemas/AuctionSnapshot"}), **STD}}},
            "/auctions/{auction_id}/bids": {"post": {
                "tags": ["Auctions"], "summary": "Place a bid (buyer, write scope)", "parameters": [_path("auction_id")],
                "requestBody": {"required": True, "content": {"application/json": {"schema": {
                    "type": "object", "required": ["amount"], "properties": {"amount": {"type": "number"},
                                                                             "message": {"type": "string"}}}}}},
                "responses": {"201": _ok("Bid accepted"), "422": _err("Below minimum / not eligible"), **STD}}},
            "/auctions/{auction_id}/proxy": {"post": {
                "tags": ["Auctions"], "summary": "Set automatic (proxy) bid maximum", "parameters": [_path("auction_id")],
                "requestBody": {"required": True, "content": {"application/json": {"schema": {
                    "type": "object", "required": ["max_amount"], "properties": {"max_amount": {"type": "number"}}}}}},
                "responses": {"201": _ok("Proxy bid set"), "422": _err("Invalid"), **STD}}},
            "/orders": {"get": {"tags": ["Orders"], "summary": "Sale orders visible to the caller",
                                "parameters": PAGINATION + [{"name": "status", "in": "query",
                                                             "schema": {"type": "string"}}],
                                "responses": {"200": _ok("Page", {"$ref": "#/components/schemas/Page"}), **STD}}},
            "/orders/{order_no}": {"get": {"tags": ["Orders"], "summary": "Order with payment, settlements & history",
                                           "parameters": [_path("order_no")],
                                           "responses": {"200": _ok("Order", {"$ref": "#/components/schemas/Order"}),
                                                         "404": _err("Not found"), **STD}}},
            "/payments/webhook": {"post": {
                "tags": ["Payments"], "summary": "Payment gateway callback (signed, idempotent)", "security": [],
                "parameters": [{"name": "X-Gateway-Signature", "in": "header", "required": True,
                                "schema": {"type": "string"}}],
                "requestBody": {"required": True, "content": {"application/json": {
                    "schema": {"$ref": "#/components/schemas/Webhook"}}}},
                "responses": {"200": _ok("Processed"), "400": _err("Invalid signature / unknown payment")}}},
            "/shipments/{shipment_no}/track": {"get": {
                "tags": ["Logistics"], "summary": "Live tracking: route, last position, ETA, deviations",
                "parameters": [_path("shipment_no")], "responses": {"200": _ok("Tracking"), "404": _err("Not found"),
                                                                    **STD}}},
            "/shipments/{shipment_no}/points": {"post": {
                "tags": ["Logistics"], "summary": "Post a GPS point (device scope)", "parameters": [_path("shipment_no")],
                "requestBody": {"required": True, "content": {"application/json": {
                    "schema": {"$ref": "#/components/schemas/TrackPoint"}}}},
                "responses": {"201": _ok("Point recorded"), "409": _err("Shipment not in transit"), **STD}}},
            "/devices/weighbridge": {"post": {
                "tags": ["Devices"], "summary": "Signed weighbridge reading (device scope)",
                "requestBody": {"required": True, "content": {"application/json": {
                    "schema": {"$ref": "#/components/schemas/WeighbridgeReading"}}}},
                "responses": {"201": _ok("Ticket created"), "401": _err("Bad signature"), **STD}}},
            "/ledger/verify": {"get": {"tags": ["Ledger"], "summary": "Verify hash chain, Merkle roots & signatures",
                                       "responses": {"200": _ok("Verification result"), **STD}}},
            "/reports/{report_no}": {"get": {"tags": ["Reports"], "summary": "Report snapshot (JSON export)",
                                             "parameters": [_path("report_no")],
                                             "responses": {"200": _ok("Report"), "404": _err("Not found"), **STD}}},
            "/keys": {"post": {"tags": ["Keys"], "summary": "Create an API key for the logged-in user (session only)",
                               "security": [{"cookieAuth": []}],
                               "requestBody": {"content": {"application/json": {"schema": {
                                   "type": "object", "properties": {"name": {"type": "string"},
                                                                    "scopes": {"type": "array",
                                                                               "items": {"type": "string"}}}}}}},
                               "responses": {"201": _ok("Key (shown once)"), **STD}}},
            "/openapi.json": {"get": {"tags": ["System"], "summary": "This specification", "security": [],
                                      "responses": {"200": _ok("OpenAPI document")}}},
        },
    }
