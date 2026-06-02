# Hệ thống Giám sát & Điều khiển Trạm Shelter (S7-1200 HMI SCADA)

Hệ thống giám sát và điều khiển thiết bị trong trạm Shelter (giao diện Web SCADA HMI và tự động hóa biên tại chỗ). Hệ thống kết nối trực tiếp đến bộ lập trình PLC Siemens S7-1200 thực tế qua giao thức Modbus TCP, tích hợp cơ chế tự động hóa tại trạm (Edge Coordinator), điều khiển an toàn qua hàng đợi MQTT, lưu trữ cơ sở dữ liệu kép (SQLite local & PostgreSQL trung tâm) và giao diện điều khiển phong cách Glassmorphism Dark Mode.

---

## 1. Cách Hoạt Động của Hệ Thống (Architecture)

Hệ thống được chia làm các phần chạy độc lập nhằm đảm bảo hoạt động liên tục, tự sửa lỗi và triệt tiêu hoàn toàn nguy cơ xung đột kết nối trên cổng Modbus `502` của PLC.

```
                    ┌──────────────────────────────────────────────┐
                    │        Giao diện Web HMI của người dùng      │
                    │   - Xem thông số nhiệt độ, độ ẩm, dòng điện  │
                    │   - Xem 6 camera trực tiếp, còi báo động     │
                    │   - Nút bấm điều khiển & Cài đặt ngưỡng      │
                    └──────────────────────┬───────────────────────┘
                                           │ Kết nối Web (FastAPI REST & WebSockets)
                                           ▼
┌───────────────────────────────────────────────────────────────────────────────────────────┐
│                     Phần mềm chạy trên máy tính IPC ở trạm (Shelter Edge)                 │
│                                                                                           │
│   ┌────────────────────────────────┐       ┌──────────────────────────────────────────┐   │
│   │   Web Server FastAPI           │       │   Bộ Điều Phối Biên (app.py)             │   │
│   │   - Quản lý tài khoản đăng nhập │       │   - Độc quyền kết nối cổng Modbus 502    │   │
│   │   - Kiểm tra mã bảo mật CSRF   │       │   - Đọc dữ liệu PLC liên tục             │   │
│   │   - Trình truyền hình ảnh CCTV │       │   - Tự động bật/tắt thiết bị tại trạm    │   │
│   │   - Xuất dữ liệu biểu đồ       │       │   - Gửi cảnh báo Telegram & Email        │   │
│   └───────────────┬────────────────┘       └──────────────────┬───────────────────────┘   │
│                   │                                           │                           │
│                   │ Lệnh điều khiển (command_id)              │ Trạng thái & Phản hồi     │
│                   ▼                                           ▼                           │
│   ┌───────────────────────────────────────────────────────────────────────────────────┐   │
│   │                          MQTT Broker (Hàng đợi gửi lệnh)                          │   │
│   │   - Kênh nhận lệnh: `shelter/shelter_01/control/write`                            │   │
│   │   - Kênh phản hồi: `shelter/shelter_01/control/response`                          │   │
│   └────────────────────────────────────────┬──────────────────────────────────────────┘   │
│                                            │                                              │
│                   ┌────────────────────────┴────────────────────────┐                     │
│                   ▼                                                 ▼                     │
│   ┌────────────────────────────────┐               ┌──────────────────────────────────┐   │
│   │ SQLite Database (Local WAL)    │               │ PostgreSQL Database (Trung tâm)  │   │
│   │ - Lưu thông số đo đạc cục bộ   │               │ - Lưu lịch sử lâu dài để         │   │
│   │ - Nhật ký sự kiện & thao tác   │───────────────▶   phục vụ phân tích tập trung    │   │
│   └────────────────────────────────┘  Đồng bộ hóa  └──────────────────────────────────┘   │
│                                      (syncer.py)                                          │
└────────────────────────────────────────────────────────────┬──────────────────────────────┘
                                                             │
                                                             │ Modbus TCP (Cổng 502 / 5020)
                                                             ▼
                                      ┌──────────────────────────────────────────────┐
                                      │    PLC Siemens S7-1200 hoặc Bộ Mô Phỏng      │
                                      │   - 136 thanh ghi Holding (từ R0 đến R135)   │
                                      └──────────────────────────────────────────────┘
```

### Cơ chế chống va chạm cổng 502 (Modbus TCP Collision Prevention)
PLC S7-1200 chỉ cho phép số lượng kết nối Modbus TCP rất hạn chế. Nếu cả Web Server và Bộ điều phối chính cùng kết nối trực tiếp vào PLC, cổng `502` sẽ lập tức bị quá tải và bị khóa.
- **Giải pháp:** Chỉ duy nhất một mình tiến trình **Bộ Điều Phối Biên** (`app.py`) được kết nối vật lý vào PLC. 
- Khi bạn nhấn nút trên Web HMI, Web Server sẽ nhận lệnh rồi đẩy lệnh đó vào hàng đợi **MQTT Broker** kèm theo một `command_id` duy nhất.
- Bộ điều phối biên sẽ lấy lệnh từ hàng đợi này ra để ghi xuống PLC trong chu kỳ quét của nó, sau đó gửi phản hồi kết quả về MQTT để giao diện cập nhật và ghi lại lịch sử thao tác của người dùng.

---

## 2. Thông số 136 Thanh Ghi (Register Map)

Bản đồ thanh ghi được thiết kế chuẩn tại tệp CSV `docs/bang-thanh-ghi-modbus-tcpip-11112024.csv`:

### A. Nhóm Giám Sát Cảm Biến (Sensor Zone: R0 - R84 | Chỉ đọc - Read-Only)
*   **R0 - R11 (Môi trường trong nhà):** Nhiệt độ phòng, nhiệt độ cửa gió điều hòa AC#1 và AC#2, nhiệt độ tủ Rack, độ ẩm trong phòng.
*   **R12 - R23 (Môi trường ngoài trời & An ninh):** Nhiệt độ/độ ẩm ngoài trời, trạng thái mở cửa chính (`DR01`), rò rỉ nước ngưng gầm điều hòa (`WL01`), báo cháy cảm biến khói (`SM01`), mất điện lưới (`PW01`), lỗi thiết bị Rectifier nguồn.
*   **R20 - R30 (Thông số điện & Bình ắc-quy):** Điện áp lưới AC, dòng điện phụ tải AC, điện áp bình ắc-quy chuỗi 1 & 2, dòng điện nạp/xả, nhiệt độ bình, dung lượng bình (SOC%), thời gian chạy còn lại của bình (phút).
*   **R31 - R35 (Chẩn đoán mạng):** Trạng thái ping kiểm tra Router (`0`=Online, `1`=Offline), ping Switch PoE, ping thiết bị dẫn đường.

### B. Nhóm Thiết Bị Điều Khiển (Control Zone: R85 - R119 | Đọc/Ghi - Read/Write)
*   **R85 - R86 (Hệ thống lạnh):** Bật/tắt điều hòa AC#1 và AC#2.
*   **R87 (Hút ẩm):** Bật/tắt máy hút ẩm phòng máy.
*   **R88 (Chiếu sáng):** Bật/tắt đèn chiếu sáng trong trạm.
*   **R89 - R90 (Reset thiết bị):** Kích hoạt rơ-le ngắt nguồn để khởi động lại cứng Router và Switch PoE khi phát hiện treo mạng.

### C. Nhóm Ngưỡng Cài Đặt (Threshold Zone: R120 - R135 | Đọc/Ghi - Read/Write)
*   **R120 - R123:** Ngưỡng nhiệt độ bật/tắt luân phiên và chạy song song (Cascade) cho AC#1 và AC#2.
*   **R124 - R125:** Ngưỡng độ ẩm để tự động bật/tắt máy hút ẩm.
*   **R126:** Ngưỡng điện áp thấp của bình ắc-quy để phát báo động.

---

## 3. Các Kịch Bản Tự Động Hóa Tại Trạm (Edge Intelligence)

Bộ điều phối chính (`app.py`) chạy liên tục ở nền để thực thi các kịch bản tự động sau:

1.  **Điều hòa luân phiên (F02):** Tự động đổi vai trò máy chạy chính và máy dự phòng giữa AC#1 và AC#2 sau mỗi 24 giờ để hai máy hao mòn đều nhau.
2.  **Bật tăng cường (Cascade):** Khi nhiệt độ phòng vượt ngưỡng khẩn cấp cài đặt tại `R121` (thường là 28°C), tự động bật cả 2 điều hòa cùng chạy để hạ nhiệt nhanh.
3.  **Phát hiện điều hòa hỏng (AC mất lạnh):** Nếu bật rơ-le điều hòa nhưng nhiệt độ cửa gió không giảm xuống (lệch so với phòng dưới 5°C liên tục trong 5 phút), hệ thống sẽ báo lỗi đứt nén khí, tự khởi động điều hòa dự phòng còn lại và gửi cảnh báo khẩn cấp.
4.  **Tự động hút ẩm (F03):** Tự động bật máy hút ẩm (`R87`) nếu độ ẩm phòng vượt ngưỡng bật (`R124`) và tắt khi độ ẩm phòng giảm dưới ngưỡng tắt (`R125`).
5.  **Tự động bật/tắt đèn (F04):** Đèn trạm (`R88`) tự bật ngay khi cửa mở. Khi đóng cửa lại, hệ thống bắt đầu đếm ngược 5 phút trước khi tắt đèn để tiết kiệm điện.
6.  **Báo động đột nhập & Chụp ảnh Camera (F05 / F09):**
    *   Nếu cửa chính mở ngoài giờ hành chính (07:00 - 17:00) khi không bật chế độ bảo trì, hệ thống sẽ hú còi báo động, chụp ảnh trực tiếp từ camera cửa và gửi tin nhắn cảnh báo kèm hình ảnh về Telegram & Email.
    *   Cảnh báo nếu cửa trạm bị bỏ mở liên tục quá 5 phút mà không đóng khóa an toàn.
7.  **Tắt điều hòa khi có cháy (Báo khói SM01):** Khi cảm biến khói báo cháy, hệ thống lập tức tắt toàn bộ điều hòa để ngắt gió thổi cấp oxy cho đám cháy, đồng thời gửi báo động đỏ kèm ảnh chụp.
8.  **Tự phục hồi mạng bị treo (F08):** Ping kiểm tra Router và Switch liên tục. Nếu mất kết nối 3 lần liên tiếp, hệ thống tự động kích hoạt rơ-le ngắt nguồn để reset cứng lại thiết bị bị treo.

---

## 4. Hướng Dẫn Sử Dụng & Các Lệnh Dòng Lệnh (CLI & Quick Start)

Hệ thống hỗ trợ cả chế độ kết nối **PLC thật** và **PLC ảo (Mô phỏng Digital Twin)**.

### Bước 1: Cài đặt các thư viện cần thiết
Mở terminal tại thư mục gốc của dự án và chạy:
```bash
pip install pymodbus fastapi uvicorn requests paho-mqtt opencv-python PyYAML psycopg2-binary
```

### Bước 2: Tạo file cấu hình trạm của bạn
Sao chép từ file cấu hình mẫu:
```bash
copy config\config.local.example.yaml config\config.local.yaml
```
Mở file `config/config.local.yaml` ra và điền thông số thực tế của bạn (IP PLC, cổng, tài khoản gửi Email, Token Telegram, link Camera...).

### Bước 3: Chạy PLC ảo (Nếu không kết nối PLC thật)
Nếu chưa có PLC thật và muốn test thử các tính năng tự động hóa biên, hãy bật trình mô phỏng giả lập:
```bash
python scripts/shelter_simulator.py
```
*PLC ảo này sẽ chạy và lắng nghe kết nối tại địa chỉ `127.0.0.1:5020`.*

### Bước 4: Khởi động hệ thống SCADA HMI
*   **BẬT hệ thống:** Click đúp vào file [start_local.bat](file:///d:/Shelter/v2/modbus/start_local.bat). File này sẽ tự khởi động Bộ điều phối (`app.py`), Web Server (`web_server.py`) chạy ẩn ngầm và mở trình duyệt giao diện SCADA: `http://localhost:8080`.
*   **TẮT hệ thống:** Click đúp vào file [stop_local.bat](file:///d:/Shelter/v2/modbus/stop_local.bat) để tắt sạch các tiến trình chạy ngầm.

### Bước 5: Cài đặt dịch vụ chạy tự động cùng Windows (Windows Service)
Để hệ thống tự chạy khi bật máy tính lên và tự khởi động lại nếu bị lỗi đột ngột:
1. Tìm ứng dụng **PowerShell**, click chuột phải chọn **Run as Administrator** (Chạy với quyền Admin).
2. Chạy lệnh sau để đăng ký dịch vụ:
   ```powershell
   Set-ExecutionPolicy Bypass -Scope Process
   .\scripts\setup-service.ps1 install
   ```
*(Bạn cũng có thể dùng `.\scripts\setup-service.ps1 remove` để gỡ bỏ dịch vụ).*

### Danh sách đầy đủ các lệnh kiểm tra dòng lệnh (CLI Tools)
Hệ thống cung cấp một CLI kiểm thử rất mạnh tại `src/app.py`:

```bash
# 1. Quét (poll) toàn bộ 136 thanh ghi liên tục (mặc định chu kỳ 5 giây, lặp vô hạn)
python src/app.py 192.168.22.195 502 poll

# 2. Quét dữ liệu với chu kỳ 10 giây, lặp đúng 5 lần và tắt lưu cơ sở dữ liệu SQLite
python src/app.py 192.168.22.195 502 poll --interval 10 --count 5 --no-db

# 3. Đọc dữ liệu từ một dải thanh ghi cụ thể (ví dụ từ địa chỉ 0 tới 10)
python src/app.py 192.168.22.195 502 read 0 10

# 4. Ghi một giá trị xuống thanh ghi (ví dụ địa chỉ 120 ghi giá trị 600 đại diện cho 60.0%)
python src/app.py 192.168.22.195 502 write 120 600

# 5. Ghi hàng loạt giá trị xuống PLC từ tệp JSON (kèm xác thực đọc lại sau khi ghi)
python src/app.py 192.168.22.195 502 write-batch control.json --confirm

# 6. Xem tình trạng sức khỏe của các cảm biến (báo offline khi nhận liên tiếp 3 giá trị 0)
python src/app.py 192.168.22.195 502 sensor-health

# 7. Xem lịch sử quét dữ liệu hoặc chuỗi thời gian của riêng thanh ghi R0
python src/app.py 192.168.22.195 502 history --limit 5
python src/app.py 192.168.22.195 502 history --addr 0 --limit 20

# 8. Thực hiện kiểm tra nhanh sức khỏe kết nối hệ thống (Exit code 0 = OK, 1 = Lỗi)
python src/app.py 192.168.22.195 502 health-check

# 9. Sử dụng cấu hình từ file YAML (tham số CLI nếu có sẽ ghi đè cấu hình file)
python src/app.py --config config\config.yaml poll --interval 10

# 10. Tạo mã băm mật khẩu bảo mật (hash) để lưu vào file config/config.local.yaml
python -B -c "import sys; sys.path.insert(0,'src'); from core.auth import hash_password; print(hash_password('mat-khau-cua-ban'))"

# 11. Đồng bộ dữ liệu thủ công từ SQLite local sang PostgreSQL trung tâm
python -m src.database.syncer
```

---

## 5. Danh Sách Các Tập Lệnh Trong Dự Án (Scripts List)

| Tên tập lệnh | Vai trò / Nhiệm vụ chính | Trạng thái |
|---|---|---|
| `src/app.py` | **CLI chính** — Hỗ trợ đọc/ghi/quét/ghi hàng loạt/lịch sử/sức khỏe cảm biến trực tiếp từ terminal. | ✅ Đang hoạt động |
| `src/core/register_map.py` | **Hợp đồng dữ liệu** — Load file CSV bản đồ thanh ghi, định nghĩa thuộc tính thanh ghi, kiểm thực giá trị thô và scale tỷ lệ. | ✅ Đang hoạt động |
| `src/database/store_sqlite.py` | **SQLite Persistence** — Adapter lưu lịch sử poll, sự kiện, audit log và trạng thái cảm biến vào SQLite. | ✅ Đang hoạt động |
| `scripts/shelter_simulator.py` | **Trình giả lập Digital Twin** — Giả lập hoạt động thực tế của trạm để test các kịch bản tự động hóa và Web SCADA. | ✅ Đang hoạt động |
| `scripts/setup-service.ps1` | **Windows Service Manager** — Cài đặt, quản lý và gỡ bỏ dịch vụ chạy ngầm NSSM trên Windows. | ✅ Đang hoạt động |
| `scripts/poc.py` | **Mã thử nghiệm kết nối** — Bản nháp kiểm thử kết nối Modbus ban đầu của dự án. | 🗄️ Chỉ lưu lịch sử |

---

## 6. Cấu Trúc Thư Mục Dự Án (Workspace Directory)

```
D:\Shelter\v2\modbus\
├── config/                     # File cấu hình YAML hệ thống
│   ├── config.yaml             # File cấu hình gốc mặc định phân phối
│   ├── config.local.yaml       # File cấu hình thực tế tại trạm (chứa IP, mật khẩu, token...)
│   └── config.local.example.yaml # File cấu hình mẫu để bạn tham khảo
├── data/                       # Dữ liệu cục bộ của trạm (được gitignore)
│   ├── modbus.db               # File cơ sở dữ liệu SQLite lưu thông số đo đạc
│   └── snapshots/              # Ảnh camera chụp lưu lại khi trạm bị đột nhập
├── docs/                       # Tài liệu thiết kế hệ thống, sơ đồ thanh ghi và kế hoạch
│   ├── PLAN.md                 # Kế hoạch tổng thể phát triển
│   ├── AC1.md                  # Thiết kế phân vùng hệ thống
│   ├── TS-MODBUS-002.md        # Đặc tả kỹ thuật quy tắc kiểm thực & scale thanh ghi
│   └── bang-thanh-ghi-modbus-tcpip-11112024.csv # Bản đồ thanh ghi chuẩn duy nhất
├── logs/                       # File nhật ký quét dữ liệu JSONL lưu theo ngày
├── scripts/                    # Các tập lệnh CLI và Trình giả lập trạm
├── src/                        # Thư mục chứa mã nguồn chính của ứng dụng
│   ├── app.py                  # Entrypoint chính - Bộ điều phối biên Edge Coordinator
│   ├── core/                   # Các thư viện kết nối PLC, nạp cấu hình và bảo mật
│   │   ├── plc_client.py       # Driver tương tác vật lý PLC Modbus TCP Client
│   │   ├── register_map.py     # Trình nạp CSV bản đồ thanh ghi chuẩn và kiểm thực logic
│   │   ├── config_loader.py    # Trình nạp và hợp nhất cấu hình YAML/Local YAML
│   │   ├── auth.py             # Hệ thống bảo mật phiên, kiểm soát CSRF & băm mật khẩu
│   │   └── security_event_logger.py # Bộ ghi nhật ký sự kiện kèm ảnh chụp an ninh
│   ├── database/               # Lớp tương tác lưu trữ dữ liệu
│   │   ├── store_sqlite.py     # Adapter SQLite hiệu năng cao (chế độ WAL)
│   │   ├── store_postgres.py   # Adapter PostgreSQL phục vụ trung tâm dữ liệu dài hạn
│   │   └── syncer.py           # Dịch vụ chạy ngầm đồng bộ SQLite sang PostgreSQL
│   ├── gateway/                # Lớp truyền thông truyền tin
│   │   └── mqtt_gateway.py     # Trình kết nối MQTT nhận lệnh điều khiển an toàn
│   └── web/                    # Giao diện Web Dashboard HMI SCADA
│       ├── web_server.py       # API Web Server dựa trên FastAPI
│       ├── camera_streamer.py  # Trình quản lý luồng ảnh CCTV RTSP dựa trên OpenCV
│       ├── static/             # Logic tương tác Web và file CSS Glassmorphism
│       └── templates/          # Trang chủ Web SCADA HMI chính
├── start_local.bat             # File khởi động nhanh hệ thống trên Windows
├── stop_local.bat              # File đóng và thu hồi toàn bộ tiến trình hệ thống
├── CHANGELOG.md                # Nhật ký kiểm toán lịch sử thay đổi phiên bản
└── README.md                   # Hướng dẫn sử dụng này
```

---

## 7. Các Giai Đoạn Phát Triển Đã Hoàn Thành (Phases)

| Giai đoạn | Trạng thái | Mô tả chi tiết |
|---|---|---|
| **Phase 1 — PoC** | ✅ Hoàn thành | Thiết lập kết nối thành công tới PLC thật, đọc/ghi/quét thành công 136 thanh ghi. |
| **Phase 2 — Client & Contract** | ✅ Hoàn thành | Xây dựng Polling Client chuyên nghiệp, nạp bản đồ thanh ghi động từ CSV, xử lý scale tầng ứng dụng và kiểm thực dữ liệu. |
| **Phase 3 — Persistence** | ✅ Hoàn thành | Tích hợp SQLite lưu trữ lịch sử quét dữ liệu, theo dõi sức khỏe cảm biến dựa trên số lần nhận giá trị 0 liên tục. |
| **Phase 4 — Control Interface** | ✅ Hoàn thành | Hỗ trợ ghi đồng thời nhiều thanh ghi từ JSON, thêm cơ chế xác nhận đọc lại dữ liệu sau khi ghi (`--confirm`). |
| **Phase 5 — Production Hardening** | ✅ Hoàn thành | Quản lý cấu hình bằng tệp YAML, cung cấp endpoint health-check nhanh, đóng gói dịch vụ Windows Service qua NSSM tự khởi động. |

---

## 8. Quyền Hạn Trên Giao Diện Web & Nhật Ký Thao Tác

Giao diện Web SCADA phân chia quyền hạn người dùng chặt chẽ để bảo đảm an toàn vận hành trạm Shelter:
-   **Quyền Xem (Viewer):** Chỉ được xem giao diện trực quan, thông số môi trường, camera và biểu đồ lịch sử. Các nút bấm điều khiển và cài đặt đều bị khóa hoặc ẩn đi.
-   **Quyền Kỹ thuật viên (Technician):** Được phép điều khiển các thiết bị phụ trợ (bật/tắt đèn trạm, bật/tắt máy hút ẩm) và bật chế độ bảo trì trạm. Bị khóa nút điều khiển điều hòa chính và thay đổi các ngưỡng cài đặt tự động.
-   **Quyền Quản trị viên (Admin):** Toàn quyền kiểm soát, bao gồm bật/tắt cưỡng bức điều hòa chính, thay đổi trực tiếp các ngưỡng nhiệt độ/độ ẩm biên tự động hóa, và kích hoạt reset cứng nguồn thiết bị mạng Router/Switch.

*Mọi hành động đăng nhập, đăng xuất, nhấn nút điều khiển thiết bị hoặc thay đổi ngưỡng tự động đều được hệ thống lưu lại chi tiết tại **Nhật ký thao tác (Audit Logs)** trên cơ sở dữ liệu để phục vụ kiểm tra an ninh.*

---

## 9. Quy Tắc Phát Triển Cho Nhà Phát Triển (AI Agent & Developer Rules)

### Kiến trúc & PLC
- Ứng dụng Python đóng vai trò là Modbus TCP **Client**, PLC Siemens S7-1200 đóng vai trò là Modbus TCP **Server** (ngược lại với bản thảo AC1.md ban đầu).
- PLC chạy khối lệnh `MB_SERVER` trên cổng mặc định `502`. Ứng dụng Python sẽ thiết lập kết nối tới địa chỉ IP của PLC.
- Xác nhận đọc thành công toàn bộ 136 thanh ghi. Trình tự cấu hình mạng trong phần mềm TIA Portal quyết định luồng dữ liệu truyền nhận thực tế.

### Nguyên tắc lập trình
1. Luôn thực thi các kịch bản python từ thư mục gốc của dự án: `python src/app.py ...`
2. Không viết cứng (hardcode) địa chỉ IP/cổng kết nối trong các mã nguồn chạy chính thức — bắt buộc cấu hình động qua tham số CLI hoặc đọc từ tệp cấu hình YAML.
3. Tệp CSV (`docs/bang-thanh-ghi-modbus-tcpip-11112024.csv`) là **nguồn dữ liệu chuẩn duy nhất (single source of truth)** chứa cấu trúc và thuộc tính của toàn bộ 136 thanh ghi.
4. Các hệ số tỷ lệ (scale factors) bắt buộc chỉ được áp dụng ở **tầng ứng dụng (application layer)**, tuyệt đối không chỉnh sửa giá trị thô khi truyền nhận Modbus.
5. Phân cấp cơ chế dự phòng sự cố (fallback): sử dụng dữ liệu bộ đệm (nếu mới dưới 2 chu kỳ quét) → tự động kết nối lại → bỏ qua chu kỳ quét nếu lỗi (tuyệt đối không để ứng dụng bị crash đột ngột).
6. Định dạng nhật ký hệ thống: Sử dụng thư viện tiêu chuẩn `logging` với định dạng chung `%(asctime)s [%(levelname)s] %(message)s`.
7. Trình diễn dữ liệu: Hiển thị mặc định định dạng thân thiện với con người để kiểm tra nhanh, hỗ trợ tham số `--json` cho đầu ra cấu trúc máy đọc.
8. Cơ sở dữ liệu SQLite: Lưu tại thư mục `data/modbus.db` bật chế độ ghi trước nhật ký (WAL) — tệp này bắt buộc được đưa vào gitignored.
9. Quản lý tài liệu: Các tệp tin tài liệu `.md` được commit như mã nguồn, các thư mục dữ liệu phát sinh `data/` và nhật ký `logs/` bắt buộc phải được gitignored.

### Thực nghiệm thực tế trên PLC S7-1200
- **Đọc dữ liệu:** Quét thành công 136 thanh ghi, phát hiện chính xác 29 thanh ghi có giá trị thực tế khác 0 (ví dụ: dòng tiêu thụ bơm ~5926 raw = 592.6A, phản hồi vị trí cửa chớp từ 0.3 - 0.4, các thông số ngưỡng cài đặt đều đã được thiết lập).
- **Ghi dữ liệu:** Ghi thành công thanh ghi 120 (ngưỡng cài đặt) và thanh ghi 104 (điều khiển bơm) — đã xác thực ghi và đọc lại thành công.
- **Từ chối ghi:** Ghi thử vào cảm biến chỉ đọc (địa chỉ 0) → PLC trả về mã lỗi Modbus Exception 0x01 (Illegal Function) hoàn toàn chính xác.
- **Kiểm thực lỗi:** Ghi giá trị ngoài dải cho phép (Modbus Exception 0x03) hoặc sai địa chỉ (Modbus Exception 0x02) đều được PLC từ chối chính xác.
- **Ghi hàng loạt:** Ghi đồng thời nhiều thanh ghi từ tệp cấu hình JSON kết hợp tham số `--confirm` vượt qua bài kiểm tra xác thực đọc lại dữ liệu thành công.

---
*Tài liệu kỹ thuật được thiết kế chuẩn theo tiêu chuẩn an toàn kỹ thuật trạm Shelter hàng không.*
