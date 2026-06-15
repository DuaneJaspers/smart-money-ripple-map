"""Smart Money Ripple Map — SQLite data layer."""
import sqlite3
from pathlib import Path
from sqlite3 import Row

DB_PATH = Path(__file__).parent / "data.db"


def get_db():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    conn = get_db()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS trades (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        trader      TEXT NOT NULL,
        chamber     TEXT NOT NULL,          -- 'House', 'Senate', 'Insider'
        party       TEXT,
        state       TEXT,
        ticker      TEXT NOT NULL,
        company     TEXT,
        trade_type  TEXT NOT NULL,           -- 'buy' or 'sell'
        amount_min  REAL,                    -- estimated min dollar value
        amount_max  REAL,                    -- estimated max dollar value
        trade_date  TEXT NOT NULL,           -- actual transaction date
        filed_date  TEXT,                    -- disclosure filing date
        disclosure_lag INTEGER,              -- days between trade and filing
        source      TEXT,
        UNIQUE(trader, ticker, trade_date, trade_type, amount_min)
    );

    CREATE TABLE IF NOT EXISTS prices (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        ticker      TEXT NOT NULL,
        date        TEXT NOT NULL,
        close       REAL,
        UNIQUE(ticker, date)
    );

    CREATE TABLE IF NOT EXISTS computed_returns (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        trade_id        INTEGER NOT NULL REFERENCES trades(id),
        ret_7d          REAL,
        ret_30d         REAL,
        ret_90d         REAL,
        UNIQUE(trade_id)
    );

    CREATE TABLE IF NOT EXISTS nl_insider_transactions (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        date        TEXT NOT NULL,
        company     TEXT NOT NULL,
        person      TEXT,
        source      TEXT,
        UNIQUE(date, company, person)
    );

    CREATE TABLE IF NOT EXISTS nl_mp_sidejobs (
        id                  INTEGER PRIMARY KEY AUTOINCREMENT,
        person_name         TEXT NOT NULL,
        functie             TEXT,
        fractie             TEXT,
        description         TEXT,
        compensation_type   TEXT,
        compensation_note   TEXT,
        is_active           INTEGER,
        period_from         TEXT,
        period_to           TEXT,
        source              TEXT,
        UNIQUE(person_name, description, period_from)
    );

    CREATE INDEX IF NOT EXISTS idx_trades_ticker ON trades(ticker);
    CREATE INDEX IF NOT EXISTS idx_trades_date ON trades(trade_date);
    CREATE INDEX IF NOT EXISTS idx_trades_trader ON trades(trader);
    CREATE INDEX IF NOT EXISTS idx_prices_ticker ON prices(ticker, date);
    CREATE INDEX IF NOT EXISTS idx_nl_insider_company ON nl_insider_transactions(company);
    CREATE INDEX IF NOT EXISTS idx_nl_insider_date ON nl_insider_transactions(date);
    CREATE INDEX IF NOT EXISTS idx_nl_mp_name ON nl_mp_sidejobs(person_name);
    """)
    conn.commit()
    conn.close()
    print(f"✓ Database initialized at {DB_PATH}")


if __name__ == "__main__":
    init_db()
