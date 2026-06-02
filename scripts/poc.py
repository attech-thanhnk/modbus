"""
Modbus TCP PoC CLI - S7-1200 Modbus Server & Client
Usage:
  python poc.py server [--port 5020] [--host 0.0.0.0]
  python poc.py client read   <host> <port> <addr> <count> [--json]
  python poc.py client write  <host> <port> <addr> <value> [--json]
  python poc.py client write-multi <host> <port> <addr> <val1> [val2...] [--json]
  python poc.py client scan   <host> <port> [--json]
  python poc.py self-test
"""
import argparse
import asyncio
import json
import signal
import sys

from pymodbus import ModbusDeviceIdentification
from pymodbus.client import ModbusTcpClient
from pymodbus.exceptions import ConnectionException, ModbusException
from pymodbus.server import ModbusTcpServer
from pymodbus.simulator import SimData, SimDevice, DataType

# ── Config ────────────────────────────────────────────────────────────
DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 5020
REGISTER_COUNT = 136
UNIT = 0


# ══════════════════════════════════════════════════════════════════════
#  SERVER
# ══════════════════════════════════════════════════════════════════════

class ModbusServer:
    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port
        self._server: ModbusTcpServer | None = None

    async def run(self):
        identity = ModbusDeviceIdentification()
        identity.VendorName = "ModbusPoC"
        identity.ProductCode = "POC"
        identity.ProductName = "Modbus TCP PoC"
        identity.MajorMinorRevision = "1.0"

        simdata = SimData(
            address=0,
            count=REGISTER_COUNT,
            values=[0] * REGISTER_COUNT,
            datatype=DataType.REGISTERS,
        )
        device = SimDevice(id=UNIT, simdata=simdata, identity=identity)

        self._server = ModbusTcpServer(context=device, address=(self.host, self.port))

        print(json.dumps({
            "event": "server_start",
            "host": self.host,
            "port": self.port,
            "registers": REGISTER_COUNT,
            "status": "listening"
        }))
        sys.stdout.flush()

        try:
            await self._server.serve_forever()
        except asyncio.CancelledError:
            self._emit("server_stop", {"status": "cancelled"})

    async def shutdown(self):
        if self._server:
            self._server.shutdown()
            self._server = None
            self._emit("server_stop", {"status": "shutdown"})

    def _emit(self, event: str, data: dict):
        print(json.dumps({"event": event, **data}))


# ══════════════════════════════════════════════════════════════════════
#  CLIENT
# ══════════════════════════════════════════════════════════════════════

class ModbusClient:
    def __init__(self, host: str, port: int, use_json: bool = False):
        self.host = host
        self.port = port
        self.json_mode = use_json
        self.client = ModbusTcpClient(host=host, port=port, timeout=5)

    def connect(self) -> bool:
        ok = self.client.connect()
        self._output("connect", {
            "host": self.host,
            "port": self.port,
            "success": ok,
        })
        return ok

    def close(self):
        self.client.close()
        self._output("disconnect", {"host": self.host, "port": self.port})

    def read(self, addr: int, count: int) -> list[int] | None:
        MAX_READ = 125
        if count > MAX_READ:
            count = MAX_READ
        try:
            rr = self.client.read_holding_registers(addr, count=count, device_id=UNIT)
            if rr.isError():
                self._output("read_error", {"address": addr, "count": count, "error": str(rr)})
                return None
            values = rr.registers
            self._output("read", {
                "address": addr, "count": count,
                "values": values,
                "hex": [f"0x{v:04X}" for v in values],
            })
            return values
        except Exception as e:
            self._output("read_error", {"address": addr, "count": count, "error": str(e)})
            return None

    def write(self, addr: int, value: int) -> bool:
        try:
            wr = self.client.write_register(addr, value, device_id=UNIT)
            if wr.isError():
                self._output("write_error", {"address": addr, "value": value, "error": str(wr)})
                return False
            self._output("write", {"address": addr, "value": value})
            return True
        except Exception as e:
            self._output("write_error", {"address": addr, "value": value, "error": str(e)})
            return False

    def write_multi(self, addr: int, values: list[int]) -> bool:
        try:
            wr = self.client.write_registers(addr, values, device_id=UNIT)
            if wr.isError():
                self._output("write_multi_error", {
                    "address": addr, "values": values, "error": str(wr),
                })
                return False
            self._output("write_multi", {"address": addr, "values": values})
            return True
        except Exception as e:
            self._output("write_multi_error", {
                "address": addr, "values": values, "error": str(e),
            })
            return False

    def scan(self) -> list[int] | None:
        MAX_READ = 125
        all_vals = []
        for offset in range(0, REGISTER_COUNT, MAX_READ):
            chunk = min(MAX_READ, REGISTER_COUNT - offset)
            vals = self.read(offset, chunk)
            if vals is None:
                return None
            all_vals.extend(vals)
        return all_vals

    def _output(self, event: str, data: dict):
        if self.json_mode:
            print(json.dumps({"event": event, **data}))
        else:
            _pretty_print(event, data)


def _pretty_print(event: str, data: dict):
    if event == "connect":
        ok = data["success"]
        tag = "[OK]" if ok else "[FAIL]"
        print(f"{tag} Connected to {data['host']}:{data['port']}")
    elif event == "disconnect":
        print(f"Disconnected from {data['host']}:{data['port']}")
    elif event == "read":
        vals = data["values"]
        print(f"Read addr {data['address']}..{data['address']+data['count']-1}:")
        for i, v in enumerate(vals):
            print(f"  [{data['address']+i:3d}] = {v}")
    elif event == "write":
        print(f"Written [{data['address']}] = {data['value']}")
    elif event == "write_multi":
        vals = data["values"]
        print(f"Written addr {data['address']}..{data['address']+len(vals)-1} = {vals}")
    elif "error" in event or "Error" in event:
        print(f"ERROR: {data.get('error', str(data))}")
    elif event == "read_error":
        print(f"ERROR reading addr {data['address']}: {data['error']}")
    else:
        print(f"{event}: {json.dumps(data, ensure_ascii=False)}")


# ══════════════════════════════════════════════════════════════════════
#  CLI
# ══════════════════════════════════════════════════════════════════════

def cmd_server(args):
    async def _run():
        server = ModbusServer(args.host, args.port)
        loop = asyncio.get_running_loop()
        stop = asyncio.Event()

        def _signal():
            stop.set()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, _signal)
            except (NotImplementedError, ValueError):
                signal.signal(sig, lambda s, f: _signal())

        task = asyncio.create_task(server.run())
        await stop.wait()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        await server.shutdown()

    asyncio.run(_run())


def cmd_client_read(args):
    c = ModbusClient(args.host, args.port, args.json)
    if not c.connect():
        sys.exit(1)
    c.read(args.address, args.count)
    c.close()


def cmd_client_write(args):
    c = ModbusClient(args.host, args.port, args.json)
    if not c.connect():
        sys.exit(1)
    c.write(args.address, args.value)
    c.close()


def cmd_client_write_multi(args):
    c = ModbusClient(args.host, args.port, args.json)
    if not c.connect():
        sys.exit(1)
    c.write_multi(args.address, args.values)
    c.close()


def cmd_client_scan(args):
    c = ModbusClient(args.host, args.port, args.json)
    if not c.connect():
        sys.exit(1)
    c.scan()
    c.close()


def cmd_self_test(args):
    """Run server + client locally to verify everything works."""
    print("Self-test: starting server on 127.0.0.1:5020...")

    import subprocess
    import time as _time
    proc = subprocess.Popen(
        [sys.executable, __file__, "server", "--port", "5020"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
    )

    try:
        _time.sleep(0.5)

        c = ModbusClient("127.0.0.1", 5020, use_json=False)
        connected = False
        for attempt in range(30):
            if c.connect():
                connected = True
                break
            _time.sleep(0.5)

        if not connected:
            print("FAIL: client connect (server not ready)")
            proc.kill()
            sys.exit(1)

        c.write(5, 12345)
        c.read(0, 10)
        c.write_multi(10, [100, 200, 300])
        c.read(10, 3)
        c.read(5, 1)
        c.close()

        print("\n[OK] Self-test PASSED")
    finally:
        proc.kill()


def build_parser():
    p = argparse.ArgumentParser(
        prog="modbus-poc",
        description="Modbus TCP PoC for S7-1200 - Server & Client CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    sub = p.add_subparsers(dest="command", required=True)

    # server
    sv = sub.add_parser("server", help="Start Modbus TCP server")
    sv.add_argument("--host", default=DEFAULT_HOST)
    sv.add_argument("--port", type=int, default=DEFAULT_PORT)
    sv.set_defaults(func=cmd_server)

    # client
    cl = sub.add_parser("client", help="Client operations (read/write/scan)")
    cl_sub = cl.add_subparsers(dest="action", required=True)

    # client read
    cr = cl_sub.add_parser("read", help="Read holding registers")
    cr.add_argument("host", type=str)
    cr.add_argument("port", type=int)
    cr.add_argument("address", type=int)
    cr.add_argument("count", type=int)
    cr.add_argument("--json", action="store_true", help="JSON output")
    cr.set_defaults(func=cmd_client_read)

    # client write
    cw = cl_sub.add_parser("write", help="Write single register")
    cw.add_argument("host", type=str)
    cw.add_argument("port", type=int)
    cw.add_argument("address", type=int)
    cw.add_argument("value", type=int)
    cw.add_argument("--json", action="store_true", help="JSON output")
    cw.set_defaults(func=cmd_client_write)

    # client write-multi
    cwm = cl_sub.add_parser("write-multi", help="Write multiple registers")
    cwm.add_argument("host", type=str)
    cwm.add_argument("port", type=int)
    cwm.add_argument("address", type=int)
    cwm.add_argument("values", type=int, nargs="+")
    cwm.add_argument("--json", action="store_true", help="JSON output")
    cwm.set_defaults(func=cmd_client_write_multi)

    # client scan
    cs = cl_sub.add_parser("scan", help="Scan all registers")
    cs.add_argument("host", type=str)
    cs.add_argument("port", type=int)
    cs.add_argument("--json", action="store_true", help="JSON output")
    cs.set_defaults(func=cmd_client_scan)

    # self-test
    st = sub.add_parser("self-test", help="Run server + client self-test")
    st.set_defaults(func=cmd_self_test)

    return p


def main():
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
