"""
PostgreSQL Data Syncer — Data Replication Layer
Performs high-performance batch syncing from local edge SQLite database to central PostgreSQL.
Uses transaction blocks and bulk inserts (psycopg2.extras.execute_values) for transactional integrity.
"""
import argparse
import json
import logging
import os
import sqlite3
import sys
import time
from typing import Optional

import psycopg2
from psycopg2 import extras

# Đảm bảo đường dẫn import chính xác
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from database.store_sqlite import StoreSQLite, DB_PATH
from core.config_loader import load_config

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("PostgresSyncer")

PROJECT_ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
DEFAULT_CONFIG_PATH = os.path.join(PROJECT_ROOT, "config", "config.yaml")

# ── PostgreSQL Target Table Schemas ───────────────────────────────────

PG_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS poll_cycles (
    id          INTEGER PRIMARY KEY,
    timestamp   TIMESTAMPTZ NOT NULL,
    status      VARCHAR(20) NOT NULL,
    elapsed     REAL,
    note        TEXT
);

CREATE TABLE IF NOT EXISTS register_snapshots (
    id              SERIAL PRIMARY KEY,
    cycle_id        INTEGER NOT NULL,
    addr            INTEGER NOT NULL,
    raw_value       INTEGER NOT NULL,
    scaled_value    REAL,
    name            VARCHAR(100),
    FOREIGN KEY (cycle_id) REFERENCES poll_cycles(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_pg_snap_cycle ON register_snapshots(cycle_id);
CREATE INDEX IF NOT EXISTS idx_pg_snap_addr ON register_snapshots(addr);
CREATE INDEX IF NOT EXISTS idx_pg_cycle_ts ON poll_cycles(timestamp);

CREATE TABLE IF NOT EXISTS latest_registers (
    addr            INTEGER PRIMARY KEY,
    raw_value       INTEGER NOT NULL,
    scaled_value    REAL,
    name            VARCHAR(100),
    updated_at      TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id              INTEGER PRIMARY KEY,
    timestamp       TIMESTAMPTZ NOT NULL,
    severity        VARCHAR(20) NOT NULL,
    event_type      VARCHAR(100) NOT NULL,
    source          VARCHAR(100) NOT NULL,
    title           TEXT NOT NULL,
    message         TEXT,
    payload         JSONB,
    acknowledged    BOOLEAN NOT NULL DEFAULT FALSE,
    acknowledged_at TIMESTAMPTZ,
    acknowledged_by TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY,
    timestamp   TIMESTAMPTZ NOT NULL,
    actor       TEXT NOT NULL,
    role        VARCHAR(30) NOT NULL,
    action      VARCHAR(100) NOT NULL,
    target      TEXT NOT NULL,
    old_value   TEXT,
    new_value   TEXT,
    success     BOOLEAN NOT NULL,
    reason      TEXT,
    source_ip   TEXT,
    payload     JSONB
);

CREATE INDEX IF NOT EXISTS idx_pg_events_ts ON events(timestamp);
CREATE INDEX IF NOT EXISTS idx_pg_audit_ts ON audit_log(timestamp);
"""


class PostgresSyncer:
    """Manages transactional data syncing between edge SQLite database and central PostgreSQL."""

    def __init__(self, sqlite_path: str = DB_PATH, pg_config: Optional[dict] = None):
        self.sqlite_path = sqlite_path
        self.pg_config = pg_config or {
            "host": "localhost",
            "port": 5432,
            "database": "shelter_db",
            "user": "postgres",
            "password": "postgres"
        }
        self.sqlite_conn: Optional[sqlite3.Connection] = None
        self._init_sqlite()

    def _init_sqlite(self):
        """Open SQLite connection and ensure sync metadata tracking tables are present."""
        self.sqlite_conn = sqlite3.connect(self.sqlite_path)
        self.sqlite_conn.execute(
            "CREATE TABLE IF NOT EXISTS sync_metadata ("
            "key TEXT PRIMARY KEY, "
            "value TEXT NOT NULL"
            ")"
        )
        self.sqlite_conn.commit()

    def _get_last_synced_id(self) -> int:
        """Fetch the last successfully synchronized poll cycle ID from SQLite."""
        return self._get_metadata_int("last_synced_cycle_id")

    def _get_metadata_int(self, key: str) -> int:
        row = self.sqlite_conn.execute(
            "SELECT value FROM sync_metadata WHERE key = ?", (key,)
        ).fetchone()
        return int(row[0]) if row else 0

    def _update_last_synced_id(self, last_id: int):
        """Record the new sync progress checkpoint in SQLite."""
        self._update_metadata_int("last_synced_cycle_id", last_id)

    def _update_metadata_int(self, key: str, value: int):
        self.sqlite_conn.execute(
            "INSERT INTO sync_metadata (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = ?",
            (key, str(value), str(value))
        )
        self.sqlite_conn.commit()

    def _payload(self, raw: Optional[str]):
        if not raw:
            return None
        try:
            return extras.Json(json.loads(raw))
        except json.JSONDecodeError:
            return extras.Json({"raw": raw})

    def sync(self, batch_size: int = 100) -> int:
        """Sync unsynced records to PostgreSQL. Returns the count of synced cycles."""
        last_id = self._get_last_synced_id()
        last_event_id = self._get_metadata_int("last_synced_event_id")
        last_audit_id = self._get_metadata_int("last_synced_audit_id")
        
        # 1. Quét SQLite lấy các poll cycles mới chưa được đồng bộ
        new_cycles = self.sqlite_conn.execute(
            "SELECT id, timestamp, status, elapsed, note FROM poll_cycles "
            "WHERE id > ? ORDER BY id ASC LIMIT ?", (last_id, batch_size)
        ).fetchall()

        new_events = self.sqlite_conn.execute(
            "SELECT id, timestamp, severity, event_type, source, title, message, payload, "
            "acknowledged, acknowledged_at, acknowledged_by FROM events "
            "WHERE id > ? ORDER BY id ASC LIMIT ?", (last_event_id, batch_size)
        ).fetchall()

        new_audit = self.sqlite_conn.execute(
            "SELECT id, timestamp, actor, role, action, target, old_value, new_value, "
            "success, reason, source_ip, payload FROM audit_log "
            "WHERE id > ? ORDER BY id ASC LIMIT ?", (last_audit_id, batch_size)
        ).fetchall()
        
        if not new_cycles and not new_events and not new_audit:
            log.info("Edge is up to date. No new records found to sync.")
            return 0

        log.info("Found %d cycles, %d events, %d audit rows to sync.",
                 len(new_cycles), len(new_events), len(new_audit))

        # 2. Kết nối tới PostgreSQL
        try:
            pg_conn = psycopg2.connect(**self.pg_config)
            pg_conn.autocommit = False # Tắt autocommit để quản lý Transaction
        except Exception as e:
            log.error("Failed to connect to PostgreSQL server: %s", e)
            return 0

        synced_count = 0
        latest_success_id = last_id
        latest_event_id = last_event_id
        latest_audit_id = last_audit_id
        
        try:
            with pg_conn.cursor() as pg_cur:
                # Tạo bảng đích trên PostgreSQL nếu chưa có
                pg_cur.execute(PG_SCHEMA_SQL)
                pg_conn.commit()
                
                # Đồng bộ từng chu kỳ quét
                for cycle in new_cycles:
                    c_id, ts, status, elapsed, note = cycle
                    
                    # Lấy toàn bộ snapshots thuộc cycle này từ SQLite
                    snapshots = self.sqlite_conn.execute(
                        "SELECT addr, raw_value, scaled_value, name FROM register_snapshots "
                        "WHERE cycle_id = ?", (c_id,)
                    ).fetchall()
                    
                    # A. Chèn Poll Cycle vào Postgres
                    pg_cur.execute(
                        "INSERT INTO poll_cycles (id, timestamp, status, elapsed, note) "
                        "VALUES (%s, %s, %s, %s, %s) "
                        "ON CONFLICT (id) DO NOTHING",
                        (c_id, ts, status, elapsed, note)
                    )
                    
                    # B. Chèn hàng loạt (Bulk insert) snapshots vào Postgres để đạt hiệu năng tối ưu nhất
                    if snapshots:
                        snap_rows = [(c_id, s[0], s[1], s[2], s[3]) for s in snapshots]
                        extras.execute_values(
                            pg_cur,
                            "INSERT INTO register_snapshots (cycle_id, addr, raw_value, scaled_value, name) "
                            "VALUES %s",
                            snap_rows
                        )
                    
                    latest_success_id = c_id
                    synced_count += 1

                for event in new_events:
                    e_id, ts, severity, event_type, source, title, message, payload, ack, ack_at, ack_by = event
                    pg_cur.execute(
                        "INSERT INTO events "
                        "(id, timestamp, severity, event_type, source, title, message, payload, "
                        "acknowledged, acknowledged_at, acknowledged_by) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                        "ON CONFLICT (id) DO UPDATE SET "
                        "acknowledged = EXCLUDED.acknowledged, "
                        "acknowledged_at = EXCLUDED.acknowledged_at, "
                        "acknowledged_by = EXCLUDED.acknowledged_by",
                        (e_id, ts, severity, event_type, source, title, message,
                         self._payload(payload), bool(ack), ack_at, ack_by)
                    )
                    latest_event_id = e_id

                for audit in new_audit:
                    a_id, ts, actor, role, action, target, old_value, new_value, success, reason, source_ip, payload = audit
                    pg_cur.execute(
                        "INSERT INTO audit_log "
                        "(id, timestamp, actor, role, action, target, old_value, new_value, "
                        "success, reason, source_ip, payload) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                        "ON CONFLICT (id) DO NOTHING",
                        (a_id, ts, actor, role, action, target, old_value, new_value,
                         bool(success), reason, source_ip, self._payload(payload))
                    )
                # D. Đồng bộ bảng cache latest_registers (Luôn ghi đè trạng thái mới nhất)
                sqlite_latest = self.sqlite_conn.execute(
                    "SELECT addr, raw_value, scaled_value, name, updated_at FROM latest_registers"
                ).fetchall()
                
                if sqlite_latest:
                    extras.execute_values(
                        pg_cur,
                        "INSERT INTO latest_registers (addr, raw_value, scaled_value, name, updated_at) "
                        "VALUES %s "
                        "ON CONFLICT (addr) DO UPDATE SET "
                        "raw_value=EXCLUDED.raw_value, "
                        "scaled_value=EXCLUDED.scaled_value, "
                        "name=EXCLUDED.name, "
                        "updated_at=EXCLUDED.updated_at",
                        sqlite_latest
                    )
                
                # Commit giao dịch PostgreSQL thành công
                pg_conn.commit()
                
                # Cập nhật checkpoint vào SQLite cục bộ
                self._update_last_synced_id(latest_success_id)
                self._update_metadata_int("last_synced_event_id", latest_event_id)
                self._update_metadata_int("last_synced_audit_id", latest_audit_id)
                log.info("Successfully synced %d cycles to PostgreSQL (New checkpoint id=%d)",
                         synced_count, latest_success_id)
                
        except Exception as e:
            pg_conn.rollback() # Rollback toàn bộ giao dịch trên Postgres nếu có lỗi xảy ra
            log.error("Error occurred during batch sync. Database transaction rolled back: %s", e)
            synced_count = 0
        finally:
            pg_conn.close()

        return synced_count


# ── CLI Runner ────────────────────────────────────────────────────────

def main():
    p = argparse.ArgumentParser(description="Smart Shelter PostgreSQL Syncer CLI")
    p.add_argument("--config", type=str, default=DEFAULT_CONFIG_PATH, help="Path to config.yaml")
    p.add_argument("--batch-size", type=int, default=100, help="Batch sync size")
    p.add_argument("--loop", action="store_true", help="Run continuously in a loop")
    p.add_argument("--interval", type=int, default=60, help="Loop interval in seconds")
    args = p.parse_args()

    cfg = load_config(args.config)

    pg_cfg = cfg.get("postgres", {
        "host": "localhost",
        "port": 5432,
        "database": "shelter_db",
        "user": "postgres",
        "password": "postgres"
    })

    sqlite_path = cfg.get("db_path", DB_PATH)
    syncer = PostgresSyncer(sqlite_path=sqlite_path, pg_config=pg_cfg)

    log.info("PostgresSyncer initialized. SQLite source: %s, Postgres host: %s",
             sqlite_path, pg_cfg.get("host"))

    if args.loop:
        log.info("Running in loop mode. Syncing every %d seconds...", args.interval)
        try:
            while True:
                syncer.sync(batch_size=args.batch_size)
                time.sleep(args.interval)
        except KeyboardInterrupt:
            log.info("Syncer interrupted by keyboard.")
    else:
        syncer.sync(batch_size=args.batch_size)


if __name__ == "__main__":
    main()
