"""Generate the demo invoice PDFs (several vendor layouts + one scanned image-only PDF).

Run:  .venv/bin/python backend/generate_samples.py
"""
import io
import random
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageFilter
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from app.seed_data import BUYER

OUT = Path(__file__).parent / "samples"
W, H = A4


def inr(x: float) -> str:
    """Indian digit grouping: 1180000 -> 11,80,000.00"""
    neg = x < 0
    s = f"{abs(x):.2f}"
    whole, frac = s.split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return ("-" if neg else "") + whole + "." + frac


# ---------------------------------------------------------------- layouts
def layout_classic(c, inv):
    """Table layout with CGST/SGST split (intra-state)."""
    c.setFont("Helvetica-Bold", 16)
    c.drawString(40, H - 50, inv["vendor_name"])
    c.setFont("Helvetica", 9)
    c.drawString(40, H - 64, inv["vendor_address"])
    c.drawString(40, H - 76, f"GSTIN: {inv['vendor_gstin']}")
    c.setFont("Helvetica-Bold", 13)
    c.drawRightString(W - 40, H - 50, "TAX INVOICE")
    c.setFont("Helvetica", 9)
    y = H - 66
    if inv.get("invoice_no"):
        c.drawRightString(W - 40, y, f"Invoice No: {inv['invoice_no']}"); y -= 12
    c.drawRightString(W - 40, y, f"Invoice Date: {inv['date']}"); y -= 12
    if inv.get("po"):
        c.drawRightString(W - 40, y, f"PO No: {inv['po']}"); y -= 12
    if inv.get("ref"):
        c.drawRightString(W - 40, y, f"Ref: {inv['ref']}"); y -= 12

    c.setFont("Helvetica-Bold", 9)
    c.drawString(40, H - 120, "Bill To:")
    c.setFont("Helvetica", 9)
    c.drawString(40, H - 132, BUYER["name"])
    c.drawString(40, H - 144, BUYER["address"])
    c.drawString(40, H - 156, f"Buyer GSTIN {BUYER['gstin']}")

    y = H - 190
    c.setFont("Helvetica-Bold", 9)
    c.drawString(40, y, "#"); c.drawString(60, y, "Description"); c.drawRightString(380, y, "Qty")
    c.drawRightString(470, y, "Rate"); c.drawRightString(W - 40, y, "Amount")
    c.line(40, y - 4, W - 40, y - 4)
    c.setFont("Helvetica", 9)
    sub = 0
    for i, (desc, qty, rate) in enumerate(inv["lines"], 1):
        y -= 16
        amt = qty * rate
        sub += amt
        c.drawString(40, y, str(i)); c.drawString(60, y, desc); c.drawRightString(380, y, str(qty))
        c.drawRightString(470, y, inr(rate)); c.drawRightString(W - 40, y, inr(amt))
    c.line(40, y - 6, W - 40, y - 6)
    y -= 24
    tax = round(sub * inv["tax_rate"], 2)
    rows = [("Sub Total", sub)]
    if inv.get("igst"):
        rows.append((f"IGST @ {int(inv['tax_rate'] * 100)}%", tax))
    else:
        rows += [(f"CGST @ {inv['tax_rate'] * 50:g}%", tax / 2), (f"SGST @ {inv['tax_rate'] * 50:g}%", tax / 2)]
    rows.append(("Grand Total", sub + tax))
    for label, val in rows:
        c.setFont("Helvetica-Bold" if label == "Grand Total" else "Helvetica", 9)
        c.drawString(330, y, label); c.drawRightString(W - 40, y, inr(val)); y -= 14
    c.setFont("Helvetica", 8)
    c.drawString(40, 60, "Payment terms: Net 30. Bank transfer only.")


def layout_service(c, inv):
    """Letter-style service bill: a single bundled line, GST embedded in the price."""
    c.setFont("Helvetica-Bold", 18)
    c.drawCentredString(W / 2, H - 55, inv["vendor_name"].upper())
    c.setFont("Helvetica", 9)
    c.drawCentredString(W / 2, H - 70, inv["vendor_address"] + "  |  GSTIN " + inv["vendor_gstin"])
    c.line(40, H - 80, W - 40, H - 80)
    c.setFont("Helvetica", 10)
    y = H - 105
    for txt in [f"Bill No: {inv['invoice_no']}", f"Date: {inv['date']}", f"Your PO Ref: {inv['po']}", "",
                f"To, {BUYER['name']}", BUYER["address"], f"Buyer GSTIN {BUYER['gstin']}"]:
        c.drawString(40, y, txt); y -= 14
    y -= 16
    c.setFont("Helvetica-Bold", 10)
    c.drawString(40, y, "Particulars"); c.drawRightString(380, y, "Qty"); c.drawRightString(470, y, "Rate")
    c.drawRightString(W - 40, y, "Amount")
    c.setFont("Helvetica", 10)
    total = 0
    for desc, qty, rate in inv["lines"]:
        y -= 18
        c.drawString(40, y, desc); c.drawRightString(380, y, str(qty)); c.drawRightString(470, y, inr(rate))
        c.drawRightString(W - 40, y, inr(qty * rate))
        total += qty * rate
    y -= 30
    c.setFont("Helvetica-Bold", 11)
    c.drawString(300, y, f"Total (incl. {int(inv['tax_rate'] * 100)}% GST)")
    c.drawRightString(W - 40, y, inr(total))
    c.setFont("Helvetica-Oblique", 9)
    c.drawString(40, y - 30, "Prices are inclusive of all taxes. Thank you for your business.")


def make_pdf(inv) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    {"classic": layout_classic, "service": layout_service}[inv["layout"]](c, inv)
    c.showPage()
    c.save()
    return buf.getvalue()


def scanify(pdf_bytes: bytes) -> bytes:
    """Rasterise to a slightly skewed, noisy greyscale image and wrap it in an image-only PDF (no text layer)."""
    page = pdfium.PdfDocument(pdf_bytes)[0]
    img = page.render(scale=200 / 72).to_pil().convert("L")
    img = img.rotate(0.7, expand=True, fillcolor=255).filter(ImageFilter.GaussianBlur(0.6))
    rnd = random.Random(7)
    px = img.load()
    for _ in range(img.width * img.height // 400):
        x, y = rnd.randrange(img.width), rnd.randrange(img.height)
        px[x, y] = rnd.choice([150, 190, 220])
    out = io.BytesIO()
    img.save(out, format="PDF", resolution=200)
    return out.getvalue()


SG = dict(vendor_name="Shree Ganesh Office Supplies Pvt Ltd", vendor_gstin="27AABCS1234F1Z5",
          vendor_address="14 Lamington Road, Grant Road, Mumbai 400007")
NIM = dict(vendor_name="Nimbus IT Solutions LLP", vendor_gstin="29AAKFN5678K1Z2",
           vendor_address="3rd Floor, Prestige Tech Park, Bengaluru 560103", igst=True)
CA = dict(vendor_name="CoolAir HVAC Services", vendor_gstin="27AAFCC9012L1Z8",
          vendor_address="Unit 7, Kurla Industrial Estate, Mumbai 400070")
KAV = dict(vendor_name="Kaveri Logistics Pvt Ltd", vendor_gstin="33AACCK3456M1Z1",
           vendor_address="21 GST Road, Guindy, Chennai 600032", igst=True)

SAMPLES = [
    # --- baseline
    ("01_happy_path.pdf", dict(SG, layout="classic", invoice_no="SG/26-27/4471", date="12-Nov-2026", po="PO-2026-0101",
        tax_rate=0.18, lines=[("A4 Copier Paper 75gsm (ream)", 200, 250.0), ("HP 88A Toner Cartridge", 20, 3500.0)])),
    # --- edge case 1: scanned image, no invoice number on the document
    ("02_scanned_no_invoice_number.pdf", dict(SG, layout="classic", invoice_no=None, date="18-Nov-2026", po="PO-2026-0109",
        tax_rate=0.18, scanned=True,
        lines=[("Floor cleaner 5L can", 40, 650.0), ("Garbage bags large pack of 30", 100, 140.0)])),
    # --- edge case 2: correct bill, single bundled line, GST embedded
    ("03_bundled_tax_inclusive.pdf", dict(CA, layout="service", invoice_no="CA/26-27/0193", date="05-Nov-2026",
        po="PO-2026-0102", tax_rate=0.18,
        lines=[("Annual maintenance package FY26-27 (all visits, filters, gas)", 1, 118000.0)])),
    # --- edge case 3a: one PO split across three invoices, ends 0.8% over (inside tolerance)
    ("04a_split_po_part1.pdf", dict(KAV, layout="classic", invoice_no="KL/1101", date="31-Jul-2026", po="PO-2026-0103",
        tax_rate=0.18, lines=[("Outbound freight services Jul 2026", 1, 200000.0)])),
    ("04b_split_po_part2.pdf", dict(KAV, layout="classic", invoice_no="KL/1102", date="31-Aug-2026", po="PO-2026-0103",
        tax_rate=0.18, lines=[("Outbound freight services Aug 2026", 1, 150000.0)])),
    ("04c_split_po_part3_within_tolerance.pdf", dict(KAV, layout="classic", invoice_no="KL/1103", date="30-Sep-2026",
        po="PO-2026-0103", tax_rate=0.18, lines=[("Outbound freight services Sep 2026", 1, 154000.0)])),
    # --- edge case 3b: split PO that overruns beyond tolerance
    ("05a_split_po_overrun_part1.pdf", dict(KAV, layout="classic", invoice_no="KL/1201", date="31-Aug-2026",
        po="PO-2026-0104", tax_rate=0.18, lines=[("Warehousing and handling services Jul-Aug 2026", 1, 150000.0)])),
    ("05b_split_po_overrun_part2.pdf", dict(KAV, layout="classic", invoice_no="KL/1202", date="30-Sep-2026",
        po="PO-2026-0104", tax_rate=0.18, lines=[("Warehousing and handling services Sep 2026", 1, 168000.0)])),
    # --- edge case 4a: no PO number, reference implies one PO clearly
    ("06_implied_po_single_candidate.pdf", dict(NIM, layout="classic", invoice_no="NIT/2026/0877", date="20-Nov-2026",
        po=None, ref="Q3 laptop refresh - Priya (IT)", tax_rate=0.18,
        lines=[("Laptop Dell Latitude 5450 i7 16GB", 25, 72000.0)])),
    # --- edge case 4b: no PO number, two POs fit almost equally
    ("07_implied_po_ambiguous.pdf", dict(NIM, layout="classic", invoice_no="NIT/2026/0912", date="24-Nov-2026",
        po=None, ref="27in monitors", tax_rate=0.18, lines=[("Dell P2723 27in Monitor", 10, 18200.0)])),
    # --- baseline: vendor not in vendor master
    ("08_unapproved_vendor.pdf", dict(vendor_name="QuickFix Traders", vendor_gstin="27AAQFQ0000Q1Z0",
        vendor_address="Shop 4, Crawford Market, Mumbai 400001", layout="classic", invoice_no="QF-0091",
        date="22-Nov-2026", po="PO-2026-0101", tax_rate=0.18, lines=[("HP 88A Toner Cartridge", 20, 3400.0)])),
]


def main():
    OUT.mkdir(exist_ok=True)
    for name, inv in SAMPLES:
        pdf = make_pdf(inv)
        if inv.get("scanned"):
            pdf = scanify(pdf)
        (OUT / name).write_bytes(pdf)
        print("wrote", name)


if __name__ == "__main__":
    main()
