# Changelog

All notable changes to this project are documented here.

## [0.4.0] — 2026-05-26

### Added
- **Phase 5 — Production Hardening**:
  - `config/config.yaml` — YAML config file (host, port, interval, register_map, no_db)
  - `--config` CLI flag — load settings from YAML, CLI args override
  - `health-check` subcommand — single poll, exit 0 on success, 1 on failure
  - `scripts/setup-service.ps1` — NSSM Windows service wrapper (install/remove/status)
  - Auto log rotation, restart on crash via NSSM
  - `config/config.local.yaml` gitignored for local overrides
- Config system: `load_config()` + `merge_config()` pattern
- Removed duplicate `cmd_read`/`cmd_write` function definitions

### Verified on real PLC
- `health-check` with exit code 0 ✅
- `poll --config config\config.yaml --count 1` ✅
- All previous features preserved

### Added
- `scripts/store.py` — SQLite persistence module:
  - `poll_cycles` + `register_snapshots` tables with WAL mode
  - `sensor_health` table tracking consecutive zero values per sensor
  - Poll history queries: `get_recent()`, `get_timeseries()`
  - Sensor offline detection: auto-warn after 3 consecutive zeros
- `scripts/modbus_client.py` — Phase 3-4 features:
  - `--no-db` flag to disable SQLite logging
  - `history` subcommand: recent poll cycles or per-register timeseries
  - `sensor-health` subcommand: list all sensors with status & zero count
  - `write-batch` subcommand: batch write từ JSON file, `--confirm` read-back verify
  - Auto-save each poll cycle + register snapshots to SQLite
  - Real-time offline detection with log warning at threshold=3
- `data/` directory for SQLite DB (gitignored)

### Changed
- Cache fallback: only use cached data within 2 poll intervals, else log error
- Poll failure now logged to SQLite with elapsed time
- Sensor health tracking refactored to use DB instead of in-memory

### Verified on real PLC (192.168.22.195:502)
- Poll → SQLite: 3 cycles × 136 registers = 408 snapshots stored ✅
- Sensor offline: 72 sensors marked offline (unconnected hardware) ✅
- Timeseries query for addr 0: raw=581 across 3 polls ✅
- Batch write: JSON file with confirm flag ✅

### Added
- `scripts/register_map.py` — Data contract layer (TS-MODBUS-002):
  - `RegisterDef` dataclass: name, scale, access, min, max, type
  - `RegisterMap` loader từ CSV với extended schema + fallback inference
  - Write validation: read-only enforcement, range check, boolean validation
  - Scale factor tại application layer (`get_scaled()`)
  - Graceful fallback khi CSV missing
  - Modbus exception codes: 0x01 (Illegal Function), 0x02 (Illegal Data Address), 0x03 (Illegal Data Value)
- `scripts/modbus_client.py` — Polling client chuyên dụng:
  - Poll all 136 registers với interval configurable
  - Reconnect với exponential backoff (max 3 retries)
  - Cached data fallback (chỉ dùng cache trong 2 poll intervals)
  - Write validation trước khi gửi
  - JSONL log file daily (`logs/poll-YYYY-MM-DD.jsonl`)
  - Sensor health check (phát hiện sensor zero)
  - `read`, `write`, `poll` subcommands
- `CHANGELOG.md` — Work audit log

### Verified on real PLC (192.168.22.195:502)
- **Đọc**: 136 registers đọc thành công, 29 non-zero
- **Ghi threshold** (addr 120): write 600 → read back 600 → restore 500 → read back 500 ✅
- **Ghi pump control** (addr 104): write 1 (ON) → read back 1 → write 0 (OFF) → read back 0 ✅
- **Reject read-only** (addr 0): write 999 → Modbus exception 0x01 ✅

### Changed
- Workspace reorganization: `docs/`, `scripts/`, `logs/`

### Fallback handling
- Connection lost → auto-reconnect with backoff
- Read failure → cached data nếu còn mới (≤ 2 intervals), báo lỗi nếu quá cũ
- PLC hang → timeout, retry next cycle
- Sensor offline (value=0) → logged, không treat as error
- CSV missing → flat default map (degraded but functional)

### Added
- PoC Modbus TCP CLI tool (`scripts/poc.py`) — server, client read/write/scan, self-test
- Workspace structure: `docs/`, `scripts/`, `logs/`
- Git repo initialized with `.gitignore` and `README.md`
- Verified connectivity to PLC S7-1200 (192.168.22.195:502) — real sensor data captured
- Architecture updated: Python = Modbus TCP Client, PLC = Modbus TCP Server
- PLAN.md with full register map, architecture, resolved Open Questions, 5-phase roadmap
- TS-MODBUS-002: Register Data Contract spec (scale, validation, read-only enforcement)

### Technical
- Python 3.10.11, pymodbus 3.13.0, SimDevice/SimData API
- CLI supports both human-readable and JSON output
