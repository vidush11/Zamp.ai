"""FastAPI app: upload / sample intake, case list + detail, rules (AOP) editor, reference data, reset."""
import shutil
import uuid
from pathlib import Path

import yaml
from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import engine
from .db import Invoice, PurchaseOrder, SessionLocal, Vendor, init_db

BASE = Path(__file__).resolve().parent.parent
SAMPLES = BASE / "samples"
UPLOADS = BASE / "uploads"
UPLOADS.mkdir(exist_ok=True)

app = FastAPI(title="Invoice Processing Agent")
init_db()


def run_case(path: Path, name: str):
    result = engine.process(str(path), name)
    cid = engine.save_case(str(path), name, result)
    return {"id": cid, **result}


def row(i: Invoice):
    return {"id": i.id, "file_name": i.file_name, "vendor": (i.result or {}).get("summary", {}).get("vendor"),
            "invoice_no": i.invoice_no, "invoice_date": i.invoice_date, "po_number": i.po_number,
            "po_basis": (i.result or {}).get("summary", {}).get("po_basis"),
            "total": i.total_amount, "net": i.net_amount, "decision": i.decision, "headline": i.headline,
            "created_at": i.created_at.isoformat() if i.created_at else None}


@app.post("/api/invoices")
async def upload(file: UploadFile):
    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(400, "Only PDF invoices are accepted")
    dest = UPLOADS / f"{uuid.uuid4().hex[:8]}_{Path(file.filename).name}"
    with dest.open("wb") as f:
        shutil.copyfileobj(file.file, f)
    return run_case(dest, Path(file.filename).name)


@app.get("/api/samples")
def samples():
    return sorted(p.name for p in SAMPLES.glob("*.pdf"))


@app.post("/api/samples/{name}")
def process_sample(name: str):
    p = SAMPLES / Path(name).name
    if not p.exists():
        raise HTTPException(404)
    return run_case(p, p.name)


@app.get("/api/samples/{name}/file")
def sample_file(name: str):
    return FileResponse(SAMPLES / Path(name).name, media_type="application/pdf")


@app.get("/api/invoices")
def list_cases():
    with SessionLocal() as s:
        return [row(i) for i in s.query(Invoice).order_by(Invoice.id.desc()).all()]


@app.get("/api/invoices/{cid}")
def get_case(cid: int):
    with SessionLocal() as s:
        i = s.get(Invoice, cid)
        if not i:
            raise HTTPException(404)
        return {**row(i), "result": i.result}


@app.post("/api/invoices/{cid}/rerun")
def rerun(cid: int):
    """Re-run a case under the current rules (excluding itself from history)."""
    with SessionLocal() as s:
        i = s.get(Invoice, cid)
        if not i:
            raise HTTPException(404)
        path, name = i.file_path, i.file_name
    result = engine.process(path, name, exclude_id=cid)
    engine.save_case(path, name, result, case_id=cid)
    return {"id": cid, **result}


@app.get("/api/invoices/{cid}/file")
def case_file(cid: int):
    with SessionLocal() as s:
        i = s.get(Invoice, cid)
        if not i:
            raise HTTPException(404)
        return FileResponse(i.file_path, media_type="application/pdf")


class RulesIn(BaseModel):
    yaml: str


@app.get("/api/rules")
def get_rules():
    return {"yaml": engine.RULES_PATH.read_text()}


@app.put("/api/rules")
def put_rules(body: RulesIn):
    try:
        parsed = yaml.safe_load(body.yaml)
        assert isinstance(parsed, dict) and "matching" in parsed
    except Exception as e:
        raise HTTPException(400, f"Invalid rules YAML: {e}")
    engine.RULES_PATH.write_text(body.yaml)
    return {"ok": True}


@app.get("/api/reference")
def reference():
    with SessionLocal() as s:
        invs = s.query(Invoice).all()
        pos = []
        for p in s.query(PurchaseOrder).all():
            billed = sum(i.net_amount or 0 for i in invs if i.po_number == p.po_number and engine.consumes_po(i))
            pos.append({"po_number": p.po_number, "vendor_id": p.vendor_id, "date": p.date, "description": p.description,
                        "requester": p.requester, "department": p.department, "net_amount": p.net_amount,
                        "billed": billed, "lines": p.lines})
        vendors = [{"id": v.id, "name": v.name, "gstin": v.gstin, "status": v.status, "aliases": v.aliases}
                   for v in s.query(Vendor).all()]
    return {"vendors": vendors, "purchase_orders": pos}


@app.post("/api/admin/reset")
def reset():
    init_db(reset=True)
    return {"ok": True}


app.mount("/", StaticFiles(directory=BASE / "static", html=True), name="static")
