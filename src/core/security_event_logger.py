"""
Security Event Logger — Snapshot & Event Registry Layer
Handles camera snapshot storage, security event logging, and automatic file purging.
"""
import os
import time
import logging
from datetime import datetime, timedelta
from typing import Optional

log = logging.getLogger("SecurityEventLogger")

# Snapshot directory definition: data/snapshots/security
DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "data")
SNAPSHOT_DIR = os.path.abspath(os.path.join(DATA_DIR, "snapshots", "security"))

def init_logger():
    """Ensure the security snapshots directory exists."""
    try:
        os.makedirs(SNAPSHOT_DIR, exist_ok=True)
        log.info("Initialized security snapshot directory at: %s", SNAPSHOT_DIR)
    except Exception as e:
        log.error("Failed to initialize security snapshot directory: %s", e)

def log_security_event(db, event_type: str, title: str, message: str,
                       severity: str = "High", snapshot_data: Optional[bytes] = None) -> int:
    """
    Log a security event to database and save its snapshot to disk.
    Auto-purges snapshots older than 90 days.
    """
    init_logger()
    ts = datetime.now()
    timestamp_str = ts.isoformat()
    
    payload = {}
    
    # 1. Save snapshot to disk if provided
    if snapshot_data:
        filename = f"event_{ts.strftime('%Y%m%d_%H%M%S_%f')}.jpg"
        file_path = os.path.join(SNAPSHOT_DIR, filename)
        try:
            with open(file_path, "wb") as f:
                f.write(snapshot_data)
            # Store the relative path from data/ directory
            payload["snapshot_path"] = f"/data/snapshots/security/{filename}"
            log.info("Saved security snapshot to: %s", file_path)
        except Exception as e:
            log.error("Failed to save security snapshot: %s", e)
            payload["snapshot_path"] = None
            payload["error"] = str(e)
            
    # 2. Save event in DB
    event_id = 0
    if db:
        try:
            event_id = db.create_event(
                severity=severity,
                event_type=event_type,
                source="security_logger",
                title=title,
                message=message,
                payload=payload
            )
            log.info("Recorded security event #%d in database", event_id)
        except Exception as e:
            log.error("Failed to create security event in database: %s", e)
            
    # 3. Purge old snapshot files (> 90 days)
    purge_old_snapshots(90)
    
    return event_id

def purge_old_snapshots(retention_days: int = 90):
    """Scan SNAPSHOT_DIR and delete JPG files older than retention_days."""
    if not os.path.isdir(SNAPSHOT_DIR):
        return
        
    cutoff = datetime.now() - timedelta(days=retention_days)
    purged_count = 0
    
    try:
        for filename in os.listdir(SNAPSHOT_DIR):
            if not filename.endswith(".jpg"):
                continue
                
            file_path = os.path.join(SNAPSHOT_DIR, filename)
            try:
                file_time = datetime.fromtimestamp(os.path.getmtime(file_path))
                if file_time < cutoff:
                    os.remove(file_path)
                    purged_count += 1
            except Exception as e:
                log.debug("Skipped purging file %s: %s", filename, e)
                
        if purged_count > 0:
            log.info("Purged %d security snapshot files older than %d days", purged_count, retention_days)
    except Exception as e:
        log.error("Error during security snapshots purge: %s", e)
