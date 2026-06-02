Rõ rồi. Để xác nhận lại architecture trước khi viết:

**S7-1200 = Modbus TCP Client** (bạn đã lập trình) → chủ động connect và poll registers  
**Python app = Modbus TCP Server** → lắng nghe, respond, expose register map

Reliability goal ở đây nghĩa là: Python server phải **luôn sẵn sàng** để S7-1200 kết nối lại bất cứ lúc nào — không drop silent, không zombie connection.

Scope này đủ cho **2 story** — tôi sẽ viết Story 1 (Connection Lifecycle) trước, Story 2 (Register Read/Write) sau. Bắt đầu:

---

## TS-MODBUS-001: Maintain Modbus TCP Server for S7-1200 Connection

**As the** Modbus TCP Server Service  
**I want to** listen on a configured TCP port, accept S7-1200 client connections, detect disconnection within a defined timeout, and reset listener state for immediate reconnect  
**So that** S7-1200 can re-establish a valid Modbus session within ≤ 10s of any TCP drop, with zero data corruption on reconnect

---

### Metadata

| Field | Value |
|---|---|
| Epic | PLC Communication Layer |
| Feature | Modbus TCP Server Lifecycle Management |
| Priority | P0 — blocking cho mọi story khác |
| Resource Budget | CPU ≤ 5% idle poll, RAM ≤ 30MB (pymodbus async), 1 thread/process |
| Tooling | pymodbus ≥ 3.x async server, asyncio, pytest-asyncio, Wireshark/tcpdump |

---

### INVEST Self-check

| Tiêu chí | ✅/⚠️ | Ghi chú |
|---|---|---|
| Independent | ✅ | Mock S7-1200 bằng pymodbus client trong test |
| Negotiable | ✅ | Port, timeout threshold chưa lock — parameterizable |
| Valuable | ✅ | Reconnect time ≤ 10s đo được bằng tcpdump timestamp |
| Estimable | ✅ | ~4–6h, pymodbus async server có example sẵn |
| Small | ✅ | 1 buổi, 1 commit — chỉ connection lifecycle, không include register logic |
| Testable | ✅ | pytest-asyncio mock client + Wireshark validate reconnect timing |

---

### AC Lớp 1 — Functional

**AC-F1: Server starts and accepts S7-1200 connection**
- **Given** server configured với `host=0.0.0.0`, `port=502` (hoặc custom), service chưa có client
- **When** S7-1200 gửi TCP SYN đến port đã cấu hình
- **Then** server accept connection, Modbus session established, sẵn sàng nhận request
- **And** connection state logged với timestamp và client IP

**AC-F2: Server detects TCP disconnection và reset state**
- **Given** S7-1200 đang connected, session active
- **When** TCP connection bị drop (cable pull, PLC restart, network partition)
- **Then** server detect disconnection trong ≤ `TCP_KEEPALIVE_TIMEOUT` giây, đóng socket cũ, reset session state
- **And** listener vẫn active — không cần restart service

**AC-F3: Server accepts reconnection sau khi drop**
- **Given** session cũ đã bị detect là disconnected và cleaned up
- **When** S7-1200 gửi TCP SYN reconnect
- **Then** server accept session mới bình thường, register state được preserve (không reset về 0)
- **And** reconnect event logged với delta time kể từ disconnect

---

### AC Lớp 2 — Performance

**AC-P1: Reconnect window end-to-end**
- **Given** S7-1200 mất kết nối đột ngột (simulate bằng `iptables -I INPUT -p tcp --dport 502 -j DROP`)
- **When** drop xảy ra và S7-1200 retry sau `RECONNECT_INTERVAL` giây
- **Then** server accept session mới trong ≤ 10s kể từ lúc drop được detect
- **And** instrument: timestamp drop detection và timestamp session accept đều logged, delta tính bằng script

**AC-P2: CPU usage khi idle (không có Modbus request)**
- **Given** server running, S7-1200 connected nhưng không poll (simulate bằng mock client silent)
- **When** đo trong window 60 giây
- **Then** CPU usage của process ≤ 5% trên DietPi (single core baseline)
- **And** instrument: `psutil.cpu_percent(interval=1)` log mỗi 5s

**AC-P3: Response latency cho single register read**
- **Given** S7-1200 gửi Read Holding Registers request (Function Code 0x03), 1 register
- **When** request nhận được bởi server
- **Then** response trả về trong ≤ 20ms (LAN, không qua internet)
- **And** instrument: Wireshark capture timestamp delta giữa request frame và response frame

---

### AC Lớp 3 — Robustness

**AC-R1: Zombie connection không block reconnect**
- **Given** S7-1200 mất điện đột ngột (không gửi TCP FIN/RST), TCP session phía server ở trạng thái ESTABLISHED nhưng thực tế đã chết
- **When** S7-1200 khởi động lại và gửi SYN với port mới
- **Then** server detect zombie connection qua `SO_KEEPALIVE` hoặc application-level heartbeat, close socket cũ, accept connection mới
- **And** không có port leak, không có thread/coroutine zombie tồn tại sau cleanup

**AC-R2: Server không crash khi nhận malformed Modbus frame**
- **Given** server đang running với S7-1200 connected
- **When** inject malformed frame (sai Function Code, PDU length không khớp header) — simulate bằng raw socket script
- **Then** server log error với frame hex dump, trả về Modbus Exception Response (code 0x01 hoặc 0x02), tiếp tục serving
- **And** session không bị drop, không có unhandled exception propagate lên main loop

**AC-R3: Graceful shutdown không corrupt register state**
- **Given** server đang serving S7-1200, registers có giá trị đang được cập nhật
- **When** SIGTERM được gửi đến process
- **Then** server hoàn thành response đang xử lý (nếu có), dump register snapshot ra file `registers_snapshot.json`, đóng socket sạch
- **And** không có `Exception ignored` trong stderr, exit code = 0

---

### Open Questions

| # | Câu hỏi | Ảnh hưởng đến |
|---|---|---|
| OQ-1 | Port có dùng 502 (cần root) hay custom port ≥ 1024? | Deployment config, systemd service user |
| OQ-2 | Register map: holding registers range nào? Bao nhiêu registers? | TS-MODBUS-002 (Read/Write logic) |
| OQ-3 | S7-1200 poll interval là bao nhiêu giây? | TCP_KEEPALIVE timeout phải nhỏ hơn poll interval |
| OQ-4 | Có cần multi-client (nhiều S7-1200 connect cùng lúc) không? | Architecture thay đổi đáng kể nếu có |
| OQ-5 | Register state persist qua restart hay reset về default? | AC-F3 và AC-R3 |

---

### Technical Notes

- **Library**: pymodbus ≥ 3.x với `StartAsyncTcpServer` — async architecture tránh blocking I/O
- **TCP Keepalive**: Set `SO_KEEPALIVE` + `TCP_KEEPIDLE=5`, `TCP_KEEPINTVL=2`, `TCP_KEEPCNT=3` để detect zombie connection trong ~11s
- **Role clarification**: S7-1200 là Modbus TCP Client (initiates), Python là Server (listens) — đây là chiều ngược với USMC Node-RED pattern đã design, cần verify không conflict với kiến trúc hiện tại
- **Port 502**: Cần `sudo` hoặc `setcap cap_net_bind_service=+ep python3` — recommend dùng port 5020 cho dev, 502 cho production với systemd service chạy dưới non-root với capability

---

**Bạn review AC trên — đặc biệt OQ-3 (poll interval S7-1200) quan trọng nhất vì nó quyết định TCP_KEEPALIVE config.** Sau khi approve tôi sẽ viết **TS-MODBUS-002: Register Read/Write Data Contract**.