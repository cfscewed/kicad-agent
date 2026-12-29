"""Live DigiKey check of bom_parts on cnat (reads the DigiKey keys from /etc/clusterhub.env).
Usage: sudo -E <server python> tools/bom_pn_live.py     prints the part picked for each sample line, and why."""
import json, os, sys
sys.path.insert(0, os.environ.get("PM_APP_DIR", "/opt/clusterhub/app"))
from part_maker import bom_pn as B
LINES = [   # first the kinds that are new in v1.8
    {"key": "L410", "value": "1.1nH", "footprint": "Inductor_SMD:L_0201_0603Metric", "symbol": "Device:L"},
    {"key": "L406", "value": "24nH", "footprint": "Inductor_SMD:L_0201_0603Metric", "symbol": "Device:L"},
    {"key": "L401", "value": "12nH", "footprint": "Inductor_SMD:L_0402_1005Metric", "symbol": "Device:L"},
    {"key": "FB801", "value": "600R", "footprint": "Inductor_SMD:L_0603_1608Metric", "symbol": "Device:FerriteBead"},
    {"key": "Y201", "value": "32MHz 10ppm CL 10pF", "footprint": "Crystal:Crystal_SMD_2016-4Pin_2.0x1.6mm", "symbol": "Device:Crystal_GND24"},
    {"key": "Y402", "value": "32MHz 8pF", "footprint": "Crystal:Crystal_SMD_3225-4Pin_3.2x2.5mm", "symbol": "Device:Crystal_GND24"},
    {"key": "U201", "value": "STM32C542ECU6", "footprint": "Package_DFN_QFN:QFN-24-1EP_4x4mm_P0.5mm_EP2.7x2.7mm", "symbol": "Connector_Generic:Conn_01x25"},
    {"key": "J401", "value": "U.FL ANT A", "footprint": "Connector_Coaxial:U.FL_Hirose_U.FL-R-SMT-1_Vertical", "symbol": "Connector:Conn_Coaxial"},
    {"key": "J501", "value": "USB-C", "footprint": "Connector_USB:USB_C_Receptacle_GCT_USB4105-xx-A_16P_TopMnt_Horizontal", "symbol": "Connector:USB_C_Receptacle_USB2.0_16P"},
    {"key": "SW401", "value": "BOOT", "footprint": "Button_Switch_SMD:SW_SPST_B3U-1000P", "symbol": "Switch:SW_Push"},
    {"key": "J601", "value": "BM02B-SRSS-TB FAN", "footprint": "Connector_JST:JST_SH_BM02B-SRSS-TB_1x02-1MP_P1.00mm_Vertical", "symbol": "Connector_Generic:Conn_01x02"},
    {"key": "C301", "value": "1nF C0G", "footprint": "Capacitor_SMD:C_0201_0603Metric", "symbol": "Device:C", "vmin": 25},
    {"key": "C205", "value": "4.7uF 6.3V", "footprint": "Capacitor_SMD:C_0402_1005Metric", "symbol": "Device:C", "vmin": 10},
    {"key": "J101", "value": "RX TX 5V GND", "footprint": "Connector_PinHeader_1.27mm:PinHeader_1x04_P1.27mm_Vertical", "symbol": "Connector_Generic:Conn_01x04"},
    {"key": "R 10k", "value": "10k", "footprint": "Resistor_SMD:R_0603_1608Metric", "symbol": "Device:R"},
    {"key": "R 5.1k", "value": "5.1k", "footprint": "Resistor_SMD:R_0603_1608Metric", "symbol": "Device:R"},
    {"key": "C 10uF 1206", "value": "10uF", "footprint": "Capacitor_SMD:C_1206_3216Metric", "symbol": "Device:C", "vmin": 10},
    {"key": "C 100nF 0603", "value": "100nF", "footprint": "Capacitor_SMD:C_0603_1608Metric", "symbol": "Device:C", "vmin": 10},
    {"key": "SS14", "value": "SS14", "footprint": "Diode_SMD:D_SMA", "symbol": "Diode:SS14"},
    {"key": "SMAJ5.0A", "value": "SMAJ5.0A", "footprint": "Diode_SMD:D_SMA", "symbol": "Diode:SMAJ5.0A"},
    {"key": "BAT54S", "value": "BAT54S", "footprint": "Package_TO_SOT_SMD:SOT-23", "symbol": "Diode:BAT54S"},
    {"key": "Polyfuse 1A 1206", "value": "Polyfuse_1A_1206", "footprint": "Fuse:Fuse_1206_3216Metric", "symbol": "Device:Polyfuse", "vmin": 6},
    {"key": "MC 1,5/3-G-3,5", "value": "PRESSURE P1", "footprint": "Connector_Phoenix_MC:PhoenixContact_MC_1,5_3-G-3.5_1x03_P3.50mm_Horizontal", "symbol": "Connector_Generic:Conn_01x03"},
    {"key": "SM04B-SRSS-TB", "value": "Qwiic", "footprint": "Connector_JST:JST_SH_SM04B-SRSS-TB_1x04-1MP_P1.00mm_Horizontal", "symbol": "Connector_Generic:Conn_01x04"},
    {"key": "USB4125", "value": "USB-C", "footprint": "Connector_USB:USB_C_Receptacle_GCT_USB4125-xx-x_6P_TopMnt_Horizontal", "symbol": "Connector:USB_C_Receptacle_PowerOnly_6P"},
    {"key": "1x20 socket", "value": "Pico left", "footprint": "Connector_PinSocket_2.54mm:PinSocket_1x20_P2.54mm_Vertical", "symbol": "Connector_Generic:Conn_01x20"},
    {"key": "1x03 header", "value": "1-Wire", "footprint": "Connector_PinHeader_2.54mm:PinHeader_1x03_P2.54mm_Vertical", "symbol": "Connector_Generic:Conn_01x03"},
]
ok = 0
for line in LINES:
    r = B.lookup(line)
    ok += bool(r["mpn"])
    print(f"{line['key']:18} -> {r.get('mfr', ''):28} {r['mpn'] or '(none)':28} {'; '.join(r.get('why') or [])[:120]}")
    if r["mpn"] and r.get("kind") in ("header", "named"):
        print(f"{'':22}{r.get('params')}  {r.get('url', '')}")
    if r.get("kind") == "header":                     # why the other candidates failed
        for x in (B.DEBUG.get("rejected") or {}).get(line["key"], [])[:8]:
            print(f"{'':22}rejected {x[:150]}")
    if not r["mpn"] and r.get("kind") != "header":
        for x in (B.DEBUG.get("rejected") or {}).get(line["key"], [])[:5]:
            print(f"{'':22}rejected {x[:140]}")
print(f"RESULT: {ok} of {len(LINES)} lines got a part number")
