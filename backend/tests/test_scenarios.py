"""End-to-end scenario tests. Uses a separate database (zamp_ap_test) so the demo data is untouched.

Run from backend/:  ../.venv/bin/python -m pytest -q
"""
import os
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://localhost/zamp_ap_test")
os.environ.pop("ANTHROPIC_API_KEY", None)  # tests must pass on the deterministic path alone

import pytest  # noqa: E402

from app.db import init_db  # noqa: E402
from app.engine import inr, process, save_case  # noqa: E402

S = Path(__file__).resolve().parent.parent / "samples"


def run(name):
    r = process(str(S / name), name)
    save_case(str(S / name), name, r)
    return r, {f["code"] for f in r["findings"]}


@pytest.fixture(autouse=True)
def fresh_db():
    init_db(reset=True)


def test_happy_path_is_touchless():
    r, codes = run("01_happy_path.pdf")
    assert r["decision"] == "APPROVE" and all(r["gates"].values())
    assert "PO_MATCHED" in codes


def test_exact_duplicate_rejected():
    run("01_happy_path.pdf")
    r, codes = run("01_happy_path.pdf")
    assert r["decision"] == "REJECT" and "DUPLICATE_INVOICE" in codes


def test_edge1_scanned_without_invoice_number():
    r, codes = run("02_scanned_no_invoice_number.pdf")
    assert r["summary"]["scanned"]
    assert r["decision"] == "REVIEW"
    assert {"SCANNED_DOCUMENT", "MISSING_INVOICE_NO", "DUPLICATE_CHECK_DEGRADED"} <= codes
    assert r["summary"]["po_number"] == "PO-2026-0109"  # everything else still got checked
    assert r["summary"]["total"] == 47200.0


def test_edge2_bundled_line_tax_inclusive_is_not_a_variance():
    r, codes = run("03_bundled_tax_inclusive.pdf")
    assert r["decision"] == "APPROVE"
    assert {"TAX_INCLUSIVE_DETECTED", "HEADER_LEVEL_MATCH"} <= codes
    assert abs(r["summary"]["net"] - 100000) < 1


def test_edge3_split_po_within_tolerance():
    for n in ("04a_split_po_part1.pdf", "04b_split_po_part2.pdf"):
        assert run(n)[0]["decision"] == "APPROVE"
    r, codes = run("04c_split_po_part3_within_tolerance.pdf")
    assert r["decision"] == "APPROVE" and "VARIANCE_WITHIN_TOLERANCE" in codes


def test_edge3_split_po_overrun_held():
    assert run("05a_split_po_overrun_part1.pdf")[0]["decision"] == "APPROVE"
    r, codes = run("05b_split_po_overrun_part2.pdf")
    assert r["decision"] == "REVIEW" and "PO_OVERBILLED" in codes


def test_edge3_same_invoice_alone_is_fine():
    """Invoice 3 is only a problem because of invoices 1 and 2 - history matters."""
    r, codes = run("04c_split_po_part3_within_tolerance.pdf")
    assert r["decision"] == "APPROVE" and "PARTIAL_BILLING" in codes


def test_edge4_implied_po_single_candidate_suggested_not_approved():
    r, codes = run("06_implied_po_single_candidate.pdf")
    assert r["decision"] == "REVIEW" and "PO_INFERRED" in codes
    assert r["summary"]["po_number"] == "PO-2026-0105"


def test_edge4_implied_po_ambiguous():
    r, codes = run("07_implied_po_ambiguous.pdf")
    assert r["decision"] == "REVIEW" and "PO_AMBIGUOUS" in codes
    assert r["summary"]["po_number"] is None


def test_unapproved_vendor_rejected():
    r, codes = run("08_unapproved_vendor.pdf")
    assert r["decision"] == "REJECT" and "VENDOR_NOT_APPROVED" in codes


def test_indian_number_format():
    assert inr(1180000) == "₹11,80,000.00"
    assert inr(141600) == "₹1,41,600.00"


def test_scanned_resubmission_is_possible_duplicate_and_does_not_consume_po():
    """No invoice number -> fallback duplicate check catches the re-submission, and it must not
    count against the PO balance (else a false PO_OVERBILLED appears)."""
    run("02_scanned_no_invoice_number.pdf")
    r, codes = run("02_scanned_no_invoice_number.pdf")
    assert r["decision"] == "REVIEW" and "POSSIBLE_DUPLICATE" in codes
    assert "PO_OVERBILLED" not in codes
    r3, codes3 = run("02_scanned_no_invoice_number.pdf")
    assert "PO_OVERBILLED" not in codes3
