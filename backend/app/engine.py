"""The invoice case pipeline: every stage records what it saw, what it did and what it concluded."""
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

import yaml
from rapidfuzz import fuzz

from . import extract as ex
from .db import Invoice, PurchaseOrder, SessionLocal, Vendor

RULES_PATH = Path(__file__).parent / "rules.yaml"
CRITICAL = ["vendor_name", "invoice_no", "invoice_date", "total"]
SEV_ORDER = {"info": 0, "warn": 1, "review": 2, "reject": 3}


def load_rules():
    return yaml.safe_load(RULES_PATH.read_text())


def inr(x):
    """Indian digit grouping: 1180000 -> ₹11,80,000.00"""
    if x is None:
        return "₹ -"
    whole, frac = f"{abs(x):.2f}".split(".")
    if len(whole) > 3:
        head, tail, groups = whole[:-3], whole[-3:], []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        whole = ",".join(([head] if head else []) + groups + [tail])
    return ("-" if x < 0 else "") + "₹" + whole + "." + frac


def consumes_po(inv) -> bool:
    """Does this stored case count against its PO's balance? Approved and in-review cases do (committed
    exposure); rejected cases and suspected duplicates do not - otherwise a re-submission double-counts."""
    codes = {f["code"] for f in ((inv.result or {}).get("findings") or [])}
    return bool(inv.po_number and inv.net_amount and inv.decision in ("APPROVE", "REVIEW")
                and not codes & {"DUPLICATE_INVOICE", "POSSIBLE_DUPLICATE"})


def norm_inv_no(s):
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper()) or None


def parse_date(s):
    for fmt in ("%d-%b-%Y", "%d %b %Y", "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt)
        except (ValueError, TypeError):
            pass
    return None


class Case:
    def __init__(self, rules):
        self.rules = rules
        self.steps, self.findings = [], []
        self._t = None

    def step(self, name, title):
        self._cur = {"name": name, "title": title, "status": "ok", "summary": "", "details": {}, "findings": []}
        self._t = time.perf_counter()
        return self._cur

    def end(self, summary, **details):
        s = self._cur
        s["summary"], s["details"] = summary, details
        s["duration_ms"] = round((time.perf_counter() - self._t) * 1000, 1)
        sev = max([SEV_ORDER[f["severity"]] for f in s["findings"]] + [0])
        s["status"] = ["ok", "warn", "attention", "fail"][sev]
        self.steps.append(s)

    def find(self, code, severity, message, owner_key=None, question=None, evidence=None):
        f = {"code": code, "severity": severity, "message": message, "step": self._cur["name"],
             "owner": self.rules["routing"].get(owner_key) if owner_key else None,
             "question": question, "evidence": evidence or {}}
        self._cur["findings"].append(f)
        self.findings.append(f)


# ====================================================================== pipeline
def process(path: str, file_name: str, exclude_id: int | None = None) -> dict:
    rules = load_rules()
    c = Case(rules)
    with SessionLocal() as s:
        # history "as of" this case's arrival: on a re-run only earlier cases count
        history = [i for i in s.query(Invoice).all() if exclude_id is None or i.id < exclude_id]
        vendors = s.query(Vendor).all()
        pos = s.query(PurchaseOrder).all()

    # 1. INGEST ---------------------------------------------------------
    c.step("ingest", "Read document")
    doc = ex.ingest(path, rules)
    scanned = doc["mode"] == "scanned"
    if scanned:
        c.find("SCANNED_DOCUMENT", "info",
               f"No text layer ({doc['native_chars']} chars) - treated as scanned image and read with "
               f"{doc['ocr_engine'] or 'NO OCR ENGINE'}"
               + (f" (mean OCR confidence {doc['ocr_mean_confidence']}%)" if doc["ocr_mean_confidence"] else ""))
    c.end(f"{doc['pages']} page(s), {'scanned image -> OCR' if scanned else 'machine-readable text'}",
          mode=doc["mode"], native_chars=doc["native_chars"], ocr_engine=doc["ocr_engine"],
          ocr_mean_confidence=doc["ocr_mean_confidence"], text=doc["text"][:4000])

    # 2. EXTRACT --------------------------------------------------------
    c.step("extract", "Extract fields")
    fields = ex.parse_text(doc["text"], scanned)
    llm_notes, llm_used = [], False
    missing_before = [k for k in CRITICAL + ["po_number"] if fields[k]["value"] is None]
    if ex.llm_available() and (scanned or missing_before):
        try:
            ex.merge_llm(fields, ex.llm_extract(doc["text"], doc.get("_images")), llm_notes)
            llm_used = True
        except Exception as e:  # LLM is optional: never break the case because of it
            llm_notes.append(f"LLM unavailable: {e}")
    # cross-validation: if lines/subtotal/tax/total reconcile, amounts are confirmed by arithmetic
    items = fields["line_items"]["value"] or []
    lines_sum = round(sum(i["amount"] for i in items), 2) if items else None
    tol = rules["tax"]["arithmetic_tolerance_abs"]
    sub, tax, tot = (fields[k]["value"] for k in ("subtotal", "tax_amount", "total"))
    if tot is not None and ((sub is not None and tax is not None and abs(sub + tax - tot) <= tol) or
                            (fields["tax_mode"]["value"] == "inclusive" and lines_sum and abs(lines_sum - tot) <= tol)):
        for k in ("subtotal", "tax_amount", "total", "line_items"):
            if fields[k]["value"] is not None:
                fields[k]["confidence"] = max(fields[k]["confidence"], 0.92)
                fields[k]["source"] += "+arithmetic-verified"
    missing = [k for k in CRITICAL if fields[k]["value"] is None]
    # vendor identity rests on GSTIN when present, so a shaky header read of the name is not critical
    low = [k for k in CRITICAL if fields[k]["value"] is not None
           and not (k == "vendor_name" and fields["vendor_gstin"]["value"])
           and fields[k]["confidence"] < rules["extraction"]["min_field_confidence"]]
    for k in missing:
        q = {"invoice_no": "Obtain the invoice number from the vendor (needed for duplicate control and GST input credit).",
             "invoice_date": "Confirm the invoice date with the vendor.",
             "total": "Confirm the invoice total - it could not be located on the document.",
             "vendor_name": "Identify the issuing vendor."}[k]
        c.find(f"MISSING_{k.upper()}", "review", f"Critical field '{k}' not present on the document", "extraction", q)
    for k in low:
        c.find("LOW_CONFIDENCE_FIELD", "review",
               f"'{k}' read as '{fields[k]['value']}' with confidence {fields[k]['confidence']} "
               f"(< {rules['extraction']['min_field_confidence']})", "extraction",
               f"Check '{k}' against the document image.")
    c.end(f"{sum(1 for v in fields.values() if v['value'] is not None)}/{len(fields)} fields found"
          + (f"; missing: {', '.join(missing)}" if missing else "") + ("; LLM assisted" if llm_used else ""),
          fields=fields, llm_used=llm_used, llm_available=ex.llm_available(), llm_notes=llm_notes)

    def v(k):
        return fields[k]["value"]

    # 3. VENDOR ---------------------------------------------------------
    c.step("vendor", "Validate vendor against vendor master")
    vendor, how = None, None
    if v("vendor_gstin"):
        vendor = next((x for x in vendors if x.gstin == v("vendor_gstin")), None)
        how = "GSTIN exact match" if vendor else None
    if not vendor and v("vendor_name"):
        best = max(((max(fuzz.token_set_ratio(v("vendor_name").lower(), n.lower()) for n in [x.name] + (x.aliases or [])), x)
                    for x in vendors), key=lambda t: t[0])
        if best[0] >= 88:
            vendor, how = best[1], f"name fuzzy match ({best[0]:.0f}%)"
    if not vendor:
        c.find("VENDOR_NOT_APPROVED", "reject",
               f"'{v('vendor_name')}' (GSTIN {v('vendor_gstin')}) is not in the approved vendor master",
               "vendor", "Should this vendor be onboarded? Payment cannot be made to an unapproved vendor.")
    elif vendor.status != "approved":
        c.find("VENDOR_INACTIVE", "reject", f"Vendor {vendor.name} status is '{vendor.status}'", "vendor")
    c.end(f"{vendor.name} ({vendor.id}) via {how}" if vendor else "Vendor not found in master",
          vendor=({"id": vendor.id, "name": vendor.name, "gstin": vendor.gstin} if vendor else None), method=how)

    # 4. VALIDATE (arithmetic + tax) -------------------------------------
    c.step("validate", "Arithmetic and tax")
    rate = v("tax_rate") or 0.18
    net, tax_amt, total = None, None, v("total")
    checks = []
    if v("tax_mode") == "inclusive" and total is not None:
        net = round(total / (1 + rate), 2)
        tax_amt = round(total - net, 2)
        checks.append(f"Tax is embedded in price ('{fields['tax_mode']['raw']}'): net = {inr(total)} / {1 + rate:.2f} = {inr(net)}, GST = {inr(tax_amt)}")
        c.find("TAX_INCLUSIVE_DETECTED", "warn",
               f"Invoice prices include GST; net value {inr(net)} derived for PO comparison (a naive gross-vs-net "
               f"compare would show a false {rate * 100:.0f}% variance)")
        if lines_sum is not None and abs(lines_sum - total) > tol:
            c.find("ARITHMETIC_MISMATCH", "review", f"Lines sum {inr(lines_sum)} != total {inr(total)}", "extraction",
                   "Which figure is correct - the line amounts or the total?")
    else:
        net, tax_amt = v("subtotal"), v("tax_amount")
        if net is None and lines_sum is not None:
            net = lines_sum
        if lines_sum is not None and net is not None:
            ok = abs(lines_sum - net) <= tol
            checks.append(f"Sum of lines {inr(lines_sum)} vs subtotal {inr(net)}: {'OK' if ok else 'MISMATCH'}")
            if not ok:
                c.find("ARITHMETIC_MISMATCH", "review", f"Line items sum to {inr(lines_sum)} but subtotal says {inr(net)}",
                       "extraction", "Confirm the correct taxable value with the vendor.")
        if None not in (net, tax_amt, total):
            ok = abs(net + tax_amt - total) <= tol
            checks.append(f"Subtotal {inr(net)} + tax {inr(tax_amt)} = {inr(net + tax_amt)} vs total {inr(total)}: {'OK' if ok else 'MISMATCH'}")
            if not ok:
                c.find("ARITHMETIC_MISMATCH", "review", f"Subtotal + tax != total ({inr(net + tax_amt)} vs {inr(total)})",
                       "extraction", "Confirm the correct total with the vendor.")
            eff = tax_amt / net if net else 0
            if not any(abs(eff - r) < 0.002 for r in rules["tax"]["gst_rates"]):
                c.find("UNUSUAL_TAX_RATE", "review", f"Effective tax rate {eff * 100:.2f}% is not a standard GST slab",
                       "extraction", "Verify GST rate and HSN/SAC classification.")
            else:
                checks.append(f"Effective GST rate {eff * 100:.0f}% is a valid slab")
    c.end("; ".join(checks[-2:]) or "Not enough amounts to check", checks=checks, net_amount=net, tax_amount=tax_amt,
          total=total, tax_mode=v("tax_mode"))

    # 5. DUPLICATES -----------------------------------------------------
    c.step("duplicates", "Duplicate check")
    same_vendor = [h for h in history if vendor and h.vendor_id == vendor.id]
    inv_norm = norm_inv_no(v("invoice_no"))
    if inv_norm:
        dup = next((h for h in same_vendor if h.invoice_no_norm == inv_norm), None)
        if dup:
            c.find("DUPLICATE_INVOICE", "reject",
                   f"Invoice {v('invoice_no')} from this vendor was already processed as case #{dup.id} "
                   f"({dup.decision}, {dup.file_name})", "duplicate", evidence={"case_id": dup.id})
        c.end(f"Primary key (vendor + normalised invoice no. '{inv_norm}'): "
              + ("DUPLICATE found" if dup else f"no match in {len(same_vendor)} prior invoice(s) from vendor"),
              method="primary", key=inv_norm)
    else:
        win = rules["duplicates"]["fallback_window_days"]
        d = parse_date(v("invoice_date"))
        near = [h for h in same_vendor if total is not None and h.total_amount is not None and abs(h.total_amount - total) < 1
                and (d is None or parse_date(h.invoice_date) is None or abs(parse_date(h.invoice_date) - d) <= timedelta(days=win))]
        if near:
            c.find("POSSIBLE_DUPLICATE", "review",
                   f"No invoice number, and case #{near[0].id} from the same vendor has the same total {inr(total)} within {win} days",
                   "duplicate", "Is this a re-submission of the earlier invoice?", {"case_id": near[0].id})
        else:
            c.find("DUPLICATE_CHECK_DEGRADED", "warn",
                   f"Invoice number missing - primary duplicate key unavailable; fallback check (vendor + total + "
                   f"{win}-day window) found no match")
        c.end(f"Fallback check (vendor + amount + date window): {len(near)} possible match(es)", method="fallback")

    # 6. PO MATCH -------------------------------------------------------
    c.step("po_match", "Match to purchase order")
    po, po_basis, candidates = None, None, []
    billed_by_po = {}
    for h in history:
        if consumes_po(h):
            billed_by_po.setdefault(h.po_number, []).append(h)
    if v("po_number"):
        po = next((p for p in pos if p.po_number == v("po_number")), None)
        po_basis = "explicit"
        if not po:
            c.find("PO_NOT_FOUND", "review", f"PO {v('po_number')} quoted on invoice does not exist", "po",
                   "Which PO should this invoice be booked against?")
        elif po.vendor_id != (vendor.id if vendor else None):
            c.find("PO_VENDOR_MISMATCH", "review", f"{po.po_number} belongs to another vendor ({po.vendor_id})", "po",
                   "Confirm the correct PO for this vendor.")
    elif vendor:
        w = rules["matching"]["implied_po"]["weights"]
        inv_items = " ".join(i["description"] for i in items)
        for p in [p for p in pos if p.vendor_id == vendor.id]:
            remaining = p.net_amount - sum(h.net_amount for h in billed_by_po.get(p.po_number, []))
            diff = abs((net or 0) - remaining) / remaining if remaining > 0 else 1
            s_amt = max(0.0, 1 - diff / 0.10)
            s_items = fuzz.token_set_ratio(inv_items.lower(), " ".join(l["description"] for l in p.lines).lower()) / 100
            ref_txt = f"{p.description} {p.requester} {p.department}".lower()
            s_ref = fuzz.token_set_ratio((v("reference") or "").lower(), ref_txt) / 100 if v("reference") else 0
            score = w["amount"] * s_amt + w["items"] * s_items + w["reference"] * s_ref
            candidates.append({"po_number": p.po_number, "description": p.description, "requester": p.requester,
                               "department": p.department, "po_net": p.net_amount, "remaining": remaining,
                               "score": round(score, 3), "amount_score": round(s_amt, 2),
                               "items_score": round(s_items, 2), "reference_score": round(s_ref, 2)})
        candidates.sort(key=lambda x: -x["score"])
        ip = rules["matching"]["implied_po"]
        top = candidates[0] if candidates else None
        gap = top["score"] - candidates[1]["score"] if len(candidates) > 1 else 1
        if top and top["score"] >= ip["min_score"] and gap >= ip["min_gap"]:
            po = next(p for p in pos if p.po_number == top["po_number"])
            po_basis = "inferred"
            c.find("PO_INFERRED", "review",
                   f"No PO number on invoice. Best candidate {po.po_number} '{po.description}' (requester {po.requester}) "
                   f"scores {top['score']:.2f}, {gap:.2f} ahead of next", "po",
                   f"Confirm invoice belongs to {po.po_number} (requester {po.requester}) and ask vendor to quote PO numbers.")
        elif top:
            close = [x for x in candidates if top["score"] - x["score"] < ip["min_gap"]]
            c.find("PO_AMBIGUOUS", "review",
                   f"No PO number on invoice and {len(close)} open POs fit similarly ("
                   + ", ".join(f"{x['po_number']} {x['score']:.2f}" for x in close) + ") - not guessing", "po",
                   "Which PO is this for? " + " or ".join(f"{x['po_number']} ({x['department']}, {x['requester']})" for x in close) + "?")
        else:
            c.find("NO_PO", "review", "No PO number and no open PO for this vendor", "po", "Is this a non-PO spend? Who approves it?")

    po_view = None
    if po and po.vendor_id != (vendor.id if vendor else None):
        po_view = {"po_number": po.po_number, "basis": po_basis, "description": po.description, "vendor_mismatch": True}
        po = None
    if po:
        prior = billed_by_po.get(po.po_number, [])
        prior_amt = round(sum(h.net_amount for h in prior), 2)
        cum = round(prior_amt + (net or 0), 2)
        tol_amt = min(po.net_amount * rules["matching"]["amount_tolerance_pct"] / 100, rules["matching"]["amount_tolerance_abs"])
        over = round(cum - po.net_amount, 2)
        po_view = {"po_number": po.po_number, "basis": po_basis, "description": po.description, "requester": po.requester,
                   "department": po.department, "po_net": po.net_amount, "lines": po.lines,
                   "prior_invoices": [{"case_id": h.id, "invoice_no": h.invoice_no, "net": h.net_amount, "decision": h.decision} for h in prior],
                   "prior_billed": prior_amt, "this_invoice": net, "cumulative": cum, "tolerance": round(tol_amt, 2), "over_by": over}
        dup_of = next((f for f in c.findings if f["code"] in ("DUPLICATE_INVOICE", "POSSIBLE_DUPLICATE")), None)
        if dup_of and net is not None:
            c.find("PO_CONSUMPTION_SKIPPED", "info",
                   f"PO balance not evaluated: this looks like a re-submission of case #{dup_of['evidence'].get('case_id')}, "
                   f"so counting it would double-bill the PO. Resolve the duplicate question first.")
        elif net is not None:
            if over > tol_amt:
                c.find("PO_OVERBILLED", "review",
                       f"Cumulative billing {inr(cum)} exceeds PO value {inr(po.net_amount)} by {inr(over)} "
                       f"({over / po.net_amount * 100:.1f}%; tolerance {inr(tol_amt)}). Prior invoices: {inr(prior_amt)} "
                       f"across {len(prior)} invoice(s)", "amount",
                       f"Approve the {inr(over)} overrun via a PO amendment, or ask the vendor for a revised invoice of "
                       f"{inr(po.net_amount - prior_amt)} (the remaining PO balance)?")
            elif over > 0:
                c.find("VARIANCE_WITHIN_TOLERANCE", "warn",
                       f"Cumulative billing {inr(cum)} exceeds PO {inr(po.net_amount)} by {inr(over)} "
                       f"({over / po.net_amount * 100:.2f}%) - within tolerance {inr(tol_amt)}; PO now fully consumed")
            elif prior or cum < po.net_amount - 1:
                c.find("PARTIAL_BILLING", "info",
                       f"Partial billing against PO: {inr(cum)} of {inr(po.net_amount)} billed after this invoice "
                       f"({len(prior)} prior invoice(s)); remaining {inr(po.net_amount - cum)}")
        # line level
        qty_lines = [l for l in po.lines if l.get("billing") == "qty"]
        if items and qty_lines and len(items) < len(qty_lines) and len(items) == 1:
            c.find("HEADER_LEVEL_MATCH", "warn",
                   f"Invoice bundles {len(qty_lines)} PO lines into one ('{items[0]['description']}'); "
                   f"line-level match impossible, matched on net value instead")
        elif items and qty_lines:
            ptol = rules["matching"]["unit_price_tolerance_pct"]
            for it in items:
                best = max(qty_lines, key=lambda l: fuzz.token_set_ratio(it["description"].lower(), l["description"].lower()))
                sim = fuzz.token_set_ratio(it["description"].lower(), best["description"].lower())
                if sim < 70:
                    c.find("LINE_NOT_ON_PO", "review", f"Line '{it['description']}' has no matching PO line", "po",
                           "Was this item ordered?")
                    continue
                var = (it["unit_price"] - best["unit_price"]) / best["unit_price"] * 100
                if abs(var) > ptol:
                    c.find("PRICE_VARIANCE", "review",
                           f"'{it['description']}' billed at {inr(it['unit_price'])} vs PO {inr(best['unit_price'])} ({var:+.1f}%, tolerance {ptol}%)",
                           "amount", "Accept the price change (PO amendment) or request a credit note?")
                if it["qty"] > best["qty"]:
                    c.find("QTY_EXCEEDS_PO", "review", f"'{it['description']}' qty {it['qty']:g} > PO qty {best['qty']}",
                           "amount", "Was the extra quantity ordered and received?")
        if not any(f["step"] == "po_match" and f["severity"] in ("review", "reject") for f in c.findings) and po_basis == "explicit":
            c.find("PO_MATCHED", "info", f"Matched {po.po_number} within tolerance")
    c.end(f"{po.po_number} ({po_basis})" if po else ("No PO resolved" + (f"; {len(candidates)} candidate(s) scored" if candidates else "")),
          po=po_view, candidates=candidates)

    # 7. APPROVAL GATES ---------------------------------------------------
    c.step("approval", "Approval gates")
    limit = rules["approval"]["auto_approve_limit"]
    if net is not None and net > limit:
        c.find("ABOVE_AUTO_APPROVE_LIMIT", "review", f"Net value {inr(net)} exceeds auto-approval limit {inr(limit)}",
               "approval", f"Approve payment of {inr(total)}?")
    c.end(f"Auto-approve limit {inr(limit)}: " + ("exceeded" if net and net > limit else "within"))

    # 8. DECIDE ---------------------------------------------------------
    c.step("decide", "Decision")
    worst = max([SEV_ORDER[f["severity"]] for f in c.findings] + [0])
    decision = {3: "REJECT", 2: "REVIEW"}.get(worst, "APPROVE")
    blockers = [f for f in c.findings if SEV_ORDER[f["severity"]] == worst and worst >= 2]
    notes = [f for f in c.findings if f["severity"] == "warn"]
    vend = vendor.name if vendor else v("vendor_name")
    if decision == "APPROVE":
        headline = f"Approve {inr(total)} to {vend} against {po.po_number}" + (" - with notes" if notes else " - touchless")
        action = "Post invoice and schedule payment per terms."
    elif decision == "REJECT":
        headline = f"Reject: {blockers[0]['message']}"
        action = "Return to vendor / notify AP lead. Do not post."
    else:
        headline = f"Hold for review: {blockers[0]['message']}" + (f" (+{len(blockers) - 1} more)" if len(blockers) > 1 else "")
        action = "Hold - route to owner(s) below; everything else has been checked."
    gates = {
        "fields_reliable": not any(f["step"] == "extract" and f["severity"] in ("review", "reject") for f in c.findings),
        "vendor_verified": vendor is not None,
        "not_duplicate": not any(f["step"] == "duplicates" and f["severity"] in ("review", "reject") for f in c.findings),
        "po_matched_within_tolerance": po is not None and po_basis == "explicit" and not any(
            f["step"] == "po_match" and f["severity"] in ("review", "reject") for f in c.findings),
        "arithmetic_ok": not any(f["step"] == "validate" and f["severity"] in ("review", "reject") for f in c.findings),
        "no_approval_gate": not any(f["step"] == "approval" for f in c.findings),
    }
    c.end(headline, decision=decision, gates=gates)

    return {
        "decision": decision, "headline": headline, "recommended_action": action,
        "open_questions": [{"owner": b["owner"], "question": b["question"], "code": b["code"], "message": b["message"]}
                           for b in blockers if decision != "APPROVE"],
        "notes": [n["message"] for n in notes], "gates": gates, "findings": c.findings, "steps": c.steps,
        "summary": {"vendor_id": vendor.id if vendor else None, "vendor": vend, "invoice_no": v("invoice_no"),
                    "invoice_no_norm": inv_norm, "invoice_date": v("invoice_date"),
                    "po_number": po.po_number if po else None, "po_basis": po_basis, "net": net, "tax": tax_amt,
                    "total": total, "scanned": scanned},
    }


def save_case(path, file_name, result, case_id=None) -> int:
    s_ = result["summary"]
    with SessionLocal() as s:
        inv = s.get(Invoice, case_id) if case_id else Invoice(file_name=file_name, file_path=path)
        inv.vendor_id, inv.invoice_no, inv.invoice_no_norm = s_["vendor_id"], s_["invoice_no"], s_["invoice_no_norm"]
        inv.invoice_date, inv.po_number, inv.net_amount, inv.total_amount = s_["invoice_date"], s_["po_number"], s_["net"], s_["total"]
        inv.decision, inv.headline, inv.result = result["decision"], result["headline"], result
        if not case_id:
            s.add(inv)
        s.commit()
        return inv.id
