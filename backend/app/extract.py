"""Ingest + extraction: PDF -> text (native or OCR) -> structured fields with confidence and source."""
import base64
import io
import json
import os
import re
import shutil

import pdfplumber
import pypdfium2 as pdfium

AMT = r"(-?[\d,]+\.\d{2})"


def parse_amount(s):
    if s is None:
        return None
    try:
        return float(str(s).replace(",", "").replace("INR", "").replace("Rs.", "").strip())
    except ValueError:
        return None


def field(value, confidence, source, raw=None):
    return {"value": value, "confidence": round(confidence, 2) if value is not None else 0.0,
            "source": source if value is not None else None, "raw": raw}


# ------------------------------------------------------------------ ingest
def ingest(path: str, rules: dict) -> dict:
    """Read the PDF. Decide native-text vs scanned and obtain text accordingly."""
    with pdfplumber.open(path) as pdf:
        pages = len(pdf.pages)
        text = "\n".join((p.extract_text() or "") for p in pdf.pages)
    native_chars = len(text.strip())
    info = {"pages": pages, "native_chars": native_chars, "mode": "native", "ocr_engine": None,
            "ocr_mean_confidence": None, "text": text}
    if native_chars >= rules["extraction"]["scanned_text_threshold"] * pages:
        return info

    info["mode"] = "scanned"
    images = [p.render(scale=300 / 72).to_pil() for p in pdfium.PdfDocument(path)]
    if shutil.which("tesseract"):
        import pytesseract
        txt, confs = [], []
        for img in images:
            txt.append(pytesseract.image_to_string(img, config="--psm 6"))
            d = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT)
            confs += [float(c) for c in d["conf"] if str(c) not in ("-1", "-1.0")]
        info.update(text="\n".join(txt), ocr_engine="tesseract",
                    ocr_mean_confidence=round(sum(confs) / len(confs), 1) if confs else None)
    else:
        info.update(text="", ocr_engine=None)
    info["_images"] = images
    return info


# ------------------------------------------------------------------ deterministic parser
LINE_RE = re.compile(r"^(?:\d{1,3}\.?\s+)?(?P<desc>[A-Za-z].*?)\s+(?P<qty>\d+(?:\.\d+)?)\s+" + AMT + r"\s+" + AMT + r"\s*$")


def parse_text(text: str, scanned: bool) -> dict:
    base = 0.75 if scanned else 0.95
    src = "ocr+regex" if scanned else "text+regex"
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    out = {}

    def find(pattern, conf=base, flags=re.I):
        m = re.search(pattern, text, flags)
        return field(m.group(1).strip(), conf, src, m.group(0).strip()) if m else field(None, 0, None)

    out["invoice_no"] = find(r"(?:Invoice\s*(?:No|Number|#)|Bill\s*No)\.?\s*[:\-]?\s*([A-Z0-9][A-Z0-9/\-]{2,})")
    out["invoice_date"] = find(r"(?:Invoice\s*Date|Date)\s*[:\-]?\s*(\d{1,2}[-/ ][A-Za-z]{3}[-/ ]\d{4}|\d{1,2}[/-]\d{1,2}[/-]\d{4})")
    out["po_number"] = find(r"(?:PO|P\.O\.|Purchase\s*Order)\s*(?:No|Ref|Number)?\.?\s*[:\-]?\s*(PO[-\s]?\d{4}[-\s]?\d{3,4})")
    if out["po_number"]["value"]:
        out["po_number"]["value"] = re.sub(r"\s", "-", out["po_number"]["value"].upper())
    out["reference"] = find(r"(?<!PO )(?<!Your PO )Ref\.?\s*:\s*(.+)")
    out["vendor_gstin"] = find(r"(?<!Buyer )GSTIN\s*[:\-]?\s*([0-9]{2}[A-Z0-9]{13})")
    header = lines[0] if lines else None
    if header:
        header = re.sub(r"\s*TAX INVOICE\s*$", "", header, flags=re.I).strip()
    out["vendor_name"] = field(header, base - 0.1, src, lines[0] if lines else None)

    items = []
    for l in lines:
        m = LINE_RE.match(l)
        if m and not re.match(r"(sub\s*total|total|grand|cgst|sgst|igst)", m.group("desc"), re.I):
            items.append({"description": m.group("desc").strip(), "qty": float(m.group("qty")),
                          "unit_price": parse_amount(m.group(3)), "amount": parse_amount(m.group(4))})
    out["line_items"] = field(items or None, base, src)

    def labelled(label_re):
        vals = []
        for l in lines:
            m = re.match(label_re + r".*?" + AMT + r"\s*$", l, re.I)
            if m:
                vals.append((parse_amount(m.group(1)), l))
        return vals

    sub = labelled(r"(?:Sub\s*Total|Taxable\s*Value)\b")
    out["subtotal"] = field(sub[-1][0], base, src, sub[-1][1]) if sub else field(None, 0, None)
    taxes = labelled(r"(?:CGST|SGST|IGST|GST)\b")
    out["tax_amount"] = field(round(sum(v for v, _ in taxes), 2), base, src, " | ".join(r for _, r in taxes)) \
        if taxes else field(None, 0, None)
    tot = labelled(r"(?:Grand\s*Total|Total\s*Amount|Amount\s*Payable|Invoice\s*Total|Total)\b")
    out["total"] = field(tot[-1][0], base, src, tot[-1][1]) if tot else field(None, 0, None)

    incl = re.search(r"incl(?:\.|usive)?\s*(?:of\s*)?(?:(\d{1,2})\s*%\s*)?(?:GST|all taxes)", text, re.I)
    rate = re.search(r"(?:GST|IGST|CGST)\s*@?\s*(\d{1,2}(?:\.\d+)?)\s*%", text, re.I) or \
        re.search(r"(\d{1,2})\s*%\s*GST", text, re.I)
    out["tax_mode"] = field("inclusive" if incl else ("exclusive" if taxes else "unknown"), base, src,
                            incl.group(0) if incl else None)
    r = float(rate.group(1)) / 100 if rate else None
    if r and taxes and re.search(r"CGST", text, re.I):
        r = r * 2  # CGST 9% + SGST 9% => 18%
    out["tax_rate"] = field(r, base, src, rate.group(0) if rate else None)
    return out


# ------------------------------------------------------------------ optional LLM (Claude)
LLM_FIELDS = ["vendor_name", "vendor_gstin", "invoice_no", "invoice_date", "po_number", "reference",
              "subtotal", "tax_amount", "total", "tax_mode", "tax_rate"]


def llm_available() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def llm_extract(text: str, images=None) -> dict:
    """Ask Claude for the same fields. Used only to fill gaps / cross-check; never to decide."""
    import anthropic
    client = anthropic.Anthropic()
    content = []
    for img in (images or [])[:2]:
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                    "data": base64.b64encode(buf.getvalue()).decode()}})
    content.append({"type": "text", "text": (
        "Extract these fields from this vendor invoice and reply with ONLY a JSON object. Use null when a field is "
        "genuinely absent - never guess. Keys: " + ", ".join(LLM_FIELDS) +
        ", line_items (list of {description, qty, unit_price, amount}). Amounts as numbers. tax_mode is "
        "'inclusive' or 'exclusive'. tax_rate as a fraction (0.18).\n\nInvoice text (may be empty for scans):\n" + text)})
    msg = client.messages.create(model=os.environ.get("LLM_MODEL", "claude-sonnet-5-5"), max_tokens=1500,
                                 messages=[{"role": "user", "content": content}])
    raw = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
    m = re.search(r"\{.*\}", raw, re.S)
    return json.loads(m.group(0)) if m else {}


def merge_llm(fields: dict, llm: dict, notes: list):
    """Fill missing / low-confidence fields from the LLM; flag disagreements."""
    for k in LLM_FIELDS + ["line_items"]:
        lv = llm.get(k)
        cur = fields.get(k) or field(None, 0, None)
        if lv in (None, "", []):
            continue
        if cur["value"] is None:
            fields[k] = field(lv, 0.8, "llm")
            notes.append(f"{k}: filled by LLM ({lv})")
        elif k in ("subtotal", "tax_amount", "total") and abs(float(lv) - float(cur["value"])) > 1:
            cur["confidence"] = min(cur["confidence"], 0.6)
            notes.append(f"{k}: parser={cur['value']} vs LLM={lv} - disagreement, confidence lowered")
        elif cur["value"] == lv or str(cur["value"]).upper() == str(lv).upper():
            cur["confidence"] = max(cur["confidence"], 0.97)
            cur["source"] = (cur["source"] or "") + "+llm-confirmed"
