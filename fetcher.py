"""
Smart Money Ripple Map — Data Fetcher

Pulls congressional trades from CongressInvests API (free, no key)
and SEC Form 4 insider data from EDGAR official bulk downloads.
"""
import json
import csv
import zipfile
import io
import sqlite3
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

DB_PATH = Path(__file__).parent / "data.db"

# ── Amount range parser ──
AMOUNT_RANGES = [
    ("$1,001 - $15,000", 1001, 15000),
    ("$15,001 - $50,000", 15001, 50000),
    ("$50,001 - $100,000", 50001, 100000),
    ("$100,001 - $250,000", 100001, 250000),
    ("$250,001 - $500,000", 250001, 500000),
    ("$500,001 - $1,000,000", 500001, 1000000),
    ("$1,000,001 - $5,000,000", 1000001, 5000000),
    ("$5,000,001 - $25,000,000", 5000001, 25000000),
    ("$25,000,001 - $50,000,000", 25000001, 50000000),
]

def parse_amount(amount_str):
    if not amount_str:
        return (0, 0)
    cleaned = str(amount_str).replace("\n", " ").replace(",", "")
    for pattern, lo, hi in AMOUNT_RANGES:
        p = pattern.replace(",", "").replace("$", "").replace(" ", "")
        if p in cleaned.replace("$", "").replace(" ", ""):
            return (lo, hi)
    return (0, 0)


def fetch_all_congress_trades():
    """Fetch ALL congressional trades from CongressInvests API with pagination."""
    base_url = "https://congressinfor-production.up.railway.app/trades"
    all_trades = []
    offset = 0
    limit = 500

    while True:
        url = f"{base_url}?limit={limit}&offset={offset}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "SmartMoneyRippleMap/1.0"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read())
                trades = data.get("trades", [])
                if not trades:
                    break
                all_trades.extend(trades)
                print(f"  Batch {offset//limit + 1}: {len(trades)} trades (total: {len(all_trades)}/{data.get('total', '?')})")
                if not data.get("has_more"):
                    break
                offset += limit
        except Exception as e:
            print(f"  API error at offset {offset}: {e}")
            break

    return all_trades


def store_congress_trade(conn, raw):
    """Store a normalized congressional trade."""
    trader = raw.get("member", "Unknown")
    ticker = str(raw.get("ticker", "")).upper().strip()
    if not ticker or ticker == "NONE" or len(ticker) > 10:
        return False

    trade_type = str(raw.get("trade_type", "")).lower().strip()
    if trade_type not in ("buy", "sell"):
        return False

    amount_min, amount_max = parse_amount(raw.get("amount", ""))
    trade_date = raw.get("tx_date")
    filed_date = raw.get("disclosed")

    disclosure_lag = None
    if trade_date and filed_date:
        try:
            td = datetime.strptime(str(trade_date)[:10], "%Y-%m-%d")
            fd = datetime.strptime(str(filed_date)[:10], "%Y-%m-%d")
            disclosure_lag = (fd - td).days
        except (ValueError, TypeError):
            pass

    try:
        conn.execute("""
            INSERT OR IGNORE INTO trades
            (trader, chamber, party, state, ticker, company, trade_type,
             amount_min, amount_max, trade_date, filed_date, disclosure_lag, source)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            trader, raw.get("chamber", "House"), None, None,
            ticker, raw.get("asset", ticker), trade_type,
            amount_min, amount_max,
            str(trade_date)[:10] if trade_date else None,
            str(filed_date)[:10] if filed_date else None,
            disclosure_lag, "CongressInvests API"
        ))
        return True
    except sqlite3.IntegrityError:
        return False


def fetch_sec_insider_trades():
    """
    Fetch SEC Form 4 insider trading data from official SEC.gov bulk downloads.
    Truly free, no API key. Quarterly ZIP files with CSV data.
    """
    all_trades = []
    quarters = [
        ("2026", "Q1"), ("2025", "Q4"), ("2025", "Q3")
    ]

    for year, qtr in quarters:
        filename = f"{year}{qtr}345.zip"
        url = f"https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/{filename}"
        print(f"  Trying {year} {qtr}...")
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "SmartMoneyRippleMap/1.0 research@example.com"
            })
            with urllib.request.urlopen(req, timeout=60) as resp:
                zf = zipfile.ZipFile(io.BytesIO(resp.read()))
                # Find the SUBMISSION csv (has RPTOWNERNAME, etc.)
                csv_files = [f for f in zf.namelist() if f.upper().endswith(".TSV") or f.upper().endswith(".CSV")]
                for csv_file in csv_files:
                    if "SUBMISSION" in csv_file.upper() or "DER" in csv_file.upper() or "NONDER" in csv_file.upper():
                        with zf.open(csv_file) as f:
                            reader = csv.DictReader(f, delimiter="|")
                            for row in reader:
                                all_trades.append(row)
                print(f"    Got {len(all_trades)} total rows so far")
                if len(all_trades) > 10000:
                    break  # enough for MVP
        except Exception as e:
            print(f"    Error: {e}")
            continue

    return all_trades


def fetch_prices_yahoo(ticker, start_date, end_date):
    """Fetch historical prices from Yahoo Finance (free, no key)."""
    import time
    try:
        period1 = int(datetime.strptime(start_date, "%Y-%m-%d").timestamp())
        period2 = int(datetime.strptime(end_date, "%Y-%m-%d").timestamp()) + 86400
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?period1={period1}&period2={period2}&interval=1d"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
            result = data.get("chart", {}).get("result", [None])
            if not result or result[0] is None:
                return []
            result = result[0]
            timestamps = result.get("timestamp", [])
            closes = result.get("indicators", {}).get("quote", [{}])[0].get("close", [])
            prices = []
            for ts, close in zip(timestamps, closes):
                if close is not None:
                    dt = datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
                    prices.append({"ticker": ticker, "date": dt, "close": round(close, 2)})
            return prices
    except Exception as e:
        print(f"    Yahoo {ticker}: {e}")
        return []


def run_fetch():
    conn = sqlite3.connect(str(DB_PATH))

    # ── 1. Congressional trades ──
    print("═══ Fetching Congressional Trades ═══")
    raw_trades = fetch_all_congress_trades()
    print(f"\n  Normalizing & storing {len(raw_trades)} trades...")
    stored = 0
    for raw in raw_trades:
        if store_congress_trade(conn, raw):
            stored += 1
    conn.commit()
    print(f"  ✓ Stored {stored} congressional trades")

    # ── 2. Stock prices for top tickers ──
    print("\n═══ Fetching Stock Prices ═══")
    top = conn.execute("""
        SELECT ticker, COUNT(*) as cnt FROM trades
        GROUP BY ticker ORDER BY cnt DESC LIMIT 40
    """).fetchall()
    top_tickers = [r[0] for r in top]
    print(f"  Top tickers: {', '.join(top_tickers[:10])}...")

    for i, ticker in enumerate(top_tickers):
        prices = fetch_prices_yahoo(ticker,
            (datetime.now() - timedelta(days=365)).strftime("%Y-%m-%d"),
            datetime.now().strftime("%Y-%m-%d"))
        for p in prices:
            conn.execute("INSERT OR IGNORE INTO prices (ticker, date, close) VALUES (?, ?, ?)",
                        (p["ticker"], p["date"], p["close"]))
        conn.commit()
        if (i+1) % 10 == 0:
            print(f"    {i+1}/{len(top_tickers)} done")
    print(f"  ✓ Prices fetched for top {len(top_tickers)} tickers")

    # ── Summary ──
    total = conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
    tickers = conn.execute("SELECT COUNT(DISTINCT ticker) FROM trades").fetchone()[0]
    traders = conn.execute("SELECT COUNT(DISTINCT trader) FROM trades").fetchone()[0]
    buys = conn.execute("SELECT COUNT(*) FROM trades WHERE trade_type='buy'").fetchone()[0]
    sells = conn.execute("SELECT COUNT(*) FROM trades WHERE trade_type='sell'").fetchone()[0]
    late = conn.execute("SELECT COUNT(*) FROM trades WHERE disclosure_lag > 45").fetchone()[0]
    price_pts = conn.execute("SELECT COUNT(*) FROM prices").fetchone()[0]

    print(f"\n═══ DATABASE SUMMARY ═══")
    print(f"  Total trades:      {total}")
    print(f"  Buys / Sells:      {buys} / {sells}")
    print(f"  Unique tickers:    {tickers}")
    print(f"  Unique traders:    {traders}")
    print(f"  Late filings (>45d): {late}")
    print(f"  Price data points: {price_pts}")

    conn.close()


if __name__ == "__main__":
    run_fetch()
