"""
MQTT gateway for telemetry publishing and remote control routing.

Control flow:
  Web/API publishes shelter/{id}/control/write with command_id.
  Poll/PLC process executes the write and publishes control/response.
  Web/API listens for the response and updates command/audit state.
"""
import json
import logging
import time
from typing import Callable, Optional

import paho.mqtt.client as mqtt

log = logging.getLogger("MQTTGateway")


class MQTTGateway:
    """Manages MQTT connection, telemetry publishing, and command routing."""

    def __init__(
        self,
        host: str = "localhost",
        port: int = 1883,
        keepalive: int = 60,
        shelter_id: str = "shelter_01",
        username: Optional[str] = None,
        password: Optional[str] = None,
    ):
        self.host = host
        self.port = port
        self.keepalive = keepalive
        self.shelter_id = shelter_id

        self.client = mqtt.Client(client_id=f"shelter_gateway_{shelter_id}_{id(self)}")
        if username and password:
            self.client.username_pw_set(username, password)

        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message

        self._control_callback: Optional[Callable[[int, int], tuple[bool, Optional[str]]]] = None
        self._response_callback: Optional[Callable[[dict], None]] = None
        self._connected = False

    def connect(self) -> bool:
        """Connect to MQTT broker in a background thread."""
        try:
            self.client.connect_async(self.host, self.port, self.keepalive)
            self.client.loop_start()
            log.info("Initialized MQTT connection to broker %s:%d", self.host, self.port)
            return True
        except Exception as e:
            log.error("Failed to start MQTT connection to %s:%d: %s", self.host, self.port, e)
            return False

    def disconnect(self):
        """Stop loop and cleanly disconnect from broker."""
        self.client.loop_stop()
        self.client.disconnect()
        log.info("Disconnected from MQTT broker %s:%d", self.host, self.port)

    def is_connected(self) -> bool:
        return self._connected

    def _on_connect(self, client, userdata, flags, rc, properties=None):
        if rc == 0:
            log.info("Successfully connected to MQTT broker at %s:%d", self.host, self.port)
            self._connected = True
            self._subscribe_to_control()
            self._subscribe_to_response()
        else:
            log.error("MQTT broker connection rejected with return code %d", rc)

    def _on_disconnect(self, client, userdata, rc, properties=None):
        log.warning("Disconnected from MQTT broker (code %d). Auto-reconnecting...", rc)
        self._connected = False

    def _on_message(self, client, userdata, msg):
        topic = msg.topic
        payload_str = msg.payload.decode("utf-8", errors="ignore")
        log.info("Received MQTT message on topic %s: %s", topic, payload_str)

        write_topic = f"shelter/{self.shelter_id}/control/write"
        response_topic = f"shelter/{self.shelter_id}/control/response"

        if topic == response_topic:
            self._route_control_response(payload_str)
            return

        if topic != write_topic:
            return

        if not self._control_callback:
            log.warning("Received control instruction but no callback is registered.")
            return

        try:
            cmd = json.loads(payload_str)
            addr = int(cmd["address"])
            val = int(cmd["value"])
        except (json.JSONDecodeError, KeyError, ValueError, TypeError) as e:
            log.error("Failed to parse remote MQTT control payload: %s (raw: %s)", e, payload_str)
            return

        log.info("Routing remote MQTT write instruction: address [%d] = %d", addr, val)
        try:
            success, reason = self._control_callback(addr, val)
        except Exception as e:
            success, reason = False, str(e)

        self.publish(
            response_topic,
            {
                "command_id": cmd.get("command_id"),
                "address": addr,
                "value": val,
                "success": success,
                "reason": reason,
                "actor": cmd.get("actor"),
                "role": cmd.get("role"),
                "source": cmd.get("source"),
                "timestamp": time.time(),
            },
        )

    def _route_control_response(self, payload_str: str) -> None:
        if not self._response_callback:
            return
        try:
            payload = json.loads(payload_str)
        except json.JSONDecodeError as e:
            log.error("Failed to parse MQTT control response payload: %s (raw: %s)", e, payload_str)
            return
        if isinstance(payload, dict):
            self._response_callback(payload)

    def _subscribe_to_control(self):
        topic = f"shelter/{self.shelter_id}/control/write"
        self.client.subscribe(topic)
        log.info("Subscribed to control topic: %s", topic)

    def _subscribe_to_response(self):
        topic = f"shelter/{self.shelter_id}/control/response"
        self.client.subscribe(topic)
        log.info("Subscribed to control response topic: %s", topic)

    def register_control_callback(self, callback: Callable[[int, int], tuple[bool, Optional[str]]]):
        """Register the method called for remote write requests."""
        self._control_callback = callback

    def register_response_callback(self, callback: Callable[[dict], None]):
        """Register the method called for write command responses."""
        self._response_callback = callback

    def publish(self, topic: str, payload: dict, qos: int = 1, retain: bool = False):
        """Serialize payload to JSON and publish to MQTT topic."""
        try:
            raw = json.dumps(payload, ensure_ascii=False)
            self.client.publish(topic, raw, qos=qos, retain=retain)
        except Exception as e:
            log.error("Failed to publish message to topic %s: %s", topic, e)

    def publish_telemetry(self, data: dict[int, dict]):
        """Publish current register values as telemetry package."""
        topic = f"shelter/{self.shelter_id}/telemetry"
        payload = {
            "shelter_id": self.shelter_id,
            "timestamp": time.time(),
            "registers": {
                str(k): {"raw": v["raw"], "scaled": v["scaled"], "name": v["name"]}
                for k, v in data.items()
            },
        }
        self.publish(topic, payload, qos=0, retain=False)
