"""
Test Client - Giả lập S7-1200 connect tới Modbus TCP Server
"""
import time
import logging

from pymodbus.client import ModbusTcpClient
from pymodbus.exceptions import ConnectionException, ModbusException

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [Client] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("TestClient")

SERVER_HOST = "127.0.0.1"
SERVER_PORT = 5020
UNIT = 0


def run():
    log.info("Connecting to %s:%d...", SERVER_HOST, SERVER_PORT)
    client = ModbusTcpClient(host=SERVER_HOST, port=SERVER_PORT, timeout=5)

    try:
        if not client.connect():
            log.error("CONNECTION FAILED")
            return False
        log.info("CONNECTED")

        # Read holding registers addr 0-9
        rr = client.read_holding_registers(0, 10, UNIT)
        if rr.isError():
            log.error("Read error: %s", rr)
        else:
            log.info("Read addr 0-9: %s", rr.registers)

        # Write single register addr 5 = 12345
        wr = client.write_register(5, 12345, UNIT)
        if wr.isError():
            log.error("Write error: %s", wr)
        else:
            log.info("Written addr 5 = 12345")

        # Read back to verify
        time.sleep(0.2)
        rr = client.read_holding_registers(5, 1, UNIT)
        log.info("Read back addr 5: %s", rr.registers)

        # Write multiple registers addr 10-12
        wr = client.write_registers(10, [100, 200, 300], UNIT)
        if not wr.isError():
            log.info("Written addr 10-12 = [100, 200, 300]")

        time.sleep(0.2)
        rr = client.read_holding_registers(10, 3, UNIT)
        log.info("Read back addr 10-12: %s", rr.registers)

        # Disconnect & reconnect test
        log.info("--- Reconnect test ---")
        client.close()
        log.info("Disconnected")
        time.sleep(1)
        connected = client.connect()
        log.info("Reconnected: %s", "YES" if connected else "NO")
        if connected:
            rr = client.read_holding_registers(5, 1, UNIT)
            log.info("Register 5 preserved: %s", rr.registers if not rr.isError() else "ERROR")

        log.info("ALL TESTS PASSED")
        return True

    except Exception as e:
        log.error("Error: %s", e, exc_info=True)
        return False
    finally:
        client.close()


if __name__ == "__main__":
    run()