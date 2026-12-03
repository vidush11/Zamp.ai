# Invoice Agent: from PDF to a reasoned AP decision

This takes a vendor invoice PDF and turns it into **APPROVE**, **REVIEW** or **REJECT**. Every step in between is visible:

- what was read, and from where on the document;
- how confident the reading was;
- which rule fired;
- who has to act;
- the exact question they need to answer.

Each invoice is handled as a **case**. A case is decided against an editable policy file, the **Agent Operating Procedure (AOP)** in `backend/app/rules.yaml`. When a case needs a person, they get the open question already investigated, not a raw alert.

## Run it

Requires Postgres running on localhost (Postgres.app or Homebrew). Tesseract (`brew install tesseract`) is needed for scanned invoices.

```bash
./run.sh                      # venv + deps + databases + sample PDFs + server
open http://localhost:8000
```

Tests use a separate database, `zamp_ap_test`, so they never touch demo data:

```bash
.venv/bin/python -m pytest -q   # 11 scenario tests
```

**Optional:** `export ANTHROPIC_API_KEY=...` before `./run.sh` turns on Claude-assisted extraction. Claude is used only when the document is scanned or a critical field is missing. It fills gaps and cross-checks the parser's amounts, and the confidence of disagreeing fields is lowered. **The LLM never makes the decision.** Decisions are deterministic, so they can be repeated and audited. Without a key, everything runs on text extraction, regex and Tesseract OCR.

## The pipeline (one case = 8 recorded steps)

| # | Step | What it does |
|---|------|--------------|
| 1 | **Read document** | Uses pdfplumber for text. If the page has (almost) no text layer, it is treated as a scan: rendered at 300 dpi and read with Tesseract OCR, recording the mean OCR confidence. |
| 2 | **Extract fields** | Each field gets a value, a confidence, a source (`text+regex`, `ocr+regex`, `llm`, `+arithmetic-verified`) and the **raw text it came from**. OCR fields start at a lower confidence. Amounts that reconcile (lines → subtotal → tax → total) are raised to "verified by arithmetic". |
| 3 | **Vendor** | Matched by exact GSTIN first, then by fuzzy name or alias. A vendor not in the master is REJECTED. |
| 4 | **Arithmetic & tax** | Lines vs subtotal, subtotal + tax vs total, and the effective GST rate must be a valid slab. Detects **tax-inclusive pricing** and backs out the net amount before any PO comparison. |
| 5 | **Duplicates** | Primary key: vendor + normalised invoice number. If the number is missing, falls back to vendor + same total within a date window, and says the check was degraded. |
| 6 | **PO match** | Explicit PO is looked up. With **no PO number**, the vendor's open POs are scored on amount fit, item similarity and reference text. Then checks cumulative billing against PO value using all earlier invoices on that PO, plus line-level price and quantity where possible. |
| 7 | **Approval gates** | Amount limit (Finance Controller sign-off above ₹10L). |
| 8 | **Decision** | Worst finding wins: `reject` → REJECT, `review` → REVIEW, otherwise APPROVE (`warn` findings become notes). Every blocking finding carries an **owner** and a **specific question**. |

The UI also shows the **touchless gates**: fields reliable, vendor verified, not a duplicate, explicit PO within tolerance, arithmetic OK, no approval gate. An invoice is processed with no human touch only if all six pass.

## Edge cases (all taken from the messiness described in the problem statement)

| Sample | Scenario | Why the obvious answer is wrong | What the process does |
|---|---|---|---|
| `02_scanned_no_invoice_number` | **Scanned image + missing invoice number** | There's no text to parse. Without an invoice number, the standard duplicate check (vendor + invoice no.) silently does nothing. | Detects the scan and runs OCR (92% mean confidence). Still matches the PO and reconciles the arithmetic. Switches to the fallback duplicate check and **says** it is degraded. → **REVIEW**: AP clerk asked to get the invoice number (needed for duplicate control and GST input credit) and to confirm the low-confidence date. |
| `03_bundled_tax_inclusive` | **Correct bill, one bundled line, GST included in the price** | PO: 3 itemised lines, ₹1,00,000 net. Invoice: one line of ₹1,18,000 "incl. 18% GST". A naive check sees an 18% overcharge and can't match any line. | Detects inclusive tax: ₹1,18,000 / 1.18 = ₹1,00,000 net. Sees that the invoice bundles 3 PO lines and matches on total value instead. → **APPROVE with notes** (not a false exception). |
| `04a/b/c_split_po_*` | **One PO billed in 3 invoices, ending 0.8% over** | Each invoice looks fine alone. Only the running total matters, and "close but not exact" has to be a policy decision, not a coin flip. | Tracks PO consumption across cases (₹2L + ₹1.5L + ₹1.54L = ₹5.04L against ₹5L). 0.8% is within the AOP tolerance (min of 1% / ₹10k). → **APPROVE with variance note**, PO marked fully consumed. |
| `05a/b_split_po_overrun_*` | **Split PO that overruns beyond tolerance** | Invoice 2 alone (₹1.68L) is well under the ₹3L PO. | Cumulative ₹3.18L is 6% over. → **REVIEW**, routed to the PO owner with the consumption bar, prior invoices, and the question: *approve the ₹18,000 overrun via PO amendment, or ask for a revised invoice of ₹1,50,000 (remaining balance)?* |
| `06_implied_po_single_candidate` | **No PO number, only "Ref: Q3 laptop refresh – Priya (IT)"** | Auto-matching on vendor alone would pick any Nimbus PO, and paying ₹21L on a guess is not acceptable. | Scores 2 open Nimbus laptop POs. PO-0105 scores 0.97, far ahead of PO-0107. → **REVIEW** with the PO **suggested, not assumed** (also above the ₹10L sign-off limit). |
| `07_implied_po_ambiguous` | **No PO number, two POs fit almost equally** | Finance and HR each have an open PO for 10 identical monitors (₹18,000 vs ₹18,500); the invoice is ₹18,200 per unit. | Scores 0.82 vs 0.81, below the minimum gap. → **REVIEW**: *"Which PO is this for? PO-2026-0106 (Finance, Rahul Mehta) or PO-2026-0108 (HR, Meena Joshi)?"* It doesn't guess. |

Baseline cases: `01_happy_path` → touchless APPROVE. Re-uploading it → REJECT as a duplicate. `08_unapproved_vendor` → REJECT.

## Demo script (≈5 min)

1. **Reset demo**, then **Run all in order**. 11 cases land in the list.
2. Open **#1**: everything green, touchless. Walk through the **Trace** tab.
3. Open **#2** (scanned): trace step 1 shows OCR, and **Extracted fields** shows confidence and the raw text each value came from. Point out the two open questions, each with an owner.
4. Open **#3** (bundled + tax inclusive): the note explains why this is *not* an 18% variance.
5. Open **#6**, then **#8**, and their **PO match** tab: the consumption bar shows prior invoices, this invoice, and the amount beyond tolerance.
6. Go to **Rules (AOP)**, change `amount_tolerance_pct: 1.0` → `0.5`, and save. Open **#6** and click **Re-run with current rules**: APPROVE flips to REVIEW. Policy is data, not code. (Set it back afterwards.)
7. Open **#9** and **#10** to show a suggested PO next to an ambiguous candidate table.
8. Upload `backend/samples/01_happy_path.pdf` again. It's rejected as a duplicate and links to the original case.

## Design decisions

- **Deterministic decisions, probabilistic reading.** OCR and LLMs are good at *reading* messy documents. Decisions about money must be repeatable and explainable, so every decision comes from a rule in the AOP with evidence attached.
- **Confidence is earned, not assumed.** OCR fields start lower. Arithmetic that cross-checks raises confidence. A critical field below the threshold blocks touchless processing.
- **Degrade loudly.** When a control can't run fully (no invoice number means only a weak duplicate check), the case says so instead of passing silently.
- **Never invent a match.** An inferred PO is always a *suggestion* for a human. Ambiguity is shown, not hidden.
- **History matters.** Cumulative billing and duplicates need memory, so cases are stored in Postgres. Re-running a case considers only the cases that arrived before it.
- **Exceptions arrive pre-investigated.** Each one names an owner (from `routing` in the AOP), gives the evidence, and asks one specific question.

## Layout

```
backend/
  app/
    main.py          FastAPI routes (intake, cases, re-run, rules, reference data, reset)
    engine.py        the 8-step case pipeline + decision policy
    extract.py       ingest (native text / OCR), regex parser, optional Claude extraction
    db.py            SQLAlchemy models (vendors, purchase_orders, invoices) + seeding
    seed_data.py     vendor master + POs (fictional)
    rules.yaml       the AOP: tolerances, thresholds, scoring weights, routing
  generate_samples.py  builds the sample PDFs (2 vendor layouts, 1 scanned image-only PDF)
  samples/           generated invoices
  static/index.html  the UI (no build step)
  tests/             11 end-to-end scenario tests
```

## What I'd build next

- Goods receipts for a 3-way match: approve what was received, hold the rest.
- Vendor bank-detail change detection, with call-back verification.
- Credit notes.
- A reviewer action log (approve, override, correct) that feeds back into the vendor's extraction profile.
- Email-inbox intake.
- Posting to the ERP, then reading the record back to verify it.
