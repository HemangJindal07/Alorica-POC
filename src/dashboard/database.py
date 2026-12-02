"""
SQLite persistence for the Data Acquisition Dashboard.

The database file lives at  <project root>/data/acquisition.db  and is created
automatically on first run. Override the location with the environment
variable ACQUISITION_DB_PATH if needed.
"""

import os
import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from pathlib import Path

# src/dashboard/database.py  ->  project root is two levels up from this folder
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DB_PATH = Path(os.environ.get("ACQUISITION_DB_PATH", PROJECT_ROOT / "data" / "acquisition.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    client_name     TEXT NOT NULL UNIQUE COLLATE NOCASE,
    sharepoint_site TEXT NOT NULL,
    folder_path     TEXT NOT NULL,
    expected_file   TEXT NOT NULL,
    frequency       TEXT NOT NULL,
    run_time        TEXT NOT NULL,              -- 24h "HH:MM"
    folder_name     TEXT,                       -- landing/<folder_name>/, set once at onboarding
    created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

# Demo rows inserted ONLY when the database file is created for the first time.
# Set to [] if you want to start with an empty dashboard.
SEED_CLIENTS = [
    ("Northwind Traders", "Northwind-Finance", "Shared Documents / Monthly Extracts", "NW_Transactions_YYYYMM.csv", "Daily", "06:00"),
    ("Contoso Ltd.", "Contoso-DataExchange", "Shared Documents / Outbound / Sales", "Contoso_Sales_YYYYMMDD.xlsx", "Daily", "07:30"),
    ("Fabrikam Inc.", "Fabrikam-Operations", "Shared Documents / Inventory", "Fabrikam_Inventory_YYYYMMDD.csv", "Weekly", "05:00"),
    ("Adventure Works", "AW-Reporting", "Shared Documents / Customer Data", "AW_Customers_YYYYMM.xlsx", "Monthly", "08:00"),
]


# Folder names Windows refuses to create.
_RESERVED_NAMES = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def slugify(name: str) -> str:
    """"Northwind Traders" -> "northwind-traders" (lowercase, a-z 0-9 and hyphens only)."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:60].strip("-")
    slug = slug or "client"
    return f"{slug}-client" if slug in _RESERVED_NAMES else slug


def _assign_folder_name(conn: sqlite3.Connection, client_id: int, name: str) -> str:
    """Give a client its folder name: the name's slug, or slug-<id> if the slug is taken."""
    base = slugify(name)
    candidate, attempt = base, 0
    while conn.execute(
        "SELECT 1 FROM clients WHERE folder_name = ? AND id != ?", (candidate, client_id)
    ).fetchone():
        candidate = f"{base}-{client_id}" if attempt == 0 else f"{base}-{client_id}-{attempt}"
        attempt += 1
    conn.execute("UPDATE clients SET folder_name = ? WHERE id = ?", (candidate, client_id))
    return candidate


def _migrate(conn: sqlite3.Connection) -> None:
    """Bring older databases up to date and fill in any missing folder names."""
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(clients)")}
    if "folder_name" not in columns:
        conn.execute("ALTER TABLE clients ADD COLUMN folder_name TEXT")

    # Oldest clients first, so they get the plain slug when two names collide.
    for row in conn.execute(
        "SELECT id, client_name FROM clients WHERE folder_name IS NULL ORDER BY id"
    ).fetchall():
        _assign_folder_name(conn, row["id"], row["client_name"])

    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_clients_folder_name ON clients(folder_name)")


class ClientExistsError(Exception):
    """Raised when a client with the same name (case-insensitive) already exists."""


@contextmanager
def _connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Create the database and table, add demo data (first creation only), and migrate."""
    is_new = not DB_PATH.exists()
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    with _connect() as conn:
        conn.executescript(SCHEMA)
        if is_new and SEED_CLIENTS:
            conn.executemany(
                """INSERT INTO clients
                   (client_name, sharepoint_site, folder_path, expected_file, frequency, run_time)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                SEED_CLIENTS,
            )
        _migrate(conn)


def get_clients() -> list[dict]:
    """All clients in the order they were onboarded."""
    with _connect() as conn:
        rows = conn.execute(
            """SELECT id,
                      client_name     AS name,
                      sharepoint_site AS site,
                      folder_path     AS folder,
                      expected_file   AS file,
                      frequency,
                      run_time,
                      folder_name
               FROM clients ORDER BY id"""
        ).fetchall()
    return [dict(r) for r in rows]


def add_client(name: str, site: str, folder: str, file: str, frequency: str, run_time: str) -> str:
    """Insert a client and return its landing folder name (e.g. "northwind-traders").

    Raises ClientExistsError on a duplicate client name.
    """
    try:
        with _connect() as conn:
            cur = conn.execute(
                """INSERT INTO clients
                   (client_name, sharepoint_site, folder_path, expected_file, frequency, run_time)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (name, site, folder, file, frequency, run_time),
            )
            return _assign_folder_name(conn, cur.lastrowid, name)
    except sqlite3.IntegrityError as exc:
        raise ClientExistsError(name) from exc