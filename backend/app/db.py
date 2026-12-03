import os
from datetime import datetime, timezone

from sqlalchemy import JSON, Column, DateTime, Float, Integer, String, Text, create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

from .seed_data import PURCHASE_ORDERS, VENDORS

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql+psycopg://localhost/zamp_ap")

engine = create_engine(DATABASE_URL, future=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)
Base = declarative_base()


class Vendor(Base):
    __tablename__ = "vendors"
    id = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    gstin = Column(String)
    aliases = Column(JSON, default=list)
    status = Column(String, default="approved")


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"
    po_number = Column(String, primary_key=True)
    vendor_id = Column(String, nullable=False)
    date = Column(String)
    description = Column(String)
    requester = Column(String)
    department = Column(String)
    lines = Column(JSON, default=list)
    net_amount = Column(Float, nullable=False)


class Invoice(Base):
    """One processed invoice = one case. `result` holds extraction, findings, decision and the full trace."""
    __tablename__ = "invoices"
    id = Column(Integer, primary_key=True, autoincrement=True)
    file_name = Column(String, nullable=False)
    file_path = Column(String, nullable=False)
    vendor_id = Column(String)
    invoice_no = Column(String)
    invoice_no_norm = Column(String)
    invoice_date = Column(String)
    po_number = Column(String)          # PO the invoice is (provisionally) booked against
    net_amount = Column(Float)
    total_amount = Column(Float)
    decision = Column(String)           # APPROVE | REVIEW | REJECT
    headline = Column(Text)
    result = Column(JSON)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


def init_db(reset: bool = False):
    if reset:
        Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with SessionLocal() as s:
        if s.query(Vendor).count() == 0:
            for v in VENDORS:
                s.add(Vendor(**v))
            for po in PURCHASE_ORDERS:
                net = sum(l["qty"] * l["unit_price"] for l in po["lines"])
                s.add(PurchaseOrder(net_amount=net, **po))
            s.commit()
