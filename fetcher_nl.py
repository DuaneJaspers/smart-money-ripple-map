"""
Smart Money Ripple Map — Netherlands Data Fetcher

Sources:
1. AFM (Autoriteit Financiële Markten) — Insider transactions register (MAR Art. 19)
   Corporate directors/PDMRs must report within T+3 business days.
2. Tweede Kamer OData API — MP side functions, income, conflicts of interest
"""
import csv
import io
import json
import sqlite3
import urllib.request
from datetime import datetime
from pathlib import Path

DB_PATH = Path(__file__).parent / "data.db"

import httpx


def fetch_afm_insiders():
    """Fetch ALL AFM insider transactions (MAR Art 19 register)."""
    url = "https://www.afm.nl/export.aspx?type=0ee836dc-5520-459d-bcf4-a4a689de6614&format=csv"
    print("  Fetching AFM insider register...")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 SmartMoneyRippleMap/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        raw = resp.read()
    # AFM uses latin-1 encoding
    data = raw.decode("latin-1")
    reader = csv.DictReader(io.StringIO(data), delimiter=";")
    transactions = []
    for row in reader:
        date_str = (row.get("Transactie") or "").strip().strip('"')
        company = (row.get("Uitgevende instelling") or "").strip().strip('"')
        person = (row.get("Meldingsplichtige") or "").strip().strip('"')
        if not date_str or not company or "Datum laatste update" in date_str:
            continue
        try:
            dt = datetime.strptime(date_str.split()[0], "%Y-%m-%d")
        except ValueError:
            continue
        transactions.append({
            "date": dt.strftime("%Y-%m-%d"),
            "company": company,
            "person": person,
        })
    print(f"    ✓ {len(transactions)} AFM insider transactions")
    return transactions


def store_afm(conn, transactions):
    stored = 0
    for t in transactions:
        try:
            conn.execute("""
                INSERT OR IGNORE INTO nl_insider_transactions
                (date, company, person, source)
                VALUES (?, ?, ?, ?)
            """, (t["date"], t["company"], t["person"], "AFM MAR19"))
            stored += 1
        except sqlite3.IntegrityError:
            pass
    conn.commit()
    return stored


def fetch_tweedekamer_nevenfuncties():
    """Fetch all MP side functions from Tweede Kamer OData API."""
    base = "https://gegevensmagazijn.tweedekamer.nl/OData/v4/2.0"
    headers = {"User-Agent": "SmartMoneyRippleMap/1.0"}

    def odata_get(entity, select, extra_filter=None, top=250, skip=0):
        """Manual URL builder to avoid $-escaping issues."""
        parts = [f"$top={top}", f"$skip={skip}", "$format=json"]
        if extra_filter:
            parts.append(f"$filter={urllib.parse.quote(extra_filter)}")
        if select:
            parts.append(f"$select={urllib.parse.quote(select)}")
        url = f"{base}/{entity}?" + "&".join(parts)
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())

    # First: get all persons to build ID→name map
    print("  Fetching Tweede Kamer persons...")
    persons = {}
    skip = 0
    while True:
        data = odata_get("Persoon",
            "Id,Achternaam,Roepnaam,Initialen,Tussenvoegsel,Functie,Fractielabel",
            "Verwijderd eq false", skip=skip)
        batch = data.get("value", [])
        if not batch:
            break
        for p in batch:
            pid = p["Id"]
            first = p.get("Roepnaam") or p.get("Initialen") or ""
            prefix = p.get("Tussenvoegsel") or ""
            last = p.get("Achternaam") or ""
            name = f"{first} {prefix} {last}".replace("  ", " ").strip() if prefix else f"{first} {last}".strip()
            if not name.strip():
                name = f"Unknown ({pid[:8]})"
            persons[pid] = {
                "name": name,
                "functie": p.get("Functie") or "",
                "fractie": p.get("Fractielabel") or "",
            }
        skip += 250
        if len(batch) < 250:
            break
    print(f"    ✓ {len(persons)} persons loaded")

    # Now: get all nevenfuncties (side functions)
    print("  Fetching nevenfuncties...")
    nevenfuncties = []
    skip = 0
    while True:
        data = odata_get("PersoonNevenfunctie",
            "Id,PersoonId,Omschrijving,VergoedingSoort,VergoedingToelichting,IsActief,PeriodeVan,PeriodeTotEnMet",
            "Verwijderd eq false", skip=skip)
        batch = data.get("value", [])
        if not batch:
            break
        for nf in batch:
            pid = nf.get("PersoonId")
            person = persons.get(pid, {"name": "Unknown", "functie": "", "fractie": ""})
            nevenfuncties.append({
                "person_name": person["name"],
                "functie": person["functie"],
                "fractie": person["fractie"],
                "description": nf.get("Omschrijving", "").strip(),
                "compensation_type": nf.get("VergoedingSoort") or "Unknown",
                "compensation_note": nf.get("VergoedingToelichting") or "",
                "is_active": nf.get("IsActief"),
                "period_from": str(nf.get("PeriodeVan") or "")[:10],
                "period_to": str(nf.get("PeriodeTotEnMet") or "")[:10] if nf.get("PeriodeTotEnMet") else None,
            })
        skip += 250
        if len(batch) < 250:
            break

    # Also: get income details for paid functions
    print("  Fetching income details...")
    skip = 0
    income_map = {}  # nevenfunctie_id → income
    while True:
        r = httpx.get(f"{base}/PersoonNevenfunctieInkomsten", params={
            "$top": "500", "$skip": str(skip), "$format": "json",
            "$filter": "Verwijderd eq false",
            "$select": "Id,Nevenfunctie_Id,Bedrag,BedragSoort,Frequentie"
        }, headers=headers, timeout=30)
        data = r.json()
        batch = data.get("value", [])
        if not batch:
            break
        for inc in batch:
            nfid = inc.get("Nevenfunctie_Id")
            if nfid:
                income_map[nfid] = {
                    "amount": inc.get("Bedrag"),
                    "amount_type": inc.get("BedragSoort") or "",
                    "frequency": inc.get("Frequentie") or "",
                }
        skip += 250
        if len(batch) < 250:
            break

    print(f"    ✓ {len(nevenfuncties)} side functions, {len(income_map)} with income data")
    return nevenfuncties, income_map


def store_tweedekamer(conn, nevenfuncties):
    stored = 0
    for nf in nevenfuncties:
        try:
            conn.execute("""
                INSERT OR IGNORE INTO nl_mp_sidejobs
                (person_name, functie, fractie, description, compensation_type,
                 compensation_note, is_active, period_from, period_to, source)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                nf["person_name"], nf["functie"], nf["fractie"],
                nf["description"], nf["compensation_type"], nf["compensation_note"],
                1 if nf["is_active"] else 0,
                nf["period_from"] or None, nf["period_to"],
                "Tweede Kamer OData API"
            ))
            stored += 1
        except sqlite3.IntegrityError:
            pass
    conn.commit()
    return stored


def run_nl_fetch():
    conn = sqlite3.connect(str(DB_PATH))

    print("═══ Netherlands: AFM Insider Transactions ═══")
    afm_data = fetch_afm_insiders()
    stored_afm = store_afm(conn, afm_data)
    print(f"  ✓ Stored {stored_afm} AFM transactions")

    print("\n═══ Netherlands: Tweede Kamer Side Functions ═══")
    nevenfuncties, income = fetch_tweedekamer_nevenfuncties()
    stored_tk = store_tweedekamer(conn, nevenfuncties)
    print(f"  ✓ Stored {stored_tk} MP side functions")

    # Summary
    afm_count = conn.execute("SELECT COUNT(*) FROM nl_insider_transactions").fetchone()[0]
    tk_count = conn.execute("SELECT COUNT(*) FROM nl_mp_sidejobs").fetchone()[0]
    paid = conn.execute("SELECT COUNT(*) FROM nl_mp_sidejobs WHERE compensation_type='Bezoldigd'").fetchone()[0]
    companies = conn.execute("SELECT COUNT(DISTINCT company) FROM nl_insider_transactions").fetchone()[0]
    mps_with_jobs = conn.execute("SELECT COUNT(DISTINCT person_name) FROM nl_mp_sidejobs").fetchone()[0]

    print(f"\n═══ NETHERLANDS SUMMARY ═══")
    print(f"  AFM insider transactions: {afm_count}")
    print(f"  Unique companies:         {companies}")
    print(f"  MP side functions:        {tk_count}")
    print(f"  Paid side functions:      {paid}")
    print(f"  MPs with side functions:  {mps_with_jobs}")

    conn.close()


if __name__ == "__main__":
    run_nl_fetch()
