"""Shared PDF engine (reportlab) implementing the document's standard report header/footer:
organisation, title, report number, APMC code, market yard, period, generated date/by, status,
"Page X of Y", confidentiality, digital-signature reference, verification QR, disclaimer,
approval authority, and checksum.

Usage:
    pdf_bytes = build_pdf(PdfMeta(title=..., report_no=..., ...), [
        ("heading", "Summary"),
        ("kv", [("Farmer", "Ramesh"), ...]),
        ("table", {"columns": [...], "rows": [[...]], "widths": None, "num_cols": [3, 4]}),
        ("paragraph", "Certified that ..."),
        ("image", {"path": "...", "width": 120}),
        ("spacer", 8),
        ("pagebreak", None),
    ])
"""
import io
from dataclasses import dataclass, field

import qrcode
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.platypus import (
    Image,
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

BRAND = colors.HexColor("#166534")
LIGHT = colors.HexColor("#ecfdf3")
GRID = colors.HexColor("#cfd4c9")


@dataclass
class PdfMeta:
    title: str
    report_no: str = "-"
    organization: str = "Agricultural Produce Market Committee"
    apmc_code: str = "-"
    market_yard: str = "-"
    period: str = "-"
    generated_at: str = "-"
    generated_by: str = "-"
    status: str = "FINAL"
    confidentiality: str = "CONFIDENTIAL - For official use"
    signature_ref: str = "-"
    checksum: str = "-"
    verify_url: str | None = None
    approval_authority: str = "Secretary, APMC"
    disclaimer: str = ("This is a system-generated document of the Online APMC Farmer Produce Seal & Transaction "
                       "System. Authenticity can be verified by scanning the QR code or using the checksum.")
    landscape: bool = False
    extra_header: list = field(default_factory=list)


_styles = getSampleStyleSheet()
S = {
    "title": ParagraphStyle("t", parent=_styles["Title"], fontSize=14, leading=17, textColor=BRAND, spaceAfter=2),
    "h": ParagraphStyle("h", parent=_styles["Heading3"], fontSize=10.5, leading=13, textColor=BRAND, spaceBefore=8,
                        spaceAfter=4),
    "p": ParagraphStyle("p", parent=_styles["BodyText"], fontSize=8.5, leading=11),
    "small": ParagraphStyle("s", parent=_styles["BodyText"], fontSize=7, leading=9, textColor=colors.HexColor("#555")),
    "cell": ParagraphStyle("c", parent=_styles["BodyText"], fontSize=7.5, leading=9.5),
    "cellb": ParagraphStyle("cb", parent=_styles["BodyText"], fontSize=7.5, leading=9.5, fontName="Helvetica-Bold"),
}


def _qr_image(data, size_mm=22):
    img = qrcode.make(data, box_size=4, border=1)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return ImageReader(buf), size_mm * mm


def _esc(v):
    if v is None:
        return "-"
    return str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class _NumberedCanvasMixin:
    pass


def _make_canvas_class(meta: PdfMeta):
    from reportlab.pdfgen import canvas as rl_canvas

    class NumberedCanvas(rl_canvas.Canvas):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self._saved = []

        def showPage(self):  # noqa: N802
            self._saved.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._saved)
            for state in self._saved:
                self.__dict__.update(state)
                self._decorate(total)
                super().showPage()
            super().save()

        def _decorate(self, total):
            w, h = self._pagesize
            # header band
            self.setFillColor(BRAND)
            self.rect(0, h - 14 * mm, w, 14 * mm, stroke=0, fill=1)
            self.setFillColor(colors.white)
            self.setFont("Helvetica-Bold", 10)
            self.drawString(12 * mm, h - 8.5 * mm, meta.organization[:95])
            self.setFont("Helvetica", 7.5)
            self.drawRightString(w - 12 * mm, h - 6.5 * mm, f"Report No: {meta.report_no}")
            self.drawRightString(w - 12 * mm, h - 10.5 * mm, f"Status: {meta.status}")
            # footer
            self.setStrokeColor(GRID)
            self.line(12 * mm, 20 * mm, w - 12 * mm, 20 * mm)
            self.setFillColor(colors.HexColor("#444"))
            self.setFont("Helvetica-Bold", 6.8)
            self.drawString(12 * mm, 16.5 * mm, meta.confidentiality)
            self.setFont("Helvetica", 6.3)
            self.drawString(12 * mm, 13.3 * mm, f"Checksum: {meta.checksum}")
            self.drawString(12 * mm, 10.3 * mm, f"Digital signature ref: {meta.signature_ref[:80]}")
            self.drawString(12 * mm, 7.3 * mm, meta.disclaimer[:150])
            self.drawRightString(w - 12 * mm if not meta.verify_url else w - 36 * mm, 16.5 * mm,
                                 f"Page {self._pageNumber} of {total}")
            self.drawRightString(w - 12 * mm if not meta.verify_url else w - 36 * mm, 13.3 * mm,
                                 f"Approval authority: {meta.approval_authority}")
            if meta.verify_url:
                img, size = _qr_image(meta.verify_url, 20)
                self.drawImage(img, w - 32 * mm, 3 * mm, size, size)

    return NumberedCanvas


def _header_table(meta: PdfMeta):
    rows = [
        ["Organization", meta.organization, "APMC Code", meta.apmc_code],
        ["Report Title", meta.title, "Market Yard", meta.market_yard],
        ["Reporting Period", meta.period, "Generated", meta.generated_at],
        ["Generated By", meta.generated_by, "Report Status", meta.status],
    ] + [list(r) for r in meta.extra_header]
    data = [[Paragraph(f"<b>{_esc(a)}</b>", S["cell"]), Paragraph(_esc(b), S["cell"]),
             Paragraph(f"<b>{_esc(c)}</b>", S["cell"]), Paragraph(_esc(d), S["cell"])] for a, b, c, d in rows]
    t = Table(data, colWidths=["18%", "37%", "15%", "30%"])
    t.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.5, GRID), ("INNERGRID", (0, 0), (-1, -1), 0.25, GRID),
                           ("BACKGROUND", (0, 0), (0, -1), LIGHT), ("BACKGROUND", (2, 0), (2, -1), LIGHT),
                           ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5)]))
    return t


def _table(spec):
    cols = spec["columns"]
    num_cols = set(spec.get("num_cols") or [])
    head = [Paragraph(f"<b>{_esc(c)}</b>", S["cell"]) for c in cols]
    body = []
    for r in spec["rows"]:
        body.append([Paragraph(_esc(v), S["cellb"] if spec.get("bold_last") and r is spec["rows"][-1] else S["cell"])
                     for v in r])
    if not body:
        body = [[Paragraph("No records for the selected period.", S["cell"])] + [""] * (len(cols) - 1)]
    t = Table([head] + body, colWidths=spec.get("widths"), repeatRows=1)
    style = [("BOX", (0, 0), (-1, -1), 0.5, GRID), ("INNERGRID", (0, 0), (-1, -1), 0.25, GRID),
             ("BACKGROUND", (0, 0), (-1, 0), BRAND), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
             ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 2),
             ("BOTTOMPADDING", (0, 0), (-1, -1), 2), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT])]
    for c in num_cols:
        style.append(("ALIGN", (c, 1), (c, -1), "RIGHT"))
    if not spec["rows"]:
        style.append(("SPAN", (0, 1), (-1, 1)))
    t.setStyle(TableStyle(style))
    # white header text needs paragraph colour override
    for p in head:
        p.style = ParagraphStyle("hc", parent=S["cell"], textColor=colors.white)
    return t


def _kv(rows, cols=2):
    cells = []
    row = []
    for k, v in rows:
        row += [Paragraph(f"<b>{_esc(k)}</b>", S["cell"]), Paragraph(_esc(v), S["cell"])]
        if len(row) == cols * 2:
            cells.append(row)
            row = []
    if row:
        row += [""] * (cols * 2 - len(row))
        cells.append(row)
    widths = ["18%", "32%"] * cols if cols == 2 else ["35%", "65%"]
    t = Table(cells, colWidths=widths)
    t.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.5, GRID), ("INNERGRID", (0, 0), (-1, -1), 0.25, GRID),
                           ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5)] +
                          [("BACKGROUND", (i, 0), (i, -1), LIGHT) for i in range(0, cols * 2, 2)]))
    return t


def build_pdf(meta: PdfMeta, blocks) -> bytes:
    buf = io.BytesIO()
    size = landscape(A4) if meta.landscape else A4
    doc = SimpleDocTemplate(buf, pagesize=size, leftMargin=12 * mm, rightMargin=12 * mm, topMargin=19 * mm,
                            bottomMargin=25 * mm, title=meta.title, author=meta.organization,
                            subject=meta.report_no)
    story = [Paragraph(_esc(meta.title), S["title"]), _header_table(meta), Spacer(1, 6)]
    for kind, val in blocks:
        if kind == "heading":
            story.append(Paragraph(_esc(val), S["h"]))
        elif kind == "paragraph":
            story.append(Paragraph(_esc(val), S["p"]))
        elif kind == "html":
            story.append(Paragraph(val, S["p"]))
        elif kind == "small":
            story.append(Paragraph(_esc(val), S["small"]))
        elif kind == "table":
            story.append(_table(val))
        elif kind == "kv":
            story.append(_kv(val))
        elif kind == "kv1":
            story.append(_kv(val, cols=1))
        elif kind == "spacer":
            story.append(Spacer(1, val or 6))
        elif kind == "pagebreak":
            story.append(PageBreak())
        elif kind == "image":
            story.append(Image(val["path"], width=val.get("width", 120), height=val.get("height", val.get("width", 120))))
        elif kind == "qr":
            s = val.get("size_mm", 30) * mm
            qbuf = io.BytesIO()
            qrcode.make(val["data"], box_size=4, border=1).save(qbuf, format="PNG")
            qbuf.seek(0)
            story.append(Image(qbuf, width=s, height=s))
        elif kind == "signature":
            story.append(Spacer(1, 18))
            story.append(KeepTogether([_kv([("Signed (digital)", val.get("by", "-")),
                                            ("Signature reference", val.get("ref", "-")),
                                            ("Designation", val.get("designation", "-")),
                                            ("Date", val.get("date", "-"))])]))
    doc.build(story, canvasmaker=_make_canvas_class(meta))
    return buf.getvalue()
