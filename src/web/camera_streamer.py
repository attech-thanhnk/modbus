import logging
import threading
import time
from typing import Callable, Optional

import cv2
import numpy as np

logger = logging.getLogger("CameraStreamer")

CameraEventCallback = Callable[[dict, Optional[bytes]], None]

class CameraStreamer:
    """
    A thread-safe singleton IP camera frame grabber.
    Grabs frames in a background thread to serve MJPEG streams efficiently 
    to multiple clients without overloading the camera.
    """
    def __init__(
        self,
        rtsp_url: str = "",
        camera_id: str = "cam01",
        camera_name: str = "CAM01",
        event_callback: CameraEventCallback | None = None,
        motion_enabled: bool = True,
    ):
        self.rtsp_url = rtsp_url
        self.camera_id = camera_id
        self.camera_name = camera_name
        self.event_callback = event_callback
        self.motion_enabled = bool(motion_enabled and rtsp_url)
        self.running = False
        self.thread = None
        self.frame_lock = threading.Lock()
        self._motion_lock = threading.Lock()

        # Create a professional black "Camera Offline" fallback frame
        self.offline_bytes = self._create_offline_frame()
        self.latest_frame = self.offline_bytes
        self.is_connected = False
        
        # Track when the stream was last requested by a web client
        self.last_accessed_time = 0.0

        # Motion analysis state
        self._motion_detector = cv2.createBackgroundSubtractorMOG2(
            history=120,
            varThreshold=36,
            detectShadows=False,
        ) if self.motion_enabled else None
        self._motion_warmup_frames = 30
        self._motion_frame_count = 0
        self._motion_cooldown_seconds = 20.0
        self._motion_min_area = 3500
        self._last_motion_at = 0.0
        self._last_motion_score = 0.0
        self._last_motion_text = ""
        self._last_motion_snapshot: bytes | None = None
        self._last_motion_ts = None

    def _create_offline_frame(self) -> bytes:
        """Create a 640x480 black JPG frame with the camera name and offline text."""
        try:
            frame = np.zeros((480, 640, 3), dtype=np.uint8)
            # Add subtle dark-gray border grid for high-end feel
            cv2.rectangle(frame, (10, 10), (630, 470), (40, 40, 40), 1)
            
            # Draw camera name
            cv2.putText(
                frame, 
                self.camera_name.upper(), 
                (30, 50), 
                cv2.FONT_HERSHEY_SIMPLEX, 
                0.6, 
                (120, 120, 120), 
                1, 
                cv2.LINE_AA
            )
            
            # Render 'CAMERA OFFLINE' in bright red
            cv2.putText(
                frame, 
                "CAMERA OFFLINE", 
                (140, 240), 
                cv2.FONT_HERSHEY_SIMPLEX, 
                1.0, 
                (50, 50, 220), # Bright red/orange in BGR
                2, 
                cv2.LINE_AA
            )
            # Render connection warning
            cv2.putText(
                frame, 
                "Retrying connection automatically...", 
                (170, 280), 
                cv2.FONT_HERSHEY_SIMPLEX, 
                0.5, 
                (120, 120, 120), 
                1, 
                cv2.LINE_AA
            )
            _, jpeg = cv2.imencode('.jpg', frame)
            return jpeg.tobytes()
        except Exception as e:
            logger.error(f"Error generating fallback frame for {self.camera_id}: {e}")
            return b""

    def start(self):
        """Start the background frame acquisition thread."""
        if not self.rtsp_url:
            logger.warning("No RTSP URL configured. Camera stream will remain offline.")
            return

        if self.running:
            return

        self.running = True
        self.thread = threading.Thread(target=self._capture_loop, name="CameraCaptureThread", daemon=True)
        self.thread.start()
        logger.info("Camera Streamer background thread started.")

    def stop(self):
        """Stop the background thread."""
        self.running = False
        if self.thread:
            self.thread.join(timeout=2.0)
            logger.info("Camera Streamer background thread stopped.")

    def trigger_reconnect(self):
        """Reset connection flag to trigger reconnection in capture loop."""
        self.is_connected = False

    def _capture_loop(self):
        """Continuous frame grabbing loop running in background thread with smart throttling."""
        cap = None
        last_processed_time = 0.0
        last_motion_analyzed_time = 0.0
        
        while self.running:
            now = time.time()
            has_viewers = (now - self.last_accessed_time) <= 10.0

            # Check if there are active viewers or if motion analysis is enabled
            if not self.motion_enabled and not has_viewers:
                if cap is not None:
                    cap.release()
                    cap = None
                    self.is_connected = False
                    logger.info(f"No active viewers for 10s. Disconnected RTSP stream for {self.camera_id} to save CPU & Bandwidth.")
                time.sleep(1.0)
                continue

            if not self.is_connected:
                if cap is not None:
                    cap.release()
                
                logger.info(f"Connecting to IP Camera stream: {self.rtsp_url} ...")
                import os
                os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp|fflags;nobuffer|flags;low_delay"
                cap = cv2.VideoCapture(self.rtsp_url, cv2.CAP_FFMPEG)
                
                # Check if camera opened successfully
                if cap.isOpened():
                    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                    logger.info(f"Successfully connected to IP Camera RTSP stream for {self.camera_id}!")
                    self.is_connected = True
                    last_processed_time = 0.0
                    last_motion_analyzed_time = 0.0
                else:
                    logger.warning(f"Failed to connect to RTSP stream for {self.camera_id}. Retrying in 5 seconds...")
                    with self.frame_lock:
                        self.latest_frame = self.offline_bytes
                    time.sleep(5.0)
                    continue

            # Read frame from camera (must do as fast as possible to prevent buffer lag)
            success, frame = cap.read()
            if not success:
                logger.warning(f"Failed to grab video frame for {self.camera_id}. Reconnecting...")
                self.is_connected = False
                with self.frame_lock:
                    self.latest_frame = self.offline_bytes
                time.sleep(2.0)
                continue

            # Throttling decision:
            # 1. We process frames for display (resize & encode) only if there are active viewers
            #    and at most 10 FPS (every 100ms) to save massive CPU
            should_process_display = has_viewers and (now - last_processed_time >= 0.1)

            # 2. We analyze motion only if enabled and at most 5 FPS (every 200ms)
            should_analyze_motion = self.motion_enabled and (now - last_motion_analyzed_time >= 0.2)

            if not should_process_display and not should_analyze_motion:
                # Discard frame quickly to avoid thread lock, but continue reading immediately
                time.sleep(0.001)
                continue

            try:
                # Resize only if we need it for display or motion analysis
                frame_resized = cv2.resize(frame, (640, 480))

                motion_score = 0.0
                motion_active = False

                if should_analyze_motion:
                    last_motion_analyzed_time = now
                    if self._motion_detector is not None:
                        motion_score = self._analyze_motion(frame_resized)
                        motion_active = motion_score >= self._motion_min_area
                        if motion_active:
                            self._draw_motion_overlay(frame_resized, motion_score)
                            self._maybe_emit_motion_event(frame_resized, motion_score)

                # Process display (JPEG encoding) only when there's an active viewer
                if should_process_display:
                    last_processed_time = now
                    
                    status = self.get_motion_status()
                    if status.get("active"):
                        # Re-draw overlay on the current frame for HMI visual feedback
                        self._draw_motion_overlay(frame_resized, self._last_motion_score)

                    # Overlay dynamic timestamp in BGR
                    timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
                    cv2.putText(
                        frame_resized, 
                        timestamp, 
                        (15, 30), 
                        cv2.FONT_HERSHEY_SIMPLEX, 
                        0.5, 
                        (0, 255, 255), # Yellow
                        1, 
                        cv2.LINE_AA
                    )
                    
                    # Encode to JPEG
                    _, jpeg = cv2.imencode('.jpg', frame_resized, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
                    frame_bytes = jpeg.tobytes()

                    with self.frame_lock:
                        self.latest_frame = frame_bytes
                    if motion_active:
                        with self._motion_lock:
                            self._last_motion_snapshot = frame_bytes

            except Exception as e:
                logger.error(f"Error processing camera {self.camera_id} frame: {e}")
                time.sleep(0.1)

            # Yield control execution
            time.sleep(0.001)

        if cap is not None:
            cap.release()

    def get_latest_frame(self) -> bytes:
        """Retrieve the absolute latest frame bytes (JPG format). Thread-safe."""
        self.last_accessed_time = time.time()
        with self.frame_lock:
            return self.latest_frame

    def get_motion_status(self) -> dict:
        with self._motion_lock:
            return {
                "enabled": self.motion_enabled,
                "active": bool(self._last_motion_at and (time.time() - self._last_motion_at) < self._motion_cooldown_seconds),
                "last_detected": self._last_motion_ts,
                "last_score": round(self._last_motion_score, 1),
                "last_text": self._last_motion_text,
            }

    def _analyze_motion(self, frame: np.ndarray) -> float:
        self._motion_frame_count += 1
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        blur = cv2.GaussianBlur(gray, (21, 21), 0)
        mask = self._motion_detector.apply(blur)
        mask = cv2.medianBlur(mask, 5)
        mask = cv2.threshold(mask, 200, 255, cv2.THRESH_BINARY)[1]
        mask = cv2.dilate(mask, None, iterations=2)

        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        max_area = 0.0
        for contour in contours:
            area = cv2.contourArea(contour)
            if area > max_area:
                max_area = float(area)

        if self._motion_frame_count <= self._motion_warmup_frames:
            return 0.0
        return max_area

    def _draw_motion_overlay(self, frame: np.ndarray, motion_score: float) -> None:
        label = f"MOTION {motion_score:.0f}"
        cv2.rectangle(frame, (12, 12), (190, 44), (0, 0, 0), -1)
        cv2.rectangle(frame, (12, 12), (190, 44), (0, 255, 255), 1)
        cv2.putText(
            frame,
            label,
            (20, 35),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (0, 255, 255),
            1,
            cv2.LINE_AA,
        )

    def _maybe_emit_motion_event(self, frame: np.ndarray, motion_score: float) -> None:
        now = time.time()
        if now - self._last_motion_at < self._motion_cooldown_seconds:
            return

        self._last_motion_at = now
        self._last_motion_score = motion_score
        self._last_motion_ts = time.strftime("%Y-%m-%d %H:%M:%S")
        self._last_motion_text = (
            "🚨 <b>CẢNH BÁO PHÁT HIỆN CHUYỂN ĐỘNG</b> 🚨\n\n"
            f"📍 <b>Vị trí:</b> {self.camera_name}\n"
            f"📊 <b>Mức độ biến động:</b> <code>{motion_score:.0f}</code>\n"
            f"🕒 <b>Thời gian:</b> {self._last_motion_ts}\n\n"
            "<i>[Hệ thống HMI/SCADA Giám sát Tự động S7-1200]</i>"
        )

        snapshot = self._encode_frame(frame)
        if self.event_callback:
            try:
                self.event_callback(
                    {
                        "camera_id": self.camera_id,
                        "camera_name": self.camera_name,
                        "event_type": "camera_motion",
                        "severity": "Info",
                        "title": f"Phát hiện chuyển động - {self.camera_name}",
                        "message": self._last_motion_text,
                        "motion_score": round(motion_score, 1),
                        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    },
                    snapshot,
                )
            except Exception as e:
                logger.warning("Motion event callback failed for %s: %s", self.camera_id, e)

    def _encode_frame(self, frame: np.ndarray) -> bytes:
        ok, jpeg = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
        return jpeg.tobytes() if ok else b""
