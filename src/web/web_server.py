"""
Smart Shelter Web Server — FastAPI API & Premium Web Dashboard Host
Serves the local glassmorphism SCADA dashboard and handles control routing.
Uses database-read-only patterns for telemetries to completely avoid Modbus S7-1200 TCP collision.
"""
import os
import sys
import logging
import secrets
import time
import csv
import io
from datetime import datetime, timedelta
from typing import Optional, List

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
import uvicorn
import requests

# Đảm bảo import đúng cấu trúc thư mục src/
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from database.store_sqlite import StoreSQLite
from database.store_postgres import StorePostgres
from gateway.mqtt_gateway import MQTTGateway
from core.register_map import RegisterMap
from core.config_loader import load_config, save_config_overlay
from core.auth import (
    CSRF_COOKIE,
    CSRF_HEADER,
    SESSION_COOKIE,
    authenticate,
    cookie_secure,
    create_session,
    read_session,
    role_allows,
    session_max_age,
)
from web.camera_streamer import CameraStreamer
from core.notifier import Notifier
from core.security_event_logger import log_security_event

def infer_unit(name: str, addr: int) -> str:
    """Determine the measurement unit based on register name and address range."""
    lowered = name.lower()
    if "độ ẩm" in lowered:
        return "%"
    if "nhiệt độ" in lowered:
        return "°C"
    if "tần số" in lowered or 91 <= addr <= 103:
        return "Hz"
    if "dòng" in lowered or "tiêu thụ" in lowered or 76 <= addr <= 78:
        return "A"
    if "điện áp" in lowered:
        return "V"
    if "công suất" in lowered:
        return "kW"
    if "cửa chớp" in lowered or 79 <= addr <= 90:
        return "%"
    if "on/off" in lowered or "bật/tắt" in lowered or 104 <= addr <= 119:
        return "bool"
    return ""


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("SmartShelterWebServer")

# ── Paths ─────────────────────────────────────────────────────────────
WEB_DIR = os.path.dirname(__file__)
PROJECT_ROOT = os.path.join(WEB_DIR, "..", "..")

app = FastAPI(title="Smart Shelter Web SCADA")

# Mount thư mục static phục vụ file CSS và JS
static_path = os.path.join(WEB_DIR, "static")
os.makedirs(static_path, exist_ok=True)
app.mount("/static", StaticFiles(directory=static_path), name="static")

# Mount thư mục snapshots phục vụ ảnh chụp sự cố an ninh từ Camera
snapshot_path = os.path.abspath(os.path.join(PROJECT_ROOT, "data", "snapshots", "security"))
os.makedirs(snapshot_path, exist_ok=True)
app.mount("/data/snapshots/security", StaticFiles(directory=snapshot_path), name="snapshots")

# ── Configuration & Database Loading ─────────────────────────────────

cfg = load_config()
rmap = RegisterMap.from_csv()

# Khởi tạo DB Adapter động (SQLite hoặc Postgres) đúng với lựa chọn của người dùng
db_store = None
pg_cfg = cfg.get("postgres", {})
if pg_cfg.get("enabled", False):
    log.info("WebServer using PostgreSQL as real-time SCADA data source.")
    db_store = StorePostgres(pg_config={
        "host": pg_cfg.get("host", "localhost"),
        "port": pg_cfg.get("port", 5432),
        "database": pg_cfg.get("database", "shelter_db"),
        "user": pg_cfg.get("user", "postgres"),
        "password": pg_cfg.get("password", "postgres")
    })
else:
    log.info("WebServer using SQLite as real-time SCADA data source.")
    db_store = StoreSQLite()

# Khởi tạo Notifier dùng chung
notifier = Notifier(cfg)


def handle_camera_event(payload: dict, snapshot: Optional[bytes]) -> None:
    camera_name = payload.get("camera_name") or payload.get("camera_id") or "camera"
    event_type = payload.get("event_type") or "camera_event"
    title = payload.get("title") or f"Camera event - {camera_name}"
    message = payload.get("message") or ""
    severity = payload.get("severity") or "Info"
    camera_id = payload.get("camera_id") or "unknown"

    try:
        if db_store:
            notifier.send_alert(
                db_store,
                event_type,
                title,
                message,
                severity,
                photo_bytes=snapshot,
            )
        else:
            log_security_event(
                db=None,
                event_type=event_type,
                title=title,
                message=message,
                severity=severity,
                snapshot_data=snapshot,
            )
        log.info("Camera event recorded: %s (%s)", camera_id, event_type)
    except Exception as e:
        log.warning("Failed to record camera event %s: %s", camera_id, e)

if db_store and hasattr(db_store, "purge_old"):
    try:
        db_store.purge_old(int(cfg.get("retention_days", 90)))
    except Exception as e:
        log.warning("Retention purge skipped: %s", e)

# Khởi tạo MQTT Gateway phục vụ cơ chế đẩy lệnh điều khiển
mqtt_cfg = cfg.get("mqtt", {})
mqtt_gateway = None
if mqtt_cfg.get("enabled", True):
    mqtt_gateway = MQTTGateway(
        host=mqtt_cfg.get("host", "localhost"),
        port=mqtt_cfg.get("port", 1883),
        shelter_id=mqtt_cfg.get("shelter_id", "shelter_01"),
        username=mqtt_cfg.get("username"),
        password=mqtt_cfg.get("password"),
    )

    def _handle_control_response(payload: dict) -> None:
        command_id = payload.get("command_id")
        success = bool(payload.get("success"))
        status = "acked" if success else "failed"
        reason = "" if payload.get("reason") is None else str(payload.get("reason"))
        if command_id and db_store and hasattr(db_store, "update_control_command"):
            db_store.update_control_command(command_id, status, success, reason, payload)
        if db_store and hasattr(db_store, "save_audit"):
            actor = str(payload.get("actor") or "mqtt")
            role = str(payload.get("role") or "system")
            db_store.save_audit(
                actor=actor,
                role=role,
                action="control_response",
                target=f"register:{payload.get('address')}",
                old_value=None,
                new_value=payload.get("value"),
                success=success,
                reason=reason,
                source_ip="mqtt",
                payload=payload,
            )

    try:
        mqtt_gateway.connect()
        mqtt_gateway.register_response_callback(_handle_control_response)
    except Exception as e:
        log.error("Failed to connect to MQTT broker: %s", e)

# Khởi tạo 6 Camera Streamer từ cấu hình
cameras_cfg = cfg.get("cameras", [
    {"id": "cam01", "name": "Cửa ra vào chính (CAM01)", "rtsp": ""},
    {"id": "cam02", "name": "Tủ máy chủ & Rack (CAM02)", "rtsp": ""},
    {"id": "cam03", "name": "Tủ nguồn & Ắc-quy (CAM03)", "rtsp": ""},
    {"id": "cam04", "name": "Dàn nóng ngoài trời (CAM04)", "rtsp": ""},
    {"id": "cam05", "name": "Hàng rào phía Đông (CAM05)", "rtsp": ""},
    {"id": "cam06", "name": "Hàng rào phía Tây (CAM06)", "rtsp": ""},
])

camera_streamers = {}
for c in cameras_cfg:
    cid = c["id"]
    cname = c["name"]
    curl = c["rtsp"]
    motion_val = bool(c.get("motion_enabled", False))
    streamer = CameraStreamer(
        rtsp_url=curl,
        camera_id=cid,
        camera_name=cname,
        event_callback=handle_camera_event,
        motion_enabled=motion_val,
    )
    camera_streamers[cid] = streamer
    if curl:
        streamer.start()

# ── Web API Request Models ──────────────────────────────────────────

class RegisterWriteItem(BaseModel):
    addr: int
    raw: int
    scaled: Optional[float] = None
    name: Optional[str] = None
    unit: Optional[str] = None

class ControlWriteRequest(BaseModel):
    confirm: bool = False
    changes: List[RegisterWriteItem]
    role: str = "viewer"

class LoginRequest(BaseModel):
    username: str = ""
    password: str = ""
    role: str = "viewer"
    pin: str = ""

class MaintenanceRequest(BaseModel):
    enabled: bool
    duration_minutes: int = 60
    note: str = ""

class TelegramAlertConfig(BaseModel):
    token: str
    chat_id: str

class EmailAlertConfig(BaseModel):
    smtp_host: str
    recipient: str

class SaveAlertsConfigRequest(BaseModel):
    telegram: Optional[TelegramAlertConfig] = None
    email: Optional[EmailAlertConfig] = None

class TestAlertRequest(BaseModel):
    channel: str

LOGIN_FAILURES = {}


def current_user(request: Request) -> dict:
    return read_session(request.cookies.get(SESSION_COOKIE), cfg)


def require_role(request: Request, role: str) -> dict:
    user = current_user(request)
    if not role_allows(user["role"], role):
        raise HTTPException(status_code=403, detail=f"Required role: {role}")
    return user


def require_csrf(request: Request) -> dict:
    user = current_user(request)
    if not user.get("authenticated"):
        raise HTTPException(status_code=401, detail="Authentication required")
    expected = user.get("csrf_token") or ""
    provided = request.headers.get(CSRF_HEADER, "")
    if not expected or not secrets.compare_digest(expected, provided):
        raise HTTPException(status_code=403, detail="CSRF token is invalid or missing")
    return user


def _login_key(request: Request, username: str) -> str:
    return f"{source_ip(request)}:{username.lower()}"


def _check_login_lockout(request: Request, username: str) -> None:
    key = _login_key(request, username)
    state = LOGIN_FAILURES.get(key)
    if not state:
        return
    locked_until = float(state.get("locked_until") or 0)
    if locked_until > time.time():
        retry = int(locked_until - time.time())
        raise HTTPException(status_code=429, detail=f"Login temporarily locked. Retry in {retry}s")


def _record_login_failure(request: Request, username: str) -> None:
    auth_cfg = cfg.get("auth", {}) if isinstance(cfg.get("auth"), dict) else {}
    max_failures = int(auth_cfg.get("max_failed_attempts") or 5)
    lockout_seconds = int(auth_cfg.get("lockout_seconds") or 300)
    key = _login_key(request, username)
    state = LOGIN_FAILURES.setdefault(key, {"count": 0, "locked_until": 0})
    state["count"] = int(state.get("count") or 0) + 1
    if state["count"] >= max_failures:
        state["locked_until"] = time.time() + lockout_seconds


def _clear_login_failures(request: Request, username: str) -> None:
    LOGIN_FAILURES.pop(_login_key(request, username), None)


def source_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def write_audit(request: Request, user: dict, action: str, target: str,
                old_value: Optional[object], new_value: Optional[object],
                success: bool, reason: str = "", payload: Optional[dict] = None) -> None:
    if db_store and hasattr(db_store, "save_audit"):
        db_store.save_audit(
            actor=user.get("name", "unknown"),
            role=user.get("role", "viewer"),
            action=action,
            target=target,
            old_value=old_value,
            new_value=new_value,
            success=success,
            reason=reason,
            source_ip=source_ip(request),
            payload=payload,
        )


def latest_raw_value(addr: int) -> Optional[int]:
    if not db_store:
        return None
    recent = db_store.get_recent(limit=1)
    if not recent:
        return None
    
    if hasattr(db_store, "get_latest_snapshots"):
        snapshots = db_store.get_latest_snapshots()
    else:
        snapshots = db_store.get_snapshots(recent[0]["id"])
        
    for snap in snapshots:
        if snap["addr"] == addr:
            return snap["raw"]
    return None


def mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "********"
    return f"{value[:4]}...{value[-4:]}"

# ── Web Dashboard Serving Routes ──────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
def index():
    """Serves the primary SCADA index file."""
    index_html = os.path.join(WEB_DIR, "templates", "index.html")
    if not os.path.exists(index_html):
        return HTMLResponse("<h1>Trang chủ đang được khởi tạo... Vui lòng F5 lại sau vài giây!</h1>")
    return FileResponse(index_html)

@app.get("/api/auth/session")
def get_auth_session(request: Request):
    user = current_user(request)
    return {"authenticated": bool(user.get("authenticated")), "user": user, "csrf_token": user.get("csrf_token", "")}


@app.post("/api/auth/login")
def post_auth_login(req: LoginRequest, request: Request, response: Response):
    username = (req.username or req.role or "").strip().lower()
    _check_login_lockout(request, username)
    user = authenticate(
        cfg,
        username=req.username,
        password=req.password,
        role=req.role,
        pin=req.pin,
    )
    if not user:
        _record_login_failure(request, username)
        if db_store and hasattr(db_store, "save_audit"):
            db_store.save_audit(
                actor=username or "unknown",
                role=req.role,
                action="login",
                target="web",
                old_value=None,
                new_value=None,
                success=False,
                reason="invalid_credentials",
                source_ip=source_ip(request),
                payload={"requested_username": username, "requested_role": req.role},
            )
        raise HTTPException(status_code=401, detail="Invalid username or password")
    _clear_login_failures(request, user.get("username", username))
    token = create_session(user, cfg)
    max_age = session_max_age(cfg)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        secure=cookie_secure(cfg),
        samesite="lax",
        max_age=max_age,
    )
    response.set_cookie(
        CSRF_COOKIE,
        user.get("csrf_token", ""),
        httponly=False,
        secure=cookie_secure(cfg),
        samesite="lax",
        max_age=max_age,
    )
    write_audit(request, user, "login", "web", None, user["role"], True)
    return {"ok": True, "user": user, "csrf_token": user.get("csrf_token", "")}


@app.post("/api/auth/logout")
def post_auth_logout(request: Request, response: Response):
    user = current_user(request)
    if user.get("authenticated"):
        require_csrf(request)
    response.delete_cookie(SESSION_COOKIE)
    response.delete_cookie(CSRF_COOKIE)
    write_audit(request, user, "logout", "web", user["role"], None, True)
    return {"ok": True}

# ── JSON Telemetry & Control APIs ────────────────────────────────────

@app.get("/api/overview")
def get_overview():
    """Fetches the high-level system states to determine network health and latency."""
    if not db_store:
        raise HTTPException(status_code=500, detail="Database offline")
        
    recent = db_store.get_recent(limit=1)
    if not recent:
        return {
            "plc": {
                "host": cfg.get("host", "192.168.22.195"),
                "port": cfg.get("port", 502),
                "online": False,
                "age_seconds": None,
                "latency_ms": None,
                "latest_cycle": None,
                "control_enabled": True
            }
        }
        
    latest_cycle = recent[0]
    online = False
    age_seconds = None
    if latest_cycle["timestamp"]:
        try:
            ts = datetime.fromisoformat(latest_cycle["timestamp"].replace("Z", "+00:00"))
            age_seconds = max(0, (datetime.now() - ts.replace(tzinfo=None)).total_seconds())
            online = latest_cycle["status"] == "ok" and age_seconds <= 45.0
        except Exception:
            online = latest_cycle["status"] == "ok"
            
    return {
        "plc": {
            "host": cfg.get("host", "192.168.22.195"),
            "port": cfg.get("port", 502),
            "online": online,
            "age_seconds": age_seconds,
            "latency_ms": round((latest_cycle.get("elapsed") or 0.0) * 1000, 1),
            "latest_cycle": latest_cycle,
            "control_enabled": True
        }
    }

@app.get("/api/registers/latest")
def get_registers_latest():
    """Returns the latest snap values for all 136 registers, merged with CSV definitions."""
    if not db_store:
        raise HTTPException(status_code=500, detail="Database offline")
        
    recent = db_store.get_recent(limit=1)
    if not recent:
        # DB is empty, return empty template to avoid HMI breaking
        rows = []
        for addr, r in rmap.registers.items():
            rows.append({
                "addr": addr,
                "name": r.name,
                "tag": r.tag,
                "raw": None,
                "scaled": None,
                "unit": infer_unit(r.name, addr),
                "access": r.access,
                "updated_at": None
            })
        return {"registers": rows}
        
    latest_cycle = recent[0]
    
    if hasattr(db_store, "get_latest_snapshots"):
        snapshots = db_store.get_latest_snapshots()
    else:
        snapshots = db_store.get_snapshots(latest_cycle["id"])
        
    snapshots_by_addr = {s["addr"]: s for s in snapshots}
    
    rows = []
    for addr, r in rmap.registers.items():
        snap = snapshots_by_addr.get(addr)
        raw = snap["raw"] if snap else None
        scaled = snap["scaled"] if snap else None
        rows.append({
            "addr": addr,
            "name": r.name,
            "tag": r.tag,
            "raw": raw,
            "scaled": scaled,
            "unit": infer_unit(r.name, addr),
            "access": r.access,
            "updated_at": latest_cycle["timestamp"]
        })
    return {"registers": rows}


@app.get("/api/export/registers.csv")
def export_registers_csv():
    """Exports the latest register snapshot as CSV for operator handoff/reporting."""
    rows = get_registers_latest()["registers"]
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["addr", "tag", "name", "raw", "scaled", "unit", "access", "updated_at"])
    for row in rows:
        writer.writerow([
            row.get("addr"),
            row.get("tag") or "",
            row.get("name") or "",
            "" if row.get("raw") is None else row.get("raw"),
            "" if row.get("scaled") is None else row.get("scaled"),
            row.get("unit") or "",
            row.get("access") or "",
            row.get("updated_at") or "",
        ])

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return Response(
        content="\ufeff" + output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="registers-latest-{timestamp}.csv"'},
    )

@app.get("/api/sensor-health")
@app.get("/api/sensors/health")
def get_sensor_health():
    """Queries consecutive zero counts from health index."""
    if not db_store:
        raise HTTPException(status_code=500, detail="Database offline")
    rows = db_store.get_sensor_health()
    return {"sensors": rows}

@app.get("/api/alarms/active")
def get_active_alarms():
    if not db_store or not hasattr(db_store, "get_active_alarms"):
        return {"alarms": []}
    return {"alarms": db_store.get_active_alarms(include_acked=True)}


@app.post("/api/alarms/{alarm_key}/ack")
def post_ack_alarm(alarm_key: str, request: Request):
    user = require_csrf(request)
    if not role_allows(user["role"], "viewer"):
        raise HTTPException(status_code=403, detail="Required role: viewer")
    if not db_store or not hasattr(db_store, "ack_alarm"):
        raise HTTPException(status_code=500, detail="Alarm store is not available")
    ok = db_store.ack_alarm(alarm_key, user["name"])
    write_audit(request, user, "ack_alarm", alarm_key, None, "acked", ok)
    if not ok:
        raise HTTPException(status_code=404, detail="Alarm not found")
    return {"ok": True}


@app.get("/api/events")
def get_events(request: Request, limit: int = 100):
    require_role(request, "viewer")
    if not db_store or not hasattr(db_store, "list_events"):
        return {"events": []}
    return {"events": db_store.list_events(limit=limit)}


@app.get("/api/audit")
def get_audit_log(request: Request, limit: int = 100):
    require_role(request, "technician")
    if not db_store or not hasattr(db_store, "list_audit"):
        return {"audit": []}
    return {"audit": db_store.list_audit(limit=limit)}


@app.get("/api/maintenance")
def get_maintenance():
    if not db_store or not hasattr(db_store, "get_maintenance"):
        return {"enabled": False, "started_at": None, "expires_at": None, "actor": None, "note": ""}
    return db_store.get_maintenance()


@app.post("/api/maintenance")
def post_maintenance(req: MaintenanceRequest, request: Request):
    require_csrf(request)
    user = require_role(request, "technician")
    if not db_store or not hasattr(db_store, "set_maintenance"):
        raise HTTPException(status_code=500, detail="Maintenance store is not available")
    state = db_store.set_maintenance(req.enabled, req.duration_minutes, user["name"], req.note)
    write_audit(
        request,
        user,
        "maintenance",
        "system",
        None,
        "enabled" if req.enabled else "disabled",
        True,
        payload={"duration_minutes": req.duration_minutes, "note": req.note},
    )
    return {"ok": True, "maintenance": state}

@app.get("/api/telemetry")
def get_telemetry():
    """Legacy backward-compatible flat registers endpoint."""
    if not db_store:
        raise HTTPException(status_code=500, detail="Database engine is offline.")
    
    recent = db_store.get_recent(limit=1)
    if not recent:
        return {"status": "error", "message": "No telemetry data recorded yet."}
    
    latest_cycle = recent[0]
    cycle_id = latest_cycle["id"]
    
    if hasattr(db_store, "get_latest_snapshots"):
        snapshots = db_store.get_latest_snapshots()
    else:
        snapshots = db_store.get_snapshots(cycle_id)
        
    registers = {}
    for s in snapshots:
        registers[str(s["addr"])] = {
            "raw": s["raw"],
            "scaled": s["scaled"],
            "name": s["name"]
        }
        
    return {
        "status": "success",
        "timestamp": latest_cycle["timestamp"],
        "cycle_id": cycle_id,
        "elapsed": latest_cycle["elapsed"],
        "db_type": "SQLite",
        "registers": registers
    }

@app.get("/api/history")
def get_history(range: str = "24h", addrs: str = "14"):
    """Queries dynamic database records matching time windows and address targets."""
    if not db_store:
        raise HTTPException(status_code=500, detail="Database offline")
        
    now = datetime.now()
    delta_map = {
        "1h": timedelta(hours=1),
        "24h": timedelta(hours=24),
        "7d": timedelta(days=7),
    }
    since = now - delta_map.get(range, delta_map["24h"])
    
    addr_list = []
    for part in addrs.split(","):
        part = part.strip()
        if part.isdigit():
            addr_list.append(int(part))
            
    series_list = []
    for addr in addr_list:
        r = rmap.registers.get(addr)
        if not r:
            continue
            
        points = db_store.get_timeseries(addr, limit=1200)
        filtered_points = []
        for p in points:
            try:
                # Convert timestamp and filter
                ts = datetime.fromisoformat(p["timestamp"].replace("Z", "+00:00"))
                if ts.replace(tzinfo=None) >= since:
                    filtered_points.append(p)
            except Exception:
                filtered_points.append(p)
                
        series_list.append({
            "addr": addr,
            "name": r.name,
            "unit": infer_unit(r.name, addr),
            "points": filtered_points
        })
        
    return {"range": range, "addrs": addr_list, "series": series_list}

@app.get("/api/alerts/config")
def get_alerts_config(request: Request):
    """Loads alert section configs."""
    require_role(request, "admin")
    current_cfg = load_config()
    alerts = current_cfg.setdefault("alerts", {})
    tg = alerts.setdefault("telegram", {})
    em = alerts.setdefault("email", {})
    return {
        "telegram": {
            "token": mask_secret(tg.get("token", "")),
            "chat_id": tg.get("chat_id", ""),
            "enabled": bool(tg.get("enabled", False))
        },
        "email": {
            "smtp_host": em.get("smtp_host", "smtp.gmail.com:587"),
            "recipient": em.get("recipient", ""),
            "enabled": bool(em.get("enabled", False))
        }
    }

@app.post("/api/alerts/config/save")
def save_alerts_config(req: SaveAlertsConfigRequest, request: Request):
    """Saves updated Telegram & Email configurations."""
    require_csrf(request)
    user = require_role(request, "admin")
    update = {"alerts": {}}
    
    if req.telegram:
        tg = update["alerts"].setdefault("telegram", {})
        if req.telegram.token and "..." not in req.telegram.token and set(req.telegram.token) != {"*"}:
            tg["token"] = req.telegram.token
        tg["chat_id"] = req.telegram.chat_id
        tg["enabled"] = bool(req.telegram.token and req.telegram.chat_id)
        
    if req.email:
        em = update["alerts"].setdefault("email", {})
        em["smtp_host"] = req.email.smtp_host
        em["recipient"] = req.email.recipient
        em["enabled"] = bool(req.email.smtp_host and req.email.recipient)
        
    try:
        save_config_overlay(update)
            
        global cfg
        cfg = load_config()
        notifier.config = cfg
        write_audit(request, user, "save_alert_config", "alerts", None, "updated", True)
        return {"ok": True, "message": "Alert settings saved successfully."}
    except Exception as e:
        write_audit(request, user, "save_alert_config", "alerts", None, "updated", False, str(e))
        raise HTTPException(status_code=500, detail=f"Failed to save configuration: {e}")

@app.post("/api/alerts/test")
def test_alerts(req: TestAlertRequest, request: Request):
    """Dispatches real-time test event to verify channel status."""
    require_csrf(request)
    user = require_role(request, "technician")
    current_cfg = load_config()
    alerts = current_cfg.get("alerts", {})
    
    if req.channel == "telegram":
        tg = alerts.get("telegram", {})
        token = tg.get("token")
        chat_id = tg.get("chat_id")
        if not token or not chat_id:
            raise HTTPException(status_code=400, detail="Telegram token hoặc chat_id chưa được cấu hình!")
            
        try:
            message = "<b>[TEST SMART SHELTER]</b>\nĐây là tin nhắn thử nghiệm từ hệ thống Web SCADA Smart Shelter!"
            notifier.config = current_cfg
            notifier._dispatch_telegram(message, photo=None)
            return {"ok": True, "message": "Test notification executed successfully."}
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Lỗi gửi telegram: {e}")
            
    elif req.channel == "email":
        em = alerts.get("email", {})
        smtp_host = em.get("smtp_host", "smtp.gmail.com:587")
        recipient = em.get("recipient")
        if not recipient:
            raise HTTPException(status_code=400, detail="Email người nhận chưa được cấu hình!")
            
        try:
            notifier.config = current_cfg
            message = "<b>[TEST SMART SHELTER]</b>\nĐây là email thử nghiệm từ hệ thống Web SCADA Smart Shelter!"
            notifier._dispatch_email("THỬ NGHIỆM CẢNH BÁO", message, photo=None)
            return {"ok": True, "message": f"SMTP test triggered successfully to {recipient} (host: {smtp_host})."}
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Lỗi gửi email: {e}")
        
    else:
        raise HTTPException(status_code=400, detail=f"Kênh cảnh báo {req.channel} không hỗ trợ.")

@app.post("/api/control/write")
def post_control_write(req: ControlWriteRequest, request: Request):
    """Accepts write commands, verifies permissions, and publishes over MQTT to prevent port 502 collisions."""
    require_csrf(request)
    user = require_role(request, "technician")
    role = user["role"]
    log.info("Received control payload from WebUI. Role: %s, Changes: %s", role, req.changes)
    
    # 1. Role-Based Access Control Checks
    if role == "viewer":
        raise HTTPException(status_code=403, detail="Quyền Viewer (Chỉ xem) không có đặc quyền điều khiển hoặc sửa đổi bất kỳ thiết bị nào!")
        
    for change in req.changes:
        addr = change.addr
        
        if role == "technician" and (addr == 85 or addr == 86 or addr == 89 or addr == 90 or addr >= 120):
            raise HTTPException(status_code=403, detail=f"Quyền Kỹ thuật viên (Technician) không được phép thay đổi Điều hòa chính (R{addr}), khởi động lại nguồn Router/Switch, hoặc thay đổi Ngưỡng cài đặt!")
            
        # Basic validation limits
        if addr < 0 or addr > 135:
            raise HTTPException(status_code=400, detail=f"Target register address must be between 0 and 135. Got {addr}.")
            
    # 2. Dispatch commands safely over MQTT
    if mqtt_gateway and mqtt_gateway.is_connected():
        topic = f"shelter/{mqtt_gateway.shelter_id}/control/write"
        results = []
        for change in req.changes:
            command_id = secrets.token_urlsafe(12)
            old_value = latest_raw_value(change.addr)
            payload = {
                "command_id": command_id,
                "address": change.addr,
                "value": change.raw,
                "actor": user["name"],
                "role": role,
                "source": "web",
            }
            if db_store and hasattr(db_store, "create_control_command"):
                db_store.create_control_command(
                    command_id=command_id,
                    actor=user["name"],
                    role=role,
                    target=f"register:{change.addr}",
                    address=change.addr,
                    requested_value=change.raw,
                    old_value=old_value,
                    payload={"name": change.name, "confirm": req.confirm},
                )
            mqtt_gateway.publish(topic, payload)
            log.info("Dispatched control command over MQTT: %s -> %s", topic, payload)
            write_audit(
                request,
                user,
                "control_write",
                f"register:{change.addr}",
                old_value,
                change.raw,
                True,
                "queued",
                payload={"name": change.name, "confirm": req.confirm, "command_id": command_id},
            )
            results.append({"command_id": command_id, "addr": change.addr, "raw": change.raw, "status": "queued"})
            
        return {"ok": True, "results": results}
    
    for change in req.changes:
        write_audit(
            request,
            user,
            "control_write",
            f"register:{change.addr}",
            latest_raw_value(change.addr),
            change.raw,
            False,
            "mqtt_offline",
        )
    raise HTTPException(status_code=503, detail="MQTT Broker connection is offline. Cannot route write command safely.")


@app.get("/api/control/commands")
def get_control_commands(request: Request, limit: int = 100):
    require_role(request, "technician")
    if not db_store or not hasattr(db_store, "list_control_commands"):
        return {"commands": []}
    return {"commands": db_store.list_control_commands(limit=limit)}


@app.get("/api/control/commands/{command_id}")
def get_control_command(command_id: str, request: Request):
    require_role(request, "technician")
    if not db_store or not hasattr(db_store, "get_control_command"):
        raise HTTPException(status_code=500, detail="Control command store is not available")
    command = db_store.get_control_command(command_id)
    if not command:
        raise HTTPException(status_code=404, detail="Control command not found")
    return {"command": command}

@app.get("/api/camera/stream")
def get_camera_stream(id: str = "cam01"):
    """Serves high-efficiency real-time camera feed via MJPEG streaming for a specific camera ID."""
    streamer = camera_streamers.get(id)
    if not streamer:
        raise HTTPException(status_code=404, detail=f"Camera ID {id} not found.")

    def frame_generator():
        try:
            while True:
                frame = streamer.get_latest_frame()
                if frame:
                    yield (b"--frame\r\n"
                           b"Content-Type: image/jpeg\r\n"
                           b"Content-Length: " + str(len(frame)).encode() + b"\r\n\r\n" +
                           frame + b"\r\n")
                time.sleep(0.1)  # 10 FPS streaming
        except Exception as e:
            log.warning("Camera stream client disconnected for %s: %s", id, e)
            
    return StreamingResponse(frame_generator(), media_type="multipart/x-mixed-replace; boundary=frame")

@app.get("/api/camera/snapshot")
def get_camera_snapshot(id: str = "cam01"):
    """Serves a single snapshot JPEG frame to avoid browser concurrent connection limit exhaustion."""
    streamer = camera_streamers.get(id)
    if not streamer:
        raise HTTPException(status_code=404, detail=f"Camera ID {id} not found.")
    
    frame = streamer.get_latest_frame()
    if not frame:
        frame = streamer.offline_bytes
        
    return Response(content=frame, media_type="image/jpeg")

@app.get("/api/camera/status")
def get_camera_status():
    """Returns the configuration and dynamic connection status of all 6 cameras."""
    status = {}
    for c in cameras_cfg:
        cid = c["id"]
        streamer = camera_streamers.get(cid)
        status[cid] = {
            "id": cid,
            "name": c["name"],
            "configured": bool(c["rtsp"]),
            "connected": streamer.is_connected if streamer else False,
            "motion": streamer.get_motion_status() if streamer else {"enabled": False, "active": False, "last_detected": None, "last_score": 0, "last_text": ""},
        }
    return status

# ── Shutdown Hook ───────────────────────────────────────────────────

@app.on_event("shutdown")
def shutdown_event():
    if db_store:
        db_store.close()
    if mqtt_gateway:
        mqtt_gateway.disconnect()
    for streamer in camera_streamers.values():
        streamer.stop()
    log.info("WebServer shut down successfully.")


if __name__ == "__main__":
    web_cfg = cfg.get("web", {})
    host = web_cfg.get("host", "0.0.0.0")
    port = int(web_cfg.get("port", 8080))
    uvicorn.run(app, host=host, port=port)
