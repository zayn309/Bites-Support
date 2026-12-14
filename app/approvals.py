import sqlite3
import uuid
import logging
from pathlib import Path
from datetime import datetime, timezone

logger = logging.getLogger(__name__)
DB_PATH = Path(__file__).parent.parent / "approvals.db"

REFUND_APPROVAL_THRESHOLD_EGP = 200.0


def _get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with _get_conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS approvals (
                id TEXT PRIMARY KEY,
                order_id TEXT NOT NULL,
                amount_egp REAL NOT NULL,
                reason TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL
            )
        """)
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(approvals)")]
        if "resolved_at" not in cols:  # migrate databases created before refund history existed
            conn.execute("ALTER TABLE approvals ADD COLUMN resolved_at TEXT")


def create_approval(order_id: str, amount_egp: float, reason: str, status: str = "pending") -> str:
    approval_id = str(uuid.uuid4())[:8]
    now = datetime.now(timezone.utc).isoformat()
    resolved_at = None if status == "pending" else now
    with _get_conn() as conn:
        conn.execute(
            "INSERT INTO approvals (id, order_id, amount_egp, reason, status, created_at, resolved_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (approval_id, order_id, amount_egp, reason, status, now, resolved_at),
        )
    logger.info("Approval created: id=%s order=%s amount=%.2f", approval_id, order_id, amount_egp)
    return approval_id


def list_pending() -> list[dict]:
    with _get_conn() as conn:
        rows = conn.execute("SELECT * FROM approvals WHERE status = 'pending' ORDER BY created_at").fetchall()
        return [dict(r) for r in rows]


def find_open_approval(order_id: str) -> dict | None:
    """Return an existing pending or approved refund request for this order, if any."""
    with _get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM approvals WHERE order_id = ? AND status IN ('pending', 'approved') LIMIT 1",
            (order_id,),
        ).fetchone()
        return dict(row) if row else None


def list_for_order(order_id: str) -> list[dict]:
    """Every refund request ever made for this order, oldest first."""
    with _get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM approvals WHERE order_id = ? ORDER BY created_at", (order_id,)
        ).fetchall()
        return [dict(r) for r in rows]


def get_approval(approval_id: str) -> dict | None:
    with _get_conn() as conn:
        row = conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        return dict(row) if row else None


def set_status(approval_id: str, status: str):
    with _get_conn() as conn:
        conn.execute(
            "UPDATE approvals SET status = ?, resolved_at = ? WHERE id = ?",
            (status, datetime.now(timezone.utc).isoformat(), approval_id),
        )
    logger.info("Approval %s marked %s", approval_id, status)


init_db()