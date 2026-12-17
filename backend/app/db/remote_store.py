"""
Optional off-server copy of the JSON store, so data survives Render restarts and redeploys.

Render's free web services have no persistent disk: every deploy or restart starts from the
files in the Docker image, which wiped uploads, quizzes, mastery and study plans. When the
DATABASE_URL environment variable points at a Postgres database (a free Neon or Supabase
database works), every JSON file the store writes is also saved there, and on boot the
files are restored from it before anything is loaded. Without DATABASE_URL nothing changes.

Writes go through a background thread so a slow database never slows a request; the latest
version of each file wins, and pending writes are flushed on shutdown.
"""

import os
import threading
from pathlib import Path
from typing import Dict, Optional

from app.core.logging_config import get_logger

logger = get_logger(__name__)

_TABLE = "ai_tutor_state"


class RemoteStore:
    def __init__(self, url: Optional[str] = None):
        self.url = (url if url is not None else os.getenv("DATABASE_URL", "")).strip()
        self.enabled = bool(self.url)
        self._pending: Dict[str, str] = {}
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._idle = threading.Event()
        self._idle.set()
        self._thread: Optional[threading.Thread] = None
        self._conn = None
        if self.enabled:
            try:
                import psycopg  # noqa: F401
            except ImportError:
                logger.warning("DATABASE_URL is set but psycopg is not installed; data will not persist.")
                self.enabled = False

    # ── connection ──
    def _connect(self):
        import psycopg
        if self._conn is None or self._conn.closed:
            self._conn = psycopg.connect(self.url, autocommit=True, connect_timeout=10)
            self._conn.execute(
                f"CREATE TABLE IF NOT EXISTS {_TABLE} ("
                "name TEXT PRIMARY KEY, body TEXT NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT now())"
            )
        return self._conn

    # ── boot: database -> local files ──
    def restore_into(self, folder: Path) -> int:
        """Write every saved file into `folder`. Returns how many were restored."""
        if not self.enabled:
            return 0
        try:
            rows = self._connect().execute(f"SELECT name, body FROM {_TABLE}").fetchall()
        except Exception as e:
            logger.warning("Could not read saved data from the database (%s); starting from local files.", e)
            self._conn = None
            return 0
        folder.mkdir(parents=True, exist_ok=True)
        for name, body in rows:
            if "/" in name or "\\" in name or not name.endswith(".json"):
                continue
            (folder / name).write_text(body, encoding="utf-8")
        logger.info("Restored %d data files from the database.", len(rows))
        return len(rows)

    # ── writes: local file -> database ──
    def save(self, name: str, body: str):
        if not self.enabled:
            return
        with self._lock:
            self._pending[name] = body
            self._idle.clear()
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._worker, name="remote-store", daemon=True)
                self._thread.start()
        self._wake.set()

    def _worker(self):
        while True:
            self._wake.wait(timeout=5)
            self._wake.clear()
            with self._lock:
                batch, self._pending = self._pending, {}
            for name, body in batch.items():
                for attempt in range(3):
                    try:
                        self._connect().execute(
                            f"INSERT INTO {_TABLE} (name, body, updated_at) VALUES (%s, %s, now()) "
                            "ON CONFLICT (name) DO UPDATE SET body = EXCLUDED.body, updated_at = now()",
                            (name, body),
                        )
                        break
                    except Exception as e:
                        self._conn = None
                        if attempt == 2:
                            logger.warning("Could not save %s to the database: %s", name, e)
            with self._lock:
                if not self._pending:
                    self._idle.set()

    def flush(self, timeout: float = 20.0) -> bool:
        """Wait until every pending write has reached the database."""
        if not self.enabled:
            return True
        self._wake.set()
        return self._idle.wait(timeout)


remote_store = RemoteStore()
