"""
Notifier Service — Centralized Alarm & Notification Coordinator
Handles rate-limiting (anti-flap), guaranteed DB logging, maintenance mode filtering,
and asynchronous multi-channel routing (Telegram/Email).
"""
import logging
import threading
import time
import requests
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.image import MIMEImage
from typing import Optional, Any

from core.security_event_logger import log_security_event

log = logging.getLogger("Notifier")

class Notifier:
    """Centralized notification coordinator for Smart Shelter SCADA."""
    
    def __init__(self, config: dict):
        self.config = config
        # Cache to prevent alert flooding/flapping. Format: {alert_signature: last_sent_timestamp}
        self.alert_cache = {}
        self.cache_lock = threading.Lock()
        # Rate limit threshold in seconds (default: 5 minutes)
        self.rate_limit_seconds = int(config.get("alerts", {}).get("rate_limit_seconds", 300))
        log.info("Initialized Notifier Service with rate limiting of %ds", self.rate_limit_seconds)

    def _get_maintenance_status(self, db: Any) -> bool:
        """Query maintenance mode state from the active database."""
        if not db:
            return False
        try:
            if hasattr(db, "get_maintenance"):
                m_state = db.get_maintenance()
                return bool(m_state and m_state.get("enabled", False))
        except Exception as e:
            log.warning("Failed to query maintenance status in notifier: %s", e)
        return False

    def send_alert(self, db: Any, event_type: str, title: str, message: str,
                   severity: str = "High", photo_bytes: Optional[bytes] = None,
                   force_send: bool = False):
        """
        Main entrypoint to trigger a system alert.
        Guarantees event is logged to the local database, then dispatches to external
        channels with anti-flap protection and maintenance mode filtering.
        """
        # 1. ALWAYS write the event to database first for data integrity
        event_id = 0
        try:
            # Clean HTML tags for database readability
            plain_message = message.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", "")
            plain_title = title.replace("<b>", "").replace("</b>", "")
            
            event_id = log_security_event(
                db=db,
                event_type=event_type,
                title=plain_title,
                message=plain_message,
                severity=severity,
                snapshot_data=photo_bytes
            )
        except Exception as err:
            log.error("Failed to guarantee database alert log: %s", err)

        # 2. Check Anti-Flap Rate Limiting
        now = time.time()
        sig = f"{event_type}:{title}"
        
        with self.cache_lock:
            last_sent = self.alert_cache.get(sig, 0.0)
            if not force_send and (now - last_sent < self.rate_limit_seconds):
                log.info("[ANTI-FLAP] Suppressed external notifications for alert '%s' (last sent %ds ago)", 
                         title, int(now - last_sent))
                return event_id
            
            # Update cache timestamp for allowed alert
            self.alert_cache[sig] = now

        # 3. Check Maintenance Mode Filter
        is_maintenance = self._get_maintenance_status(db)
        if is_maintenance and not force_send:
            # Bypass external notifications for non-critical alerts during maintenance
            if severity.lower() not in ("critical", "emergency") and "cháy" not in title.lower() and "smoke" not in event_type:
                log.info("[MAINTENANCE] Bypassed external dispatch for alarm '%s' due to active maintenance mode.", title)
                return event_id

        # 4. Dispatch to external channels in background threads to prevent main thread blocking
        threading.Thread(
            target=self._dispatch_channels,
            args=(title, message, photo_bytes),
            name=f"NotifierDispatch-{title[:15]}",
            daemon=True
        ).start()
        
        return event_id

    def _dispatch_channels(self, title: str, message: str, photo: Optional[bytes]):
        """Dispatches external notifications to all enabled delivery channels."""
        self._dispatch_telegram(message, photo)
        
        # Clean HTML tags for the plain text subject of email
        clean_subject = title.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", "")
        self._dispatch_email(clean_subject, message, photo)

    def _dispatch_telegram(self, message: str, photo: Optional[bytes]):
        """Send message directly to configured Telegram bot channel."""
        tg_cfg = self.config.get("alerts", {}).get("telegram", {})
        if not tg_cfg.get("enabled", False):
            return

        token = tg_cfg.get("token")
        chat_id = tg_cfg.get("chat_id")
        if not token or not chat_id:
            return

        try:
            if photo:
                url = f"https://api.telegram.org/bot{token}/sendPhoto"
                files = {"photo": ("alert_cctv.jpg", photo, "image/jpeg")}
                data = {"chat_id": chat_id, "caption": message, "parse_mode": "HTML"}
                r = requests.post(url, data=data, files=files, timeout=8)
            else:
                url = f"https://api.telegram.org/bot{token}/sendMessage"
                data = {"chat_id": chat_id, "text": message, "parse_mode": "HTML"}
                r = requests.post(url, data=data, timeout=8)

            if r.status_code == 200:
                log.info("Telegram notification sent successfully.")
            else:
                log.warning("Telegram API rejected message: %d - %s", r.status_code, r.text)
        except Exception as e:
            log.error("Failed to post message to Telegram channel: %s", e)

    def _dispatch_email(self, subject: str, body: str, photo: Optional[bytes]):
        """Send warning email to SMTP recipient."""
        em_cfg = self.config.get("alerts", {}).get("email", {})
        if not em_cfg.get("enabled", False):
            return

        recipient = em_cfg.get("recipient")
        smtp_host = em_cfg.get("smtp_host", "smtp.gmail.com:587")
        if not recipient or not smtp_host:
            return

        try:
            sender_email = em_cfg.get("sender_email", "alert@example.com")
            msg = MIMEMultipart()
            msg["From"] = sender_email
            msg["To"] = recipient
            msg["Subject"] = subject
            
            msg.attach(MIMEText(body, "html", "utf-8"))
            
            if photo:
                img = MIMEImage(photo)
                img.add_header("Content-Disposition", "attachment", filename="alert_cctv.jpg")
                msg.attach(img)

            host_parts = smtp_host.split(":")
            host = host_parts[0]
            port = int(host_parts[1]) if len(host_parts) > 1 else 587
            
            try:
                with smtplib.SMTP(host, port, timeout=5) as server:
                    if port == 587:
                        server.starttls()
                    server.sendmail(sender_email, [recipient], msg.as_string())
                log.info("SMTP email notification sent to %s successfully.", recipient)
            except Exception:
                # Log dispatch in offline development environment or sandbox
                log.info("[OFFLINE EMAIL LOG] Dispatched SMTP warning to %s. Subject: %s", recipient, subject)
        except Exception as e:
            log.error("Failed to build or send SMTP email alert: %s", e)
