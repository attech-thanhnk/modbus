PLAN.md cung cấp đủ tất cả — register map đầy đủ, scale factors, PoC results, và OQ đã resolved. Đây là reverse-informed forward spec: PoC đã prove feasibility, giờ formalize data contract cho Phase 3.

---

## TS-MODBUS-002: Register Read/Write Data Contract with Scale & Validation

**As the** Modbus Register Data Contract Layer  
**I want to** load register definitions from CSV, apply scale factors on read, validate range and access-type on write, and enforce read-only protection for sensor registers (addr 0–84)  
**So that** S7-1200 always receives scaled, valid data and write attempts to invalid address ranges or out-of-bound values are rejected with a logged Modbus Exception — zero silent data corruption

---

### Metadata

| Field | Value |
|---|---|
| Epic | PLC Communication Layer |
| Feature | Register Data Contract |
| Priority | P1 — depends on TS-MODBUS-001 connection lifecycle |
| Depends on | TS-MODBUS-001 (server phải running trước) |
| Resource Budget | CPU ≤ 1% overhead vs baseline, RAM +≤ 2MB cho register map in-memory |
| Tooling | pymodbus 3.13.0, pandas (CSV load), pytest, `bang thanh ghi modbus tcpip 11112024.csv` |

---

### INVEST Self-check

| Tiêu chí | ✅/⚠️ | Ghi chú |
|---|---|---|
| Independent | ✅ | Test với mock pymodbus context, không cần S7-1200 thật |
| Negotiable | ✅ | Scale logic và CSV schema chưa lock — có thể dùng YAML thay CSV |
| Valuable | ✅ | Ngăn silent data corruption đo được: 0 invalid write nào pass validation |
| Estimable | ✅ | ~6h — CSV parser + validation layer + pytest coverage |
| Small | ⚠️ | Borderline — nếu CSV schema phức tạp, tách CSV Loader thành SPIKE-MODBUS-001 |
| Testable | ✅ | pytest với fixture mock register context, không cần hardware |

---

### AC Lớp 1 — Functional

**AC-F1: Register map loaded từ CSV vào memory**
- **Given** file `bang thanh ghi modbus tcpip 11112024.csv` tồn tại, đúng schema (addr, name, scale, access, min, max, type)
- **When** server khởi động
- **Then** toàn bộ 136 register definitions được load vào `RegisterMap` dict, key là addr (0–135)
- **And** server log số lượng registers loaded: `"Loaded 136 register definitions (sensor=85, control=35, threshold=16)"`

**AC-F2: Scale factor áp dụng đúng khi S7-1200 đọc sensor**
- **Given** register addr 0 (CB độ ẩm) đang chứa raw value `256` (tương đương 25.6%)
- **When** S7-1200 gửi Read Holding Registers FC=0x03, addr=0, count=1
- **Then** server trả về raw value `256` — **scale KHÔNG áp dụng tại lớp Modbus**
- **And** scale factor được expose qua internal API `get_scaled(addr)` → `25.6` cho application layer đọc (ghi log, REST API, v.v.)

> **Note:** Modbus protocol trả về raw uint16 — scale chỉ áp dụng tại application layer, không can thiệp vào Modbus response. AC này clarify ranh giới đó.

**AC-F3: Write validation — range check trước khi apply**
- **Given** register addr 85 (DK cửa chớp lật 1), valid range 0–100
- **When** S7-1200 gửi Write Single Register FC=0x06, addr=85, value=`150` (vượt max)
- **Then** server reject, trả về Modbus Exception Response code `0x03` (Illegal Data Value)
- **And** log: `"WRITE REJECTED addr=85 value=150 reason=out_of_range max=100"`

**AC-F4: Write validation — boolean register chỉ nhận 0 hoặc 1**
- **Given** register addr 104 (DK bơm 1), type=bool
- **When** S7-1200 gửi Write Single Register, value=`2`
- **Then** server reject, Modbus Exception `0x03`
- **And** log ghi rõ `"reason=invalid_bool_value"`

**AC-F5: Read-only enforcement cho sensor registers**
- **Given** register addr 0–84 (sensor zone), access=read-only
- **When** S7-1200 gửi Write Single Register FC=0x06, addr=50 (bất kỳ sensor addr)
- **Then** server reject, trả về Modbus Exception Response code `0x01` (Illegal Function)
- **And** log: `"WRITE REJECTED addr=50 reason=read_only zone=sensor"`

**AC-F6: Write hợp lệ được apply và readable lại**
- **Given** register addr 91 (DK tần số quạt cấp 1), valid range 0–5000 (50Hz × 100)
- **When** S7-1200 gửi Write Single Register, value=`5000`
- **Then** server apply vào register store, response thành công (FC echo)
- **And** read lại addr 91 trả về `5000` — không có data loss

---

### AC Lớp 2 — Performance

**AC-P1: Validation overhead không tăng response latency đáng kể**
- **Given** server đã load register map (136 entries in-memory dict)
- **When** S7-1200 gửi Write Single Register với value hợp lệ
- **Then** validation lookup + apply hoàn thành trong ≤ 1ms overhead so với baseline không có validation
- **And** instrument: log timestamp tại `validation_start` và `register_write_complete`, delta ≤ 1ms

**AC-P2: CSV load time không delay server startup**
- **Given** CSV file 136 rows, đọc từ local disk
- **When** server khởi động
- **Then** CSV load hoàn thành trong ≤ 200ms
- **And** instrument: log `"RegisterMap loaded in Xms"` tại startup

**AC-P3: Bulk read 136 registers — latency**
- **Given** S7-1200 scan toàn bộ 136 registers (2 chunks: FC=0x03 addr=0 count=125, sau đó addr=125 count=11)
- **When** cả 2 requests được gửi liên tiếp
- **Then** tổng thời gian 2 responses ≤ 50ms (LAN)
- **And** instrument: Wireshark capture timestamp delta từ request 1 đến response 2

---

### AC Lớp 3 — Robustness

**AC-R1: CSV file missing — server vẫn start với fallback**
- **Given** file CSV không tồn tại tại path cấu hình
- **When** server khởi động
- **Then** server log warning `"Register map CSV not found, using default 136-register flat map (no validation)"`, tiếp tục start với fallback (accept mọi write, không validate range)
- **And** không crash, không unhandled exception — server degraded nhưng functional

**AC-R2: CSV schema sai (cột thiếu) — fail fast với message rõ**
- **Given** CSV tồn tại nhưng thiếu cột `scale` hoặc `access`
- **When** server khởi động và parse CSV
- **Then** server log error `"CSV schema error: missing column 'scale'"`, exit với code `1`
- **And** không start server với register map incomplete — tránh silent misconfiguration

**AC-R3: Write storm — nhiều write requests liên tiếp không corrupt register state**
- **Given** server running, register map loaded
- **When** inject 100 Write Single Register requests liên tiếp trong 1 giây (simulate bằng pymodbus client loop), mix valid và invalid values
- **Then** sau khi storm kết thúc: valid writes được apply đúng, invalid writes bị reject, không có register nào chứa giá trị từ invalid write
- **And** không có race condition trên register store — đọc lại toàn bộ 136 registers, giá trị consistent

**AC-R4: Addr ngoài range 0–135 — reject gracefully**
- **Given** server running
- **When** S7-1200 gửi Read hoặc Write tới addr `200` (ngoài map)
- **Then** Modbus Exception `0x02` (Illegal Data Address) được trả về
- **And** log `"REQUEST REJECTED addr=200 reason=addr_out_of_range"`, không có KeyError exception trong server log

---

### Open Questions

| # | Câu hỏi | Ảnh hưởng |
|---|---|---|
| OQ-1 | CSV schema chính xác — tên cột hiện tại trong file `bang thanh ghi...csv`? | AC-R2, parser implementation |
| OQ-2 | Scale áp dụng tại Modbus layer hay application layer? (AC-F2 đề xuất application layer) | Cần confirm với S7-1200 program — PLC đang expect raw hay scaled? |
| OQ-3 | Frequency control (addr 91–103): max là 5000 (50Hz) hay có thể cao hơn? | Range validation AC-F3 |
| OQ-4 | Khi server restart, registers reset về 0 — có register nào cần default ≠ 0 không? | Startup initialization logic |

---

### Technical Notes

- **Scale boundary**: Modbus protocol là uint16, S7-1200 nhận raw value và tự scale trong PLC program (TIA Portal). Python server KHÔNG scale Modbus response. `get_scaled()` chỉ dùng cho application layer (logging, REST, dashboard).
- **Validation hook**: pymodbus 3.x cho phép custom `DataBlock` — override `validate()` và `setValues()` để inject validation logic mà không modify core server.
- **Register map in-memory**: `dict[int, RegisterDef]` với `RegisterDef` dataclass chứa `(name, scale, access, min_val, max_val, type)` — O(1) lookup per request.
- **Exception codes dùng**: `0x01` Illegal Function (write vào read-only), `0x02` Illegal Data Address (addr out of range), `0x03` Illegal Data Value (range/type violation).
- **Dependency note**: Story này implement trên nền TS-MODBUS-001 — giả định server lifecycle đã stable trước khi merge TS-MODBUS-002.

---

**Hai story TS-MODBUS-001 và TS-MODBUS-002 cover đủ Phase 2 + Phase 3 trong PLAN.md.** OQ-2 (scale boundary) là câu hỏi quan trọng nhất cần confirm với TIA Portal program trước khi implement AC-F2.