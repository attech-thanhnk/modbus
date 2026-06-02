# Hướng dẫn sử dụng — Modbus TCP Client

## 1. Tổng quan

`src/app.py` là CLI tool đọc/ghi PLC S7-1200 qua Modbus TCP.
Có 3 cách sử dụng: **CLI trực tiếp**, **config file**, **Windows service**.

```
Python Client ──TCP:502──> PLC S7-1200
       │
       ├── stdout (human / JSON)
       ├── logs/poll-YYYY-MM-DD.jsonl
       └── data/modbus.db (SQLite)
```

## 2. CLI Reference

Tất cả subcommand đều có `--json` để output dạng structured (pipe được).

### 2.1 poll — Poll định kỳ

```bash
# Mặc định: poll vô hạn, 5s interval
python src/app.py 192.168.22.195 502 poll

# 10 poll, 2s interval, không SQLite
python src/app.py 192.168.22.195 502 poll --count 10 --interval 2 --no-db

# Dùng config file
python src/app.py --config config\config.yaml poll

# JSON output (mỗi poll = 1 dòng JSON)
python src/app.py 192.168.22.195 502 poll --json
```

Output mỗi poll:
```
Poll at 2026-05-26T17:27:15.321322  (29 non-zero)
  [  0] CB độ ẩm ngoài trời            raw=  581  scaled=    58.1
  [ 76] GS Bơm 1(gs dòng tiêu thụ)     raw= 5926  scaled=   592.6
  [120] ngưỡng thấp độ ẩm khu buồng trộn raw=  500  scaled=    50.0
```

### 2.2 health-check — Kiểm tra kết nối

```bash
# Exit 0 = OK, 1 = lỗi
python src/app.py 192.168.22.195 502 health-check
python src/app.py 192.168.22.195 502 health-check --json
```

Dùng cho: PRTG, Nagios, Zabbix, Windows Task Scheduler, watchdog script.

### 2.3 read — Đọc nhanh

```bash
# Đọc 10 registers từ addr 0
python src/app.py 192.168.22.195 502 read 0 10

# JSON
python src/app.py 192.168.22.195 502 read 0 10 --json
```

### 2.4 write — Ghi đơn

```bash
# Ghi threshold (có validation)
python src/app.py 192.168.22.195 502 write 120 600

# Ghi pump ON
python src/app.py 192.168.22.195 502 write 104 1
```

Validation tự động: read-only → reject, out-of-range → reject, wrong type → reject.

### 2.5 write-batch — Ghi hàng loạt

```bash
# File JSON
echo {"104": 1, "120": 600} > control.json

# Ghi + verify read-back
python src/app.py 192.168.22.195 502 write-batch control.json --confirm

# JSON output
python src/app.py 192.168.22.195 502 write-batch control.json --json
```

### 2.6 history — Lịch sử poll

```bash
# 10 chu kỳ gần nhất
python src/app.py 192.168.22.195 502 history

# Timeseries của 1 register
python src/app.py 192.168.22.195 502 history --addr 0 --limit 100
```

### 2.7 sensor-health — Trạng thái sensor

```bash
# Tất cả sensor
python src/app.py 192.168.22.195 502 sensor-health

# 1 sensor cụ thể
python src/app.py 192.168.22.195 502 sensor-health --addr 0
```

## 3. Tích hợp với phần mềm khác

### 3.1 Dashboard (Grafana, Redmine, Web app)

**Cách 1: Đọc trực tiếp SQLite**

Dashboard đọc thẳng file `data/modbus.db`:

```sql
-- 10 giá trị gần nhất của sensor độ ẩm ngoài trời
SELECT c.timestamp, s.raw_value, s.scaled_value
FROM register_snapshots s
JOIN poll_cycles c ON c.id = s.cycle_id
WHERE s.addr = 0
ORDER BY c.id DESC LIMIT 10;

-- Sensor offline gần đây
SELECT * FROM sensor_health WHERE status = 'offline';

-- Thống kê poll gần nhất
SELECT COUNT(*) as total, AVG(elapsed) as avg_elapsed
FROM poll_cycles
WHERE timestamp > datetime('now', '-1 hour');
```

**Cách 2: Pipe JSON qua HTTP**

```bash
# Poll 1 lần, pipe JSON vào REST API
python src/app.py 192.168.22.195 502 poll --count 1 --json | curl -X POST -d @- http://dashboard.local/api/sensors
```

**Cách 3: Batch export**

```bash
python src/app.py 192.168.22.195 502 history --addr 0 --limit 1000 --json > export.json
```

### 3.2 Ghi dữ liệu vào Database khác

SQLite là trung gian. Có thể ETL sang PostgreSQL/InfluxDB/MongoDB:

```python
# example_etl.py — Đọc SQLite, ghi vào PostgreSQL
import sqlite3
import psycopg2

src = sqlite3.connect("data/modbus.db")
dst = psycopg2.connect("host=... dbname=...")

rows = src.execute("""
    SELECT c.timestamp, s.addr, s.raw_value, s.scaled_value, s.name
    FROM register_snapshots s
    JOIN poll_cycles c ON c.id = s.cycle_id
    WHERE c.timestamp > (SELECT COALESCE(MAX(timestamp), '1970-01-01') FROM dest.snapshots)
""").fetchall()

cur = dst.cursor()
cur.executemany("INSERT INTO dest.snapshots VALUES (%s,%s,%s,%s,%s)", rows)
dst.commit()
```

Hoặc script batch export:

```bash
# Export JSONL → log shipper (Fluentd, Logstash, Filebeat)
tail -f logs/poll-2026-05-26.jsonl | your-log-shipper
```

### 3.3 Tích hợp điều khiển (SCADA, BMS, Web dashboard)

**Scenario: Dashboard ghi control register**

```python
# dashboard_control.py
import subprocess, json

def write_pump(pump_id: int, on: bool):
    addr = 103 + pump_id  # addr 104-106
    cmd = [
        "python", "src/app.py",
        "192.168.22.195", "502", "write",
        str(addr), str(1 if on else 0), "--json",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    return json.loads(result.stdout)

def write_batch(spec: dict):
    # spec = {"104": 1, "120": 600}
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        json.dump(spec, f)
        f.flush()
        cmd = [
            "python", "src/app.py",
            "192.168.22.195", "502", "write-batch",
            f.name, "--confirm", "--json",
        ]
        result = subprocess.run(cmd, capture_output=True, text=True)
    return json.loads(result.stdout)
```

Hoặc gọi trực tiếp Python API:

```python
from src.core.plc_client import PLCClient
from src.core.register_map import RegisterMap

rmap = RegisterMap.from_csv()
client = PLCClient("192.168.22.195", 502, rmap)
client.connect()

# Đọc
data = client.read_all()
print(data[0]["scaled"])  # humidity

# Ghi + verify
ok, reason = client.write_register(104, 1)  # pump 1 ON

client.close()
```

### 3.4 Monitoring & Alert (PRTG, Nagios, Zabbix)

Sử dụng `health-check`:

```
# PRTG: EXE/Script Advanced sensor
C:\Python310\python.exe src\app.py 192.168.22.195 502 health-check --json

# Nagios: check command
define command {
    command_name    check_modbus
    command_line    python $USER1$/src/app.py $HOSTADDRESS$ 502 health-check
}
```

Script monitor nâng cao:

```bash
# monitor_sensors.sh — Kiểm tra sensor offline
OFFLINE=$(python src/app.py 192.168.22.195 502 sensor-health --json | python -c "
import sys, json
data = json.load(sys.stdin)
offline = [s for s in data['sensors'] if s['status'] != 'ok']
print(len(offline))
")
if [ "$OFFLINE" -gt 10 ]; then
    echo "CRITICAL: $OFFLINE sensors offline"
    exit 2
fi
```

### 3.5 Schedule với Windows Task Scheduler

```
Task: Poll PLC mỗi 60 giây
Action: python D:\Projects\modbus\src\app.py 192.168.22.195 502 poll --count 1
Start in: D:\Projects\modbus
```

Hoặc chạy background với `--count 1` trong Task Scheduler trigger by time.

### 3.6 Windows Service (NSSM)

Yêu cầu: [NSSM](https://nssm.cc/download)

```powershell
# Install
.\scripts\setup-service.ps1 install

# Status
.\scripts\setup-service.ps1 status

# Remove
.\scripts\setup-service.ps1 remove
```

Service chạy `src/app.py --config config\config.yaml poll` với:
- Auto-restart khi crash
- Log rotation 10MB
- Working directory đúng

### 3.7 Log shipper (Fluentd, Logstash, Filebeat)

JSONL log format (`logs/poll-YYYY-MM-DD.jsonl`):

```json
{"timestamp": "2026-05-26T17:27:15", "status": "ok", "registers": {"0": {"raw": 581, "name": "..."}, ...}}
```

Filebeat config:

```yaml
filebeat.inputs:
  - type: log
    paths:
      - D:\Projects\modbus\logs\*.jsonl
    json.keys_under_root: true
    json.add_error_key: true
output.elasticsearch:
  hosts: ["localhost:9200"]
  index: "modbus-sensors-%{+yyyy.MM.dd}"
```

## 4. Ví dụ tích hợp hoàn chỉnh

### 4.1 Dashboard real-time với WebSocket

```python
# ws_server.py — Push poll data tới web dashboard qua WebSocket
import asyncio
import json
import websockets
from src.core.plc_client import PLCClient
from src.core.register_map import RegisterMap

clients = set()

async def poll_loop(websocket, path):
    clients.add(websocket)
    try:
        async for _ in websocket:
            pass
    finally:
        clients.remove(websocket)

async def modbus_poller():
    rmap = RegisterMap.from_csv()
    client = PLCClient("192.168.22.195", 502, rmap)
    client.connect()
    while True:
        data = client.read_all()
        if data and clients:
            msg = json.dumps({"event": "poll", "registers": {
                str(k): {"raw": v["raw"], "scaled": v["scaled"], "name": v["name"]}
                for k, v in data.items()
            }})
            websockets.broadcast(clients, msg)
        await asyncio.sleep(5)

async def main():
    async with websockets.serve(poll_loop, "0.0.0.0", 8765):
        await modbus_poller()

asyncio.run(main())
```

### 4.2 Ghi vào InfluxDB cho Grafana

```python
# influx_writer.py
import time
from influxdb_client import InfluxDBClient, Point
from influxdb_client.client.write_api import SYNCHRONOUS
from src.core.plc_client import PLCClient
from src.core.register_map import RegisterMap

influx = InfluxDBClient(url="http://localhost:8086", token="...", org="myorg")
write_api = influx.write_api(write_options=SYNCHRONOUS)

rmap = RegisterMap.from_csv()
client = PLCClient("192.168.22.195", 502, rmap)
client.connect()

while True:
    data = client.read_all()
    if data:
        points = []
        for addr, r in data.items():
            if r["raw"] != 0:
                points.append(
                    Point("sensor")
                    .tag("addr", addr)
                    .tag("name", r["name"])
                    .field("raw", r["raw"])
                    .field("scaled", r["scaled"])
                )
        if points:
            write_api.write(bucket="modbus", record=points)
    time.sleep(5)
```

## 5. File format

### Config YAML

```yaml
# config/config.yaml (tracked)
host: 192.168.22.195
port: 502
interval: 5
register_map: docs/bang-thanh-ghi-modbus-tcpip-11112024.csv
no_db: false
```

```yaml
# config/config.local.yaml (gitignored) — override local
host: 10.0.0.1
```

### Batch write JSON

```json
{
  "104": 1,
  "105": 0,
  "120": 550,
  "121": 600
}
```

### JSONL log

```json
{"timestamp": "2026-05-26T17:27:15", "status": "ok", "registers": {"0": {"raw": 581, "name": "..."}}}
```

## 6. Tóm tắt

| Nhu cầu | Giải pháp |
|---------|-----------|
| Đọc sensor real-time | `poll --count N --interval X` |
| Kiểm tra kết nối | `health-check` (exit code) |
| Ghi điều khiển | `write` hoặc `write-batch --confirm` |
| Lưu lịch sử | SQLite (`data/modbus.db`) |
| Export dữ liệu | `history --addr X --limit N --json` |
| Dashboard | Đọc SQLite hoặc pipe JSON qua WebSocket/HTTP |
| Log shipper | Filebeat + JSONL trong `logs/` |
| Monitoring | `health-check` + `sensor-health` |
| Service | NSSM wrapper (`setup-service.ps1`) |
| Tích hợp Python | Import `PLCClient`, `RegisterMap` trực tiếp |
