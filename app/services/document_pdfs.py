"""Transactional PDFs: inspection report / quality certificate, seal labels, sale contract,
tax invoice / farmer bill / fee receipt, payment receipt. Built on app.reports.pdf."""
import os

from flask import current_app

from app.reports.pdf import PdfMeta, build_pdf
from app.utils.crypto import hash_obj
from app.utils.helpers import utcnow


def _base(title, report_no, apmc, user=None, period="-", status="FINAL", checksum="-", sig="-", verify=None):
    return PdfMeta(
        title=title, report_no=report_no, organization=apmc.name if apmc else "APMC",
        apmc_code=apmc.code if apmc else "-",
        market_yard=(apmc.yards.first().name if apmc and apmc.yards.first() else "-"),
        period=period, generated_at=utcnow().strftime("%d-%m-%Y %H:%M UTC"),
        generated_by=(f"{user.full_name} ({user.role_label})" if user else "System"),
        status=status, checksum=checksum, signature_ref=sig or "-", verify_url=verify,
    )


def _base_url():
    return current_app.config["PLATFORM_BASE_URL"].rstrip("/")


def inspection_pdf(insp, user=None):
    lot = insp.lot
    readings = [[r.parameter.name, f"{r.value} {r.parameter.unit}", r.source,
                 f"{r.parameter.min_value}-{r.parameter.max_value}"] for r in insp.readings]
    certified = insp.status == "APPROVED" and insp.result == "PASS"
    title = "Quality Certificate & Weighment Inspection Report" if certified else "Weighment & Quality Inspection Report"
    meta = _base(title, insp.certificate_no or insp.report_no, lot.apmc, user, status=insp.status,
                 checksum=insp.report_hash or "-", sig=(insp.inspector_signature or "-")[:60],
                 verify=f"{_base_url()}/verify/{lot.active_seal.seal_id}" if lot.active_seal else None)
    blocks = [
        ("heading", "Produce lot"),
        ("kv", [("Inspection Report No.", insp.report_no), ("Produce Lot ID", lot.lot_no),
                ("Commodity & Variety", f"{lot.commodity.name} / {lot.variety.name if lot.variety else '-'}"),
                ("Farmer", f"{lot.farmer.full_name} ({lot.farmer.farmer_code})"),
                ("Source location", lot.source_address or f"{lot.source_lat}, {lot.source_lng}"),
                ("Inspection location", insp.location_label or (f"{insp.lat}, {insp.lng}" if insp.lat else "-"))]),
        ("heading", "Weighment"),
        ("kv", [("Gross Weight", f"{insp.gross_weight} {insp.weight_unit}"),
                ("Tare Weight", f"{insp.tare_weight} {insp.weight_unit}"),
                ("Net Weight", f"{insp.net_weight} {insp.weight_unit}"),
                ("Weight source", insp.weight_source + (f" / ticket {insp.weighbridge_ticket.ticket_no}"
                                                        if insp.weighbridge_ticket else "")),
                ("Bags / packages", insp.bags_count), ("Packaging", insp.packaging_type)]),
        ("heading", "Quality parameters"),
        ("table", {"columns": ["Parameter", "Value", "Source", "Valid range"], "rows": readings}),
        ("spacer", 4),
        ("kv", [("Computed grade", insp.computed_grade.code if insp.computed_grade else "-"),
                ("Final grade", insp.final_grade.code if insp.final_grade else "-"),
                ("Override reason", insp.grade_override_reason), ("Test result", insp.result),
                ("Inspection date", insp.inspected_at.strftime("%d-%m-%Y %H:%M") if insp.inspected_at else "-"),
                ("Inspector", insp.inspector.full_name),
                ("Laboratory reference", ", ".join(lt.lab_ref for lt in insp.lab_tests) or "-"),
                ("Approval status", insp.status), ("Approved by", insp.approved_by.full_name if insp.approved_by else "-"),
                ("Remarks", insp.remarks)]),
    ]
    if certified:
        blocks.append(("paragraph", "Certified that the above produce lot has been inspected and graded according to "
                                    "the applicable APMC quality standards."))
    blocks.append(("signature", {"by": insp.inspector.full_name, "ref": (insp.inspector_signature or "-")[:48],
                                 "designation": insp.inspector.designation or "Quality Inspector",
                                 "date": insp.submitted_at.strftime("%d-%m-%Y") if insp.submitted_at else "-"}))
    return build_pdf(meta, blocks)


def seal_labels_pdf(seal, count=6, user=None):
    lot = seal.lot
    meta = _base(f"Digital Produce Seal Labels - {seal.seal_id}", seal.seal_id, seal.apmc, user, status=seal.status,
                 checksum=seal.payload_hash[:32], sig=seal.signature[:60], verify=None)
    from app.services.seal_service import verify_url

    blocks = []
    qr_path = os.path.join(current_app.static_folder, seal.qr_path) if seal.qr_path else None
    for i in range(max(1, min(count, 60))):
        blocks.append(("heading", f"Label {i + 1} of {count}"))
        if qr_path and os.path.exists(qr_path):
            blocks.append(("image", {"path": qr_path, "width": 90, "height": 90}))
        else:
            blocks.append(("qr", {"data": verify_url(seal), "size_mm": 30}))
        blocks.append(("kv", [("Seal ID", seal.seal_id), ("UID code", seal.uid_code), ("Lot", lot.lot_no),
                              ("Commodity", lot.commodity.name), ("Grade", lot.grade.code if lot.grade else "-"),
                              ("Net qty", f"{lot.quantity} {lot.unit}"), ("APMC", seal.apmc.code),
                              ("Encoding", seal.encoding + (f" tag {seal.tag_id}" if seal.tag_id else ""))]))
        if (i + 1) % 3 == 0 and i + 1 < count:
            blocks.append(("pagebreak", None))
    return build_pdf(meta, blocks)


def contract_pdf(order, user=None):
    from app.services.sale_service import contract_terms

    t = contract_terms(order)
    meta = _base("Agricultural Produce Sale Contract", order.contract_no or order.order_no, order.apmc, user,
                 status=order.status, checksum=order.contract_hash or "-", sig=(order.contract_signature or "-")[:60],
                 verify=f"{_base_url()}/verify/{order.seal.seal_id}")
    snap = order.fee_snapshot or {}
    blocks = [
        ("heading", "Parties"),
        ("kv", [("Seller (farmer)", f"{order.farmer.full_name} ({order.farmer.farmer_code})"),
                ("Buyer", f"{order.buyer.business_name} ({order.buyer.buyer_code})"),
                ("Buyer licence", order.buyer.licence_no), ("APMC", order.apmc.name),
                ("Sale order", order.order_no), ("Auction", order.auction.auction_no)]),
        ("heading", "Produce"),
        ("kv", [("Seal ID", order.seal.seal_id), ("Lot", order.lot.lot_no), ("Commodity", order.commodity.name),
                ("Grade", t["grade"]), ("Quantity", f"{order.quantity} {order.unit}"),
                ("Unit price", f"Rs {order.unit_price}/{order.unit}")]),
        ("heading", "Consideration"),
        ("table", {"columns": ["Item", "Basis", "Amount (Rs)"], "num_cols": [2], "rows": [
            ["Gross sale value", f"{order.quantity} x {order.unit_price}", order.gross_amount],
            ["APMC market fee (buyer)", f"{snap.get('market_fee_pct')}%", order.market_fee],
            ["Supervision cess (buyer)", f"{snap.get('supervision_cess_pct')}%", order.statutory_charges],
            ["GST on fee (buyer)", f"{snap.get('gst_pct_on_fee')}%", order.gst_on_fee],
            ["Transport (buyer)", f"{snap.get('distance_km', 0)} km", order.transport_charges],
            ["Total payable by buyer", "", order.buyer_payable],
            ["Handling (farmer)", f"Rs {snap.get('handling_per_unit')}/{order.unit}", order.handling_charges],
            ["Weighing (farmer)", f"Rs {snap.get('weighing_per_unit')}/{order.unit}", order.weighing_charges],
            ["Other deductions (farmer)", f"{snap.get('farmer_deduction_pct')}%", order.other_deductions],
            ["Net payable to farmer", "", order.farmer_net]]}),
        ("heading", "Terms"),
    ] + [("paragraph", f"{i + 1}. {line}") for i, line in enumerate(t["terms"])] + [
        ("small", f"Payment due: {t['payment_due']} UTC. Contract hash (SHA-256): {order.contract_hash}"),
        ("signature", {"by": "APMC (system digital signature)", "ref": (order.contract_signature or "-")[:48],
                       "designation": "Secretary, " + order.apmc.name, "date": order.created_at.strftime("%d-%m-%Y")}),
    ]
    return build_pdf(meta, blocks)


INVOICE_TITLES = {"TAX_INVOICE": "Tax Invoice (Buyer)", "FARMER_BILL": "Farmer Sale Bill (Patti)",
                  "FEE_RECEIPT": "APMC Market Fee Receipt", "PAYMENT_RECEIPT": "Payment Receipt"}


def invoice_pdf(inv, user=None):
    order = inv.order
    party = {"buyer": f"{order.buyer.business_name} ({order.buyer.buyer_code}) GSTIN {order.buyer.gstin or '-'}",
             "farmer": f"{order.farmer.full_name} ({order.farmer.farmer_code})",
             "apmc": order.apmc.name}.get(inv.party_type, "-")
    meta = _base(INVOICE_TITLES.get(inv.invoice_type, inv.invoice_type), inv.invoice_no, order.apmc, user,
                 status="CANCELLED" if inv.cancelled else "FINAL", checksum=inv.checksum or "-",
                 verify=f"{_base_url()}/verify/{order.seal.seal_id}")
    rows = [list(line) for line in (inv.lines or [])] + [["Total", "", f"{inv.amount}"]]
    blocks = [
        ("kv", [("Invoice No.", inv.invoice_no), ("Date", inv.issued_at.strftime("%d-%m-%Y %H:%M")),
                ("Billed to", party), ("Sale order", order.order_no), ("Seal ID", order.seal.seal_id),
                ("Commodity", f"{order.commodity.name} ({order.commodity.hsn_code or 'HSN -'})"),
                ("Quantity", f"{order.quantity} {order.unit}"), ("Rate", f"Rs {order.unit_price}/{order.unit}")]),
        ("spacer", 6),
        ("table", {"columns": ["Description", "Basis", "Amount (Rs)"], "rows": rows, "num_cols": [2], "bold_last": True}),
        ("small", "Agricultural produce sold by an agriculturist is exempt from GST; fee GST as applicable."),
    ]
    return build_pdf(meta, blocks)


def payment_receipt_pdf(pay, user=None):
    order = pay.order
    chk = hash_obj({"txn": pay.txn_no, "utr": pay.gateway_ref, "amount": str(pay.amount), "status": pay.status})
    meta = _base("Payment Receipt", pay.txn_no, order.apmc, user, status=pay.status, checksum=chk,
                 verify=f"{_base_url()}/verify/{order.seal.seal_id}")
    blocks = [("kv", [("Transaction No.", pay.txn_no), ("Sale order", order.order_no),
                      ("Buyer", order.buyer.business_name), ("Method", pay.method),
                      ("Bank / gateway reference (UTR)", pay.gateway_ref), ("Gateway order", pay.gateway_order_id),
                      ("Amount received", f"Rs {pay.amount}"),
                      ("Payment date", pay.paid_at.strftime("%d-%m-%Y %H:%M") if pay.paid_at else "-"),
                      ("Escrow / hold status", pay.escrow_status), ("Status", pay.status),
                      ("Reconciled", "Yes" if pay.reconciled else "No")])]
    refunds = [[r.refund_no, r.amount, r.reason, r.status] for r in pay.refunds]
    if refunds:
        blocks += [("heading", "Refunds"), ("table", {"columns": ["Refund", "Amount", "Reason", "Status"],
                                                      "rows": refunds, "num_cols": [1]})]
    return build_pdf(meta, blocks)
