"""
PostgreSQL Store — Direct Local/Central Persistence Layer
Implements the exact same database API as StoreSQLite but writes directly to PostgreSQL.
Uses transactions and fast bulk insertions for high-reliability industrial SCADA logging.
"""
import logging
import json
import time
from datetime import datetime, timedelta
from typing import Optional

import psycopg2
from psycopg2 import extras

log = logging.getLogger("StorePostgres")

PG_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS poll_cycles (
    id          SERIAL PRIMARY KEY,
    timestamp   TIMESTAMPTZ NOT NULL,
    status      VARCHAR(20) NOT NULL DEFAULT 'ok',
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

CREATE TABLE IF NOT EXISTS latest_registers (
    addr          INTEGER PRIMARY KEY,
    raw_value     INTEGER NOT NULL,
    scaled_value  REAL,
    name          VARCHAR(100),
    updated_at    TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS sensor_health (
    addr                INTEGER PRIMARY KEY,
    name                VARCHAR(100) NOT NULL,
    consecutive_zeros   INTEGER NOT NULL DEFAULT 0,
    status              VARCHAR(20) NOT NULL DEFAULT 'ok',
    last_seen_zero      TIMESTAMPTZ,
    last_seen_ok        TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS events (
    id              SERIAL PRIMARY KEY,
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
    id          SERIAL PRIMARY KEY,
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

CREATE TABLE IF NOT EXISTS alarm_state (
    alarm_key            TEXT PRIMARY KEY,
    severity             VARCHAR(20) NOT NULL,
    status               VARCHAR(20) NOT NULL DEFAULT 'active',
    title                TEXT NOT NULL,
    message              TEXT,
    first_seen           TIMESTAMPTZ NOT NULL,
    last_seen            TIMESTAMPTZ NOT NULL,
    repeat_after_seconds INTEGER NOT NULL DEFAULT 300,
    last_notified        TIMESTAMPTZ,
    acked_at             TIMESTAMPTZ,
    acked_by             TEXT,
    payload              JSONB
);

CREATE TABLE IF NOT EXISTS maintenance_state (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    enabled     BOOLEAN NOT NULL DEFAULT FALSE,
    started_at  TIMESTAMPTZ,
    expires_at  TIMESTAMPTZ,
    actor       TEXT,
    note        TEXT
);

CREATE TABLE IF NOT EXISTS control_commands (
    command_id      TEXT PRIMARY KEY,
    timestamp       TIMESTAMPTZ NOT NULL,
    actor           TEXT NOT NULL,
    role            VARCHAR(30) NOT NULL,
    target          TEXT NOT NULL,
    address         INTEGER NOT NULL,
    requested_value INTEGER NOT NULL,
    old_value       TEXT,
    status          VARCHAR(30) NOT NULL DEFAULT 'queued',
    success         BOOLEAN,
    reason          TEXT,
    response_at     TIMESTAMPTZ,
    payload         JSONB
);

CREATE INDEX IF NOT EXISTS idx_pg_snap_cycle ON register_snapshots(cycle_id);
CREATE INDEX IF NOT EXISTS idx_pg_snap_addr ON register_snapshots(addr);
CREATE INDEX IF NOT EXISTS idx_pg_cycle_ts ON poll_cycles(timestamp);
CREATE INDEX IF NOT EXISTS idx_pg_events_ts ON events(timestamp);
CREATE INDEX IF NOT EXISTS idx_pg_events_ack ON events(acknowledged, severity);
CREATE INDEX IF NOT EXISTS idx_pg_audit_ts ON audit_log(timestamp);
CREATE INDEX IF NOT EXISTS idx_pg_alarm_status ON alarm_state(status, severity);
CREATE INDEX IF NOT EXISTS idx_pg_control_commands_ts ON control_commands(timestamp);
CREATE INDEX IF NOT EXISTS idx_pg_control_commands_status ON control_commands(status);
"""


class StorePostgres:
    """Manages direct PostgreSQL operations, fully matching StoreSQLite interface."""

    def __init__(self, pg_config: dict):
        self.pg_config = pg_config
        self.conn: Optional[psycopg2.extensions.connection] = None
        self._connect()
        self._init_schema()
        
        # COV (Change of Value) Cache
        self._last_saved_raw = {}
        self._last_saved_time = 0.0

    def _connect(self):
        """Open PostgreSQL connection."""
        try:
            self.conn = psycopg2.connect(**self.pg_config)
            self.conn.autocommit = False # Sử dụng Transactions
            log.info("Connected to PostgreSQL Database at %s", self.pg_config.get("host"))
        except Exception as e:
            log.critical("Failed to connect to PostgreSQL Database: %s", e)
            raise e

    def _init_schema(self):
        """Initialize PostgreSQL table structures."""
        try:
            with self.conn.cursor() as cur:
                cur.execute(PG_SCHEMA_SQL)
            self.conn.commit()
            log.info("PostgreSQL schema successfully verified/created.")
        except Exception as e:
            self.conn.rollback()
            log.error("Failed to initialize PostgreSQL schema: %s", e)
            raise e

    def close(self):
        """Cleanly close connection."""
        if self.conn:
            self.conn.close()
            self.conn = None
            log.info("Closed PostgreSQL database connection.")

    def _ensure_connection(self):
        """Verify connection is alive; reconnect if closed."""
        if not self.conn or self.conn.closed:
            log.warning("PostgreSQL connection lost. Reconnecting...")
            self._connect()

    # ── Poll Cycle Writes ───────────────────────────────────────────

    def save_poll(self, data: dict[int, dict], elapsed: float,
                  status: str = "ok", note: str = "") -> int:
        """Save poll cycle, updating latest registers and storing COV snapshots."""
        self._ensure_connection()
        ts = datetime.now()
        
        try:
            with self.conn.cursor() as cur:
                # 1. Chèn Poll Cycle
                cur.execute(
                    "INSERT INTO poll_cycles (timestamp, status, elapsed, note) "
                    "VALUES (%s, %s, %s, %s) RETURNING id",
                    (ts, status, elapsed, note)
                )
                cycle_id = cur.fetchone()[0]

                # 2. Update latest_registers table (Always upsert full set)
                latest_rows = []
                for addr, r in data.items():
                    latest_rows.append((addr, r["raw"], r["scaled"], r["name"], ts))
                
                extras.execute_values(
                    cur,
                    "INSERT INTO latest_registers (addr, raw_value, scaled_value, name, updated_at) "
                    "VALUES %s "
                    "ON CONFLICT(addr) DO UPDATE SET "
                    "raw_value=EXCLUDED.raw_value, "
                    "scaled_value=EXCLUDED.scaled_value, "
                    "name=EXCLUDED.name, "
                    "updated_at=EXCLUDED.updated_at",
                    latest_rows
                )

                # 3. Historical snapshots with COV
                # Force a full save every 5 minutes (300 seconds)
                force_save = (time.time() - self._last_saved_time) >= 300.0
                
                history_rows = []
                for addr, r in data.items():
                    raw = r["raw"]
                    if force_save or self._last_saved_raw.get(addr) != raw:
                        history_rows.append((cycle_id, addr, raw, r["scaled"], r["name"]))
                        self._last_saved_raw[addr] = raw
                
                if history_rows:
                    extras.execute_values(
                        cur,
                        "INSERT INTO register_snapshots (cycle_id, addr, raw_value, scaled_value, name) "
                        "VALUES %s",
                        history_rows
                    )
                
                if force_save:
                    self._last_saved_time = time.time()
            
            self.conn.commit()
            return cycle_id
        except Exception as e:
            self.conn.rollback()
            log.error("Failed to save poll to PostgreSQL: %s", e)
            return 0

    def get_latest_snapshots(self) -> list[dict]:
        """Fetch all register values from the quick latest_registers table."""
        self._ensure_connection()
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    "SELECT addr, raw_value, scaled_value, name FROM latest_registers ORDER BY addr"
                )
                rows = cur.fetchall()
            return [
                {"addr": r[0], "raw": r[1], "scaled": r[2], "name": r[3]}
                for r in rows
            ]
        except Exception as e:
            log.error("Failed to query latest snapshots from PostgreSQL: %s", e)
            return []

    def save_poll_failed(self, elapsed: float, note: str = "") -> int:
        self._ensure_connection()
        ts = datetime.now()
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO poll_cycles (timestamp, status, elapsed, note) "
                    "VALUES (%s, 'failed', %s, %s) RETURNING id",
                    (ts, elapsed, note)
                )
                cycle_id = cur.fetchone()[0]
            self.conn.commit()
            return cycle_id
        except Exception as e:
            self.conn.rollback()
            log.error("Failed to save failed poll to PostgreSQL: %s", e)
            return 0

    # ── Historical Queries ──────────────────────────────────────────

    def get_recent(self, limit: int = 10) -> list[dict]:
        self._ensure_connection()
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    "SELECT id, timestamp, status, elapsed, note FROM poll_cycles "
                    "ORDER BY id DESC LIMIT %s", (limit,)
                )
                rows = cur.fetchall()
            return [
                {"id": r[0], "timestamp": r[1].isoformat(), "status": r[2],
                 "elapsed": r[3], "note": r[4]}
                for r in rows
            ]
        except Exception as e:
            log.error("Failed to query recent cycles from PostgreSQL: %s", e)
            return []

    def get_snapshots(self, cycle_id: int) -> list[dict]:
        self._ensure_connection()
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    "SELECT addr, raw_value, scaled_value, name FROM register_snapshots "
                    "WHERE cycle_id = %s ORDER BY addr", (cycle_id,)
                )
                rows = cur.fetchall()
            return [
                {"addr": r[0], "raw": r[1], "scaled": r[2], "name": r[3]}
                for r in rows
            ]
        except Exception as e:
            log.error("Failed to query snapshots from PostgreSQL: %s", e)
            return []

    def get_timeseries(self, addr: int, limit: int = 100) -> list[dict]:
        self._ensure_connection()
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    "SELECT c.timestamp, s.raw_value, s.scaled_value "
                    "FROM register_snapshots s "
                    "JOIN poll_cycles c ON c.id = s.cycle_id "
                    "WHERE s.addr = %s ORDER BY c.id DESC LIMIT %s",
                    (addr, limit)
                )
                rows = cur.fetchall()
            return [
                {"timestamp": r[0].isoformat(), "raw": r[1], "scaled": r[2]}
                for r in reversed(rows)
            ]
        except Exception as e:
            log.error("Failed to query timeseries from PostgreSQL: %s", e)
            return []

    # ── Sensor Health Tracking ──────────────────────────────────────

    def update_sensor_health(self, addr: int, name: str, raw: int) -> dict:
        self._ensure_connection()
        now = datetime.now()
        
        # Đọc dữ liệu cũ
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    "SELECT consecutive_zeros, status FROM sensor_health WHERE addr = %s",
                    (addr,)
                )
                existing = cur.fetchone()
        except Exception as e:
            log.error("Error reading health state: %s", e)
            existing = None

        if raw == 0:
            zeros = (existing[0] + 1) if existing else 1
            status = "offline" if zeros >= 3 else "warning"
            try:
                with self.conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO sensor_health (addr, name, consecutive_zeros, status, last_seen_zero) "
                        "VALUES (%s, %s, %s, %s, %s) "
                        "ON CONFLICT(addr) DO UPDATE SET "
                        "consecutive_zeros = EXCLUDED.consecutive_zeros, "
                        "status = EXCLUDED.status, "
                        "last_seen_zero = EXCLUDED.last_seen_zero",
                        (addr, name, zeros, status, now)
                    )
                self.conn.commit()
            except Exception as e:
                self.conn.rollback()
                log.error("Failed to update sensor health in PostgreSQL: %s", e)
        else:
            zeros = 0
            status = "ok"
            try:
                with self.conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO sensor_health (addr, name, consecutive_zeros, status, last_seen_ok) "
                        "VALUES (%s, %s, %s, %s, %s) "
                        "ON CONFLICT(addr) DO UPDATE SET "
                        "consecutive_zeros = 0, "
                        "status = 'ok', "
                        "last_seen_ok = EXCLUDED.last_seen_ok",
                        (addr, name, 0, status, now)
                    )
                self.conn.commit()
            except Exception as e:
                self.conn.rollback()
                log.error("Failed to update sensor health in PostgreSQL: %s", e)
                
        return {"addr": addr, "name": name, "consecutive_zeros": zeros, "status": status}

    def get_sensor_health(self, addr: Optional[int] = None) -> list[dict]:
        self._ensure_connection()
        try:
            with self.conn.cursor() as cur:
                if addr is not None:
                    cur.execute(
                        "SELECT addr, name, consecutive_zeros, status, last_seen_zero, last_seen_ok "
                        "FROM sensor_health WHERE addr = %s", (addr,)
                    )
                else:
                    cur.execute(
                        "SELECT addr, name, consecutive_zeros, status, last_seen_zero, last_seen_ok "
                        "FROM sensor_health ORDER BY addr"
                    )
                rows = cur.fetchall()
            return [
                {"addr": r[0], "name": r[1], "consecutive_zeros": r[2],
                 "status": r[3], "last_seen_zero": r[4].isoformat() if r[4] else None,
                 "last_seen_ok": r[5].isoformat() if r[5] else None}
                for r in rows
            ]
        except Exception as e:
            log.error("Failed to query sensor health from PostgreSQL: %s", e)
            return []

    def _json(self, payload: Optional[dict]):
        return extras.Json(payload) if payload is not None else None

    def _normalize_payload(self, payload):
        if payload is None or isinstance(payload, dict):
            return payload
        if isinstance(payload, str):
            try:
                data = json.loads(payload)
                return data if isinstance(data, dict) else {"value": data}
            except json.JSONDecodeError:
                return {"raw": payload}
        return {"value": payload}

    def create_event(self, severity: str, event_type: str, source: str,
                     title: str, message: str = "", payload: Optional[dict] = None,
                     acknowledged: bool = False) -> int:
        self._ensure_connection()
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO events "
                    "(timestamp, severity, event_type, source, title, message, payload, acknowledged) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                    (datetime.now(), severity, event_type, source, title, message, self._json(payload), acknowledged),
                )
                event_id = cur.fetchone()[0]
            self.conn.commit()
            return event_id
        except Exception as e:
            self.conn.rollback()
            log.error("Failed to create event in PostgreSQL: %s", e)
            return 0

    def list_events(self, limit: int = 100, only_unacknowledged: bool = False) -> list[dict]:
        self._ensure_connection()
        where = "WHERE acknowledged = FALSE " if only_unacknowledged else ""
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    "SELECT id, timestamp, severity, event_type, source, title, message, payload, "
                    "acknowledged, acknowledged_at, acknowledged_by FROM events "
                    f"{where}ORDER BY id DESC LIMIT %s",
                    (limit,),
                )
                rows = cur.fetchall()
            return [
                {
                    "id": r[0], "timestamp": r[1].isoformat(), "severity": r[2],
                    "event_type": r[3], "source": r[4], "title": r[5],
                    "message": r[6], "payload": self._normalize_payload(r[7]),
                    "acknowledged": bool(r[8]),
                    "acknowledged_at": r[9].isoformat() if r[9] else None,
                    "acknowledged_by": r[10],
                }
                for r in rows
            ]
        except Exception as e:
            log.error("Failed to query events from PostgreSQL: %s", e)
            return []

    def ack_event(self, event_id: int, actor: str) -> bool:
        self._ensure_connection()
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    "UPDATE events SET acknowledged = TRUE, acknowledged_at = %s, acknowledged_by = %s WHERE id = %s",
                    (datetime.now(), actor, event_id),
                )
                ok = cur.rowcount > 0
            self.conn.commit()
            return ok
        except Exception as e:
            self.conn.rollback()
            log.error("Failed to ack event in PostgreSQL: %s", e)
            return False

    def save_audit(self, actor: str, role: str, action: str, target: str,
                   old_value: Optional[object], new_value: Optional[object],
                   success: bool, reason: str = "", source_ip: str = "",
                   payload: Optional[dict] = None) -> int:
        self._ensure_connection()
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO audit_log "
                    "(timestamp, actor, role, action, target, old_value, new_value, success, reason, source_ip, payload) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                    (
                        datetime.now(), actor, role, action, target,
                        None if old_value is None else str(old_value),
                        None if new_value is None else str(new_value),
                        success, reason, source_ip, self._json(payload),
                    ),
                )
                audit_id = cur.fetchone()[0]
            self.conn.commit()
            return audit_id
        except Exception as e:
            self.conn.rollback()
            log.error("Failed to write audit log to PostgreSQL: %s", e)
            return 0

    def list_audit(self, limit: int = 100) -> list[dict]:
        self._ensure_connection()
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    "SELECT id, timestamp, actor, role, action, target, old_value, new_value, "
                    "success, reason, source_ip, payload FROM audit_log ORDER BY id DESC LIMIT %s",
                    (limit,),
                )
                rows = cur.fetchall()
            return [
                {
                    "id": r[0], "timestamp": r[1].isoformat(), "actor": r[2],
                    "role": r[3], "action": r[4], "target": r[5],
                    "old_value": r[6], "new_value": r[7], "success": bool(r[8]),
                    "reason": r[9], "source_ip": r[10], "payload": self._normalize_payload(r[11]),
                }
                for r in rows
            ]
        except Exception as e:
            log.error("Failed to query audit log from PostgreSQL: %s", e)
            return []

    def create_control_command(self, command_id: str, actor: str, role: str, target: str,
                               address: int, requested_value: int,
                               old_value: Optional[object] = None,
                               payload: Optional[dict] = None) -> str:
        self._ensure_connection()
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO control_commands "
                    "(command_id, timestamp, actor, role, target, address, requested_value, old_value, status, payload) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'queued', %s)",
                    (
                        command_id, datetime.now(), actor, role, target, address, requested_value,
                        None if old_value is None else str(old_value),
                        self._json(payload),
                    ),
                )
            self.conn.commit()
        except Exception as e:
            self.conn.rollback()
            log.error("Failed to create control command in PostgreSQL: %s", e)
        return command_id

    def update_control_command(self, command_id: str, status: str,
                               success: Optional[bool] = None, reason: str = "",
                               payload: Optional[dict] = None) -> bool:
        self._ensure_connection()
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    "UPDATE control_commands SET status = %s, success = %s, reason = %s, "
                    "response_at = %s, payload = COALESCE(%s, payload) WHERE command_id = %s",
                    (status, success, reason, datetime.now(), self._json(payload), command_id),
                )
                ok = cur.rowcount > 0
            self.conn.commit()
            return ok
        except Exception as e:
            self.conn.rollback()
            log.error("Failed to update control command in PostgreSQL: %s", e)
            return False

    def get_control_command(self, command_id: str) -> Optional[dict]:
        self._ensure_connection()
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    "SELECT command_id, timestamp, actor, role, target, address, requested_value, old_value, "
                    "status, success, reason, response_at, payload FROM control_commands WHERE command_id = %s",
                    (command_id,),
                )
                row = cur.fetchone()
            return self._control_command_row(row) if row else None
        except Exception as e:
            log.error("Failed to query control command from PostgreSQL: %s", e)
            return None

    def list_control_commands(self, limit: int = 100) -> list[dict]:
        self._ensure_connection()
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    "SELECT command_id, timestamp, actor, role, target, address, requested_value, old_value, "
                    "status, success, reason, response_at, payload FROM control_commands "
                    "ORDER BY timestamp DESC LIMIT %s",
                    (limit,),
                )
                rows = cur.fetchall()
            return [self._control_command_row(r) for r in rows]
        except Exception as e:
            log.error("Failed to list control commands from PostgreSQL: %s", e)
            return []

    def _control_command_row(self, row) -> dict:
        return {
            "command_id": row[0],
            "timestamp": row[1].isoformat() if row[1] else None,
            "actor": row[2],
            "role": row[3],
            "target": row[4],
            "address": row[5],
            "requested_value": row[6],
            "old_value": row[7],
            "status": row[8],
            "success": None if row[9] is None else bool(row[9]),
            "reason": row[10],
            "response_at": row[11].isoformat() if row[11] else None,
            "payload": self._normalize_payload(row[12]),
        }

    def upsert_alarm(self, alarm_key: str, severity: str, title: str, message: str = "",
                     payload: Optional[dict] = None, repeat_after_seconds: int = 300) -> dict:
        self._ensure_connection()
        now = datetime.now()
        try:
            with self.conn.cursor() as cur:
                cur.execute("SELECT alarm_key FROM alarm_state WHERE alarm_key = %s", (alarm_key,))
                exists = cur.fetchone()
                if exists:
                    cur.execute(
                        "UPDATE alarm_state SET severity = %s, status = 'active', title = %s, message = %s, "
                        "last_seen = %s, repeat_after_seconds = %s, payload = %s WHERE alarm_key = %s",
                        (severity, title, message, now, repeat_after_seconds, self._json(payload), alarm_key),
                    )
                else:
                    cur.execute(
                        "INSERT INTO alarm_state "
                        "(alarm_key, severity, status, title, message, first_seen, last_seen, repeat_after_seconds, payload) "
                        "VALUES (%s, %s, 'active', %s, %s, %s, %s, %s, %s)",
                        (alarm_key, severity, title, message, now, now, repeat_after_seconds, self._json(payload)),
                    )
            self.conn.commit()
            if not exists:
                self.create_event(severity, alarm_key, "alarm", title, message, payload)
            return self.get_alarm(alarm_key) or {}
        except Exception as e:
            self.conn.rollback()
            log.error("Failed to upsert alarm in PostgreSQL: %s", e)
            return {}

    def mark_alarm_notified(self, alarm_key: str) -> bool:
        self._ensure_connection()
        try:
            with self.conn.cursor() as cur:
                cur.execute("UPDATE alarm_state SET last_notified = %s WHERE alarm_key = %s", (datetime.now(), alarm_key))
                ok = cur.rowcount > 0
            self.conn.commit()
            return ok
        except Exception as e:
            self.conn.rollback()
            log.error("Failed to mark alarm notified in PostgreSQL: %s", e)
            return False

    def resolve_alarm(self, alarm_key: str, message: str = "") -> bool:
        self._ensure_connection()
        existing = self.get_alarm(alarm_key)
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    "UPDATE alarm_state SET status = 'resolved', last_seen = %s, "
                    "message = COALESCE(NULLIF(%s, ''), message) "
                    "WHERE alarm_key = %s AND status != 'resolved'",
                    (datetime.now(), message, alarm_key),
                )
                ok = cur.rowcount > 0
            self.conn.commit()
            if ok and existing:
                self.create_event("Info", f"{alarm_key}_resolved", "alarm", f"{existing['title']} resolved", message)
            return ok
        except Exception as e:
            self.conn.rollback()
            log.error("Failed to resolve alarm in PostgreSQL: %s", e)
            return False

    def ack_alarm(self, alarm_key: str, actor: str) -> bool:
        self._ensure_connection()
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    "UPDATE alarm_state SET acked_at = %s, acked_by = %s WHERE alarm_key = %s",
                    (datetime.now(), actor, alarm_key),
                )
                ok = cur.rowcount > 0
            self.conn.commit()
            return ok
        except Exception as e:
            self.conn.rollback()
            log.error("Failed to ack alarm in PostgreSQL: %s", e)
            return False

    def get_alarm(self, alarm_key: str) -> Optional[dict]:
        self._ensure_connection()
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    "SELECT alarm_key, severity, status, title, message, first_seen, last_seen, "
                    "repeat_after_seconds, last_notified, acked_at, acked_by, payload "
                    "FROM alarm_state WHERE alarm_key = %s",
                    (alarm_key,),
                )
                row = cur.fetchone()
            if not row:
                return None
            return self._alarm_row(row)
        except Exception as e:
            log.error("Failed to query alarm from PostgreSQL: %s", e)
            return None

    def _alarm_row(self, row) -> dict:
        return {
            "alarm_key": row[0],
            "severity": row[1],
            "status": row[2],
            "title": row[3],
            "message": row[4],
            "first_seen": row[5].isoformat() if row[5] else None,
            "last_seen": row[6].isoformat() if row[6] else None,
            "repeat_after_seconds": row[7],
            "last_notified": row[8].isoformat() if row[8] else None,
            "acked_at": row[9].isoformat() if row[9] else None,
            "acked_by": row[10],
            "payload": self._normalize_payload(row[11]),
        }

    def get_active_alarms(self, include_acked: bool = True) -> list[dict]:
        self._ensure_connection()
        sql = (
            "SELECT alarm_key, severity, status, title, message, first_seen, last_seen, "
            "repeat_after_seconds, last_notified, acked_at, acked_by, payload "
            "FROM alarm_state WHERE status = 'active'"
        )
        params = ()
        if not include_acked:
            sql += " AND acked_at IS NULL"
        sql += (
            " ORDER BY CASE severity WHEN 'Critical' THEN 0 WHEN 'High' THEN 1 "
            "WHEN 'Medium' THEN 2 ELSE 3 END, last_seen DESC"
        )
        try:
            with self.conn.cursor() as cur:
                cur.execute(sql, params)
                rows = cur.fetchall()
            return [self._alarm_row(r) for r in rows]
        except Exception as e:
            log.error("Failed to query active alarms from PostgreSQL: %s", e)
            return []

    def set_maintenance(self, enabled: bool, duration_minutes: int, actor: str, note: str = "") -> dict:
        self._ensure_connection()
        now = datetime.now()
        expires_at = now + timedelta(minutes=max(1, int(duration_minutes))) if enabled else now
        try:
            with self.conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO maintenance_state (id, enabled, started_at, expires_at, actor, note) "
                    "VALUES (1, %s, %s, %s, %s, %s) "
                    "ON CONFLICT(id) DO UPDATE SET enabled = EXCLUDED.enabled, "
                    "started_at = EXCLUDED.started_at, expires_at = EXCLUDED.expires_at, "
                    "actor = EXCLUDED.actor, note = EXCLUDED.note",
                    (enabled, now, expires_at, actor, note),
                )
            self.conn.commit()
            self.create_event(
                "Info",
                "maintenance_on" if enabled else "maintenance_off",
                "web",
                "Maintenance mode enabled" if enabled else "Maintenance mode disabled",
                note,
                {"duration_minutes": duration_minutes, "actor": actor},
                acknowledged=True,
            )
            return self.get_maintenance()
        except Exception as e:
            self.conn.rollback()
            log.error("Failed to set maintenance in PostgreSQL: %s", e)
            return self.get_maintenance()

    def get_maintenance(self) -> dict:
        self._ensure_connection()
        try:
            with self.conn.cursor() as cur:
                cur.execute("SELECT enabled, started_at, expires_at, actor, note FROM maintenance_state WHERE id = 1")
                row = cur.fetchone()
            if not row:
                return {"enabled": False, "started_at": None, "expires_at": None, "actor": None, "note": ""}
            enabled = bool(row[0])
            if enabled and row[2] and row[2].replace(tzinfo=None) <= datetime.now():
                enabled = False
                with self.conn.cursor() as cur:
                    cur.execute("UPDATE maintenance_state SET enabled = FALSE WHERE id = 1")
                self.conn.commit()
            return {
                "enabled": enabled,
                "started_at": row[1].isoformat() if row[1] else None,
                "expires_at": row[2].isoformat() if row[2] else None,
                "actor": row[3],
                "note": row[4] or "",
            }
        except Exception as e:
            log.error("Failed to query maintenance from PostgreSQL: %s", e)
            return {"enabled": False, "started_at": None, "expires_at": None, "actor": None, "note": ""}

    def purge_old(self, retention_days: int = 90) -> int:
        self._ensure_connection()
        cutoff = datetime.now() - timedelta(days=retention_days)
        try:
            with self.conn.cursor() as cur:
                cur.execute("DELETE FROM register_snapshots WHERE cycle_id IN (SELECT id FROM poll_cycles WHERE timestamp < %s)", (cutoff,))
                cur.execute("DELETE FROM poll_cycles WHERE timestamp < %s", (cutoff,))
                deleted = cur.rowcount
                cur.execute("DELETE FROM events WHERE timestamp < %s", (cutoff,))
                cur.execute("DELETE FROM audit_log WHERE timestamp < %s", (cutoff,))
                cur.execute("DELETE FROM control_commands WHERE timestamp < %s", (cutoff,))
            self.conn.commit()
            return deleted
        except Exception as e:
            self.conn.rollback()
            log.error("Failed to purge old PostgreSQL data: %s", e)
            return 0
