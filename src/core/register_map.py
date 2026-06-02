"""
Register Map — Data Contract Layer (TS-MODBUS-002)
Load register definitions from CSV, validate reads/writes, apply scale factors.
"""
import csv
import logging
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Optional

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("RegisterMap")

# Cập nhật đường dẫn CSV đi lên 2 cấp thư mục từ src/core/
CSV_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "docs",
                        "bang-thanh-ghi-modbus-tcpip-11112024.csv")
REGISTER_COUNT = 136
UNIT = 0

# ── Data Types ───────────────────────────────────────────────────────

ACCESS_READ_ONLY = "ro"
ACCESS_READ_WRITE = "rw"


@dataclass
class RegisterDef:
    name: str
    tag: str = ""
    scale: int = 1
    access: str = ACCESS_READ_WRITE
    min_val: int = 0
    max_val: int = 65535
    type: str = "uint16"
    note: str = ""


# ── Register Map ─────────────────────────────────────────────────────

class RegisterMap:
    """In-memory register map loaded from CSV.

    Provides lookup, scale conversion, and write validation.
    """

    def __init__(self, registers: dict[int, RegisterDef]):
        self.registers = registers
        log.info("Loaded %d register definitions", len(registers))

    @classmethod
    def from_csv(cls, path: str = CSV_PATH) -> "RegisterMap":
        """Load register map from CSV file.

        Extended schema: địa chỉ, tên, scale, access, min, max, type, ghi chú
        Fallback schema: địa chỉ, tên chức năng, ghi chú  (infer from address ranges)
        """
        if not os.path.isfile(path):
            log.warning("CSV not found: %s — using flat default (no validation)", path)
            return cls._default_flat_map()

        registers = {}
        with open(path, encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            if not reader.fieldnames:
                log.error("Empty CSV: %s", path)
                return cls._default_flat_map()

            headers = [h.strip() for h in reader.fieldnames]
            has_extended = all(c in headers for c in ("scale", "access"))

            for row in reader:
                try:
                    addr = int(row.get("địa chỉ", "").strip())
                except (ValueError, TypeError):
                    continue

                if has_extended:
                    registers[addr] = cls._parse_extended_row(row)
                else:
                    registers[addr] = cls._infer_row(row)

        if len(registers) != REGISTER_COUNT:
            log.warning("CSV has %d registers, expected %d — filling gaps",
                        len(registers), REGISTER_COUNT)

        return cls(registers)

    @staticmethod
    def _parse_extended_row(row: dict) -> RegisterDef:
        return RegisterDef(
            name=row.get("tên", "").strip(),
            tag=row.get("tag_id", "").strip(),
            scale=int(row.get("scale", "1").strip()),
            access=row.get("access", ACCESS_READ_WRITE).strip(),
            min_val=int(row.get("min", "0").strip()),
            max_val=int(row.get("max", "65535").strip()),
            type=row.get("type", "uint16").strip(),
            note=row.get("ghi chú", "").strip(),
        )

    @staticmethod
    def _infer_row(row: dict) -> RegisterDef:
        """Infer register properties from address range and note text."""
        name = row.get("tên chức năng", row.get("tên", "")).strip()
        tag = row.get("tag_id", "").strip()
        note = row.get("ghi chú", "").strip()
        addr_str = row.get("địa chỉ", "").strip()
        try:
            addr = int(addr_str)
        except (ValueError, TypeError):
            addr = -1

        if addr < 85:
            access = ACCESS_READ_ONLY
        else:
            access = ACCESS_READ_WRITE

        scale = 1
        min_val = 0
        max_val = 65535
        reg_type = "uint16"

        if note:
            scale_m = re.search(r"chia\s*(\d+)", note.lower())
            if scale_m:
                scale = int(scale_m.group(1))
            mul_m = re.search(r"nhân\s*(\d+)", note.lower())
            if mul_m:
                scale = int(mul_m.group(1))

            if "1/0" in note or "bật/tắt" in note or "on/off" in note.lower():
                reg_type = "bool"
                max_val = 1
            if "0-100" in note or "0-10v" in note.lower():
                max_val = 100
            if "tần số" in note.lower():
                max_val = 5000

        return RegisterDef(
            name=name, tag=tag, scale=scale, access=access,
            min_val=min_val, max_val=max_val, type=reg_type, note=note,
        )

    @classmethod
    def _default_flat_map(cls) -> "RegisterMap":
        """Fallback: 136 registers, all read/write, no validation."""
        registers = {}
        for i in range(REGISTER_COUNT):
            registers[i] = RegisterDef(name=f"reg_{i}")
        return cls(registers)

    # ── Public API ───────────────────────────────────────────────────

    def get(self, addr: int) -> Optional[RegisterDef]:
        return self.registers.get(addr)

    def get_scaled(self, addr: int, raw: int) -> float:
        """Convert raw register value to scaled engineering value."""
        reg = self.get(addr)
        if not reg:
            return float(raw)
        if reg.scale == 0:
            return float(raw)
        return raw / reg.scale

    def validate_write(self, addr: int, value: int) -> Optional[str]:
        """Validate a write operation. Returns None if valid, error string if rejected."""
        reg = self.get(addr)
        if not reg:
            return "addr_out_of_range"
        if reg.access == ACCESS_READ_ONLY:
            return "read_only"
        if reg.type == "bool" and value not in (0, 1):
            return "invalid_bool_value"
        if value < reg.min_val or value > reg.max_val:
            return f"out_of_range (min={reg.min_val}, max={reg.max_val})"
        return None

    def validate_addr(self, addr: int) -> Optional[str]:
        """Check if address is valid for reading."""
        reg = self.get(addr)
        if not reg:
            return "addr_out_of_range"
        return None

    def modbus_exception_code(self, reason: str) -> int:
        """Map validation reason to Modbus exception code."""
        if reason == "addr_out_of_range":
            return 0x02
        if reason == "read_only":
            return 0x01
        if reason.startswith("out_of_range") or reason == "invalid_bool_value":
            return 0x03
        return 0x04


# ── Quick test ───────────────────────────────────────────────────────

if __name__ == "__main__":
    rmap = RegisterMap.from_csv()
    reg = rmap.get(0)
    if reg:
        print(f"[0] {reg.name}  scale={reg.scale}  access={reg.access}")
    print(f"Validate write addr=0 val=999: {rmap.validate_write(0, 999)}")
    print(f"Validate write addr=85 val=150: {rmap.validate_write(85, 150)}")
    print(f"Validate write addr=104 val=2: {rmap.validate_write(104, 2)}")
    print(f"Scaled addr=0 raw=599: {rmap.get_scaled(0, 599)}")
