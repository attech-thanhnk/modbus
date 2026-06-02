"""
SQLite Store — Local Persistence & Health Tracking Layer
Stores historical poll cycles and monitors sensor health. Runs in WAL mode for safe concurrent I/O.
"""
import logging
import os
import json
import sqlite3
import time
from datetime import datetime, timedelta
from typing import Optional

log = logging.getLogger("StoreSQLite")

# Định nghĩa đường dẫn database nằm ở thư mục data/ tại thư mục gốc của dự án
DB_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "data")
DB_PATH = os.path.join(DB_DIR, "modbus.db")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS poll_cycles (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp   TEXT    NOT NULL,
    status      TEXT    NOT NULL DEFAULT 'ok',
    elapsed     REAL,
    note        TEXT
);

CREATE TABLE IF NOT EXISTS register_snapshots (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    cycle_id    INTEGER NOT NULL,
    addr        INTEGER NOT NULL,
    raw_value   INTEGER NOT NULL,
    scaled_value REAL,
    name        TEXT,
    FOREIGN KEY (cycle_id) REFERENCES poll_cycles(id)
);

CREATE INDEX IF NOT EXISTS idx_snap_cycle ON register_snapshots(cycle_id);
CREATE INDEX IF NOT EXISTS idx_snap_addr  ON register_snapshots(addr);
CREATE INDEX IF NOT EXISTS idx_cycle_ts   ON poll_cycles(timestamp);

CREATE TABLE IF NOT EXISTS latest_registers (
    addr          INTEGER PRIMARY KEY,
    raw_value     INTEGER NOT NULL,
    scaled_value  REAL,
    name          TEXT,
    tag_id        TEXT,
    updated_at    TEXT
);

CREATE TABLE IF NOT EXISTS sensor_health (
    addr                INTEGER PRIMARY KEY,
    name                TEXT    NOT NULL,
    consecutive_zeros   INTEGER NOT NULL DEFAULT 0,
    status              TEXT    NOT NULL DEFAULT 'ok',
    last_seen_zero      TEXT,
    last_seen_ok        TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp       TEXT NOT NULL,
    severity        TEXT NOT NULL,
    event_type      TEXT NOT NULL,
    source          TEXT NOT NULL,
    title           TEXT NOT NULL,
    message         TEXT,
    payload         TEXT,
    acknowledged    INTEGER NOT NULL DEFAULT 0,
    acknowledged_at TEXT,
    acknowledged_by TEXT
);

CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp   TEXT NOT NULL,
    actor       TEXT NOT NULL,
    role        TEXT NOT NULL,
    action      TEXT NOT NULL,
    target      TEXT NOT NULL,
    old_value   TEXT,
    new_value   TEXT,
    success     INTEGER NOT NULL,
    reason      TEXT,
    source_ip   TEXT,
    payload     TEXT
);

CREATE TABLE IF NOT EXISTS alarm_state (
    alarm_key            TEXT PRIMARY KEY,
    severity             TEXT NOT NULL,
    status               TEXT NOT NULL DEFAULT 'active',
    title                TEXT NOT NULL,
    message              TEXT,
    first_seen           TEXT NOT NULL,
    last_seen            TEXT NOT NULL,
    repeat_after_seconds INTEGER NOT NULL DEFAULT 300,
    last_notified        TEXT,
    acked_at             TEXT,
    acked_by             TEXT,
    payload              TEXT
);

CREATE TABLE IF NOT EXISTS maintenance_state (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    enabled     INTEGER NOT NULL DEFAULT 0,
    started_at  TEXT,
    expires_at  TEXT,
    actor       TEXT,
    note        TEXT
);

CREATE TABLE IF NOT EXISTS control_commands (
    command_id      TEXT PRIMARY KEY,
    timestamp       TEXT NOT NULL,
    actor           TEXT NOT NULL,
    role            TEXT NOT NULL,
    target          TEXT NOT NULL,
    address         INTEGER NOT NULL,
    requested_value INTEGER NOT NULL,
    old_value       TEXT,
    status          TEXT NOT NULL DEFAULT 'queued',
    success         INTEGER,
    reason          TEXT,
    response_at     TEXT,
    payload         TEXT
);

CREATE INDEX IF NOT EXISTS idx_events_ts ON events(timestamp);
CREATE INDEX IF NOT EXISTS idx_events_ack ON events(acknowledged, severity);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(timestamp);
CREATE INDEX IF NOT EXISTS idx_alarm_status ON alarm_state(status, severity);
CREATE INDEX IF NOT EXISTS idx_control_commands_ts ON control_commands(timestamp);
CREATE INDEX IF NOT EXISTS idx_control_commands_status ON control_commands(status);
"""


class StoreSQLite:
    """Manages local SQLite database operations, indexing, and sensor offline detection."""

    def __init__(self, db_path: str = DB_PATH):
        db_dir = os.path.dirname(db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        self.db_path = db_path
        self._conn: Optional[sqlite3.Connection] = None
        self._connect()
        self._init_schema()
        
        # COV (Change of Value) Cache
        self._last_saved_raw = {}
        self._last_saved_time = 0.0

    def _connect(self):
        """Open SQLite database connection with a large timeout to prevent write locks."""
        self._conn = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False)
        # Bật WAL mode và synchronous NORMAL giúp tăng tốc ghi và an toàn sập nguồn
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA foreign_keys=ON")

    def _init_schema(self):
        """Initialize core table schemas and indices."""
        self._conn.executescript(SCHEMA_SQL)
        self._conn.commit()

    def close(self):
        """Safely close sqlite connection."""
        if self._conn:
            self._conn.close()
            self._conn = None
            log.info("Closed SQLite database at %s", self.db_path)

    # ── Poll Cycle Writes ───────────────────────────────────────────

    def save_poll(self, data: dict[int, dict], elapsed: float,
                  status: str = "ok", note: str = "") -> int:
        """Save a successful poll cycle, updating latest registers and storing COV snapshots."""
        ts = datetime.now().isoformat()
        cur = self._conn.execute(
            "INSERT INTO poll_cycles (timestamp, status, elapsed, note) VALUES (?, ?, ?, ?)",
            (ts, status, elapsed, note),
        )
        cycle_id = cur.lastrowid

        # 1. Update latest_registers table (Always upsert full set)
        latest_rows = []
        for addr, r in data.items():
            latest_rows.append((addr, r["raw"], r["scaled"], r["name"], r.get("tag", ""), ts))
            
        self._conn.executemany(
            "INSERT INTO latest_registers (addr, raw_value, scaled_value, name, tag_id, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(addr) DO UPDATE SET "
            "raw_value=excluded.raw_value, "
            "scaled_value=excluded.scaled_value, "
            "name=excluded.name, "
            "tag_id=excluded.tag_id, "
            "updated_at=excluded.updated_at",
            latest_rows
        )

        # 2. Historical snapshots with COV (Change of Value)
        # Force a full save every 5 minutes (300 seconds)
        force_save = (time.time() - self._last_saved_time) >= 300.0
        
        history_rows = []
        for addr, r in data.items():
            raw = r["raw"]
            if force_save or self._last_saved_raw.get(addr) != raw:
                history_rows.append((cycle_id, addr, raw, r["scaled"], r["name"]))
                self._last_saved_raw[addr] = raw

        if history_rows:
            self._conn.executemany(
                "INSERT INTO register_snapshots (cycle_id, addr, raw_value, scaled_value, name) "
                "VALUES (?, ?, ?, ?, ?)", history_rows,
            )
            
        if force_save:
            self._last_saved_time = time.time()

        self._conn.commit()
        return cycle_id

    def get_latest_snapshots(self) -> list[dict]:
        """Fetch all register values from the quick latest_registers table."""
        rows = self._conn.execute(
            "SELECT addr, raw_value, scaled_value, name, tag_id FROM latest_registers ORDER BY addr"
        ).fetchall()
        return [
            {"addr": r[0], "raw": r[1], "scaled": r[2], "name": r[3], "tag": r[4]}
            for r in rows
        ]

    def save_poll_failed(self, elapsed: float, note: str = "") -> int:
        """Record a failed cycle to track network quality."""
        ts = datetime.now().isoformat()
        cur = self._conn.execute(
            "INSERT INTO poll_cycles (timestamp, status, elapsed, note) VALUES (?, ?, ?, ?)",
            (ts, "failed", elapsed, note),
        )
        cycle_id = cur.lastrowid
        self._conn.commit()
        return cycle_id

    # ── Historical Queries ──────────────────────────────────────────

    def get_recent(self, limit: int = 10) -> list[dict]:
        """Query recent poll cycles."""
        rows = self._conn.execute(
            "SELECT id, timestamp, status, elapsed, note FROM poll_cycles "
            "ORDER BY id DESC LIMIT ?", (limit,),
        ).fetchall()
        return [
            {"id": r[0], "timestamp": r[1], "status": r[2],
             "elapsed": r[3], "note": r[4]}
            for r in rows
        ]

    def get_snapshots(self, cycle_id: int) -> list[dict]:
        """Fetch all register values for a specific cycle."""
        rows = self._conn.execute(
            "SELECT addr, raw_value, scaled_value, name FROM register_snapshots "
            "WHERE cycle_id = ? ORDER BY addr", (cycle_id,),
        ).fetchall()
        return [
            {"addr": r[0], "raw": r[1], "scaled": r[2], "name": r[3]}
            for r in rows
        ]

    def get_timeseries(self, addr: int, limit: int = 100) -> list[dict]:
        """Query historical values of a specific sensor register for chart drawing."""
        rows = self._conn.execute(
            "SELECT c.timestamp, s.raw_value, s.scaled_value "
            "FROM register_snapshots s "
            "JOIN poll_cycles c ON c.id = s.cycle_id "
            "WHERE s.addr = ? ORDER BY c.id DESC LIMIT ?",
            (addr, limit),
        ).fetchall()
        return [
            {"timestamp": r[0], "raw": r[1], "scaled": r[2]}
            for r in reversed(rows)
        ]

    # ── Sensor Health Tracking ──────────────────────────────────────

    def update_sensor_health(self, addr: int, name: str, raw: int) -> dict:
        """Update sensor's consecutive zero count. Detects dead or disconnected sensors."""
        now = datetime.now().isoformat()
        existing = self._conn.execute(
            "SELECT addr, consecutive_zeros, status FROM sensor_health WHERE addr = ?",
            (addr,),
        ).fetchone()

        if raw == 0:
            zeros = (existing[1] + 1) if existing else 1
            status = "offline" if zeros >= 3 else "warning"
            self._conn.execute(
                "INSERT INTO sensor_health (addr, name, consecutive_zeros, status, last_seen_zero) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(addr) DO UPDATE SET "
                "consecutive_zeros = ?, status = ?, last_seen_zero = ?",
                (addr, name, zeros, status, now, zeros, status, now),
            )
        else:
            zeros = 0
            status = "ok"
            self._conn.execute(
                "INSERT INTO sensor_health (addr, name, consecutive_zeros, status, last_seen_ok) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(addr) DO UPDATE SET "
                "consecutive_zeros = 0, status = 'ok', last_seen_ok = ?",
                (addr, name, 0, status, now, now),
            )
        self._conn.commit()
        return {"addr": addr, "name": name, "consecutive_zeros": zeros, "status": status}

    def get_sensor_health(self, addr: Optional[int] = None) -> list[dict]:
        """Fetch all sensor health statuses."""
        if addr is not None:
            rows = self._conn.execute(
                "SELECT addr, name, consecutive_zeros, status, last_seen_zero, last_seen_ok "
                "FROM sensor_health WHERE addr = ?", (addr,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT addr, name, consecutive_zeros, status, last_seen_zero, last_seen_ok "
                "FROM sensor_health ORDER BY addr",
            ).fetchall()
        return [
            {"addr": r[0], "name": r[1], "consecutive_zeros": r[2],
             "status": r[3], "last_seen_zero": r[4], "last_seen_ok": r[5]}
            for r in rows
        ]

    def get_offline_sensors(self) -> list[dict]:
        """Return only offline/warning sensors."""
        rows = self.get_sensor_health()
        return [r for r in rows if r["status"] != "ok"]

    def _json(self, payload: Optional[dict]) -> Optional[str]:
        return json.dumps(payload, ensure_ascii=False) if payload is not None else None

    def _loads(self, payload: Optional[str]) -> Optional[dict]:
        if not payload:
            return None
        try:
            data = json.loads(payload)
            return data if isinstance(data, dict) else {"value": data}
        except json.JSONDecodeError:
            return {"raw": payload}

    def create_event(self, severity: str, event_type: str, source: str,
                     title: str, message: str = "", payload: Optional[dict] = None,
                     acknowledged: bool = False) -> int:
        ts = datetime.now().isoformat()
        cur = self._conn.execute(
            "INSERT INTO events "
            "(timestamp, severity, event_type, source, title, message, payload, acknowledged) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (ts, severity, event_type, source, title, message, self._json(payload), int(acknowledged)),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def list_events(self, limit: int = 100, only_unacknowledged: bool = False) -> list[dict]:
        where = "WHERE acknowledged = 0 " if only_unacknowledged else ""
        rows = self._conn.execute(
            "SELECT id, timestamp, severity, event_type, source, title, message, payload, "
            "acknowledged, acknowledged_at, acknowledged_by FROM events "
            f"{where}ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [
            {
                "id": r[0],
                "timestamp": r[1],
                "severity": r[2],
                "event_type": r[3],
                "source": r[4],
                "title": r[5],
                "message": r[6],
                "payload": self._loads(r[7]),
                "acknowledged": bool(r[8]),
                "acknowledged_at": r[9],
                "acknowledged_by": r[10],
            }
            for r in rows
        ]

    def ack_event(self, event_id: int, actor: str) -> bool:
        cur = self._conn.execute(
            "UPDATE events SET acknowledged = 1, acknowledged_at = ?, acknowledged_by = ? WHERE id = ?",
            (datetime.now().isoformat(), actor, event_id),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def save_audit(self, actor: str, role: str, action: str, target: str,
                   old_value: Optional[object], new_value: Optional[object],
                   success: bool, reason: str = "", source_ip: str = "",
                   payload: Optional[dict] = None) -> int:
        ts = datetime.now().isoformat()
        cur = self._conn.execute(
            "INSERT INTO audit_log "
            "(timestamp, actor, role, action, target, old_value, new_value, success, reason, source_ip, payload) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ts, actor, role, action, target,
                None if old_value is None else str(old_value),
                None if new_value is None else str(new_value),
                int(success), reason, source_ip, self._json(payload),
            ),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def list_audit(self, limit: int = 100) -> list[dict]:
        rows = self._conn.execute(
            "SELECT id, timestamp, actor, role, action, target, old_value, new_value, "
            "success, reason, source_ip, payload FROM audit_log ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [
            {
                "id": r[0],
                "timestamp": r[1],
                "actor": r[2],
                "role": r[3],
                "action": r[4],
                "target": r[5],
                "old_value": r[6],
                "new_value": r[7],
                "success": bool(r[8]),
                "reason": r[9],
                "source_ip": r[10],
                "payload": self._loads(r[11]),
            }
            for r in rows
        ]

    def create_control_command(self, command_id: str, actor: str, role: str, target: str,
                               address: int, requested_value: int,
                               old_value: Optional[object] = None,
                               payload: Optional[dict] = None) -> str:
        ts = datetime.now().isoformat()
        self._conn.execute(
            "INSERT INTO control_commands "
            "(command_id, timestamp, actor, role, target, address, requested_value, old_value, status, payload) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?)",
            (
                command_id, ts, actor, role, target, address, requested_value,
                None if old_value is None else str(old_value),
                self._json(payload),
            ),
        )
        self._conn.commit()
        return command_id

    def update_control_command(self, command_id: str, status: str,
                               success: Optional[bool] = None, reason: str = "",
                               payload: Optional[dict] = None) -> bool:
        cur = self._conn.execute(
            "UPDATE control_commands SET status = ?, success = ?, reason = ?, "
            "response_at = ?, payload = COALESCE(?, payload) WHERE command_id = ?",
            (
                status,
                None if success is None else int(success),
                reason,
                datetime.now().isoformat(),
                self._json(payload),
                command_id,
            ),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def get_control_command(self, command_id: str) -> Optional[dict]:
        row = self._conn.execute(
            "SELECT command_id, timestamp, actor, role, target, address, requested_value, old_value, "
            "status, success, reason, response_at, payload FROM control_commands WHERE command_id = ?",
            (command_id,),
        ).fetchone()
        if not row:
            return None
        return self._control_command_row(row)

    def list_control_commands(self, limit: int = 100) -> list[dict]:
        rows = self._conn.execute(
            "SELECT command_id, timestamp, actor, role, target, address, requested_value, old_value, "
            "status, success, reason, response_at, payload FROM control_commands "
            "ORDER BY timestamp DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [self._control_command_row(r) for r in rows]

    def _control_command_row(self, row) -> dict:
        return {
            "command_id": row[0],
            "timestamp": row[1],
            "actor": row[2],
            "role": row[3],
            "target": row[4],
            "address": row[5],
            "requested_value": row[6],
            "old_value": row[7],
            "status": row[8],
            "success": None if row[9] is None else bool(row[9]),
            "reason": row[10],
            "response_at": row[11],
            "payload": self._loads(row[12]),
        }

    def upsert_alarm(self, alarm_key: str, severity: str, title: str, message: str = "",
                     payload: Optional[dict] = None, repeat_after_seconds: int = 300) -> dict:
        now = datetime.now().isoformat()
        existing = self._conn.execute(
            "SELECT alarm_key FROM alarm_state WHERE alarm_key = ?",
            (alarm_key,),
        ).fetchone()
        if existing:
            self._conn.execute(
                "UPDATE alarm_state SET severity = ?, status = 'active', title = ?, message = ?, "
                "last_seen = ?, repeat_after_seconds = ?, payload = ? WHERE alarm_key = ?",
                (severity, title, message, now, repeat_after_seconds, self._json(payload), alarm_key),
            )
        else:
            self._conn.execute(
                "INSERT INTO alarm_state "
                "(alarm_key, severity, status, title, message, first_seen, last_seen, repeat_after_seconds, payload) "
                "VALUES (?, ?, 'active', ?, ?, ?, ?, ?, ?)",
                (alarm_key, severity, title, message, now, now, repeat_after_seconds, self._json(payload)),
            )
            self.create_event(severity, alarm_key, "alarm", title, message, payload)
        self._conn.commit()
        return self.get_alarm(alarm_key) or {}

    def mark_alarm_notified(self, alarm_key: str) -> bool:
        cur = self._conn.execute(
            "UPDATE alarm_state SET last_notified = ? WHERE alarm_key = ?",
            (datetime.now().isoformat(), alarm_key),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def resolve_alarm(self, alarm_key: str, message: str = "") -> bool:
        existing = self.get_alarm(alarm_key)
        cur = self._conn.execute(
            "UPDATE alarm_state SET status = 'resolved', last_seen = ?, message = COALESCE(NULLIF(?, ''), message) "
            "WHERE alarm_key = ? AND status != 'resolved'",
            (datetime.now().isoformat(), message, alarm_key),
        )
        self._conn.commit()
        if cur.rowcount > 0 and existing:
            self.create_event("Info", f"{alarm_key}_resolved", "alarm", f"{existing['title']} resolved", message)
        return cur.rowcount > 0

    def ack_alarm(self, alarm_key: str, actor: str) -> bool:
        cur = self._conn.execute(
            "UPDATE alarm_state SET acked_at = ?, acked_by = ? WHERE alarm_key = ?",
            (datetime.now().isoformat(), actor, alarm_key),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def get_alarm(self, alarm_key: str) -> Optional[dict]:
        row = self._conn.execute(
            "SELECT alarm_key, severity, status, title, message, first_seen, last_seen, "
            "repeat_after_seconds, last_notified, acked_at, acked_by, payload "
            "FROM alarm_state WHERE alarm_key = ?",
            (alarm_key,),
        ).fetchone()
        if not row:
            return None
        return {
            "alarm_key": row[0],
            "severity": row[1],
            "status": row[2],
            "title": row[3],
            "message": row[4],
            "first_seen": row[5],
            "last_seen": row[6],
            "repeat_after_seconds": row[7],
            "last_notified": row[8],
            "acked_at": row[9],
            "acked_by": row[10],
            "payload": self._loads(row[11]),
        }

    def get_active_alarms(self, include_acked: bool = True) -> list[dict]:
        sql = (
            "SELECT alarm_key, severity, status, title, message, first_seen, last_seen, "
            "repeat_after_seconds, last_notified, acked_at, acked_by, payload "
            "FROM alarm_state WHERE status = 'active'"
        )
        if not include_acked:
            sql += " AND acked_at IS NULL"
        sql += (
            " ORDER BY CASE severity WHEN 'Critical' THEN 0 WHEN 'High' THEN 1 "
            "WHEN 'Medium' THEN 2 ELSE 3 END, last_seen DESC"
        )
        rows = self._conn.execute(sql).fetchall()
        return [
            {
                "alarm_key": r[0],
                "severity": r[1],
                "status": r[2],
                "title": r[3],
                "message": r[4],
                "first_seen": r[5],
                "last_seen": r[6],
                "repeat_after_seconds": r[7],
                "last_notified": r[8],
                "acked_at": r[9],
                "acked_by": r[10],
                "payload": self._loads(r[11]),
            }
            for r in rows
        ]

    def set_maintenance(self, enabled: bool, duration_minutes: int, actor: str, note: str = "") -> dict:
        now = datetime.now()
        expires_at = now + timedelta(minutes=max(1, int(duration_minutes))) if enabled else now
        self._conn.execute(
            "INSERT INTO maintenance_state (id, enabled, started_at, expires_at, actor, note) "
            "VALUES (1, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET enabled = ?, started_at = ?, expires_at = ?, actor = ?, note = ?",
            (
                int(enabled), now.isoformat(), expires_at.isoformat(), actor, note,
                int(enabled), now.isoformat(), expires_at.isoformat(), actor, note,
            ),
        )
        self._conn.commit()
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

    def get_maintenance(self) -> dict:
        row = self._conn.execute(
            "SELECT enabled, started_at, expires_at, actor, note FROM maintenance_state WHERE id = 1"
        ).fetchone()
        if not row:
            return {"enabled": False, "started_at": None, "expires_at": None, "actor": None, "note": ""}
        enabled = bool(row[0])
        if enabled and row[2]:
            try:
                if datetime.fromisoformat(row[2]) <= datetime.now():
                    enabled = False
                    self._conn.execute("UPDATE maintenance_state SET enabled = 0 WHERE id = 1")
                    self._conn.commit()
            except ValueError:
                enabled = False
        return {
            "enabled": enabled,
            "started_at": row[1],
            "expires_at": row[2],
            "actor": row[3],
            "note": row[4] or "",
        }

    def purge_old(self, retention_days: int = 90) -> int:
        cutoff = (datetime.now() - timedelta(days=retention_days)).isoformat()
        old_cycles = self._conn.execute(
            "SELECT id FROM poll_cycles WHERE timestamp < ?",
            (cutoff,),
        ).fetchall()
        old_ids = [r[0] for r in old_cycles]
        if old_ids:
            placeholders = ",".join("?" for _ in old_ids)
            self._conn.execute(f"DELETE FROM register_snapshots WHERE cycle_id IN ({placeholders})", old_ids)
            self._conn.execute(f"DELETE FROM poll_cycles WHERE id IN ({placeholders})", old_ids)
        self._conn.execute("DELETE FROM events WHERE timestamp < ?", (cutoff,))
        self._conn.execute("DELETE FROM audit_log WHERE timestamp < ?", (cutoff,))
        self._conn.execute("DELETE FROM control_commands WHERE timestamp < ?", (cutoff,))
        self._conn.commit()
        return len(old_ids)
