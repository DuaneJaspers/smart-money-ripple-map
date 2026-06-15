"""
Smart Money Ripple Map — Analysis Engine

Computes trade returns, detects clusters, flags suspicious patterns.
Outputs all data as JSON for the static site.
"""
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from collections import defaultdict

DB_PATH = Path(__file__).parent / "data.db"
OUT = Path(__file__).parent / "docs" / "data.json"


def get_price(conn, ticker, date_str, days_after=0):
    """Get closing price on or nearest to a date (optionally N days after)."""
    target = datetime.strptime(date_str, "%Y-%m-%d") + timedelta(days=days_after)
    target_str = target.strftime("%Y-%m-%d")
    row = conn.execute("""
        SELECT close FROM prices
        WHERE ticker = ? AND date >= ?
        ORDER BY date ASC LIMIT 1
    """, (ticker, target_str)).fetchone()
    return row[0] if row else None


def compute_returns():
    """Compute 7/30/90-day returns for every trade with available price data."""
    conn = sqlite3.connect(str(DB_PATH))

    trades = conn.execute("""
        SELECT id, ticker, trade_type, trade_date FROM trades
        WHERE trade_date IS NOT NULL
    """).fetchall()

    computed = 0
    for trade_id, ticker, trade_type, trade_date in trades:
        entry_price = get_price(conn, ticker, trade_date, days_after=0)
        if not entry_price:
            continue

        ret_7d = ret_30d = ret_90d = None
        for days, label in [(7, "ret_7d"), (30, "ret_30d"), (90, "ret_90d")]:
            exit_price = get_price(conn, ticker, trade_date, days_after=days)
            if exit_price:
                ret = (exit_price - entry_price) / entry_price * 100
                if trade_type == "sell":
                    ret = -ret  # selling before a gain = missed it
                if label == "ret_7d": ret_7d = round(ret, 2)
                elif label == "ret_30d": ret_30d = round(ret, 2)
                else: ret_90d = round(ret, 2)

        if ret_7d is not None or ret_30d is not None or ret_90d is not None:
            conn.execute("""
                INSERT OR REPLACE INTO computed_returns
                (trade_id, ret_7d, ret_30d, ret_90d)
                VALUES (?, ?, ?, ?)
            """, (trade_id, ret_7d, ret_30d, ret_90d))
            computed += 1

    conn.commit()
    conn.close()
    print(f"  ✓ Computed returns for {computed}/{len(trades)} trades")


def detect_clusters():
    """Detect clusters: multiple politicians trading same ticker within 7 days."""
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row

    trades = conn.execute("""
        SELECT trader, chamber, ticker, company, trade_type, trade_date,
               amount_min, amount_max
        FROM trades
        WHERE trade_date IS NOT NULL AND chamber != 'Insider'
        ORDER BY trade_date
    """).fetchall()

    clusters = []
    # Group by ticker + trade_type, then find temporal clusters
    by_ticker_type = defaultdict(list)
    for t in trades:
        key = (t["ticker"], t["trade_type"])
        by_ticker_type[key].append(dict(t))

    for (ticker, trade_type), group in by_ticker_type.items():
        if len(group) < 2:
            continue
        group.sort(key=lambda x: x["trade_date"])

        # Sliding window: find clusters where >=2 unique traders within 7 days
        used = set()
        for i, trade in enumerate(group):
            if id(trade) in used:
                continue
            cluster_traders = {trade["trader"]}
            cluster_members = [trade]
            cluster_start = datetime.strptime(trade["trade_date"], "%Y-%m-%d")

            for j in range(i + 1, len(group)):
                other = group[j]
                if id(other) in used:
                    continue
                other_date = datetime.strptime(other["trade_date"], "%Y-%m-%d")
                if (other_date - cluster_start).days > 14:
                    break
                if other["trader"] not in cluster_traders:
                    cluster_traders.add(other["trader"])
                    cluster_members.append(other)
                    used.add(id(other))

            if len(cluster_traders) >= 3:  # 3+ unique traders = interesting cluster
                total_min = sum(m["amount_min"] or 0 for m in cluster_members)
                total_max = sum(m["amount_max"] or 0 for m in cluster_members)
                clusters.append({
                    "ticker": ticker,
                    "company": cluster_members[0].get("company", ""),
                    "trade_type": trade_type,
                    "trader_count": len(cluster_traders),
                    "traders": list(cluster_traders),
                    "trade_count": len(cluster_members),
                    "date_range": f"{cluster_members[0]['trade_date']} → {cluster_members[-1]['trade_date']}",
                    "amount_est": f"${total_min:,.0f} – ${total_max:,.0f}",
                })
                for m in cluster_members:
                    used.add(id(m))

    clusters.sort(key=lambda x: (x["trader_count"], x["trade_count"]), reverse=True)
    conn.close()
    print(f"  ✓ Detected {len(clusters)} trade clusters (3+ politicians)")
    return clusters


def export():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    data = {}

    # ── Stats ──
    data["stats"] = {
        "total_trades": conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0],
        "total_buys": conn.execute("SELECT COUNT(*) FROM trades WHERE trade_type='buy'").fetchone()[0],
        "total_sells": conn.execute("SELECT COUNT(*) FROM trades WHERE trade_type='sell'").fetchone()[0],
        "unique_tickers": conn.execute("SELECT COUNT(DISTINCT ticker) FROM trades").fetchone()[0],
        "unique_traders": conn.execute("SELECT COUNT(DISTINCT trader) FROM trades").fetchone()[0],
        "late_filings": conn.execute("SELECT COUNT(*) FROM trades WHERE disclosure_lag > 45").fetchone()[0],
        "avg_disclosure_lag": round(conn.execute("SELECT AVG(disclosure_lag) FROM trades WHERE disclosure_lag IS NOT NULL").fetchone()[0] or 0, 1),
        "price_points": conn.execute("SELECT COUNT(*) FROM prices").fetchone()[0],
        "date_range": [
            conn.execute("SELECT MIN(trade_date) FROM trades WHERE trade_date IS NOT NULL").fetchone()[0],
            conn.execute("SELECT MAX(trade_date) FROM trades WHERE trade_date IS NOT NULL").fetchone()[0],
        ],
    }

    # ── Top traders by volume ──
    data["top_traders"] = [dict(r) for r in conn.execute("""
        SELECT trader, chamber,
               COUNT(*) as total_trades,
               SUM(CASE WHEN trade_type='buy' THEN 1 ELSE 0 END) as buys,
               SUM(CASE WHEN trade_type='sell' THEN 1 ELSE 0 END) as sells,
               SUM(CASE WHEN disclosure_lag > 45 THEN 1 ELSE 0 END) as late_filings,
               COUNT(DISTINCT ticker) as unique_tickers,
               ROUND(AVG(disclosure_lag), 1) as avg_lag,
               SUM(amount_max) as est_volume
        FROM trades
        GROUP BY trader
        ORDER BY est_volume DESC
        LIMIT 20
    """).fetchall()]

    # ── Most traded tickers ──
    data["top_tickers"] = [dict(r) for r in conn.execute("""
        SELECT ticker, company,
               COUNT(*) as trade_count,
               SUM(CASE WHEN trade_type='buy' THEN 1 ELSE 0 END) as buys,
               SUM(CASE WHEN trade_type='sell' THEN 1 ELSE 0 END) as sells,
               COUNT(DISTINCT trader) as unique_traders,
               MAX(trade_date) as last_trade
        FROM trades
        GROUP BY ticker
        ORDER BY trade_count DESC
        LIMIT 25
    """).fetchall()]

    # ── Trader performance (returns) ──
    data["performers"] = [dict(r) for r in conn.execute("""
        SELECT t.trader,
               COUNT(cr.id) as scored_trades,
               ROUND(AVG(cr.ret_7d), 2) as avg_ret_7d,
               ROUND(AVG(cr.ret_30d), 2) as avg_ret_30d,
               ROUND(AVG(cr.ret_90d), 2) as avg_ret_90d,
               SUM(CASE WHEN cr.ret_30d > 0 THEN 1 ELSE 0 END) as winners_30d,
               SUM(CASE WHEN cr.ret_30d < 0 THEN 1 ELSE 0 END) as losers_30d
        FROM trades t
        JOIN computed_returns cr ON cr.trade_id = t.id
        GROUP BY t.trader
        HAVING scored_trades >= 3
        ORDER BY avg_ret_30d DESC
        LIMIT 20
    """).fetchall()]

    # ── Recent trades feed ──
    data["recent_trades"] = [dict(r) for r in conn.execute("""
        SELECT trader, chamber, ticker, company, trade_type,
               amount_min, amount_max, trade_date, filed_date, disclosure_lag
        FROM trades
        WHERE trade_date IS NOT NULL
        ORDER BY trade_date DESC
        LIMIT 50
    """).fetchall()]

    # ── Late filers ──
    data["late_filers"] = [dict(r) for r in conn.execute("""
        SELECT trader, chamber,
               COUNT(*) as total_trades,
               SUM(CASE WHEN disclosure_lag > 45 THEN 1 ELSE 0 END) as late_count,
               ROUND(AVG(disclosure_lag), 1) as avg_lag,
               MAX(disclosure_lag) as worst_lag
        FROM trades
        WHERE disclosure_lag IS NOT NULL
        GROUP BY trader
        HAVING late_count > 0
        ORDER BY late_count DESC
        LIMIT 15
    """).fetchall()]

    # ── Buy/sell ratio by month ──
    data["monthly_flow"] = [dict(r) for r in conn.execute("""
        SELECT SUBSTR(trade_date, 1, 7) as month,
               SUM(CASE WHEN trade_type='buy' THEN 1 ELSE 0 END) as buys,
               SUM(CASE WHEN trade_type='sell' THEN 1 ELSE 0 END) as sells,
               COUNT(*) as total
        FROM trades
        WHERE trade_date IS NOT NULL
        GROUP BY month
        ORDER BY month
    """).fetchall()]

    # ── Chamber breakdown ──
    data["chamber_breakdown"] = [dict(r) for r in conn.execute("""
        SELECT chamber,
               COUNT(*) as trades,
               SUM(CASE WHEN trade_type='buy' THEN 1 ELSE 0 END) as buys,
               SUM(CASE WHEN trade_type='sell' THEN 1 ELSE 0 END) as sells,
               ROUND(AVG(disclosure_lag), 1) as avg_lag,
               COUNT(DISTINCT trader) as traders
        FROM trades
        GROUP BY chamber
    """).fetchall()]

    # ── Ticker performance (which tickers do politicians trade best?) ──
    data["ticker_performance"] = [dict(r) for r in conn.execute("""
        SELECT t.ticker, t.company,
               COUNT(cr.id) as scored,
               ROUND(AVG(cr.ret_30d), 2) as avg_ret_30d,
               SUM(CASE WHEN cr.ret_30d > 0 THEN 1 ELSE 0 END) as winners,
               SUM(CASE WHEN cr.ret_30d < 0 THEN 1 ELSE 0 END) as losers,
               COUNT(DISTINCT t.trader) as traders
        FROM trades t
        JOIN computed_returns cr ON cr.trade_id = t.id
        GROUP BY t.ticker
        HAVING scored >= 3
        ORDER BY avg_ret_30d DESC
        LIMIT 15
    """).fetchall()]

    conn.close()

    # ── Clusters (from detect function) ──
    data["clusters"] = detect_clusters()

    # ════════════════════════════════════════════════════
    # NETHERLANDS DATA
    # ════════════════════════════════════════════════════
    conn2 = sqlite3.connect(str(DB_PATH))
    conn2.row_factory = sqlite3.Row
    nl = {}

    try:
        nl["stats"] = {
            "afm_transactions": conn2.execute("SELECT COUNT(*) FROM nl_insider_transactions").fetchone()[0],
            "afm_companies": conn2.execute("SELECT COUNT(DISTINCT company) FROM nl_insider_transactions").fetchone()[0],
            "mp_sidejobs": conn2.execute("SELECT COUNT(*) FROM nl_mp_sidejobs").fetchone()[0],
            "paid_sidejobs": conn2.execute("SELECT COUNT(*) FROM nl_mp_sidejobs WHERE compensation_type='Bezoldigd'").fetchone()[0],
            "mps_with_sidejobs": conn2.execute("SELECT COUNT(DISTINCT person_name) FROM nl_mp_sidejobs").fetchone()[0],
            "date_range": [
                conn2.execute("SELECT MIN(date) FROM nl_insider_transactions").fetchone()[0],
                conn2.execute("SELECT MAX(date) FROM nl_insider_transactions").fetchone()[0],
            ],
        }

        # Most active insider companies
        nl["top_companies"] = [dict(r) for r in conn2.execute("""
            SELECT company,
                   COUNT(*) as transactions,
                   COUNT(DISTINCT person) as insiders,
                   MAX(date) as latest,
                   MIN(date) as earliest
            FROM nl_insider_transactions
            GROUP BY company
            ORDER BY transactions DESC
            LIMIT 25
        """).fetchall()]

        # Insider clusters (multiple insiders at same company within 30 days)
        nl_insiders = [dict(r) for r in conn2.execute("""
            SELECT date, company, person FROM nl_insider_transactions
            ORDER BY date DESC LIMIT 5000
        """).fetchall()]
        from collections import defaultdict as dd
        by_company = dd(list)
        for t in nl_insiders:
            by_company[t["company"]].append(t)

        nl["clusters"] = []
        for company, txs in by_company.items():
            txs.sort(key=lambda x: x["date"])
            for i, t in enumerate(txs):
                window = [t]
                for j in range(i + 1, len(txs)):
                    from datetime import datetime as dt2
                    d1 = dt2.strptime(t["date"][:10], "%Y-%m-%d")
                    d2 = dt2.strptime(txs[j]["date"][:10], "%Y-%m-%d")
                    if (d2 - d1).days > 30:
                        break
                    window.append(txs[j])
                unique_insiders = set(w["person"] for w in window)
                if len(unique_insiders) >= 3:
                    nl["clusters"].append({
                        "company": company,
                        "insider_count": len(unique_insiders),
                        "transaction_count": len(window),
                        "date_range": f"{window[0]['date'][:10]} → {window[-1]['date'][:10]}",
                        "insiders": list(unique_insiders)[:5],
                    })
                    break  # one cluster per company
        nl["clusters"].sort(key=lambda x: x["insider_count"], reverse=True)

        # MP side jobs — top earners / most jobs
        nl["top_mp_sidejobs"] = [dict(r) for r in conn2.execute("""
            SELECT person_name, fractie,
                   COUNT(*) as total_jobs,
                   SUM(CASE WHEN compensation_type='Bezoldigd' THEN 1 ELSE 0 END) as paid_jobs,
                   SUM(CASE WHEN compensation_type='Onbezoldigd' THEN 1 ELSE 0 END) as unpaid_jobs
            FROM nl_mp_sidejobs
            GROUP BY person_name
            ORDER BY paid_jobs DESC, total_jobs DESC
            LIMIT 20
        """).fetchall()]

        # Recent insider transactions
        nl["recent_insiders"] = [dict(r) for r in conn2.execute("""
            SELECT date, company, person FROM nl_insider_transactions
            ORDER BY date DESC LIMIT 30
        """).fetchall()]

        # Side jobs by party
        nl["sidejobs_by_party"] = [dict(r) for r in conn2.execute("""
            SELECT fractie,
                   COUNT(*) as total_jobs,
                   SUM(CASE WHEN compensation_type='Bezoldigd' THEN 1 ELSE 0 END) as paid,
                   COUNT(DISTINCT person_name) as mps
            FROM nl_mp_sidejobs
            WHERE fractie IS NOT NULL AND fractie != ''
            GROUP BY fractie
            ORDER BY paid DESC
        """).fetchall()]

    except sqlite3.OperationalError:
        nl = {"stats": {"afm_transactions": 0, "mp_sidejobs": 0}}
    conn2.close()

    data["nl"] = nl

    # ── Insights ──
    insights = []
    s = data["stats"]
    late_pct = round(s["late_filings"] / max(s["total_trades"], 1) * 100)
    insights.append({
        "text": f"{s['late_filings']} trades ({late_pct}%) were filed after the 45-day legal deadline",
        "type": "negative"
    })
    if data["performers"]:
        best = data["performers"][0]
        insights.append({
            "text": f"Top performer: {best['trader']} with avg {best['avg_ret_30d']:+.1f}% return over 30 days ({best['scored_trades']} scored trades)",
            "type": "positive" if best["avg_ret_30d"] > 0 else "negative"
        })
    if data["clusters"]:
        c = data["clusters"][0]
        insights.append({
            "text": f"Biggest cluster: {c['trader_count']} politicians all {c['trade_type']} {c['ticker']} within 2 weeks ({c['date_range']})",
            "type": "highlight"
        })
    if data["top_tickers"]:
        t = data["top_tickers"][0]
        insights.append({
            "text": f"Most traded: {t['ticker']} ({t['company'][:30]}) — {t['trade_count']} trades by {t['unique_traders']} politicians",
            "type": "info"
        })
    buy_ratio = round(s["total_buys"] / max(s["total_trades"], 1) * 100)
    insights.append({
        "text": f"Congress is net {'BUYING' if buy_ratio > 50 else 'SELLING'} — {buy_ratio}% buy ratio across {s['total_trades']} trades",
        "type": "highlight"
    })
    data["insights"] = insights

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, "w") as f:
        json.dump(data, f, indent=2, default=str)

    print(f"\n✓ Exported to {OUT} ({OUT.stat().st_size / 1024:.0f} KB)")
    print(f"  {s['total_trades']} trades, {s['unique_traders']} traders, {s['unique_tickers']} tickers")
    print(f"  {len(data['clusters'])} clusters, {len(data['performers'])} scored performers")


if __name__ == "__main__":
    print("═══ Computing Returns ═══")
    compute_returns()
    print("\n═══ Detecting Clusters ═══")
    print("\n═══ Exporting ═══")
    export()
