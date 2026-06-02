# Kế Hoạch Tổng Thể — Modbus TCP cho S7-1200

## 1. Kiến Trúc (Thực tế)

```
┌─────────────────────────────────────────────────────────────────┐
│  Python App (Modbus TCP Client)                                 │
│  ┌───────────────────────────────────────────────────────────┐  │
│  │  Polling Loop                    Application Layer         │  │
│  │  ┌─────────────┐  ┌────────────────────────────────────┐  │  │
│  │  │ Scheduler   │─→│ RegisterMap (from CSV)               │  │  │
│  │  │ (interval)  │  │ - scale factor                       │  │  │
│  │  └─────────────┘  │ - validation rules                   │  │  │
│  │                   │ - access control (read-only)          │  │  │
│  │  ┌─────────────┐  └────────────────────────────────────┘  │  │
│  │  │ Data Logger │─→ logs/, DB                              │  │  │
│  │  └─────────────┘                                          │  │
│  │                                                           │  │
│  │  ┌──────────────────────────────────────────────────────┐ │  │
│  │  │ pymodbus ModbusTcpClient  (Modbus Protocol Layer)    │ │  │
│  │  │ - FC 03: Read Holding Registers                      │ │  │
│  │  │ - FC 06: Write Single Register                       │ │  │
│  │  │ - FC 16: Write Multiple Registers                    │ │  │
│  │  └──────────────────────────────────────────────────────┘ │  │
│  └───────────────────────────────────────────────────────────┘  │
│                             │                                    │
│                       TCP:502│                                    │
└─────────────────────────────┼────────────────────────────────────┘
                              │
                              ▼
              ┌───────────────────────────────┐
              │  S7-1200 (Modbus TCP Server)   │
              │  - MB_SERVER block             │
              │  - 136 holding registers       │
              │  - addr 0-135                  │
              └───────────────────────────────┘
```

> **Ghi chú**: Kiến trúc thực tế NGƯỢC với AC1.md. PLC chạy `MB_SERVER`, Python làm Client.

## 2. Kết Quả PoC

### 2.1 Môi trường thử nghiệm

| Thông số | Giá trị |
|----------|---------|
| Python | 3.10.11 |
| pymodbus | 3.13.0 |
| PLC IP | 192.168.22.195 |
| PLC Port | 502 (Modbus mặc định) |
| Số lượng registers | 136 (addr 0-135) |
| Unit ID | 0 |

### 2.2 Kết quả test loopback (localhost)

| Test case | Kết quả | Ghi chú |
|-----------|---------|---------|
| Server start + listen | ✅ | ModbusTcpServer + SimDevice API |
| Client connect | ✅ | |
| Read holding registers | ✅ | |
| Write single register | ✅ | addr 5 = 9999, read back OK |
| Write multiple registers | ✅ | addr 10-12 = [100,200,300], read back OK |
| Full scan 136 registers | ✅ | 2 chunks (125 + 11) |
| JSON output | ✅ | `--json` flag |
| Human-readable output | ✅ | default mode |
| Self-test loopback | ✅ | server + client integrated |

### 2.3 Kết quả test với PLC thật (192.168.22.195:502)

| Test | Kết quả | Chi tiết |
|------|---------|----------|
| Kết nối TCP | ✅ | Kết nối thành công ngay lập tức |
| Đọc sensor (addr 0-11) | ✅ | 6/12 sensor có dữ liệu |
| Đọc sensor (addr 12-23) | ✅ | 4/12 sensor có dữ liệu |
| Đọc fan status (addr 24-55) | ✅ | All 0 — quạt đang tắt |
| Đọc fan hút (addr 56-75) | ✅ | Tất cả 0 |
| Đọc bơm (addr 76-78) | ✅ | Tất cả 0 |
| Đọc cửa chớp in (addr 79-84) | ✅ | Tất cả 0 |
| Đọc control (addr 85-119) | ✅ | Tất cả 0 — chưa có lệnh điều khiển |
| Đọc threshold (addr 120-135) | ✅ | **Có giá trị cài đặt** |

### 2.4 Dữ liệu snapshot từ PLC thật

Một số giá trị sensor bằng 0 hoặc không có giá trị là do chưa lắp, lắp thiếu.

#### Humidity (addr 0-11) — raw/10
```
[0]  599 = 59.9%   — độ ẩm ngoài trời
[1]    0 =  0.0%   — buồng trộn
[2]  553 = 55.3%   — nhà máy 1
[3]  531 = 53.1%   — nhà máy 2
[4]    0 =  0.0%   — nhà máy 3
[5]  544 = 54.4%   — nhà máy 4
[6-11] 0           — nhà máy 5-10
```

#### Temperature (addr 12-23) — raw/10
```
[12] 241 = 24.1°C  — ngoài trời
[13]   0 =  0.0°C  — buồng trộn
[14] 254 = 25.4°C  — nhà máy 1
[15] 262 = 26.2°C  — nhà máy 2
[16]   0 =  0.0°C  — nhà máy 3
[17] 256 = 25.6°C  — nhà máy 4
[18-23] 0          — nhà máy 5-10
```

#### Threshold (addr 120-135)
```
[120]  500 →  50.0%   ngưỡng thấp độ ẩm buồng trộn
[121]  550 →  55.0%   ngưỡng cao  độ ẩm buồng trộn
[122]  520 →  52.0%   ngưỡng thấp độ ẩm máy con 1
[123]  570 →  57.0%   ngưỡng cao  độ ẩm máy con 1
[124]  520 →  52.0%   ngưỡng thấp độ ẩm máy con 2
[125]  570 →  57.0%   ngưỡng cao  độ ẩm máy con 2
[126]  650 →  65.0%   ngưỡng thấp độ ẩm máy ống
[127]  700 →  70.0%   ngưỡng cao  độ ẩm máy ống
[128]  280 →  28.0°C  ngưỡng thấp nhiệt buồng trộn
[129]  320 →  32.0°C  ngưỡng cao  nhiệt buồng trộn
[130]  280 →  28.0°C  ngưỡng thấp nhiệt máy con 1
[131]  320 →  32.0°C  ngưỡng cao  nhiệt máy con 1
[132]  280 →  28.0°C  ngưỡng thấp nhiệt máy con 2
[133]  320 →  32.0°C  ngưỡng cao  nhiệt máy con 2
[134]  280 →  28.0°C  ngưỡng thấp nhiệt máy ống
[135]  320 →  32.0°C  ngưỡng cao  nhiệt máy ống
```

### 2.5 Script PoC

**File**: `scripts/poc.py`

```bash
python scripts/poc.py client read   <host> <port> <addr> <cnt>  # Read registers
python scripts/poc.py client write  <host> <port> <addr> <val>  # Write single
python scripts/poc.py client write-multi <host> <port> <addr> <v1> [v2..]  # Write multi
python scripts/poc.py client scan   <host> <port>               # Scan all
python scripts/poc.py server [--port 5020]                      # Start test server
python scripts/poc.py self-test                                 # Loopback test
```

## 3. Thông Số Kết Nối

| Tham số | Giá trị |
|---------|---------|
| PLC IP | 192.168.22.195 |
| HMI IP | 192.168.22.198 |
| PLC Port | 502 |
| Protocol | Modbus TCP |
| Unit ID | 0 (broadcast/default) |

## 4. Register Map (136 Holding Registers)

### 4.1 Sensor — Giám sát (addr 0-84, Read-Only)

| Addr | Số lượng | Tên | Scale | Ý nghĩa |
|------|----------|-----|-------|---------|
| 0-11 | 12 | CB độ ẩm ngoài trời & trong nhà máy 1-10 | raw/10 | Độ ẩm thực tế (%) |
| 12-23 | 12 | CB nhiệt độ ngoài trời & trong nhà máy 1-10 | raw/10 | Nhiệt độ thực tế (°C) |
| 24-55 | 32 | GS quạt cấp 1-8 (tốc độ, dòng, áp, công suất) | TS: raw/100, còn lại: raw/10 | Trạng thái quạt cấp |
| 56-75 | 20 | GS quạt hút 1-5 (tốc độ, dòng, áp, công suất) | TS: raw/100, còn lại: raw/10 | Trạng thái quạt hút |
| 76-78 | 3 | GS dòng tiêu thụ bơm 1-3 | raw/10 | |
| 79-84 | 6 | GS cửa chớp lật (in) 1-6 | raw/10 | Phản hồi vị trí cửa |

### 4.2 Control — Điều khiển (addr 85-119, Read/Write)

| Addr | Số lượng | Tên | Range | Kiểu |
|------|----------|-----|-------|------|
| 85-90 | 6 | DK cửa chớp lật (out) 1-6 | 0-100 | uint16 |
| 91-98 | 8 | DK tần số quạt cấp 1-8 | 0-5000 (×100) | uint16 |
| 99-103 | 5 | DK tần số quạt hút 1-5 | 0-5000 (×100) | uint16 |
| 104-106 | 3 | DK bơm 1-3 | 0 hoặc 1 | bool |
| 107-114 | 8 | on/off quạt cấp 1-8 | 0 hoặc 1 | bool |
| 115-119 | 5 | on/off quạt hút 1-5 | 0 hoặc 1 | bool |

### 4.3 Threshold — Ngưỡng cài đặt (addr 120-135, Read/Write)

| Addr | Số lượng | Tên | Scale |
|------|----------|-----|-------|
| 120-121 | 2 | Ngưỡng độ ẩm buồng trộn (thấp/cao) | raw/10 |
| 122-123 | 2 | Ngưỡng độ ẩm máy con 1 (thấp/cao) | raw/10 |
| 124-125 | 2 | Ngưỡng độ ẩm máy con 2 (thấp/cao) | raw/10 |
| 126-127 | 2 | Ngưỡng độ ẩm máy ống (thấp/cao) | raw/10 |
| 128-129 | 2 | Ngưỡng nhiệt buồng trộn (thấp/cao) | raw/10 |
| 130-131 | 2 | Ngưỡng nhiệt máy con 1 (thấp/cao) | raw/10 |
| 132-133 | 2 | Ngưỡng nhiệt máy con 2 (thấp/cao) | raw/10 |
| 134-135 | 2 | Ngưỡng nhiệt máy ống (thấp/cao) | raw/10 |

### 4.4 Tổng hợp

| Dải | Loại | Quyền | Số lượng |
|-----|------|-------|----------|
| 0-84 | Sensor | Read-only | 85 |
| 85-119 | Điều khiển | Read/Write | 35 |
| 120-135 | Ngưỡng | Read/Write | 16 |
| **Tổng** | | | **136** |

## 5. Trả Lời Open Questions

### OQ-1 (AC1.md): Port — 502 (root) hay custom ≥ 1024?
> PLC thật dùng port **502**.
> - Python Client kết nối tới 192.168.22.195:502 thành công
> - Nếu Python làm Server thì cần port 5020 (tránh conflict)

### OQ-2 (AC1.md): Register map range?
> **136 holding registers, addr 0-135.**
> - Đã verify đọc toàn bộ 136 register từ PLC thật
> - Sensor read-only, control + threshold read/write

### OQ-3 (AC1.md): S7-1200 poll interval?
> **Không áp dụng** — PLC là Server, Python là Client tự quyết định interval.

### OQ-4 (AC1.md): Có cần multi-client?
> **Không** — một Python Client poll một PLC. Mở rộng sau nếu cần.

### OQ-5 (AC1.md): Register state persist qua restart?
> Dữ liệu do PLC giữ. Python chỉ đọc, không persist.

### OQ-1 (TS-MODBUS-002): CSV schema?
> CSV hiện tại có cột: `địa chỉ, tên chức năng, ghi chú`.
> Cần bổ sung cột: `scale, access, min, max, type` để phục vụ validation.

### OQ-2 (TS-MODBUS-002): Scale áp dụng tại Modbus layer hay application layer?
> **Application layer.** Modbus protocol chỉ truyền raw uint16.
> - S7-1200 nhận raw và tự scale trong TIA Portal program
> - Python `get_scaled()` dùng cho logging/REST/dashboard

### OQ-3 (TS-MODBUS-002): Frequency max?
> **5000 = 50.00Hz.** Nếu có biến tần chạy >50Hz (60Hz), cần xác nhận từ vận hành.

### OQ-4 (TS-MODBUS-002): Default value ≠ 0 cho register nào?
> **Chưa phát hiện.** Threshold đã có giá trị từ PLC. Các control register mặc định 0 là an toàn.

## 6. Feature Stories

### STORY-001: Polling Client + Register Data Contract

**Mục tiêu**: Script Python chuyên dụng poll PLC định kỳ, parse register map từ CSV, áp dụng validation.

**AC-F1**: Load register map từ CSV vào `RegisterMap` (136 entries)
**AC-F2**: Đọc tất cả sensor registers, trả về kèm scaled value
**AC-F3**: Range validation trước khi ghi control register
**AC-F4**: Boolean validation cho on/off register
**AC-F5**: Read-only enforcement cho sensor zone (addr 0-84)
**AC-F6**: Write confirm (read back verify)

**Kỹ thuật**:
- `RegisterDef` dataclass: `(name, scale, access, min, max, type)`
- `RegisterMap` : `dict[int, RegisterDef]` — O(1) lookup
- CSV schema mở rộng: `địa chỉ, tên, scale, access, min, max, type`
- Graceful fallback khi CSV missing

### STORY-002: Persistence & Logging ✅

- Lưu poll data vào SQLite ✅
- Log mỗi phiên poll với timestamp ✅
- Detect sensor offline (giá trị 0 kéo dài N phiên) ✅

### STORY-003: Control Interface ✅

- Ghi control registers từ CLI hoặc file config ✅
- Batch write nhiều registers ✅
- Write confirm (read back verify) ✅

### STORY-004: Production Hardening ✅

- Config file (YAML) ✅
- Windows service (NSSM) ✅
- Error handling, reconnect, health check ✅

## 7. Kế Hoạch Phát Triển

### Phase 1 — PoC ✅ (Hoàn thành)
- `scripts/poc.py`: CLI tool read/write/scan
- Kết nối thành công PLC 192.168.22.195:502
- Verify 136 registers, snapshot dữ liệu thực tế

### Phase 2 — Polling Client + Data Contract ✅ (Hoàn thành)
- `scripts/modbus_client.py`: Polling chuyên dụng + CLI
- `scripts/register_map.py`: RegisterMap loader từ CSV
- Validation layer: range, type, read-only
- Scale factor tại application layer
- Graceful fallback, cache age limit
- Write verification trên PLC thật

### Phase 3 — Persistence & Logging ✅ (Hoàn thành)
- `scripts/store.py`: SQLite lưu lịch sử poll
- `poll_cycles` + `register_snapshots` tables
- `sensor_health` tracking (consecutive zeros)
- `history`, `sensor-health` CLI subcommands
- Log poll failure với elapsed time

### Phase 4 — Control Interface ✅ (Hoàn thành)
- `write-batch` subcommand: ghi từ JSON file
- `--confirm` flag: read-back verify sau ghi
- Single write + write-batch đều verified trên PLC thật

### Phase 5 — Production ✅ (Hoàn thành)

- `config/config.yaml`: YAML config file (host, port, interval, register_map, no_db)
- `--config` CLI flag: load settings từ YAML, CLI args ghi đè
- `health-check` subcommand: single poll, exit 0 success / exit 1 failure
- `scripts/setup-service.ps1`: NSSM Windows service wrapper (install/remove/status)
- Auto log rotation, restart on crash
- `config.local.yaml` gitignored — cho phép override config local
- Config YAML
- Service wrapper
- Error handling, reconnect
- Health check

## 8. File Structure

```
D:\Projects\modbus\
├── README.md
├── .gitignore
├── docs/
│   ├── AC1.md                         # Acceptance Criteria (cần update)
│   ├── PLAN.md                        # This file
│   ├── TS-MODBUS-002.md               # Register Data Contract spec
│   └── bang-thanh-ghi-modbus-tcpip-11112024.csv  # Register map
├── scripts/
│   ├── __init__.py
│   ├── poc.py                         # PoC CLI tool
│   ├── modbus_server_poc.py           # (deprecated)
│   └── test_client.py                 # (deprecated)
└── logs/
    └── .gitkeep
```
