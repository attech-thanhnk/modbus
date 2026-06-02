"""
Smart Shelter — Main Entrypoint & Edge Coordinator App (PRODUCTION STANDARD)
Orchestrates hardware drivers (PLCClient), persistence adapters (StoreSQLite),
active edge automation rules, real-time Telegram/Email alerts, and command-line interfaces.
"""
import argparse
import json
import logging
import os
import sys
import time
import subprocess
import platform
import smtplib
import atexit
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.image import MIMEImage
from datetime import datetime
from typing import Optional

import requests

# Đảm bảo đường dẫn import luôn trỏ chính xác vào thư mục src/
sys.path.insert(0, os.path.dirname(__file__))

# Cấu hình lại mã hóa terminal trên Windows để tránh lỗi Unicode tiếng Việt
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8")
        except Exception:
            pass

from core.register_map import RegisterMap
from core.plc_client import PLCClient
from database.store_sqlite import StoreSQLite
from database.store_postgres import StorePostgres
from gateway.mqtt_gateway import MQTTGateway
from core.config_loader import load_config as load_config_file
from core.notifier import Notifier

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("SmartShelterApp")

# ── Paths & Defaults ─────────────────────────────────────────────────

PROJECT_ROOT = os.path.join(os.path.dirname(__file__), "..")
DEFAULT_CONFIG_PATH = os.path.join(PROJECT_ROOT, "config", "config.yaml")
LOG_DIR = os.path.join(PROJECT_ROOT, "logs")
_INSTANCE_LOCK_HANDLE = None


def _acquire_single_instance_lock(name: str):
    """Hold an OS file lock so only one long-running poller owns the PLC socket."""
    global _INSTANCE_LOCK_HANDLE
    os.makedirs(LOG_DIR, exist_ok=True)
    lock_path = os.path.join(LOG_DIR, f"{name}.lock")
    lock_file = open(lock_path, "a+", encoding="utf-8")

    try:
        if platform.system().lower() == "windows":
            import msvcrt
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock_file.close()
        return None

    lock_file.seek(0)
    lock_file.truncate()
    lock_file.write(str(os.getpid()))
    lock_file.flush()
    _INSTANCE_LOCK_HANDLE = lock_file
    return lock_file


def _release_single_instance_lock():
    global _INSTANCE_LOCK_HANDLE
    if not _INSTANCE_LOCK_HANDLE:
        return
    try:
        if platform.system().lower() == "windows":
            import msvcrt
            _INSTANCE_LOCK_HANDLE.seek(0)
            msvcrt.locking(_INSTANCE_LOCK_HANDLE.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(_INSTANCE_LOCK_HANDLE.fileno(), fcntl.LOCK_UN)
    finally:
        _INSTANCE_LOCK_HANDLE.close()
        _INSTANCE_LOCK_HANDLE = None


atexit.register(_release_single_instance_lock)


# ── Configuration Merging ─────────────────────────────────────────────

def load_config(path: str) -> dict:
    """Load configuration variables from YAML config file."""
    try:
        return load_config_file(path)
    except Exception as e:
        log.error("Error reading config file %s: %s", path, e)
        return {}


def merge_config(cli_args: argparse.Namespace) -> dict:
    """Merge CLI arguments and YAML configuration. CLI arguments take precedence."""
    config_path = getattr(cli_args, "config", None) or DEFAULT_CONFIG_PATH
    cfg = load_config(config_path)
    
    resolved = {
        "host": getattr(cli_args, "host", None) or cfg.get("host"),
        "port": getattr(cli_args, "port", None) or cfg.get("port"),
        "interval": getattr(cli_args, "interval", None) or cfg.get("interval", 5.0),
        "no_db": getattr(cli_args, "no_db", False) or cfg.get("no_db", False),
        "json": getattr(cli_args, "json", False),
        "mqtt": cfg.get("mqtt", {}),
    }
    return resolved


# ── Cross-Platform Ping Watchdog Helper ────────────────────────────────

def ping_host(host: str) -> bool:
    """Cross-platform ping utility (timeout 1s, count 1)."""
    param = "-n" if platform.system().lower() == "windows" else "-c"
    cmd = ["ping", param, "1", "-w" if platform.system().lower() == "windows" else "-W", "1000", host]
    try:
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2.0)
        return res.returncode == 0
    except Exception:
        return False


# ── Core Conductor class ──────────────────────────────────────────────

class ShelterConductor:
    """Manages the main polling loop, database persistence, log generation,
    active Edge Automation rules, real-time alerts, and sensor health metrics.
    """

    def __init__(self, client: PLCClient, db: Optional[StoreSQLite], interval: float, json_mode: bool,
                 mqtt: Optional[MQTTGateway] = None):
        self.plc = client
        self.db = db
        self.interval = interval
        self.json_mode = json_mode
        self.mqtt = mqtt
        self._last_data: Optional[dict[int, dict]] = None
        self._last_success_time: Optional[float] = None
        
        # Load local configurations
        self.config = load_config(DEFAULT_CONFIG_PATH)
        self.notifier = Notifier(self.config)

        # Đăng ký hàm callback điều khiển nếu MQTT bật
        if self.mqtt:
            self.mqtt.register_control_callback(self.plc.write_register)

        # ── TRẠNG THÁI KHỞI TẠO EDGE AUTOMATION (SMART SHELTER STANDARD) ──
        self._router_failures = 0
        self._switch_failures = 0
        self._last_ping_time = 0.0
        self._door_open_start_time = None
        self._light_off_timer_start = None
        self._last_alternation_date = None
        self._primary_ac = 1  # 1 hoặc 2 (Luân phiên)
        self._router_resetting = False
        self._router_reset_start = 0.0
        self._switch_resetting = False
        self._switch_reset_start = 0.0
        self._ac1_fault_timer = 0.0
        self._ac2_fault_timer = 0.0
        self._last_door_state = 0
        self._forget_warned = False

        # ── BỘ NHỚ LƯU TRẠNG THÁI GỬI CẢNH BÁO (EDGE-TRIGGERED) ──
        self._last_grid_status = None
        self._last_smoke_status = None
        self._last_leak_status = None
        self._last_ac1_fail = False
        self._last_ac2_fail = False

    def poll_once(self) -> Optional[dict[int, dict]]:
        """A single polling iteration: reads registers, runs automation & alerts,
        saves to DB and emits over MQTT.
        """
        ts = time.time()
        data = self.plc.read_all()
        elapsed = time.time() - ts

        if data is not None:
            self._last_data = data
            self._last_success_time = time.time()
            
            # 1. Phát tín hiệu quét thành công
            self._emit("poll", {
                "timestamp": datetime.now().isoformat(),
                "registers": data,
            })
            
            # 2. Ghi file logs hàng ngày (Đã tắt để tránh đầy ổ cứng trạm, dữ liệu đã có SQLite lo)
            # self._log_to_daily_file(data)
            
            # 3. Lưu vào Database local & Cập nhật sức khỏe cảm biến
            if self.db:
                self.db.save_poll(data, elapsed=elapsed)
                self._track_sensor_health(data)
                
            # 4. Đẩy telemetry qua MQTT Broker
            if self.mqtt:
                self.mqtt.publish_telemetry(data)
            
            # 5. THỰC THI TRÍ TUỆ BIÊN & CẢNH BÁO THỜI GIAN THỰC
            try:
                self._resolve_alarm("plc_poll_failed", "PLC polling restored")
                self._run_edge_automation(data)
            except Exception as e:
                log.error("Error executing edge automation rules: %s", e)
                
            return data

        # Xử lý khi quét thất bại
        log.error("PLC Poll iteration FAILED — could not acquire registers")
        self._raise_alarm(
            "plc_poll_failed",
            "High",
            "PLC polling failed",
            "IPC could not read the S7-1200 Modbus register block.",
            {"elapsed": elapsed},
        )
        if self.db:
            self.db.save_poll_failed(elapsed=elapsed)

        # Trả về dữ liệu đệm nếu còn hạn
        if self._last_data is not None and self._last_success_time is not None:
            age = time.time() - self._last_success_time
            max_age = self.interval * 2
            if age <= max_age:
                log.warning("Using temporary cached register data (age=%.1fs, threshold=%.1fs)", age, max_age)
                return self._last_data
            log.error("Local cache expired (age=%.1fs > threshold=%.1fs) — cache invalid", age, max_age)

        return None

    def poll_loop(self, count: Optional[int] = None):
        """Continuous polling loop. Runs infinitely if count is None."""
        iteration = 0
        while count is None or iteration < count:
            iteration += 1
            ts = datetime.now()

            log.info("Starting Poll Cycle #%d", iteration)
            data = self.poll_once()
            
            if data is not None:
                elapsed = (datetime.now() - ts).total_seconds()
                active = sum(1 for r in data.values() if r["raw"] != 0)
                log.info("Poll Cycle #%d completed successfully in %.2fs (%d registers are non-zero)",
                         iteration, elapsed, active)
            else:
                log.warning("Poll Cycle #%d failed", iteration)

            if count is None or iteration < count:
                time.sleep(self.interval)

    def _track_sensor_health(self, data: dict[int, dict]):
        """Evaluate offline sensor threshold rules."""
        for addr, r in data.items():
            if addr > 84:
                break
            status = self.db.update_sensor_health(addr, r["name"], r["raw"])
            if status["status"] != "ok" and status["consecutive_zeros"] == 3:
                log.warning("Critical Warning: Sensor [%d] %s went OFFLINE (value has been zero for 3 consecutive polls)",
                             addr, r["name"])
                self._raise_alarm(
                    f"sensor_offline_{addr}",
                    "Medium",
                    f"Sensor offline R{addr}",
                    f"{r['name']} has reported zero for 3 consecutive polls.",
                    {"addr": addr, "name": r["name"]},
                    repeat_after_seconds=900,
                )
            elif status["status"] == "ok":
                self._resolve_alarm(f"sensor_offline_{addr}", "Sensor value restored")

    def _log_to_daily_file(self, data: dict[int, dict]):
        """Appends raw values to a daily rotated JSONL file for raw logging backups."""
        os.makedirs(LOG_DIR, exist_ok=True)
        today = datetime.now().strftime("%Y-%m-%d")
        log_path = os.path.join(LOG_DIR, f"poll-{today}.jsonl")
        
        record = {
            "timestamp": datetime.now().isoformat(),
            "registers": {str(k): {"raw": v["raw"], "name": v["name"]} for k, v in data.items()},
        }
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError as e:
            log.error("Failed to write to daily backup log: %s", e)

    def _emit(self, event: str, data: dict):
        """Format and print standard CLI outputs."""
        if self.json_mode:
            print(json.dumps({"event": event, **data}, ensure_ascii=False))
        else:
            _pretty_print(event, data)

    def _record_event(self, severity: str, event_type: str, title: str,
                      message: str = "", payload: Optional[dict] = None):
        if self.db and hasattr(self.db, "create_event"):
            try:
                self.db.create_event(severity, event_type, "edge", title, message, payload)
            except Exception as e:
                log.debug("Could not record event %s: %s", event_type, e)

    def _raise_alarm(self, alarm_key: str, severity: str, title: str,
                     message: str = "", payload: Optional[dict] = None,
                     repeat_after_seconds: int = 300):
        if self.db and hasattr(self.db, "upsert_alarm"):
            try:
                self.db.upsert_alarm(alarm_key, severity, title, message, payload, repeat_after_seconds)
            except Exception as e:
                log.debug("Could not upsert alarm %s: %s", alarm_key, e)

    def _resolve_alarm(self, alarm_key: str, message: str = ""):
        if self.db and hasattr(self.db, "resolve_alarm"):
            try:
                self.db.resolve_alarm(alarm_key, message)
            except Exception as e:
                log.debug("Could not resolve alarm %s: %s", alarm_key, e)

    def _maintenance_active(self) -> bool:
        if self.db and hasattr(self.db, "get_maintenance"):
            try:
                return bool(self.db.get_maintenance().get("enabled"))
            except Exception:
                return False
        return False



    def _capture_live_snapshot(self) -> Optional[bytes]:
        """Captures a snapshot frame dynamically from Web Server API or falls back to config RTSP."""
        # 1. Lấy danh sách cameras từ cấu hình để xác định camera đầu tiên (cửa chính)
        cameras = self.config.get("cameras", [])
        primary_cam_id = "cam01"
        if cameras and isinstance(cameras, list):
            primary_cam_id = cameras[0].get("id", "cam01")

        # 2. Lấy cấu hình host/port của Web Server từ file config.yaml
        web_cfg = self.config.get("web", {})
        web_host = web_cfg.get("host", "127.0.0.1")
        web_port = web_cfg.get("port", 8080)
        
        # Cách 1: Đọc ảnh chụp thật từ Web Server API động
        try:
            url = f"http://{web_host}:{web_port}/api/camera/snapshot?id={primary_cam_id}"
            res = requests.get(url, timeout=2.0)
            if res.status_code == 200 and len(res.content) > 1000:
                return res.content
        except Exception as e:
            log.debug("Failed to fetch snapshot dynamically from WebServer API: %s", e)

        # Cách 2: Tự mở kết nối RTSP từ config list làm phương án dự phòng
        rtsp_url = None
        for cam in cameras:
            if cam.get("id") == primary_cam_id:
                rtsp_url = cam.get("rtsp")
                break
                
        if rtsp_url:
            try:
                import cv2
                cap = cv2.VideoCapture(rtsp_url)
                if cap.isOpened():
                    success, frame = cap.read()
                    cap.release()
                    if success:
                        _, jpeg = cv2.imencode('.jpg', frame)
                        return jpeg.tobytes()
            except Exception as e:
                log.debug("OpenCV fallback frame capture failed: %s", e)

        return None

    # ── TRÍ TUỆ BIÊN TỰ ĐỘNG & GỬI BÁO ĐỘNG (EDGE AUTOMATION CORE ENGINE) ──

    def _run_edge_automation(self, data: dict[int, dict]):
        """Runs the active high-level edge coordination loops.
        Applies rules F02, F03, F04, F05, F07, and F08 for Aviation Smart Shelter.
        """
        # 1. Trích xuất trạng thái thô để tính toán từ bản đồ thanh ghi S7-1200 thực tế
        indoor_temp = data[0]["scaled"] if 0 in data else 25.0
        ac1_vent = data[1]["scaled"] if 1 in data else indoor_temp
        ac2_vent = data[2]["scaled"] if 2 in data else indoor_temp
        rack_temp = data[3]["scaled"] if 3 in data else indoor_temp
        outdoor_temp = data[4]["scaled"] if 4 in data else 30.0
        humidity = data[5]["scaled"] if 5 in data else 50.0
        outdoor_humi = data[6]["scaled"] if 6 in data else 55.0
        
        door_open = data[10]["raw"] == 1 if 10 in data else False
        leak_active = data[11]["raw"] == 1 if 11 in data else False
        smoke_active = data[12]["raw"] == 1 if 12 in data else False
        is_ac_fail = data[13]["raw"] == 0 if 13 in data else False # 0=Fail, 1=OK
        rect1_fault = data[14]["raw"] == 1 if 14 in data else False
        rect2_fault = data[15]["raw"] == 1 if 15 in data else False
        
        grid_v = data[20]["scaled"] if 20 in data else 220.0
        grid_a = data[21]["scaled"] if 21 in data else 5.0
        bat1_v = data[22]["scaled"] if 22 in data else 54.2
        bat2_v = data[23]["scaled"] if 23 in data else 54.2
        bat_i = data[24]["scaled"] if 24 in data else 0.0
        bat_temp = data[25]["scaled"] if 25 in data else 25.0
        
        # Ánh xạ rơ-le điều khiển thiết bị thực tế (85 - 88)
        ac1_relay = data[85]["raw"] if 85 in data else 0
        ac2_relay = data[86]["raw"] if 86 in data else 0
        dehum_relay = data[87]["raw"] if 87 in data else 0
        light_relay = data[88]["raw"] if 88 in data else 0
        
        # Load setpoints dynamically from Modbus thresholds registers (120 - 126)
        ac1_start = (data[120]["scaled"] if 120 in data else 0) or 28.0
        ac2_start = (data[121]["scaled"] if 121 in data else 0) or 30.0
        ac2_stop = (data[122]["scaled"] if 122 in data else 0) or 20.0
        ac1_stop = (data[123]["scaled"] if 123 in data else 0) or 18.0
        dehum_start = (data[124]["scaled"] if 124 in data else 0) or 75.0
        dehum_stop = (data[125]["scaled"] if 125 in data else 0) or 60.0
        bat_v_low = (data[126]["scaled"] if 126 in data else 0) or 47.0

        station = self.config.get("station_name", "Trạm Shelter S7-1200")
        maintenance_active = self._maintenance_active()

        # ==========================================
        # 1. ĐIỀU KHIỂN HÚT ẨM TỰ ĐỘNG (F03)
        # ==========================================
        if humidity > dehum_start:
            if dehum_relay == 0 and not maintenance_active:
                log.info("[EDGE AUTO] Indoor humidity (%.1f%%) > %.1f%%. Activating Dehumidifier relay (Address 87).", humidity, dehum_start)
                self.plc.write_register(87, 1)
        elif humidity < dehum_stop:
            if dehum_relay == 1 and not maintenance_active:
                log.info("[EDGE AUTO] Indoor humidity (%.1f%%) < %.1f%%. Deactivating Dehumidifier relay (Address 87).", humidity, dehum_stop)
                self.plc.write_register(87, 0)

        # ==========================================
        # 2. ĐIỀU KHIỂN ĐÈN TỰ ĐỘNG KÈM TIMER 5 PHÚT (F04)
        # ==========================================
        if door_open:
            if light_relay == 0 and not maintenance_active:
                log.info("[EDGE AUTO] Door detected OPEN. Activating interior Lighting (Address 88) immediately.")
                self.plc.write_register(88, 1)
            self._light_off_timer_start = None  # Reset timer
        else:
            if self._last_door_state == 1:
                self._light_off_timer_start = time.time()
                log.info("[EDGE AUTO] Door closed. Starting 5-minute countdown timer to turn off Lighting.")
            
            if self._light_off_timer_start is not None:
                elapsed_door_closed = time.time() - self._light_off_timer_start
                if elapsed_door_closed >= 300.0: # 5 phút
                    if light_relay == 1 and not maintenance_active:
                        log.info("[EDGE AUTO] 5-minute timer expired. Turning off Lighting (Address 88).")
                        self.plc.write_register(88, 0)
                    self._light_off_timer_start = None

        # ==========================================
        # 3. GIÁM SÁT AN NINH CỬA RA VÀO & BÁO ĐỘNG (F05 / F09)
        # ==========================================
        if door_open:
            if self._door_open_start_time is None:
                self._door_open_start_time = time.time()
                self._forget_warned = False
                
                now = datetime.now()
                if (now.hour < 7 or now.hour >= 17) and not maintenance_active:
                    # Gửi cảnh báo qua Telegram/Email
                    msg = (
                        f"<b>[{station.upper()}]</b>\n"
                        "<b>CẢNH BÁO: Cửa mở ngoài giờ hành chính!</b>\n"
                        f"Cửa trạm bị mở ngoài khung giờ từ 07:00 đến 17:00.\n"
                        f"Thời gian ghi nhận: {now.strftime('%Y-%m-%d %H:%M:%S')}\n"
                        "<i>(Ảnh chụp thực tế từ camera giám sát)</i>"
                    )
                    photo = self._capture_live_snapshot()
                    self.notifier.send_alert(self.db, "door_intrusion", f"Cảnh báo cửa mở ngoài giờ hành chính - {station}", msg, "Critical", photo)
            else:
                open_dur = time.time() - self._door_open_start_time
                if open_dur >= 300.0 and not self._forget_warned and not maintenance_active:
                    log.warning("[EDGE ALARM] DOOR LEFT OPEN: Door open > 5m!")
                    self._raise_alarm(
                        "door_left_open",
                        "High",
                        "Door left open",
                        "Door has been open for more than 5 minutes.",
                        {"duration_seconds": round(open_dur, 1)},
                        repeat_after_seconds=900,
                    )
                    msg = (
                        f"<b>[{station.upper()}]</b>\n"
                        "<b>CẢNH BÁO: Cửa mở quá thời gian quy định!</b>\n"
                        "Cửa trạm mở liên tục quá 5 phút chưa đóng.\n"
                        f"Thời gian ghi nhận: {datetime.now().strftime('%H:%M:%S')}"
                    )
                    self.notifier.send_alert(self.db, "door_left_open", "Cảnh báo cửa mở quá thời gian quy định", msg, "High")
                    self._forget_warned = True
        else:
            self._door_open_start_time = None
            self._resolve_alarm("door_left_open", "Door closed")
            self._resolve_alarm("door_out_of_hours", "Door closed")
 
        # Gửi cảnh báo Telegram/Email khi cửa mở bình thường (Info)
        if self._last_door_state is not None and door_open != (self._last_door_state == 1):
            if door_open:
                # Gửi cảnh báo khi cửa mở trong giờ (Info)
                now = datetime.now()
                if 7 <= now.hour < 17:
                    msg = (
                        f"<b>[{station.upper()}]</b>\n"
                        "<b>Thông báo: Cửa mở trong giờ hành chính.</b>\n"
                        f"Thời gian ghi nhận: {now.strftime('%Y-%m-%d %H:%M:%S')}\n"
                        "<i>(Ảnh chụp thực tế từ camera giám sát)</i>"
                    )
                    photo = self._capture_live_snapshot()
                    self.notifier.send_alert(self.db, "door_opened_info", "Thông báo cửa mở trong giờ hành chính", msg, "Info", photo)
            else:
                msg = (
                    f"<b>[{station.upper()}]</b>\n"
                    "Thông báo: Cửa trạm đã đóng."
                )
                self.notifier.send_alert(self.db, "door_closed_info", "Thông báo cửa đã đóng", msg, "Info")

        self._last_door_state = 1 if door_open else 0

        # ==========================================
        # 4. ĐIỀU HÒA LUÂN PHIÊN + CASCADE + PHÁT HIỆN SỰ CỐ MẤT LẠNH (F02)
        # ==========================================
        # A. Luân phiên mỗi 24h
        today_str = datetime.now().strftime("%Y-%m-%d")
        if self._last_alternation_date != today_str:
            self._primary_ac = 2 if self._primary_ac == 1 else 1
            self._last_alternation_date = today_str
            log.info("[EDGE AUTO] 24-Hour Swap: AC#%d is now Primary.", self._primary_ac)

        backup_ac = 2 if self._primary_ac == 1 else 1

        # B. Cascade
        if indoor_temp > ac2_start:
            if (ac1_relay == 0 or ac2_relay == 0) and not maintenance_active:
                log.info("[EDGE AUTO] Cascade trigger: Temp (%.1f°C) > %.1f°C. Activating both AC units.", indoor_temp, ac2_start)
                self.plc.write_register(85, 1)
                self.plc.write_register(86, 1)
        elif indoor_temp > ac1_start:
            prim_reg = 85 if self._primary_ac == 1 else 86
            if data[prim_reg]["raw"] == 0 and not maintenance_active:
                log.info("[EDGE AUTO] Temp (%.1f°C) > %.1f°C. Activating Primary AC#%d.", indoor_temp, ac1_start, self._primary_ac)
                self.plc.write_register(prim_reg, 1)
        elif indoor_temp < ac1_stop:
            if (ac1_relay == 1 or ac2_relay == 1) and not maintenance_active:
                log.info("[EDGE AUTO] Temp (%.1f°C) < %.1f°C. Deactivating both AC units.", indoor_temp, ac1_stop)
                self.plc.write_register(85, 0)
                self.plc.write_register(86, 0)
        elif indoor_temp < ac2_stop:
            back_reg = 85 if backup_ac == 1 else 86
            if data[back_reg]["raw"] == 1 and not maintenance_active:
                log.info("[EDGE AUTO] Temp (%.1f°C) < %.1f°C. Deactivating Backup AC#%d.", indoor_temp, ac2_stop, backup_ac)
                self.plc.write_register(back_reg, 0)

        # C. AC Mất Lạnh (Gửi cảnh báo đứt nén khí)
        if ac1_relay == 1:
            diff_ac1 = abs(indoor_temp - ac1_vent)
            if diff_ac1 < 5.0:
                self._ac1_fault_timer += self.interval
                if self._ac1_fault_timer >= 300.0 and not self._last_ac1_fail:
                    log.error("[EDGE FAULT] AC#1 loss of cold error!")
                    self._raise_alarm(
                        "ac1_loss_of_cold",
                        "High",
                        "AC#1 loss of cold",
                        "AC#1 vent temperature is too close to indoor temperature for 5 minutes.",
                        {"indoor_temp": indoor_temp, "ac1_vent": ac1_vent},
                        repeat_after_seconds=900,
                    )
                    self.plc.write_register(86, 1) # Force backup AC2
                    msg = (
                        f"<b>[{station.upper()}]</b>\n"
                        f"<b>CẢNH BÁO SỰ CỐ: ĐIỀU HÒA AC#1 MẤT LẠNH!</b>\n"
                        f"Nhiệt độ phòng (%.1f°C) so với nhiệt độ cửa gió AC#1 (%.1f°C) lệch ít hơn 5°C.\n"
                        "Hệ thống đã tự động kích hoạt điều hòa AC#2 dự phòng chéo."
                    )
                    self.notifier.send_alert(self.db, "ac_fault", "CẢNH BÁO SỰ CỐ: ĐIỀU HÒA AC#1 MẤT LẠNH", msg, "High")
                    self._last_ac1_fail = True
            else:
                self._ac1_fault_timer = 0.0
                self._resolve_alarm("ac1_loss_of_cold", "AC#1 cooling delta restored")
                self._last_ac1_fail = False
        else:
            self._ac1_fault_timer = 0.0
            self._resolve_alarm("ac1_loss_of_cold", "AC#1 relay is off")
            self._last_ac1_fail = False

        if ac2_relay == 1:
            diff_ac2 = abs(indoor_temp - ac2_vent)
            if diff_ac2 < 5.0:
                self._ac2_fault_timer += self.interval
                if self._ac2_fault_timer >= 300.0 and not self._last_ac2_fail:
                    log.error("[EDGE FAULT] AC#2 loss of cold error!")
                    self._raise_alarm(
                        "ac2_loss_of_cold",
                        "High",
                        "AC#2 loss of cold",
                        "AC#2 vent temperature is too close to indoor temperature for 5 minutes.",
                        {"indoor_temp": indoor_temp, "ac2_vent": ac2_vent},
                        repeat_after_seconds=900,
                    )
                    self.plc.write_register(85, 1) # Force backup AC1
                    msg = (
                        f"<b>[{station.upper()}]</b>\n"
                        f"<b>CẢNH BÁO SỰ CỐ: ĐIỀU HÒA AC#2 MẤT LẠNH!</b>\n"
                        f"Nhiệt độ phòng (%.1f°C) so với nhiệt độ cửa gió AC#2 (%.1f°C) lệch ít hơn 5°C.\n"
                        "Hệ thống đã tự động kích hoạt điều hòa AC#1 dự phòng chéo."
                    )
                    self.notifier.send_alert(self.db, "ac_fault", "CẢNH BÁO SỰ CỐ: ĐIỀU HÒA AC#2 MẤT LẠNH", msg, "High")
                    self._last_ac2_fail = True
            else:
                self._ac2_fault_timer = 0.0
                self._resolve_alarm("ac2_loss_of_cold", "AC#2 cooling delta restored")
                self._last_ac2_fail = False
        else:
            self._ac2_fault_timer = 0.0
            self._resolve_alarm("ac2_loss_of_cold", "AC#2 relay is off")
            self._last_ac2_fail = False

        # ==========================================
        # 5. PHÁT HIỆN SỰ CỐ ĐẦU BÁO KHÓI & RÒ NƯỚC (F09)
        # ==========================================
        # Lỗi Báo Khói (SM01)
        if self._last_smoke_status is not None and smoke_active != self._last_smoke_status:
            if smoke_active:
                log.critical("[EDGE ALARM] SMOKE DETECTED! Shutting down AC units.")
                self._raise_alarm(
                    "smoke_detected",
                    "Critical",
                    "Smoke detected",
                    "Smoke detector is active. AC units are being shut down.",
                    {"station": station},
                    repeat_after_seconds=300,
                )
                # Tắt hết điều hòa để ngăn cấp oxy nuôi lửa
                self.plc.write_register(85, 0)
                self.plc.write_register(86, 0)
                
                photo = self._capture_live_snapshot()
                msg = (
                    f"<b>[{station.upper()}]</b>\n"
                    "<b>CẢNH BÁO NGUY CẤP: PHÁT HIỆN KHÓI TRONG PHÒNG MÁY!</b>\n"
                    "Đầu báo khói trạm đã kích hoạt. Hệ thống tự tắt toàn bộ điều hòa chống hỏa hoạn.\n"
                    f"Thời gian: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
                )
                self.notifier.send_alert(self.db, "smoke_detected", f"BÁO CHÁY KHẨN CẤP - {station}", msg, "Critical", photo)
            else:
                msg = f"<b>[{station.upper()}]</b>\nCảnh báo khói phòng máy đã trở lại bình thường."
                self.notifier.send_alert(self.db, "smoke_resolved", "Cảnh báo khói phòng máy đã trở lại bình thường", msg, "Info")
        
        self._last_smoke_status = 1 if smoke_active else 0

        # Lỗi Rò Rỉ Nước (WL01)
        if self._last_leak_status is not None and leak_active != self._last_leak_status:
            if leak_active:
                log.error("[EDGE ALARM] Water leak detected!")
                self._raise_alarm(
                    "water_leak",
                    "Critical",
                    "Water leak detected",
                    "Water leak sensor is active near the cooling unit.",
                    {"station": station},
                    repeat_after_seconds=300,
                )
                msg = (
                    f"<b>[{station.upper()}]</b>\n"
                    "<b>CẢNH BÁO: PHÁT HIỆN RÒ RỈ NƯỚC GẦM DÀN LẠNH!</b>\n"
                    "Cáp cảm biến ngập nước đã đóng tiếp điểm. Vui lòng kiểm tra khay xả nước ngưng.\n"
                    f"Thời gian: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
                )
                self.notifier.send_alert(self.db, "water_leak", "PHÁT HIỆN RÒ RỈ NƯỚC GẦM DÀN LẠNH", msg, "Critical")
            else:
                msg = f"<b>[{station.upper()}]</b>\nCảnh báo rò rỉ nước gầm dàn lạnh đã hết."
                self.notifier.send_alert(self.db, "water_leak_resolved", "Cảnh báo rò rỉ nước gầm dàn lạnh đã hết", msg, "Info")

        self._last_leak_status = 1 if leak_active else 0

        # ==========================================
        # 6. PING DIAGNOSTICS & RESET CỨNG ROUTER / SWITCH (F08)
        # ==========================================
        dev_cfg = self.config.get("devices", {})
        router_ip = dev_cfg.get("router_ip", "192.168.22.1")
        switch_ip = dev_cfg.get("switch_ip", "192.168.22.2")
        nav_ip = dev_cfg.get("nav_ip", "192.168.22.10")

        now_ts = time.time()
        if now_ts - self._last_ping_time >= 60.0:
            self._last_ping_time = now_ts
            router_alive = ping_host(router_ip)
            switch_alive = ping_host(switch_ip)
            nav_alive = ping_host(nav_ip)
            
            # Ghi trạng thái Ping trực tiếp lên PLC (0=Online, 1=Offline)
            self.plc.write_register(31, 0 if router_alive else 1)
            self.plc.write_register(32, 0 if switch_alive else 1)
            self.plc.write_register(33, 0 if nav_alive else 1)
            
            # Watchdog Router
            if not router_alive:
                self._router_failures += 1
                log.warning("[EDGE WATCHDOG] Ping to Router failed (%d/3)", self._router_failures)
            else:
                self._router_failures = 0
                
            # Watchdog Switch
            if not switch_alive:
                self._switch_failures += 1
                log.warning("[EDGE WATCHDOG] Ping to Switch failed (%d/3)", self._switch_failures)
            else:
                self._switch_failures = 0
                
        # Router Auto-Reset
        if self._router_failures >= 3 and not self._router_resetting:
            log.error("[EDGE WATCHDOG] Router offline. Hard resetting Router via relay DO9 (Address 89) for 10s.")
            self._raise_alarm(
                "router_offline",
                "High",
                "Router watchdog reset",
                "Router ping failed 3 times. IPC is power-cycling the router relay.",
                {"ping_failures": self._router_failures},
                repeat_after_seconds=900,
            )
            self.plc.write_register(89, 1)
            self._router_resetting = True
            self._router_reset_start = time.time()

        if self._router_resetting:
            reset_dur = time.time() - self._router_reset_start
            if reset_dur >= 10.0:
                log.info("[EDGE WATCHDOG] Restoring Router power.")
                self.plc.write_register(89, 0)
                self._router_resetting = False
                self._router_failures = 0
                self._resolve_alarm("router_offline", "Router power-cycle completed")

        # Switch Auto-Reset
        if self._switch_failures >= 3 and not self._switch_resetting:
            log.error("[EDGE WATCHDOG] Switch offline. Hard resetting Switch via relay DO10 (Address 90) for 10s.")
            self._raise_alarm(
                "switch_offline",
                "High",
                "Switch watchdog reset",
                "Switch ping failed 3 times. IPC is power-cycling the switch relay.",
                {"ping_failures": self._switch_failures},
                repeat_after_seconds=900,
            )
            self.plc.write_register(90, 1)
            self._switch_resetting = True
            self._switch_reset_start = time.time()

        if self._switch_resetting:
            reset_dur = time.time() - self._switch_reset_start
            if reset_dur >= 10.0:
                log.info("[EDGE WATCHDOG] Restoring Switch power.")
                self.plc.write_register(90, 0)
                self._switch_resetting = False
                self._switch_failures = 0
                self._resolve_alarm("switch_offline", "Switch power-cycle completed")

        # ==========================================
        # 7. MẤT ĐIỆN LƯỚI & TÍNH TOÁN RUNTIME PIN (F07 / F09)
        # ==========================================
        # Calculate SOC and Runtime remaining
        avg_bat_v = (bat1_v + bat2_v) / 2.0 if (bat1_v > 0 and bat2_v > 0) else bat1_v if bat1_v > 0 else 54.2
        soc = int(((avg_bat_v - 44.0) / 10.0) * 100.0)
        soc = max(0, min(100, soc))
        
        discharge_current = abs(bat_i)
        if discharge_current > 0.5:
            runtime_mins = int((soc / 100.0) * 100.0 / discharge_current * 60.0)
        else:
            runtime_mins = 240 # Default 4 hours if discharging very low or fully charged / charging
            
        # Write calculated parameters back to Modbus registers 26 and 27
        self.plc.write_register(26, soc)
        self.plc.write_register(27, runtime_mins)

        if self._last_grid_status is not None and is_ac_fail != (self._last_grid_status == 1):
            if is_ac_fail:
                log.warning("[EDGE POWER] Grid failed!")
                self._raise_alarm(
                    "grid_fail",
                    "Critical",
                    "Grid power failed",
                    "AC grid input failed. Shelter is running on backup power.",
                    {"battery_voltage": avg_bat_v},
                    repeat_after_seconds=300,
                )
                photo = self._capture_live_snapshot()
                msg = (
                    f"<b>[{station.upper()}]</b>\n"
                    "<b>CẢNH BÁO CRITICAL: MẤT NGUỒN ĐIỆN LƯỚI AC!</b>\n"
                    "Hệ thống tự chuyển sang nguồn dự phòng Ắc-quy.\n"
                    f"Điện áp Pin: %.1f VDC. SOC hiện tại: %d%%.\n"
                    f"Thời gian: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
                )
                self.notifier.send_alert(self.db, "grid_power_failure", f"MẤT ĐIỆN LƯỚI AC - {station}", msg, "Critical", photo)
            else:
                log.info("[EDGE POWER] Grid restored!")
                self._resolve_alarm("grid_fail", "Grid power restored")
                msg = (
                    f"<b>[{station.upper()}]</b>\n"
                    "<b>KHÔI PHỤC: CÓ ĐIỆN LƯỚI AC TRỞ LẠI!</b>\n"
                    f"Lưới điện an toàn đã ổn định. Hệ thống đang nạp sạc lại Ắc-quy."
                )
                self.notifier.send_alert(self.db, "grid_power_restored", f"KHÔI PHỤC ĐIỆN LƯỚI AC - {station}", msg, "Info")

        self._last_grid_status = 1 if is_ac_fail else 0

        # Graceful shutdown if battery < 10% SOC
        if is_ac_fail:
            if soc < 10:
                log.critical("[EDGE POWER] SOC < 10%. Graceful IPC shutdown!")
                if platform.system().lower() == "windows":
                    os.system("shutdown /s /t 5")
                else:
                    os.system("sudo shutdown -h now")


# ── Pretty Print Helper ──────────────────────────────────────────────

def _pretty_print(event: str, data: dict):
    if event == "poll":
        regs = data["registers"]
        active = {a: r for a, r in regs.items() if r["raw"] != 0}
        print(f"\n--- Poll Capture at {data['timestamp']} ---")
        if active:
            for addr in sorted(active.keys()):
                r = active[addr]
                print(f"  [{addr:3d}] {r['name']:30s} Raw={r['raw']:5d}  Scaled={r['scaled']:>8.1f}")
        else:
            print("  All registers read zero.")


# ── CLI Commands Implementation ───────────────────────────────────────

def cmd_poll(args, conductor: ShelterConductor):
    if args.count is None:
        lock = _acquire_single_instance_lock("edge-poller")
        if lock is None:
            log.error("Another Edge Poller instance is already running. Refusing to open a second PLC connection.")
            sys.exit(2)

    if conductor.mqtt:
        conductor.mqtt.connect()
        
    try:
        conductor.poll_loop(count=args.count)
    except KeyboardInterrupt:
        print("\nPolling loop interrupted by keyboard.")
    finally:
        if conductor.mqtt:
            conductor.mqtt.disconnect()
        _release_single_instance_lock()


def cmd_read(args, conductor: ShelterConductor):
    if not conductor.plc.connect():
        sys.exit(1)
    data = conductor.plc.read_zone(args.address, args.count)
    if data is not None:
        if args.json:
            print(json.dumps({"event": "read", "address": args.address, "values": data}))
        else:
            print(f"Read holding registers {args.address} to {args.address + args.count - 1}:")
            for i, val in enumerate(data):
                addr = args.address + i
                reg = conductor.plc.rmap.get(addr)
                scaled = conductor.plc.rmap.get_scaled(addr, val)
                name = reg.name if reg else f"reg_{addr}"
                print(f"  [{addr:3d}] {name:30s} Raw={val:5d}  Scaled={scaled:>8.1f}")
    conductor.plc.close()


def cmd_write(args, conductor: ShelterConductor):
    success, reason = conductor.plc.write_register(args.address, args.value)
    if args.json:
        print(json.dumps({"event": "write", "address": args.address, "value": args.value, "success": success, "reason": reason}))
    else:
        if success:
            print(f"Successfully wrote Address [{args.address}] = {args.value}")
        else:
            print(f"FAILED to write Address [{args.address}] = {args.value}. Reason: {reason}")


def cmd_write_batch(args, conductor: ShelterConductor):
    try:
        with open(args.file, encoding="utf-8") as f:
            spec = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        log.error("Could not parse JSON batch file: %s", e)
        sys.exit(1)

    if not isinstance(spec, dict):
        log.error("Batch file must be formatted as a JSON object: {addr_num: value, ...}")
        sys.exit(1)

    if not conductor.plc.connect():
        sys.exit(1)

    results = []
    for addr_str, val in spec.items():
        addr = int(addr_str)
        ok, reason = conductor.plc.write_register(addr, val)
        
        if ok and args.confirm:
            time.sleep(0.1)
            rr = conductor.plc.read_zone(addr, 1)
            confirmed = (rr is not None and rr[0] == val)
            if not confirmed:
                ok = False
                reason = "verify_failed"
                log.warning("Write confirmation failed: address %d wrote %d but read back %s",
                            addr, val, rr[0] if rr else "None")
                
        results.append({"address": addr, "value": val, "success": ok, "reason": reason})

    conductor.plc.close()

    if args.json:
        print(json.dumps({"event": "write-batch", "results": results}, ensure_ascii=False))
    else:
        success_count = sum(1 for r in results if r["success"])
        print(f"Batch write finished: {success_count}/{len(results)} registers succeeded.")
        for r in results:
            tag = "[OK]" if r["success"] else "[FAIL]"
            reason_str = f" ({r['reason']})" if r['reason'] else ""
            print(f"  {tag} Address [{r['address']}] = {r['value']}{reason_str}")


def cmd_sensor_health(args, conductor: ShelterConductor):
    if not conductor.db:
        log.error("Database persistence is disabled. Cannot read health statuses.")
        sys.exit(1)
    
    rows = conductor.db.get_sensor_health(addr=args.addr)
    if args.json:
        print(json.dumps({"event": "sensor-health", "sensors": rows}, ensure_ascii=False))
    else:
        if not rows:
            print("No sensor health records found. Run the 'poll' command first.")
            return
        offline = [r for r in rows if r["status"] != "ok"]
        print(f"Sensor Health Report: {len(offline)} offline out of {len(rows)} tracked.")
        for r in rows:
            tag = "[OFFLINE]" if r["status"] != "ok" else "[OK]"
            print(f"  {tag} [{r['addr']:3d}] {r['name']:30s} "
                  f"consecutive_zeros={r['consecutive_zeros']}  last_ok={r['last_seen_ok'] or 'never'}")


def cmd_history(args, conductor: ShelterConductor):
    if not conductor.db:
        log.error("Database persistence is disabled. Cannot read history.")
        sys.exit(1)

    if args.addr is not None:
        hist = conductor.db.get_timeseries(args.addr, limit=args.limit)
        if args.json:
            print(json.dumps({"event": "history", "addr": args.addr, "values": hist}, ensure_ascii=False))
        else:
            if not hist:
                print(f"No history records found for Address {args.addr}")
                return
            reg = conductor.plc.rmap.get(args.addr)
            name = reg.name if reg else f"reg_{args.addr}"
            print(f"Timeseries for [{args.addr}] {name} (last {len(hist)} samples):")
            for h in hist:
                print(f"  {h['timestamp']}  Raw={h['raw']:5d}  Scaled={h['scaled']:>8.1f}")
    else:
        cycles = conductor.db.get_recent(limit=args.limit)
        if args.json:
            print(json.dumps({"event": "history", "cycles": cycles}, ensure_ascii=False))
        else:
            if not cycles:
                print("No recent cycles found. Run the 'poll' command first.")
                return
            print(f"Recent Poll Cycles (last {len(cycles)}):")
            for c in cycles:
                tag = "[OK]" if c["status"] == "ok" else "[FAIL]"
                elapsed = c.get("elapsed") or 0.0
                note_str = f" — {c['note']}" if c.get("note") else ""
                print(f"  {tag} #{c['id']:4d}  {c['timestamp']}  elapsed={elapsed:.2f}s{note_str}")


def cmd_health_check(args, conductor: ShelterConductor):
    """1 Pass diagnostics connection health test. Exit 0 on success, 1 on fail."""
    if not conductor.plc.connect():
        log.error("Health check failed: unable to connect to PLC.")
        sys.exit(1)
    
    data = conductor.plc.read_all()
    ok = (data is not None)
    conductor.plc.close()
    
    if args.json:
        print(json.dumps({"event": "health-check", "success": ok}))
    else:
        if ok:
            print("[OK] Health check passed successfully.")
        else:
            print("[FAIL] Health check failed: connection succeeded but reading registers failed.")
            
    sys.exit(0 if ok else 1)


# ── Parser Definition ─────────────────────────────────────────────────

def build_parser():
    p = argparse.ArgumentParser(
        prog="smart-shelter",
        description="Smart Shelter PLC Gateway & Edge Controller — Clean Architecture",
    )
    p.add_argument("host", type=str, nargs="?", default=None,
                   help="PLC IP Address (overrides config file)")
    p.add_argument("port", type=int, nargs="?", default=None,
                   help="PLC Modbus Port (overrides config file)")
    p.add_argument("--config", type=str, default=None,
                   help=f"YAML configuration file path (default: {DEFAULT_CONFIG_PATH})")

    sub = p.add_subparsers(dest="action", required=True)

    # Lệnh poll
    poll = sub.add_parser("poll", help="Poll PLC registers in a continuous loop")
    poll.add_argument("--interval", type=float, default=None, help="Polling interval in seconds")
    poll.add_argument("--count", type=int, default=None, help="Stop after N iterations")
    poll.add_argument("--json", action="store_true", help="JSON output format")
    poll.add_argument("--no-db", action="store_true", help="Do not write to local SQLite database")
    poll.set_defaults(func=cmd_poll)

    # Lệnh read
    rd = sub.add_parser("read", help="Read raw register block")
    rd.add_argument("address", type=int, help="Start address (0-135)")
    rd.add_argument("count", type=int, help="Number of registers")
    rd.add_argument("--json", action="store_true", help="JSON output format")
    rd.set_defaults(func=cmd_read)

    # Lệnh write
    wr = sub.add_parser("write", help="Write single register value with contract check")
    wr.add_argument("address", type=int, help="Target register address")
    wr.add_argument("value", type=int, help="Raw value to write")
    wr.add_argument("--json", action="store_true", help="JSON output format")
    wr.set_defaults(func=cmd_write)

    # Lệnh write-batch
    wb = sub.add_parser("write-batch", help="Batch write registers from a JSON file")
    wb.add_argument("file", type=str, help="JSON file path mapping {addr: value}")
    wb.add_argument("--confirm", action="store_true", help="Read back and verify success")
    wb.add_argument("--json", action="store_true")
    wb.set_defaults(func=cmd_write_batch)

    # Lệnh sensor-health
    hs = sub.add_parser("sensor-health", help="Query local offline sensors history")
    hs.add_argument("addr", type=int, nargs="?", default=None, help="Optional specific register address")
    hs.add_argument("--json", action="store_true")
    hs.set_defaults(func=cmd_sensor_health)

    # Lệnh history
    hist = sub.add_parser("history", help="Query recent cycles timeseries")
    hist.add_argument("--limit", type=int, default=10, help="Max records count")
    hist.add_argument("--addr", type=int, default=None, help="Filter by register address")
    hist.add_argument("--json", action="store_true")
    hist.set_defaults(func=cmd_history)

    # Lệnh health-check
    hc = sub.add_parser("health-check", help="1 Pass diagnostics connection health test")
    hc.add_argument("--json", action="store_true")
    hc.set_defaults(func=cmd_health_check)

    return p


# ── Conductor Init & Main ─────────────────────────────────────────────

def main():
    parser = build_parser()
    args = parser.parse_args()
    
    cfg = merge_config(args)
    host = cfg["host"]
    port = cfg["port"]
    
    if not host or not port:
        log.error("PLC Target IP and Port must be supplied via config.yaml or as command line arguments.")
        sys.exit(1)
        
    rmap = RegisterMap.from_csv()
    plc_client = PLCClient(host=host, port=port, register_map=rmap)
    
    db_store = None
    if not cfg["no_db"]:
        pg_cfg = cfg.get("postgres", {})
        if pg_cfg.get("enabled", False):
            db_store = StorePostgres(pg_config={
                "host": pg_cfg.get("host", "localhost"),
                "port": pg_cfg.get("port", 5432),
                "database": pg_cfg.get("database", "shelter_db"),
                "user": pg_cfg.get("user", "postgres"),
                "password": pg_cfg.get("password", "postgres")
            })
        else:
            db_store = StoreSQLite()
        if db_store and hasattr(db_store, "purge_old"):
            try:
                db_store.purge_old(int(load_config(DEFAULT_CONFIG_PATH).get("retention_days", 90)))
            except Exception as e:
                log.warning("Retention purge skipped: %s", e)
    
    mqtt_gateway = None
    mqtt_cfg = cfg.get("mqtt", {})
    if mqtt_cfg.get("enabled", False) and args.action == "poll":
        mqtt_gateway = MQTTGateway(
            host=mqtt_cfg.get("host", "localhost"),
            port=mqtt_cfg.get("port", 1883),
            shelter_id=mqtt_cfg.get("shelter_id", "shelter_01"),
            username=mqtt_cfg.get("username"),
            password=mqtt_cfg.get("password")
        )
    
    conductor = ShelterConductor(
        client=plc_client,
        db=db_store,
        interval=cfg["interval"],
        json_mode=cfg["json"],
        mqtt=mqtt_gateway
    )
    
    args.func(args, conductor)


if __name__ == "__main__":
    main()
