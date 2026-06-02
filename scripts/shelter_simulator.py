# -*- coding: utf-8 -*-
"""
High-Fidelity S7-1200 Smart Shelter Digital Twin Modbus TCP Simulator
Simulates realistic temperature/humidity dynamics, power parameters, ping states,
and responds to control inputs (AC on/off, hard resets of Router/Switch).
"""
import time
import random
import threading
import logging
import sys

from pymodbus.server import StartTcpServer
from pymodbus.datastore import ModbusSequentialDataBlock, ModbusDeviceContext, ModbusServerContext

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [Simulator] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("ShelterSimulator")

# ── Register Maps ─────────────────────────────────────────────────────
REGISTER_COUNT = 136

# Initialize unified register block (addr 0 to 135)
block = ModbusSequentialDataBlock(1, [0] * REGISTER_COUNT)

# Helper function to get/set values
def get_reg(addr: int) -> int:
    return block.simdata[0].values[addr]

def set_reg(addr: int, val: int):
    block.simdata[0].values[addr] = int(val)

# ── Populate default state values ─────────────────────────────────────
set_reg(0, 245)   # R0: Room Temp TT01 (24.5°C)
set_reg(1, 142)   # R1: AC#1 temp TT02 (14.2°C)
set_reg(2, 145)   # R2: AC#2 temp TT03 (14.5°C)
set_reg(3, 291)   # R3: Rack Temp TT04 (29.1°C)
set_reg(4, 322)   # R4: Outdoor Temp TT05 (32.2°C)
set_reg(5, 542)   # R5: Room Humidity (54.2%)
set_reg(6, 685)   # R6: Outdoor Humidity (68.5%)

set_reg(10, 0)    # R10: Door DR01 (0=Closed)
set_reg(11, 0)    # R11: Water leak WL01 (0=Normal)
set_reg(12, 0)    # R12: Smoke SM01 (0=Normal)
set_reg(13, 1)    # R13: Grid status PW01 (1=Online)
set_reg(14, 0)    # R14: Rectifier fault #1 (0=Normal)
set_reg(15, 0)    # R15: Rectifier fault #2 (0=Normal)

set_reg(20, 2205) # R20: AC voltage (220.5V)
set_reg(21, 125)  # R21: AC current (12.5A)
set_reg(22, 535)  # R22: Battery String 1 voltage (53.5V)
set_reg(23, 534)  # R23: Battery String 2 voltage (53.4V)
set_reg(24, 15)   # R24: Battery current (1.5A, charging)
set_reg(25, 268)  # R25: Battery Temp (26.8°C)
set_reg(26, 98)   # R26: Battery SOC% (98%)
set_reg(27, 240)  # R27: Battery Runtime (240 mins)

set_reg(31, 0)    # R31: Ping Router (0=Online)
set_reg(32, 0)    # R32: Ping Switch (0=Online)
set_reg(33, 0)    # R33: Ping DME/VOR (0=Online)

set_reg(85, 1)    # R85: AC#1 control state (1=On)
set_reg(86, 0)    # R86: AC#2 control state (0=Off)
set_reg(87, 0)    # R87: Dehumidifier control state (0=Off)
set_reg(88, 1)    # R88: Lamp control state (1=On)
set_reg(89, 0)    # R89: Reset Router trigger
set_reg(90, 0)    # R90: Reset Switch trigger
set_reg(91, 0)    # R91: Maintenance mode

# Thresholds
set_reg(120, 260) # Ngưỡng bật AC1 (26.0°C)
set_reg(121, 275) # Ngưỡng bật AC2 (27.5°C)
set_reg(122, 250) # Ngưỡng tắt AC2 (25.0°C)
set_reg(123, 240) # Ngưỡng tắt AC1 (24.0°C)
set_reg(124, 650) # Ngưỡng bật hút ẩm (65.0%)
set_reg(125, 550) # Ngưỡng tắt hút ẩm (55.0%)
set_reg(126, 480) # Ngưỡng điện áp thấp Ắc-quy (48.0V)

# ── Dynamic Simulation Engine Thread ──────────────────────────────────
def simulation_worker():
    log.info("Digital twin simulation engine thread started.")
    
    # State flags for reset operations
    router_reset_timer = 0
    switch_reset_timer = 0
    door_simulation_timer = 0
    
    while True:
        try:
            # 1. Fluctuates environment variables
            ac1_on = get_reg(85) == 1
            ac2_on = get_reg(86) == 1
            dehumidity_on = get_reg(87) == 1
            
            # Temp dynamics
            current_temp = get_reg(0)
            target_temp = 245
            if ac1_on and ac2_on:
                target_temp = 180
            elif ac1_on or ac2_on:
                target_temp = 220
            else:
                target_temp = 320 # AC off -> heat up to outdoor temp
                
            # Approach target temp
            if current_temp < target_temp:
                current_temp += random.choice([0, 1, 2])
            elif current_temp > target_temp:
                current_temp -= random.choice([0, 1, 2])
                
            set_reg(0, current_temp)
            
            # Rack temp follows room temp with delay
            set_reg(3, current_temp + 45 + random.choice([-1, 0, 1]))
            
            # Humidity dynamics
            humi = get_reg(5)
            if dehumidity_on:
                humi = max(450, humi - random.choice([1, 2]))
            else:
                humi = min(650, humi + random.choice([-1, 0, 1, 2]))
            set_reg(5, humi)
            
            # Outdoor temp fluctuates naturally
            out_temp = get_reg(4)
            out_temp += random.choice([-1, 0, 1])
            out_temp = max(300, min(360, out_temp))
            set_reg(4, out_temp)
            
            # Fluctuates AC voltage and current
            set_reg(20, 2200 + random.randint(-15, 15))
            current = 0
            if ac1_on: current += 65
            if ac2_on: current += 65
            if dehumidity_on: current += 40
            set_reg(21, current + 15 + random.randint(-2, 2))
            
            # 2. Hard Reset Router watchdog simulation
            if get_reg(89) == 1:
                log.info("WATCHDOG: Router Hard Reset triggered by HMI (R89=1)!")
                set_reg(31, 1) # Set Router to Offline
                router_reset_timer = 10 # 10 seconds offline
                set_reg(89, 0) # Clear reset flag
                
            if router_reset_timer > 0:
                router_reset_timer -= 1
                if router_reset_timer == 0:
                    log.info("WATCHDOG: Router boot completed. Setting status to ONLINE (R31=0).")
                    set_reg(31, 0)
                    
            # 3. Hard Reset Switch watchdog simulation
            if get_reg(90) == 1:
                log.info("WATCHDOG: Switch Hard Reset triggered by HMI (R90=1)!")
                set_reg(32, 1) # Set Switch to Offline
                switch_reset_timer = 10 # 10 seconds offline
                set_reg(90, 0) # Clear reset flag
                
            if switch_reset_timer > 0:
                switch_reset_timer -= 1
                if switch_reset_timer == 0:
                    log.info("WATCHDOG: Switch boot completed. Setting status to ONLINE (R32=0).")
                    set_reg(32, 0)
            
            # 4. Occasional random door opening (every 120s, opens for 15s)
            door_simulation_timer += 1
            if door_simulation_timer >= 120:
                log.info("INTRUDER SIMULATION: Main door opened (DR01=1)!")
                set_reg(10, 1)
                door_simulation_timer = 0
                
            if get_reg(10) == 1 and door_simulation_timer >= 15:
                log.info("INTRUDER SIMULATION: Main door closed (DR01=0).")
                set_reg(10, 0)
                
        except Exception as ex:
            log.error("Simulation loop error: %s", ex)
            
        time.sleep(1.0)

# Start background simulation worker
sim_thread = threading.Thread(target=simulation_worker, daemon=True)
sim_thread.start()

# ── Modbus Server Setup ───────────────────────────────────────────────
context = ModbusDeviceContext(hr=block, ir=block, co=block, di=block)
server_context = ModbusServerContext(devices=context, single=True)

def run_server():
    log.info("Starting S7-1200 Digital Twin Modbus TCP Server on 127.0.0.1:5020...")
    try:
        StartTcpServer(context=server_context, address=("127.0.0.1", 5020))
    except Exception as e:
        log.error("Failed to start Modbus server: %s", e)

if __name__ == "__main__":
    run_server()
