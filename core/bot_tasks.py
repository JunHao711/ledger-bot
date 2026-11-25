"""The mailbox from the website to the bot (table bot_tasks). The website calls enqueue(); the bot's job takes tasks with
claim(), does them, and calls finish(). A task is done once; a task the bot took but never finished (it crashed) is offered
again after RETRY_AFTER."""
from psycopg2.extras import Json, RealDictCursor

from core.database import get_conn

KINDS = ("approve", "reject", "reschedule_recurring")
RETRY_AFTER = "2 minutes"


def enqueue(kind: str, payload: dict) -> int:
    if kind not in KINDS:
        raise ValueError(f"unknown task: {kind}")
    conn = get_conn()
    try:
        cur = conn.cursor()
        cur.execute("INSERT INTO bot_tasks (kind, payload) VALUES (%s, %s) RETURNING id", (kind, Json(payload)))
        task_id = cur.fetchone()[0]
        conn.commit()
        return task_id
    finally:
        conn.close()


def claim(limit: int = 10) -> list:
    """Tasks nobody has finished, oldest first, marked as taken now. Safe if two bots ask at once."""
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute(f"UPDATE bot_tasks SET started_at = now() WHERE id IN (SELECT id FROM bot_tasks WHERE done_at IS NULL "
                    f"AND (started_at IS NULL OR started_at < now() - interval '{RETRY_AFTER}') ORDER BY id LIMIT %s "
                    "FOR UPDATE SKIP LOCKED) RETURNING id, kind, payload", (limit,))
        rows = sorted((dict(r) for r in cur.fetchall()), key=lambda r: r["id"])
        conn.commit()
        return rows
    finally:
        conn.close()


def finish(task_id: int, error: str = None) -> None:
    conn = get_conn()
    try:
        conn.cursor().execute("UPDATE bot_tasks SET done_at = now(), error = %s WHERE id = %s", ((error or "")[:500] or None, task_id))
        conn.commit()
    finally:
        conn.close()


def recent(limit: int = 8) -> list:
    """The latest tasks with a status word: waiting, done or failed (for the admin page)."""
    conn = get_conn()
    try:
        cur = conn.cursor(cursor_factory=RealDictCursor)
        cur.execute("SELECT id, kind, payload, created_at, done_at, error FROM bot_tasks ORDER BY id DESC LIMIT %s", (limit,))
        return [{**r, "status": "failed" if r["error"] else ("done" if r["done_at"] else "waiting")} for r in cur.fetchall()]
    finally:
        conn.close()
