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
 prod("LQP03TN1N1B02D", "Murata Electronics", {"Inductance": "1.1 nH", "Tolerance": "±0.1nH", "Current Rating (Amps)": "750 mA", "Package / Case": "0201 (0603 Metric)"}, price=0.1),
 prod("LQG15HS1N1S02D", "Murata Electronics", {"Inductance": "1.1 nH", "Tolerance": "±0.3nH", "Current Rating (Amps)": "1 A", "Package / Case": "0402 (1005 Metric)"}, price=0.01),
 prod("LQP03TN24NH02D", "Murata Electronics", {"Inductance": "24 nH", "Tolerance": "±3%", "Current Rating (Amps)": "140 mA", "Package / Case": "0201 (0603 Metric)"}, price=0.1),
 prod("LQP03TN24NM02D", "Murata Electronics", {"Inductance": "24 nH", "Tolerance": "±20%", "Current Rating (Amps)": "140 mA", "Package / Case": "0201 (0603 Metric)"}, price=0.01),
 prod("LQG15HS12NJ02D", "Murata Electronics", {"Inductance": "12 nH", "Tolerance": "±5%", "Current Rating (Amps)": "500 mA", "Package / Case": "0402 (1005 Metric)"}, price=0.1),
 prod("LQW-1U2", "Murata Electronics", {"Inductance": "1.2 µH", "Tolerance": "±5%", "Current Rating (Amps)": "300 mA", "Package / Case": "0201 (0603 Metric)"}, price=0.01),
 prod("BLM18KG601SN1D", "Murata Electronics", {"Impedance @ Frequency": "600 Ohms @ 100 MHz", "Current Rating (Max)": "1.3A", "Package / Case": "0603 (1608 Metric)"}),
 prod("BLM18-WEAK", "Murata Electronics", {"Impedance @ Frequency": "600 Ohms @ 100 MHz", "Current Rating (Max)": "200mA", "Package / Case": "0603 (1608 Metric)"}, price=0.01),
 prod("ECS-320-10-37-CKM-TR", "ECS Inc.", {"Type": "MHz Crystal", "Frequency": "32 MHz", "Frequency Tolerance": "±10ppm", "Load Capacitance": "10pF", "ESR (Equivalent Series Resistance)": "60 Ohms", "Package / Case": "4-SMD, No Lead", "Size / Dimension": "0.079\" L x 0.063\" W (2.00mm x 1.60mm)"}),
 prod("FA-128 32.0000MF10Z-W3", "EPSON", {"Type": "MHz Crystal", "Frequency": "32 MHz", "Frequency Tolerance": "±10ppm", "Load Capacitance": "12pF", "Package / Case": "4-SMD, No Lead", "Size / Dimension": "0.079\" L x 0.063\" W (2.00mm x 1.60mm)"}, price=0.01),
 prod("E3X320081X09", "Eaton - Electronics Division", {"Type": "MHz Crystal", "Frequency": "32 MHz", "Frequency Tolerance": "±10ppm", "Load Capacitance": "8pF", "Package / Case": "4-SMD, No Lead", "Size / Dimension": "0.126\" L x 0.098\" W (3.20mm x 2.50mm)"}),
 prod("STM32C542ECU6", "STMicroelectronics", {"Package / Case": "24-UFQFN Exposed Pad"}, stock=0),
 prod("U.FL-R-SMT-1(10)", "Hirose Electric Co Ltd", {"Connector Type": "Receptacle, Male Pin"}),
 prod("U.FL-R-SMT(10)", "Hirose Electric Co Ltd", {"Connector Type": "Receptacle, Male Pin"}, price=0.01),
 prod("USB4105-GF-A-060", "GCT", {"Connector Type": "USB-C"}, price=0.01), prod("USB4105-GF-A", "GCT", {"Connector Type": "USB-C"}),
 prod("B3U-1000P", "Omron Electronics Inc-EMC Div", {}), prod("B3U-1000PM", "Omron Electronics Inc-EMC Div", {}, price=0.01),
 prod("BM02B-SRSS-TB(LF)(SN)", "JST Sales America Inc.", {"Number of Positions": "2"}),
 prod("GRM0335C1E102JA01D", "Murata Electronics", {"Capacitance": "1000 pF", "Voltage - Rated": "25V", "Temperature Coefficient": "C0G, NP0", "Package / Case": "0201 (0603 Metric)"}),
 prod("C0603X7R1E102K030BA", "TDK", {"Capacitance": "1000 pF", "Voltage - Rated": "25V", "Temperature Coefficient": "X7R", "Package / Case": "0201 (0603 Metric)"}, price=0.01),
 prod("CL05A475MP5NRNC", "Samsung Electro-Mechanics", {"Capacitance": "4.7 µF", "Voltage - Rated": "10V", "Temperature Coefficient": "X5R", "Package / Case": "0402 (1005 Metric)"}),
 prod("FTS-104-01-L-S", "Samtec Inc.", {"Number of Positions": "4", "Number of Rows": "1", "Pitch - Mating": "0.050\" (1.27mm)", "Connector Type": "Header", "Contact Type": "Male Pin", "Mounting Type": "Through Hole", "Shrouding": "Unshrouded"}),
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

cases = [   # v1.8: the 17 lines that stayed empty on elrs-gemini-lr2021, and their neighbours
 ({"key": "L410", "value": "1.1nH", "footprint": "Inductor_SMD:L_0201_0603Metric", "symbol": "Device:L", "vmin": 0}, "LQP03TN1N1B02D"),
 ({"key": "L406", "value": "24nH", "footprint": "Inductor_SMD:L_0201_0603Metric", "symbol": "Device:L", "vmin": 0}, "LQP03TN24NH02D"),
 ({"key": "L401", "value": "12nH", "footprint": "Inductor_SMD:L_0402_1005Metric", "symbol": "Device:L", "vmin": 0}, "LQG15HS12NJ02D"),
 ({"key": "L9", "value": "13nH", "footprint": "Inductor_SMD:L_0402_1005Metric", "symbol": "Device:L", "vmin": 0}, ""),
 ({"key": "FB801", "value": "600R", "footprint": "Inductor_SMD:L_0603_1608Metric", "symbol": "Device:FerriteBead", "vmin": 0}, "BLM18KG601SN1D"),
 ({"key": "FB1", "value": "600R", "footprint": "Inductor_SMD:L_0603_1608Metric", "symbol": "Device:L", "vmin": 0}, "BLM18KG601SN1D"),
 ({"key": "Y201", "value": "32MHz 10ppm CL 10pF", "footprint": "Crystal:Crystal_SMD_2016-4Pin_2.0x1.6mm", "symbol": "Device:Crystal_GND24", "vmin": 0}, "ECS-320-10-37-CKM-TR"),
 ({"key": "Y401", "value": "32MHz", "footprint": "Crystal:Crystal_SMD_3225-4Pin_3.2x2.5mm", "symbol": "Device:Crystal_GND24", "vmin": 0}, ""),
 ({"key": "Y402", "value": "32MHz 8pF", "footprint": "Crystal:Crystal_SMD_3225-4Pin_3.2x2.5mm", "symbol": "Device:Crystal_GND24", "vmin": 0}, "E3X320081X09"),
 ({"key": "U201", "value": "STM32C542ECU6", "footprint": "Package_DFN_QFN:QFN-24-1EP_4x4mm_P0.5mm_EP2.7x2.7mm", "symbol": "Connector_Generic:Conn_01x25", "vmin": 0}, "STM32C542ECU6"),
 ({"key": "J401", "value": "U.FL ANT A", "footprint": "Connector_Coaxial:U.FL_Hirose_U.FL-R-SMT-1_Vertical", "symbol": "Connector:Conn_Coaxial", "vmin": 0}, "U.FL-R-SMT-1(10)"),
 ({"key": "J501", "value": "USB-C", "footprint": "Connector_USB:USB_C_Receptacle_GCT_USB4105-xx-A_16P_TopMnt_Horizontal", "symbol": "Connector:USB_C_Receptacle_USB2.0_16P", "vmin": 0}, "USB4105-GF-A"),
 ({"key": "SW401", "value": "BOOT", "footprint": "Button_Switch_SMD:SW_SPST_B3U-1000P", "symbol": "Switch:SW_Push", "vmin": 0}, "B3U-1000P"),
 ({"key": "J601", "value": "BM02B-SRSS-TB FAN", "footprint": "Connector_JST:JST_SH_BM02B-SRSS-TB_1x02-1MP_P1.00mm_Vertical", "symbol": "Connector_Generic:Conn_01x02", "vmin": 0}, "BM02B-SRSS-TB(LF)(SN)"),
 ({"key": "C301", "value": "1nF C0G", "footprint": "Capacitor_SMD:C_0201_0603Metric", "symbol": "Device:C", "vmin": 25}, "GRM0335C1E102JA01D"),
 ({"key": "C205", "value": "4.7uF 6.3V", "footprint": "Capacitor_SMD:C_0402_1005Metric", "symbol": "Device:C", "vmin": 10}, "CL05A475MP5NRNC"),
 ({"key": "J101", "value": "RX TX 5V GND", "footprint": "Connector_PinHeader_1.27mm:PinHeader_1x04_P1.27mm_Vertical", "symbol": "Connector_Generic:Conn_01x04", "vmin": 0}, "FTS-104-01-L-S"),
   # the first eight: wrong or missing picks on stm32-dual-lr2021, 2026-12-26
 ({"key": "C909", "value": "2.2pF", "footprint": "Capacitor_SMD:C_0402_1005Metric", "symbol": "Device:C", "vmin": 25}, "GJM1555C1H2R2BB01D"),
 ({"key": "C105", "value": "4.7uF 100V", "footprint": "Capacitor_SMD:C_1210_3225Metric", "symbol": "Device:C", "vmin": 25}, "CAP-100V"),
 ({"key": "F101", "value": "0451003.MRL 3A 125V", "footprint": "Fuse:Fuse_Littelfuse-NANO2-451_453", "symbol": "Device:Fuse", "vmin": 6}, "0451003.MRL"),
 ({"key": "F102", "value": "Fuse 3A 125V", "footprint": "Fuse:Fuse_Littelfuse-NANO2-451_453", "symbol": "Device:Fuse", "vmin": 6}, "0451003.MRL"),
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
