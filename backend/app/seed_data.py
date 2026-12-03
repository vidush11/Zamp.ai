"""Procurement master data (vendor master + purchase orders) for the demo company.

All vendors are fictional. Amounts are in INR, PO values are NET of GST.
"""

BUYER = {
    "name": "Acme Retail India Pvt Ltd",
    "gstin": "27AAACA1111B1Z9",
    "address": "Plot 12, MIDC Andheri East, Mumbai 400093",
}

VENDORS = [
    {"id": "V001", "name": "Shree Ganesh Office Supplies Pvt Ltd", "gstin": "27AABCS1234F1Z5",
     "aliases": ["Shree Ganesh Office Supplies", "SG Office Supplies"], "status": "approved"},
    {"id": "V002", "name": "Nimbus IT Solutions LLP", "gstin": "29AAKFN5678K1Z2",
     "aliases": ["Nimbus IT", "Nimbus IT Solutions"], "status": "approved"},
    {"id": "V003", "name": "CoolAir HVAC Services", "gstin": "27AAFCC9012L1Z8",
     "aliases": ["Cool Air HVAC", "CoolAir Services"], "status": "approved"},
    {"id": "V004", "name": "Kaveri Logistics Pvt Ltd", "gstin": "33AACCK3456M1Z1",
     "aliases": ["Kaveri Logistics"], "status": "approved"},
]

# billing: "qty"    -> goods: unit price + quantity checked line by line
#          "amount" -> services / value-based PO line, billed in instalments against its value
PURCHASE_ORDERS = [
    {"po_number": "PO-2026-0101", "vendor_id": "V001", "date": "2026-10-05",
     "description": "Q4 stationery and printer consumables", "requester": "Kavya Iyer", "department": "Admin",
     "lines": [
         {"description": "A4 Copier Paper 75gsm (ream)", "qty": 200, "unit_price": 250.0, "billing": "qty"},
         {"description": "HP 88A Toner Cartridge", "qty": 20, "unit_price": 3500.0, "billing": "qty"},
     ]},
    {"po_number": "PO-2026-0109", "vendor_id": "V001", "date": "2026-10-20",
     "description": "Housekeeping supplies - Andheri office", "requester": "Kavya Iyer", "department": "Admin",
     "lines": [
         {"description": "Floor cleaner 5L can", "qty": 40, "unit_price": 650.0, "billing": "qty"},
         {"description": "Garbage bags large pack of 30", "qty": 100, "unit_price": 140.0, "billing": "qty"},
     ]},
    {"po_number": "PO-2026-0102", "vendor_id": "V003", "date": "2026-09-01",
     "description": "Annual HVAC maintenance contract FY26-27", "requester": "Suresh Nair", "department": "Facilities",
     "lines": [
         {"description": "Quarterly preventive maintenance visit", "qty": 4, "unit_price": 15000.0, "billing": "qty"},
         {"description": "Air filter replacement set", "qty": 1, "unit_price": 25000.0, "billing": "qty"},
         {"description": "Refrigerant gas top-up", "qty": 1, "unit_price": 15000.0, "billing": "qty"},
     ]},
    {"po_number": "PO-2026-0103", "vendor_id": "V004", "date": "2026-07-01",
     "description": "Q3 outbound freight - Mumbai/Chennai lanes", "requester": "Deepak Rao", "department": "Supply Chain",
     "lines": [
         {"description": "Outbound freight services Q3 2026", "qty": 1, "unit_price": 500000.0, "billing": "amount"},
     ]},
    {"po_number": "PO-2026-0104", "vendor_id": "V004", "date": "2026-07-01",
     "description": "Q3 warehousing - Bhiwandi", "requester": "Deepak Rao", "department": "Supply Chain",
     "lines": [
         {"description": "Warehousing and handling services Q3 2026", "qty": 1, "unit_price": 300000.0, "billing": "amount"},
     ]},
    {"po_number": "PO-2026-0105", "vendor_id": "V002", "date": "2026-08-12",
     "description": "Q3 laptop refresh", "requester": "Priya Sharma", "department": "IT",
     "lines": [
         {"description": "Laptop Dell Latitude 5450 i7 16GB", "qty": 25, "unit_price": 72000.0, "billing": "qty"},
     ]},
    {"po_number": "PO-2026-0107", "vendor_id": "V002", "date": "2026-09-02",
     "description": "Sales team laptops", "requester": "Anil Kumar", "department": "Sales",
     "lines": [
         {"description": "Laptop HP EliteBook 840 G11", "qty": 30, "unit_price": 74000.0, "billing": "qty"},
     ]},
    {"po_number": "PO-2026-0106", "vendor_id": "V002", "date": "2026-10-01",
     "description": "Monitor upgrade - Finance", "requester": "Rahul Mehta", "department": "Finance",
     "lines": [
         {"description": "Dell P2723 27in Monitor", "qty": 10, "unit_price": 18000.0, "billing": "qty"},
     ]},
    {"po_number": "PO-2026-0108", "vendor_id": "V002", "date": "2026-10-03",
     "description": "Monitor upgrade - HR", "requester": "Meena Joshi", "department": "HR",
     "lines": [
         {"description": "Dell P2723 27in Monitor", "qty": 10, "unit_price": 18500.0, "billing": "qty"},
     ]},
]
