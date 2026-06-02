"""
PLC Client — Core Hardware Driver Layer
Handles pure Modbus TCP connection, socket persistence, error retries, and read/write operations.
"""
import logging
import time
from typing import Optional, Union

from pymodbus.client import ModbusTcpClient
from pymodbus.exceptions import ModbusException, ConnectionException

from .register_map import RegisterMap

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("PLCClient")

UNIT = 0
MAX_READ = 125
REGISTER_COUNT = 136
MAX_RETRIES = 3
RETRY_DELAY = 2
CONNECT_TIMEOUT = 3


class PLCClient:
    """Core hardware driver for communicating with S7-1200 Modbus TCP server."""

    def __init__(self, host: str, port: int, register_map: RegisterMap):
        self.host = host
        self.port = port
        self.rmap = register_map
        self.client = ModbusTcpClient(host=host, port=port, timeout=CONNECT_TIMEOUT)
        self._consecutive_failures = 0

    def connect(self) -> bool:
        """Open Modbus TCP socket connection."""
        if self.is_connected():
            return True
        ok = self.client.connect()
        if ok:
            log.info("Connected to PLC at %s:%d", self.host, self.port)
            self._consecutive_failures = 0
        else:
            log.error("Failed to connect to PLC at %s:%d", self.host, self.port)
        return ok

    def close(self):
        """Close Modbus TCP connection."""
        self.client.close()
        log.info("Closed connection to PLC at %s:%d", self.host, self.port)

    def is_connected(self) -> bool:
        """Check if socket connection is alive."""
        return self.client.is_socket_open()

    def ensure_connected(self) -> bool:
        """Verify socket is open, auto-reconnect with retry backoff if dead."""
        if self.is_connected():
            return True
        log.warning("PLC Connection lost or not open. Attempting to reconnect...")
        return self._connect_with_retry()

    def _connect_with_retry(self) -> bool:
        """Attempt connection with exponential retry delay."""
        delay = RETRY_DELAY
        for attempt in range(1, MAX_RETRIES + 1):
            if self.connect():
                log.info("Successfully reconnected to PLC after %d attempt(s)", attempt)
                return True
            if attempt < MAX_RETRIES:
                log.warning("Reconnect attempt %d/%d failed. Retrying in %ds...",
                            attempt, MAX_RETRIES, delay)
                time.sleep(delay)
                delay *= 2
        log.error("All %d reconnect attempts to PLC failed.", MAX_RETRIES)
        return False

    def read_zone(self, addr: int, count: int) -> Optional[list[int]]:
        """Read a contiguous range of registers. Automatically handles Modbus chunking (>125)."""
        all_vals = []
        remaining = count
        offset = 0
        while remaining > 0:
            chunk = min(remaining, MAX_READ)
            try:
                rr = self.client.read_holding_registers(
                    addr + offset, count=chunk, device_id=UNIT)
                if rr.isError():
                    log.error("Modbus read exception at address %d (chunk size %d): %s",
                              addr + offset, chunk, rr)
                    self.close()
                    return None
                all_vals.extend(rr.registers)
                offset += chunk
                remaining -= chunk
            except (ModbusException, ConnectionException, OSError) as e:
                log.error("Modbus communication error during read at address %d: %s",
                          addr + offset, e)
                self.close()
                return None
        return all_vals

    def read_all(self) -> Optional[dict[int, dict]]:
        """Read all 136 registers, return a dict mapped with raw + scaled values."""
        if not self.ensure_connected():
            return None

        raw = self.read_zone(0, REGISTER_COUNT)
        if raw is None:
            self._consecutive_failures += 1
            if self._consecutive_failures >= 3:
                log.warning("Too many consecutive read failures (%d). Forcing socket reconnect...", self._consecutive_failures)
                self.close()  # Force close so the next ensure_connected() will reconnect
            return None

        self._consecutive_failures = 0

        result = {}
        for addr, val in enumerate(raw):
            reg = self.rmap.get(addr)
            scaled = self.rmap.get_scaled(addr, val) if reg else float(val)
            result[addr] = {
                "raw": val,
                "scaled": scaled,
                "name": reg.name if reg else f"reg_{addr}",
                "tag": reg.tag if reg else "",
            }
        return result

    def write_register(self, addr: int, value: int) -> tuple[bool, Optional[str]]:
        """Write single register. Includes strict contract validation and connection safety.

        Returns a tuple: (success: bool, error_reason: Optional[str])
        """
        # 1. Validate data contract before physical transmit
        reason = self.rmap.validate_write(addr, value)
        if reason:
            log.warning("Write rejected for address %d with value %d: %s", addr, value, reason)
            return False, reason

        # 2. Ensure connection is active
        if not self.ensure_connected():
            return False, "plc_offline"

        # 3. Transmit write instruction
        try:
            wr = self.client.write_register(addr, value, device_id=UNIT)
            if wr.isError():
                log.error("PLC rejected Modbus write at address %d with value %d: %s", addr, value, wr)
                self.close()
                return False, str(wr)
            log.info("Successfully wrote address %d = %d", addr, value)
            return True, None
        except (ModbusException, ConnectionException, OSError) as e:
            log.error("Modbus communication error during write at address %d: %s", addr, e)
            self.close()
            return False, f"network_error: {type(e).__name__}"
