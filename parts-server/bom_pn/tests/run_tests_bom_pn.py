"""Mock self-test for part_maker.bom_pn (no network): python3 -I tests/run_tests_bom_pn.py"""
import json, os, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
for d in (os.environ.get("PM_APP_DIR", ""), os.path.join(HERE, ".."), "/opt/clusterhub/app"):
    if os.path.isdir(os.path.join(d, "part_maker")):
        sys.path.insert(0, d); break
os.environ["BOM_PN_CACHE"] = os.path.join(tempfile.mkdtemp(), "c.json")
from part_maker import bom_pn as B, select as S

def prod(mpn, mfr, params, stock=1000, price=0.1, status="Active", desc=""):
    return {"ManufacturerProductNumber": mpn, "Manufacturer": {"Name": mfr}, "QuantityAvailable": stock,
            "UnitPrice": price, "ProductStatus": {"Status": status}, "Description": {"ProductDescription": desc},
            "ProductVariations": [{"DigiKeyProductNumber": mpn + "-DK"}],
            "Parameters": [{"ParameterText": k, "ValueText": v} for k, v in params.items()]}

CAT = [
 prod("RC0603FR-0710KL", "YAGEO", {"Resistance": "10 kOhms", "Tolerance": "±1%", "Package / Case": "0603 (1608 Metric)"}),
 prod("RC0805FR-0710KL", "YAGEO", {"Resistance": "10 kOhms", "Tolerance": "±1%", "Package / Case": "0805 (2012 Metric)"}),
 prod("RC0603JR-0710KL", "YAGEO", {"Resistance": "10 kOhms", "Tolerance": "±5%", "Package / Case": "0603 (1608 Metric)"}, price=0.05),
 prod("RC0603FR-07330RL", "YAGEO", {"Resistance": "330 Ohms", "Tolerance": "±1%", "Package / Case": "0603 (1608 Metric)"}),
 prod("CL31A106KBHNNNE", "Samsung Electro-Mechanics", {"Capacitance": "10 µF", "Voltage - Rated": "50V", "Temperature Coefficient": "X5R", "Package / Case": "1206 (3216 Metric)"}),
 prod("CL31A106KOHNNNE", "Samsung Electro-Mechanics", {"Capacitance": "10 µF", "Voltage - Rated": "6.3V", "Temperature Coefficient": "X5R", "Package / Case": "1206 (3216 Metric)"}, price=0.05),
 prod("CC0603KRX7R9BB104", "YAGEO", {"Capacitance": "0.1 µF", "Voltage - Rated": "50V", "Temperature Coefficient": "X7R", "Package / Case": "0603 (1608 Metric)"}),
 prod("C0603Y5V104", "Nobody", {"Capacitance": "0.1 µF", "Voltage - Rated": "50V", "Temperature Coefficient": "Y5V", "Package / Case": "0603 (1608 Metric)"}, price=0.01),
 prod("SS14", "onsemi", {"Package / Case": "DO-214AC, SMA", "Supplier Device Package": "SMA"}),
 prod("SS14FL", "onsemi", {"Package / Case": "SOD-123F", "Supplier Device Package": "SOD-123FL"}, price=0.01),
 prod("BAT54S-7-F", "Diodes Incorporated", {"Package / Case": "TO-236-3, SC-59, SOT-23-3", "Supplier Device Package": "SOT-23-3"}),
 prod("BAT54SW-7-F", "Diodes Incorporated", {"Package / Case": "SC-70, SOT-323", "Supplier Device Package": "SOT-323"}, price=0.01),
 prod("SM04B-SRSS-TB(LF)(SN)", "JST Sales America Inc.", {"Number of Positions": "4"}),
 prod("1844223", "Phoenix Contact", {"Number of Positions": "3", "Pitch": "0.138\" (3.50mm)", "Series": ""}, desc="TERM BLK HDR 3POS R/A 3.5MM"),
 prod("1844210", "Phoenix Contact", {"Number of Positions": "2", "Pitch": "0.138\" (3.50mm)", "Series": "MC", "Terminal Block Type": "Header, Male Pins, Shrouded"}, desc="TERM BLK HDR 2POS R/A 3.5MM"),
 prod("USB4125-GF-A", "GCT", {"Connector Type": "USB-C"}),
 prod("0022053141", "Molex", {"Number of Positions": "20", "Number of Rows": "1", "Pitch - Mating": "0.100\" (2.54mm)", "Connector Type": "Header", "Contact Type": "Male Pin", "Mounting Type": "Through Hole, Right Angle", "Style": "Board to Cable/Wire", "Features": "Friction Lock"}, desc="CONN HEADER R/A 20POS 2.54MM", price=0.01),
 prod("0022173202", "Molex", {"Number of Positions": "20", "Number of Rows": "1", "Pitch - Mating": "0.100\" (2.54mm)", "Connector Type": "Receptacle, Bottom Entry", "Contact Type": "Female, Cat Ear", "Mounting Type": "Through Hole", "Style": "Board to Board or Cable"}, desc="CONN RCPT 20POS 0.1 TIN PCB", price=0.01),
 prod("PPPC201LFBN-RC", "Sullins Connector Solutions", {"Number of Positions": "20", "Number of Rows": "1", "Pitch - Mating": "0.100\" (2.54mm)", "Connector Type": "Receptacle", "Contact Type": "Female Socket", "Mounting Type": "Through Hole", "Style": "Board to Board", "Shrouding": "Unshrouded"}, desc="CONN HDR 20POS 0.1 TIN PCB"),
 prod("PPTC201LFBN-RC", "Sullins Connector Solutions", {"Number of Positions": "20", "Number of Rows": "1", "Pitch - Mating": "0.100\" (2.54mm)", "Connector Type": "Header", "Contact Type": "Female Socket", "Mounting Type": "Through Hole", "Style": "Board to Board", "Shrouding": "Unshrouded"}, desc="CONN HDR 20POS 0.1 TIN PCB"),
 prod("SSA-120-S-T", "Samtec Inc.", {"Number of Positions": "20", "Number of Rows": "1", "Pitch - Mating": "0.100\" (2.54mm)", "Connector Type": "Receptacle, Breakaway", "Contact Type": "Female Socket", "Mounting Type": "Through Hole", "Style": "Board to Board", "Shrouding": "Unshrouded"}, desc="CONN HDR 20POS 0.1 TIN PCB"),
 prod("PRPC003SAAN-RC", "Sullins Connector Solutions", {"Number of Positions": "3", "Number of Rows": "1", "Pitch - Mating": "0.100\" (2.54mm)", "Connector Type": "Header", "Contact Type": "Male Pin", "Mounting Type": "Through Hole", "Style": "Board to Board", "Shrouding": "Unshrouded"}, desc="CONN HEADER VERT 3POS 2.54MM"),
 prod("PRPC020SAAN-RC", "Sullins Connector Solutions", {"Number of Positions": "20", "Number of Rows": "1", "Pitch - Mating": "0.100\" (2.54mm)", "Connector Type": "Header", "Mounting Type": "Through Hole", "Style": "Board to Board"}),
 prod("0ZCJ0050AF2E", "Bel Fuse Inc.", {"Current - Hold (Ih) (Max)": "500 mA", "Voltage - Max": "16 V", "Package / Case": "1206 (3216 Metric)"}),
 prod("0ZCJ0100AF2E", "Bel Fuse Inc.", {"Current - Hold (Ih) (Max)": "1 A", "Voltage - Max": "16 V", "Package / Case": "1206 (3216 Metric)"}),
 prod("GJM0225C2A2R2WB01L", "Murata Electronics", {"Capacitance": "2.2 pF", "Voltage - Rated": "100V", "Temperature Coefficient": "C0G, NP0", "Package / Case": "01005 (0402 Metric)"}, price=0.01),
 prod("GJM1555C1H2R2BB01D", "Murata Electronics", {"Capacitance": "2.2 pF", "Voltage - Rated": "50V", "Temperature Coefficient": "C0G, NP0", "Package / Case": "0402 (1005 Metric)"}),
 prod("CL32B475KBUYNWE", "Samsung Electro-Mechanics", {"Capacitance": "4.7 µF", "Voltage - Rated": "50V", "Temperature Coefficient": "X7R", "Package / Case": "1210 (3225 Metric)"}, price=0.05),
 prod("CAP-100V", "Samsung Electro-Mechanics", {"Capacitance": "4.7 µF", "Voltage - Rated": "100V", "Temperature Coefficient": "X7R", "Package / Case": "1210 (3225 Metric)"}),
 prod("MF-R300", "Bourns Inc.", {"Current - Hold (Ih) (Max)": "3 A", "Voltage - Max": "30 V", "Package / Case": "Radial, Disc"}),
 prod("0451003.MRL", "Littelfuse Inc.", {"Package / Case": "2-SMD, Square End Block"}),
 prod("XAL6060-153MEC", "Coilcraft", {"Package / Case": "Nonstandard"}),
 prod("RC0402JR-070RL", "YAGEO", {"Resistance": "0 Ohms", "Tolerance": "Jumper", "Package / Case": "0402 (1005 Metric)"}),
 prod("OLD-10K", "YAGEO", {"Resistance": "10 kOhms", "Tolerance": "±1%", "Package / Case": "0603 (1608 Metric)"}, status="Obsolete", price=0.001),
]
SEEN_KW = []
def search(body):
    SEEN_KW.append(body["Keywords"])
    cf = (body.get("FilterOptionsRequest") or {}).get("CategoryFilter")
    if cf and cf[0]["Id"] not in ("314", "315"):
        raise AssertionError("bad category")
    if body["Keywords"].startswith("CONN"):      # like the live run: DigiKey answers nothing for some words
        return {"Products": []}
    return {"Products": CAT}
details = lambda pn: [p for p in CAT if p["ManufacturerProductNumber"] == pn]

cases = [   # the first eight: wrong or missing picks on stm32-dual-lr2021, 2026-12-26
 ({"key": "C909", "value": "2.2pF", "footprint": "Capacitor_SMD:C_0402_1005Metric", "symbol": "Device:C", "vmin": 25}, "GJM1555C1H2R2BB01D"),
 ({"key": "C105", "value": "4.7uF 100V", "footprint": "Capacitor_SMD:C_1210_3225Metric", "symbol": "Device:C", "vmin": 25}, "CAP-100V"),
 ({"key": "F101", "value": "0451003.MRL 3A 125V", "footprint": "Fuse:Fuse_Littelfuse-NANO2-451_453", "symbol": "Device:Fuse", "vmin": 6}, "0451003.MRL"),
 ({"key": "F102", "value": "Fuse 3A 125V", "footprint": "Fuse:Fuse_Littelfuse-NANO2-451_453", "symbol": "Device:Fuse", "vmin": 6}, ""),
 ({"key": "L201", "value": "15uH XAL6060-153", "footprint": "Inductor_SMD:L_Coilcraft_XAL6060-XXX", "symbol": "Device:L"}, "XAL6060-153MEC"),
 ({"key": "L401", "value": "8.2uH", "footprint": "Inductor_SMD:L_Bourns-SRN6028", "symbol": "Device:L"}, ""),
 ({"key": "R1003", "value": "0R", "footprint": "Resistor_SMD:R_0402_1005Metric", "symbol": "Device:R"}, "RC0402JR-070RL"),
 ({"key": "C907", "value": "DNP", "footprint": "Capacitor_SMD:C_0402_1005Metric", "symbol": "Device:C"}, ""),
 ({"key": "R1", "value": "10k", "footprint": "Resistor_SMD:R_0603_1608Metric", "symbol": "Device:R"}, "RC0603FR-0710KL"),
 ({"key": "R2", "value": "10k 1%", "footprint": "Resistor_SMD:R_0603_1608Metric", "symbol": "Device:R"}, "RC0603FR-0710KL"),
 ({"key": "R3", "value": "330R", "footprint": "Resistor_SMD:R_0603_1608Metric", "symbol": "Device:R"}, "RC0603FR-07330RL"),
 ({"key": "R4", "value": "4.7k", "footprint": "Resistor_SMD:R_0603_1608Metric", "symbol": "Device:R"}, ""),
 ({"key": "C1", "value": "10uF", "footprint": "Capacitor_SMD:C_1206_3216Metric", "symbol": "Device:C", "vmin": 10}, "CL31A106KBHNNNE"),
 ({"key": "C2", "value": "100nF", "footprint": "Capacitor_SMD:C_0603_1608Metric", "symbol": "Device:C", "vmin": 10}, "CC0603KRX7R9BB104"),
 ({"key": "D1", "value": "SS14", "footprint": "Diode_SMD:D_SMA", "symbol": "Diode:SS14"}, "SS14"),
 ({"key": "D3", "value": "BAT54S", "footprint": "Package_TO_SOT_SMD:SOT-23", "symbol": "Diode:BAT54S"}, "BAT54S-7-F"),
 ({"key": "J5", "value": "Qwiic I2C", "footprint": "Connector_JST:JST_SH_SM04B-SRSS-TB_1x04-1MP_P1.00mm_Horizontal", "symbol": "Connector_Generic:Conn_01x04"}, "SM04B-SRSS-TB(LF)(SN)"),
 ({"key": "J3", "value": "PRESSURE P1", "footprint": "Connector_Phoenix_MC:PhoenixContact_MC_1,5_3-G-3.5_1x03_P3.50mm_Horizontal", "symbol": "Connector_Generic:Conn_01x03"}, "1844223"),
 ({"key": "J4", "value": "WELL", "footprint": "Connector_Phoenix_MC:PhoenixContact_MC_1,5_2-G-3.5_1x02_P3.50mm_Horizontal", "symbol": "Connector_Generic:Conn_01x02"}, "1844210"),
 ({"key": "J1", "value": "USB_C_PowerOnly_6P", "footprint": "Connector_USB:USB_C_Receptacle_GCT_USB4125-xx-x_6P_TopMnt_Horizontal", "symbol": "Connector:USB_C_Receptacle_PowerOnly_6P"}, "USB4125-GF-A"),
 ({"key": "J2", "value": "Pico Socket Left", "footprint": "Connector_PinSocket_2.54mm:PinSocket_1x20_P2.54mm_Vertical", "symbol": "Connector_Generic:Conn_01x20"}, "SSA-120-S-T"),
 ({"key": "F1", "value": "Polyfuse_1A_1206", "footprint": "Fuse:Fuse_1206_3216Metric", "symbol": "Device:Polyfuse", "vmin": 5}, "0ZCJ0100AF2E"),
 ({"key": "F2", "value": "PTC 50mA", "footprint": "Fuse:Fuse_0805_2012Metric", "symbol": "Device:Polyfuse", "vmin": 5}, ""),
 ({"key": "J6", "value": "1-Wire", "footprint": "Connector_PinHeader_2.54mm:PinHeader_1x03_P2.54mm_Vertical", "symbol": "Connector_Generic:Conn_01x03"}, "PRPC003SAAN-RC"),
 ({"key": "U1", "value": "LM4040DBZ-3", "footprint": "Package_TO_SOT_SMD:SOT-23", "symbol": "Reference_Voltage:LM4040DBZ-3"}, ""),
 ({"key": "JP1", "value": "SolderJumper_2_Open", "footprint": "Jumper:SolderJumper-2_P1.3mm_Open", "symbol": "Jumper:SolderJumper_2_Open"}, ""),
 ({"key": "D4", "value": "LED_Power", "footprint": "LED_SMD:LED_0603_1608Metric", "symbol": "Device:LED"}, ""),
]
fails = 0
for line, want in cases:
    r = B.lookup(line, search=search, details=details)
    ok = r["mpn"] == want
    fails += not ok
    print(("PASS" if ok else "FAIL"), line["key"], repr(r["mpn"]), r.get("mfr", ""), "|", "; ".join(r.get("why", []))[:110])
print("keywords tried:", len(SEEN_KW)); print("RESULT:", "ALL PASS" if not fails else f"{fails} FAILED")
sys.exit(1 if fails else 0)
