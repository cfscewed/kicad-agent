# PCB design brief: All blocks

## Goal
test

Design name: `all-blocks`.

Board 140 x 100 mm, 4 layers.

## Module plan (read by the agent)
The agent makes one module per row and joins them by the exact net names below. The parts and wiring of the modules are in the Connections table near the end of this brief. All nets that are not listed here stay inside their module.

| Module | Contents | Parts | Provides | Uses |
|---|---|---|---|---|
| PWR | PWR block | SMAJ51A, LTC4364CMS, CSD19534Q5A x2, INA240A2D | VIN_PROT, BUCK_EN, 3V3, IIN_SENSE, VBAT_SENSE | GND |
| BUCK | BUCK block | LMR38025FSQDRRRQ1 | 5V0 | BUCK_EN, VIN_PROT, GND |
| ORING | ORING block | LTC4412xS6 x3, AO3401A x3, SMAJ15A | VSYS, VBUS, VEXT | 5V0, GND |
| LV | LV block | LMR51610YDBVR |  | VSYS, 3V3, GND |
| MCU | MCU block | STM32C542RCT6 | NRST, FEM_A_VDET, FEM_B_VDET, SPI1_SCK, SPI1_MISO, SPI1_MOSI, RFA_NSS, RFA_BUSY, RFA_NRESET, RFB_NSS, SPI2_SCK, SPI2_MISO, SPI2_MOSI, RFB_BUSY, USB_DM, USB_DP, SWDIO, SWCLK, RFB_NRESET, SWO, RFA_DIO8, RFA_DIO9, RFB_DIO8, RFB_DIO9, FEM_A_EN, FEM_B_EN | 3V3, VBAT_SENSE, IIN_SENSE, VEXT, GND |
| USB | USB block | USBLC6-2SC6, SMAJ5.0A |  | VBUS, USB_DP, USB_DM, GND |
| DBG | DBG block |  |  | 3V3, SWDIO, SWCLK, SWO, NRST, GND |
| LVFEM | LVFEM block | LMR51610YDBVR | 3V6_FEM_A | VSYS, GND |
| LVFEMB | LVFEMB block | LMR51610YDBVR | 3V6_FEM_B | VSYS, GND |
| SW1 | SW1 block | TPS22810DBV | VFEM_A | 3V6_FEM_A, 5V0, FEM_A_EN, GND |
| RADIO | RADIO block | LR2021, TG2520SMN-xx.xxxxxxMhz-xxxxNM | RFA_VR_PA, RFA_RFO_LF, RFA_RFI_LF, RFA_RFI_HF, RFA_RFO_HF, RFA_DIO7, RFA_DIO10, RFA_DIO11 | 3V3, SPI1_SCK, SPI1_MISO, SPI1_MOSI, RFA_NSS, RFA_BUSY, RFA_NRESET, RFA_DIO8, RFA_DIO9, GND |
| MATCH | MATCH block | ESD131-B1-W0201 | RFA_PA_IN, RFA_TR | RFA_RFO_LF, RFA_VR_PA, RFA_RFO_HF, RFA_RFI_LF, RFA_RFI_HF, GND |
| FEM | FEM block | SKY66122-11 |  | RFA_DIO10, RFA_DIO11, RFA_PA_IN, RFA_TR, RFA_DIO7, VFEM_A, FEM_A_VDET, GND |
| SW2 | Copy of SW1: FEM_A = FEM_B | | | |
| RADIO2 | Copy of RADIO: SPI1_ = SPI2_, RFA_ = RFB_, FEM_A = FEM_B | | | |
| MATCH2 | Copy of MATCH: RFA_ = RFB_, FEM_A = FEM_B | | | |
| FEM2 | Copy of FEM: RFA_ = RFB_, FEM_A = FEM_B | | | |

## Rail voltages (highest voltage on each net, for capacitor ratings)
| Net | Max V |
|---|---|
| PWR_VBAT_IN | 50.4 |
| PWR_VBAT_FUSED | 50.4 |
| VIN_PROT | 50.4 |
| VSYS | 13 |
| VEXT | 13 |
| ORING_VEXT_SW | 13 |
| VBUS | 5.5 |
| VFEM_A | 5.5 |

## Mechanical and environment
- Board 140 x 100 mm, 4 layers, rounded corners, 4 x M3 mounting holes.

## Deliverables
KiCad 9 schematic and PCB (4-layer, FR4, 1.6 mm), ERC/DRC reports, BOM with manufacturer part numbers, Gerbers and drill files.

## Parts to use (exact KiCad library names; no searching needed)
| Ref / use | Symbol | Footprint |
|---|---|---|
| XT30 | Connector_Generic:Conn_01x02 | Connector_AMASS:AMASS_XT30U-F_1x02_P5.0mm_Vertical |
| 0451003.MRL 3A 125V | Device:Fuse | Fuse:Fuse_Littelfuse-NANO2-451_453 |
| SMAJ51A | Diode:SMAJ51A | Diode_SMD:D_SMA |
| LTC4364-2 | Power_Management:LTC4364CMS | Package_SO:MSOP-16_3x4.039mm_P0.5mm |
| CSD19534Q5A | Transistor_FET:CSD19534Q5A | Package_TO_SOT_SMD:TDSON-8-1 |
| 20m | Device:R | Resistor_SMD:R_2512_6332Metric |
| 15V | Device:D_Zener | Diode_SMD:D_SOD-123 |
| 100R, 2.2k, 226k, 4.99k, 57.6k, 10k and others | Device:R | Resistor_SMD:R_0603_1608Metric |
| 47nF 100V, 100nF 100V, 2.2uF 25V, 4.7uF, 2.2uF 10V, 10uF 10V and others | Device:C | Capacitor_SMD:C_0805_2012Metric |
| 47nF, 100nF, 100nF 50V, 100nF 25V, 1nF | Device:C | Capacitor_SMD:C_0603_1608Metric |
| 47uF 100V | Device:C_Polarized | Capacitor_SMD:CP_Elec_10x12.5 |
| 4.7uF 100V | Device:C | Capacitor_SMD:C_1210_3225Metric |
| INA240A2D | Amplifier_Current:INA240A2D | Package_SO:SOIC-8_3.9x4.9mm_P1.27mm |
| LMR38025FSQDRRRQ1 | Powell_Auto:LMR38025FSQDRRRQ1 | Package_SON:WSON-12-1EP_3x3mm_P0.5mm_EP1.5x2.5mm_ThermalVias |
| 15uH XAL6060-153 | Device:L | Inductor_SMD:L_Coilcraft_XAL6060-XXX |
| 22uF, 22uF 25V | Device:C | Capacitor_SMD:C_1206_3216Metric |
| 0R | Device:R | Resistor_SMD:R_1206_3216Metric |
| 5V0, GND, 3V3, 3V6_FEM_A, 3V6_FEM_B, RFA_VR_PA and others | Connector:TestPoint | TestPoint:TestPoint_Pad_D1.0mm |
| LTC4412 | Power_Management:LTC4412xS6 | Package_TO_SOT_SMD:TSOT-23-6 |
| AO3401A | Transistor_FET:AO3401A | Package_TO_SOT_SMD:SOT-23 |
| VEXT | Connector_Generic:Conn_01x02 | Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical |
| VEXT_EN | Jumper:Jumper_2_Open | Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical |
| SMAJ15A | Diode:SMAJ15A | Diode_SMD:D_SMA |
| LMR51610YDBVR | Powell_Auto:LMR51610YDBVR | Package_TO_SOT_SMD:SOT-23-6 |
| 8.2uH | Device:L | Inductor_SMD:L_Bourns-SRN6028 |
| STM32C542RCT6 | Powell_Auto:STM32C542RCT6 | Powell_Auto:LQFP-64_10x10mm_P0.5mm |
| 100nF, 1uF, 10pF, 2.2uF, 1nF, 47pF and others | Device:C | Capacitor_SMD:C_0402_1005Metric |
| 32MHz | Device:Crystal_GND24 | Crystal:Crystal_SMD_3225-4Pin_3.2x2.5mm |
| 32.768kHz | Device:Crystal | Crystal:Crystal_SMD_2012-2Pin_2.0x1.2mm |
| RESET, BOOT | Switch:SW_Push | Button_Switch_SMD:SW_SPST_B3U-1000P |
| 10k, 1k, 470R, 220R, 430R, 12R and others | Device:R | Resistor_SMD:R_0402_1005Metric |
| GREEN, LED | Device:LED | LED_SMD:LED_0603_1608Metric |
| SPARE IO | Connector_Generic:Conn_02x07_Odd_Even | Connector_PinHeader_2.54mm:PinHeader_2x07_P2.54mm_Vertical |
| BM04B-GHS-TBT HOST | Connector_Generic_MountingPin:Conn_01x04_MountingPin | Connector_JST:JST_GH_BM04B-GHS-TBT_1x04-1MP_P1.25mm_Vertical |
| CONSOLE | Connector_Generic:Conn_01x04 | Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical |
| USB-C | Connector:USB_C_Receptacle_USB2.0_16P | Connector_USB:USB_C_Receptacle_GCT_USB4105-xx-A_16P_TopMnt_Horizontal |
| USBLC6-2SC6 | Power_Protection:USBLC6-2SC6 | Package_TO_SOT_SMD:SOT-23-6 |
| SMAJ5.0A | Diode:SMAJ5.0A | Diode_SMD:D_SMA |
| SWD | Connector:Conn_ARM_JTAG_SWD_10 | Connector_PinHeader_1.27mm:PinHeader_2x05_P1.27mm_Vertical_SMD |
| TC2030 | Connector:Conn_ARM_SWD_TagConnect_TC2030-NL | Connector:Tag-Connect_TC2030-IDC-NL_2x03_P1.27mm_Vertical |
| FEM A FEED | Jumper:SolderJumper_3_Bridged12 | Jumper:SolderJumper-3_P1.3mm_Bridged12_RoundedPad1.0x1.5mm |
| TPS22810 | Power_Management:TPS22810DBV | Package_TO_SOT_SMD:SOT-23-6 |
| LR2021 | Powell_RF:LR2021 | Package_DFN_QFN:QFN-32-1EP_5x5mm_P0.5mm_EP3.7x3.7mm |
| 2.2uH LQM18PN2R2MGH | Device:L | Inductor_SMD:L_0603_1608Metric |
| 600R | Device:FerriteBead | Inductor_SMD:L_0603_1608Metric |
| TG2520SMN-32.0000M-ECGNNM0 | Oscillator:TG2520SMN-xx.xxxxxxMhz-xxxxNM | Oscillator:Oscillator_SMD_SeikoEpson_TG2520SMN-xxx-xxxxxx-4Pin_2.5x2.0mm |
| 47nH, 18nH, 4.7nH, 24nH, 1.5nH, 1.6nH and others | Device:L | Inductor_SMD:L_0402_1005Metric |
| SMA 2G4, SMA LF | Connector:Conn_Coaxial | Connector_Coaxial:SMA_Amphenol_132289_EdgeMount |
| DNP | Diode:ESD131-B1-W0201 | Diode_SMD:Infineon_SG-WLL-2-3_0.58x0.28_P0.36mm |
| SKY66122-11 | Powell_Auto:SKY66122-11 | Package_DFN_QFN:QFN-36-1EP_6x6mm_P0.5mm_EP3.7x3.7mm |
| mounting holes | Mechanical:MountingHole | MountingHole:MountingHole_3.2mm_M3 |

## Connections (read by the agent)
Every part of these modules with its exact pin connections (233 parts in this table). The agent builds these modules from this table; the model does not design them. Change a value or a connection here and run again. Pins not listed are left open.

| Module | Ref | Value | Lib symbol | Lib footprint | Pins |
|---|---|---|---|---|---|
| PWR | J101 | XT30 | Connector_Generic:Conn_01x02 | Connector_AMASS:AMASS_XT30U-F_1x02_P5.0mm_Vertical | 1=PWR_VBAT_IN, 2=GND |
| PWR | F101 | 0451003.MRL 3A 125V | Device:Fuse | Fuse:Fuse_Littelfuse-NANO2-451_453 | 1=PWR_VBAT_IN, 2=PWR_VBAT_FUSED |
| PWR | D101 | SMAJ51A | Diode:SMAJ51A | Diode_SMD:D_SMA | 1=PWR_VBAT_FUSED, 2=GND |
| PWR | U101 | LTC4364-2 | Power_Management:LTC4364CMS | Package_SO:MSOP-16_3x4.039mm_P0.5mm | 1=VIN_PROT, 2=PWR_SENSE_NODE, 4=PWR_DGATE, 5=PWR_HS_SOURCE, 6=PWR_HGATE, 8=PWR_VCC_HS, 10=PWR_UV_DIV, 11=GND, 12=GND, 14=BUCK_EN, 15=PWR_TMR, 16=PWR_HS_FB |
| PWR | Q101 | CSD19534Q5A | Transistor_FET:CSD19534Q5A | Package_TO_SOT_SMD:TDSON-8-1 | 1=PWR_HS_SOURCE, 2=PWR_HS_SOURCE, 3=PWR_HS_SOURCE, 4=PWR_HGATE, 5=PWR_VBAT_FUSED |
| PWR | Q102 | CSD19534Q5A | Transistor_FET:CSD19534Q5A | Package_TO_SOT_SMD:TDSON-8-1 | 1=PWR_HS_SOURCE, 2=PWR_HS_SOURCE, 3=PWR_HS_SOURCE, 4=PWR_DGATE, 5=PWR_SENSE_NODE |
| PWR | R101 | 20m | Device:R | Resistor_SMD:R_2512_6332Metric | 1=PWR_SENSE_NODE, 2=VIN_PROT |
| PWR | D102 | 15V | Device:D_Zener | Diode_SMD:D_SOD-123 | 1=PWR_HGATE, 2=PWR_HS_SOURCE |
| PWR | D103 | 15V | Device:D_Zener | Diode_SMD:D_SOD-123 | 1=PWR_DGATE, 2=PWR_HS_SOURCE |
| PWR | R102 | 100R | Device:R | Resistor_SMD:R_0603_1608Metric | 1=PWR_HGATE, 2=PWR_HG_RC |
| PWR | C101 | 47nF 100V | Device:C | Capacitor_SMD:C_0805_2012Metric | 1=PWR_HG_RC, 2=GND |
| PWR | R103 | 2.2k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=PWR_VBAT_FUSED, 2=PWR_VCC_HS |
| PWR | C102 | 100nF 100V | Device:C | Capacitor_SMD:C_0805_2012Metric | 1=PWR_VCC_HS, 2=GND |
| PWR | R104 | 226k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=VIN_PROT, 2=PWR_HS_FB |
| PWR | R105 | 4.99k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=PWR_HS_FB, 2=GND |
| PWR | R106 | 57.6k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=PWR_VBAT_FUSED, 2=PWR_UV_DIV |
| PWR | R107 | 10k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=PWR_UV_DIV, 2=GND |
| PWR | C103 | 47nF | Device:C | Capacitor_SMD:C_0603_1608Metric | 1=PWR_TMR, 2=GND |
| PWR | C104 | 47uF 100V | Device:C_Polarized | Capacitor_SMD:CP_Elec_10x12.5 | 1=VIN_PROT, 2=GND |
| PWR | C105 | 4.7uF 100V | Device:C | Capacitor_SMD:C_1210_3225Metric | 1=VIN_PROT, 2=GND |
| PWR | C106 | 4.7uF 100V | Device:C | Capacitor_SMD:C_1210_3225Metric | 1=VIN_PROT, 2=GND |
| PWR | U102 | INA240A2D | Amplifier_Current:INA240A2D | Package_SO:SOIC-8_3.9x4.9mm_P1.27mm | 1=VIN_PROT, 2=GND, 3=GND, 4=GND, 5=PWR_INA_OUT, 6=3V3, 7=GND, 8=PWR_SENSE_NODE |
| PWR | C107 | 100nF | Device:C | Capacitor_SMD:C_0603_1608Metric | 1=3V3, 2=GND |
| PWR | R108 | 1k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=PWR_INA_OUT, 2=IIN_SENSE |
| PWR | C108 | 100nF | Device:C | Capacitor_SMD:C_0603_1608Metric | 1=IIN_SENSE, 2=GND |
| PWR | R109 | 180k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=VIN_PROT, 2=VBAT_SENSE |
| PWR | R110 | 10k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=VBAT_SENSE, 2=GND |
| PWR | C109 | 100nF | Device:C | Capacitor_SMD:C_0603_1608Metric | 1=VBAT_SENSE, 2=GND |
| BUCK | U201 | LMR38025FSQDRRRQ1 | Powell_Auto:LMR38025FSQDRRRQ1 | Package_SON:WSON-12-1EP_3x3mm_P0.5mm_EP1.5x2.5mm_ThermalVias | 1=GND, 2=GND, 3=BUCK_EN, 5=VIN_PROT, 6=VIN_PROT, 7=BUCK_RT5, 8=BUCK_FB5, 9=BUCK_PG5, 10=BUCK_BOOT5, 11=BUCK_SW5, 12=BUCK_SW5, 13=GND |
| BUCK | R201 | 64.9k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=BUCK_RT5, 2=GND |
| BUCK | L201 | 15uH XAL6060-153 | Device:L | Inductor_SMD:L_Coilcraft_XAL6060-XXX | 1=BUCK_SW5, 2=BUCK_5V0_OUT |
| BUCK | R202 | 100k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=BUCK_5V0_OUT, 2=BUCK_FB5 |
| BUCK | R203 | 24.9k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=BUCK_FB5, 2=GND |
| BUCK | C201 | 100nF | Device:C | Capacitor_SMD:C_0603_1608Metric | 1=BUCK_BOOT5, 2=BUCK_SW5 |
| BUCK | C202 | 4.7uF 100V | Device:C | Capacitor_SMD:C_1210_3225Metric | 1=VIN_PROT, 2=GND |
| BUCK | C203 | 4.7uF 100V | Device:C | Capacitor_SMD:C_1210_3225Metric | 1=VIN_PROT, 2=GND |
| BUCK | C204 | 100nF 100V | Device:C | Capacitor_SMD:C_0805_2012Metric | 1=VIN_PROT, 2=GND |
| BUCK | C205 | 22uF | Device:C | Capacitor_SMD:C_1206_3216Metric | 1=BUCK_5V0_OUT, 2=GND |
| BUCK | C206 | 22uF | Device:C | Capacitor_SMD:C_1206_3216Metric | 1=BUCK_5V0_OUT, 2=GND |
| BUCK | C207 | 22uF | Device:C | Capacitor_SMD:C_1206_3216Metric | 1=BUCK_5V0_OUT, 2=GND |
| BUCK | R204 | 100k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=VIN_PROT, 2=BUCK_EN |
| BUCK | R205 | 16.9k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=BUCK_EN, 2=GND |
| BUCK | R206 | 100k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=BUCK_PG5, 2=BUCK_5V0_OUT |
| BUCK | R207 | 0R | Device:R | Resistor_SMD:R_1206_3216Metric | 1=BUCK_5V0_OUT, 2=5V0 |
| BUCK | TP201 | 5V0 | Connector:TestPoint | TestPoint:TestPoint_Pad_D1.0mm | 1=5V0 |
| BUCK | TP202 | GND | Connector:TestPoint | TestPoint:TestPoint_Pad_D1.0mm | 1=GND |
| ORING | U301 | LTC4412 | Power_Management:LTC4412xS6 | Package_TO_SOT_SMD:TSOT-23-6 | 1=5V0, 2=GND, 3=GND, 5=ORING_OR_G0, 6=VSYS |
| ORING | Q301 | AO3401A | Transistor_FET:AO3401A | Package_TO_SOT_SMD:SOT-23 | 1=ORING_OR_G0, 2=VSYS, 3=5V0 |
| ORING | C301 | 100nF 50V | Device:C | Capacitor_SMD:C_0603_1608Metric | 1=5V0, 2=GND |
| ORING | U302 | LTC4412 | Power_Management:LTC4412xS6 | Package_TO_SOT_SMD:TSOT-23-6 | 1=VBUS, 2=GND, 3=GND, 5=ORING_OR_G1, 6=VSYS |
| ORING | Q302 | AO3401A | Transistor_FET:AO3401A | Package_TO_SOT_SMD:SOT-23 | 1=ORING_OR_G1, 2=VSYS, 3=VBUS |
| ORING | C302 | 100nF 50V | Device:C | Capacitor_SMD:C_0603_1608Metric | 1=VBUS, 2=GND |
| ORING | U303 | LTC4412 | Power_Management:LTC4412xS6 | Package_TO_SOT_SMD:TSOT-23-6 | 1=ORING_VEXT_SW, 2=GND, 3=GND, 5=ORING_OR_G2, 6=VSYS |
| ORING | Q303 | AO3401A | Transistor_FET:AO3401A | Package_TO_SOT_SMD:SOT-23 | 1=ORING_OR_G2, 2=VSYS, 3=ORING_VEXT_SW |
| ORING | C303 | 100nF 50V | Device:C | Capacitor_SMD:C_0603_1608Metric | 1=ORING_VEXT_SW, 2=GND |
| ORING | J301 | VEXT | Connector_Generic:Conn_01x02 | Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical | 1=VEXT, 2=GND |
| ORING | JP301 | VEXT_EN | Jumper:Jumper_2_Open | Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical | 1=VEXT, 2=ORING_VEXT_SW |
| ORING | D301 | SMAJ15A | Diode:SMAJ15A | Diode_SMD:D_SMA | 1=VEXT, 2=GND |
| ORING | C304 | 22uF 25V | Device:C | Capacitor_SMD:C_1206_3216Metric | 1=VSYS, 2=GND |
| ORING | C305 | 22uF 25V | Device:C | Capacitor_SMD:C_1206_3216Metric | 1=VSYS, 2=GND |
| LV | U401 | LMR51610YDBVR | Powell_Auto:LMR51610YDBVR | Package_TO_SOT_SMD:SOT-23-6 | 1=LV_B0_CB, 2=GND, 3=LV_B0_FB, 4=LV_B0_EN, 5=VSYS, 6=LV_B0_SW |
| LV | L401 | 8.2uH | Device:L | Inductor_SMD:L_Bourns-SRN6028 | 1=LV_B0_SW, 2=LV_3V3_OUT |
| LV | C401 | 2.2uF 25V | Device:C | Capacitor_SMD:C_0805_2012Metric | 1=VSYS, 2=GND |
| LV | C402 | 100nF 25V | Device:C | Capacitor_SMD:C_0603_1608Metric | 1=VSYS, 2=GND |
| LV | C403 | 22uF | Device:C | Capacitor_SMD:C_1206_3216Metric | 1=LV_3V3_OUT, 2=GND |
| LV | C404 | 100nF | Device:C | Capacitor_SMD:C_0603_1608Metric | 1=LV_B0_CB, 2=LV_B0_SW |
| LV | R401 | 100k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=VSYS, 2=LV_B0_EN |
| LV | R402 | 69.8k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=LV_3V3_OUT, 2=LV_B0_FB |
| LV | R403 | 22.1k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=LV_B0_FB, 2=GND |
| LV | R404 | 0R | Device:R | Resistor_SMD:R_1206_3216Metric | 1=LV_3V3_OUT, 2=3V3 |
| LV | TP401 | 3V3 | Connector:TestPoint | TestPoint:TestPoint_Pad_D1.0mm | 1=3V3 |
| LV | TP402 | GND | Connector:TestPoint | TestPoint:TestPoint_Pad_D1.0mm | 1=GND |
| MCU | U501 | STM32C542RCT6 | Powell_Auto:STM32C542RCT6 | Powell_Auto:LQFP-64_10x10mm_P0.5mm | 1=PE2, 2=PC13, 3=LSE_IN, 4=LSE_OUT, 5=HSE_IN, 6=HSE_OUT, 7=NRST, 8=PC0, 9=PC1, 10=PC2, 11=PC3, 12=GND, 13=3V3, 14=FEM_A_VDET, 15=FEM_B_VDET, 16=HOST_TX, 17=HOST_RX, 18=GND, 19=3V3, 20=VBAT_SENSE, 21=SPI1_SCK, 22=SPI1_MISO, 23=SPI1_MOSI, 24=PC4, 25=PC5, 26=IIN_SENSE, 27=RFA_NSS, 28=RFA_BUSY, 29=RFA_NRESET, 30=VCAP, 31=GND, 32=3V3, 33=RFB_NSS, 34=SPI2_SCK, 35=SPI2_MISO, 36=SPI2_MOSI, 37=LED_A_TX, 38=LED_A_RX, 39=LED_B_TX, 40=LED_B_RX, 41=RFB_BUSY, 42=CON_TX, 43=CON_RX, 44=USB_DM, 45=USB_DP, 46=SWDIO, 47=GND, 48=3V3, 49=SWCLK, 50=RFB_NRESET, 51=PC10, 52=PC11, 53=PC12, 54=PD2, 55=SWO, 56=RFA_DIO8, 57=RFA_DIO9, 58=RFB_DIO8, 59=RFB_DIO9, 60=BOOT0, 61=FEM_A_EN, 62=FEM_B_EN, 63=GND, 64=3V3 |
| MCU | C501 | 100nF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=3V3, 2=GND |
| MCU | C502 | 100nF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=3V3, 2=GND |
| MCU | C503 | 100nF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=3V3, 2=GND |
| MCU | C504 | 100nF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=3V3, 2=GND |
| MCU | C505 | 100nF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=3V3, 2=GND |
| MCU | C506 | 4.7uF | Device:C | Capacitor_SMD:C_0805_2012Metric | 1=3V3, 2=GND |
| MCU | C507 | 1uF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=3V3, 2=GND |
| MCU | C508 | 2.2uF 10V | Device:C | Capacitor_SMD:C_0805_2012Metric | 1=VCAP, 2=GND |
| MCU | Y501 | 32MHz | Device:Crystal_GND24 | Crystal:Crystal_SMD_3225-4Pin_3.2x2.5mm | 1=HSE_IN, 2=GND, 3=HSE_OUT, 4=GND |
| MCU | Y502 | 32.768kHz | Device:Crystal | Crystal:Crystal_SMD_2012-2Pin_2.0x1.2mm | 1=LSE_IN, 2=LSE_OUT |
| MCU | C509 | 10pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=HSE_IN, 2=GND |
| MCU | C510 | 10pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=HSE_OUT, 2=GND |
| MCU | C511 | 10pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=LSE_IN, 2=GND |
| MCU | C512 | 10pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=LSE_OUT, 2=GND |
| MCU | C513 | 100nF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=NRST, 2=GND |
| MCU | SW501 | RESET | Switch:SW_Push | Button_Switch_SMD:SW_SPST_B3U-1000P | 1=NRST, 2=GND |
| MCU | R501 | 10k | Device:R | Resistor_SMD:R_0402_1005Metric | 1=BOOT0, 2=GND |
| MCU | SW502 | BOOT | Switch:SW_Push | Button_Switch_SMD:SW_SPST_B3U-1000P | 1=BOOT0, 2=3V3 |
| MCU | R502 | 1k | Device:R | Resistor_SMD:R_0402_1005Metric | 1=3V3, 2=PWR_LED_A |
| MCU | D501 | GREEN | Device:LED | LED_SMD:LED_0603_1608Metric | 1=GND, 2=PWR_LED_A |
| MCU | R503 | 1k | Device:R | Resistor_SMD:R_0402_1005Metric | 1=LED_A_TX, 2=LED_A_TX_A |
| MCU | D502 | LED | Device:LED | LED_SMD:LED_0603_1608Metric | 1=GND, 2=LED_A_TX_A |
| MCU | R504 | 1k | Device:R | Resistor_SMD:R_0402_1005Metric | 1=LED_A_RX, 2=LED_A_RX_A |
| MCU | D503 | LED | Device:LED | LED_SMD:LED_0603_1608Metric | 1=GND, 2=LED_A_RX_A |
| MCU | R505 | 1k | Device:R | Resistor_SMD:R_0402_1005Metric | 1=LED_B_TX, 2=LED_B_TX_A |
| MCU | D504 | LED | Device:LED | LED_SMD:LED_0603_1608Metric | 1=GND, 2=LED_B_TX_A |
| MCU | R506 | 1k | Device:R | Resistor_SMD:R_0402_1005Metric | 1=LED_B_RX, 2=LED_B_RX_A |
| MCU | D505 | LED | Device:LED | LED_SMD:LED_0603_1608Metric | 1=GND, 2=LED_B_RX_A |
| MCU | J501 | SPARE IO | Connector_Generic:Conn_02x07_Odd_Even | Connector_PinHeader_2.54mm:PinHeader_2x07_P2.54mm_Vertical | 1=3V3, 2=PE2, 3=PC13, 4=PC0, 5=PC1, 6=PC2, 7=PC3, 8=PC4, 9=PC5, 10=PC10, 11=PC11, 12=PC12, 13=PD2, 14=GND |
| MCU | J542 | BM04B-GHS-TBT HOST | Connector_Generic_MountingPin:Conn_01x04_MountingPin | Connector_JST:JST_GH_BM04B-GHS-TBT_1x04-1MP_P1.25mm_Vertical | 1=VEXT, 2=HOST_TX, 3=HOST_RX, 4=GND, MP=GND |
| MCU | J543 | CONSOLE | Connector_Generic:Conn_01x04 | Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical | 1=3V3, 2=CON_TX, 3=CON_RX, 4=GND |
| USB | J601 | USB-C | Connector:USB_C_Receptacle_USB2.0_16P | Connector_USB:USB_C_Receptacle_GCT_USB4105-xx-A_16P_TopMnt_Horizontal | A1=GND, A12=GND, A4=VBUS, A5=USB_CC1, A6=USB_DP, A7=USB_DM, A9=VBUS, B1=GND, B12=GND, B4=VBUS, B5=USB_CC2, B6=USB_DP, B7=USB_DM, B9=VBUS, S1=GND |
| USB | R601 | 5.1k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=USB_CC1, 2=GND |
| USB | R602 | 5.1k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=USB_CC2, 2=GND |
| USB | U601 | USBLC6-2SC6 | Power_Protection:USBLC6-2SC6 | Package_TO_SOT_SMD:SOT-23-6 | 1=USB_DP, 2=GND, 3=USB_DM, 4=USB_DM, 5=VBUS, 6=USB_DP |
| USB | D601 | SMAJ5.0A | Diode:SMAJ5.0A | Diode_SMD:D_SMA | 1=VBUS, 2=GND |
| USB | C601 | 4.7uF | Device:C | Capacitor_SMD:C_0805_2012Metric | 1=VBUS, 2=GND |
| DBG | J701 | SWD | Connector:Conn_ARM_JTAG_SWD_10 | Connector_PinHeader_1.27mm:PinHeader_2x05_P1.27mm_Vertical_SMD | 1=3V3, 2=SWDIO, 3=GND, 4=SWCLK, 5=GND, 6=SWO, 9=GND, 10=NRST |
| DBG | J702 | TC2030 | Connector:Conn_ARM_SWD_TagConnect_TC2030-NL | Connector:Tag-Connect_TC2030-IDC-NL_2x03_P1.27mm_Vertical | 1=3V3, 2=SWDIO, 3=NRST, 4=SWCLK, 5=GND, 6=SWO |
| LVFEM | U801 | LMR51610YDBVR | Powell_Auto:LMR51610YDBVR | Package_TO_SOT_SMD:SOT-23-6 | 1=LVFEM_B0_CB, 2=GND, 3=LVFEM_B0_FB, 4=LVFEM_B0_EN, 5=VSYS, 6=LVFEM_B0_SW |
| LVFEM | L801 | 8.2uH | Device:L | Inductor_SMD:L_Bourns-SRN6028 | 1=LVFEM_B0_SW, 2=LVFEM_3V3_OUT |
| LVFEM | C801 | 2.2uF 25V | Device:C | Capacitor_SMD:C_0805_2012Metric | 1=VSYS, 2=GND |
| LVFEM | C802 | 100nF 25V | Device:C | Capacitor_SMD:C_0603_1608Metric | 1=VSYS, 2=GND |
| LVFEM | C803 | 22uF | Device:C | Capacitor_SMD:C_1206_3216Metric | 1=LVFEM_3V3_OUT, 2=GND |
| LVFEM | C804 | 100nF | Device:C | Capacitor_SMD:C_0603_1608Metric | 1=LVFEM_B0_CB, 2=LVFEM_B0_SW |
| LVFEM | R801 | 100k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=VSYS, 2=LVFEM_B0_EN |
| LVFEM | R802 | 69.8k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=LVFEM_3V3_OUT, 2=LVFEM_B0_FB |
| LVFEM | R803 | 22.1k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=LVFEM_B0_FB, 2=GND |
| LVFEM | R804 | 0R | Device:R | Resistor_SMD:R_1206_3216Metric | 1=LVFEM_3V3_OUT, 2=3V6_FEM_A |
| LVFEM | TP801 | 3V6_FEM_A | Connector:TestPoint | TestPoint:TestPoint_Pad_D1.0mm | 1=3V6_FEM_A |
| LVFEM | TP802 | GND | Connector:TestPoint | TestPoint:TestPoint_Pad_D1.0mm | 1=GND |
| LVFEMB | U901 | LMR51610YDBVR | Powell_Auto:LMR51610YDBVR | Package_TO_SOT_SMD:SOT-23-6 | 1=LVFEMB_B0_CB, 2=GND, 3=LVFEMB_B0_FB, 4=LVFEMB_B0_EN, 5=VSYS, 6=LVFEMB_B0_SW |
| LVFEMB | L901 | 8.2uH | Device:L | Inductor_SMD:L_Bourns-SRN6028 | 1=LVFEMB_B0_SW, 2=LVFEMB_3V3_OUT |
| LVFEMB | C901 | 2.2uF 25V | Device:C | Capacitor_SMD:C_0805_2012Metric | 1=VSYS, 2=GND |
| LVFEMB | C902 | 100nF 25V | Device:C | Capacitor_SMD:C_0603_1608Metric | 1=VSYS, 2=GND |
| LVFEMB | C903 | 22uF | Device:C | Capacitor_SMD:C_1206_3216Metric | 1=LVFEMB_3V3_OUT, 2=GND |
| LVFEMB | C904 | 100nF | Device:C | Capacitor_SMD:C_0603_1608Metric | 1=LVFEMB_B0_CB, 2=LVFEMB_B0_SW |
| LVFEMB | R901 | 100k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=VSYS, 2=LVFEMB_B0_EN |
| LVFEMB | R902 | 69.8k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=LVFEMB_3V3_OUT, 2=LVFEMB_B0_FB |
| LVFEMB | R903 | 22.1k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=LVFEMB_B0_FB, 2=GND |
| LVFEMB | R904 | 0R | Device:R | Resistor_SMD:R_1206_3216Metric | 1=LVFEMB_3V3_OUT, 2=3V6_FEM_B |
| LVFEMB | TP901 | 3V6_FEM_B | Connector:TestPoint | TestPoint:TestPoint_Pad_D1.0mm | 1=3V6_FEM_B |
| LVFEMB | TP902 | GND | Connector:TestPoint | TestPoint:TestPoint_Pad_D1.0mm | 1=GND |
| SW1 | JP1001 | FEM A FEED | Jumper:SolderJumper_3_Bridged12 | Jumper:SolderJumper-3_P1.3mm_Bridged12_RoundedPad1.0x1.5mm | 1=3V6_FEM_A, 2=SW1_FEMA_FEED, 3=5V0 |
| SW1 | U1001 | TPS22810 | Power_Management:TPS22810DBV | Package_TO_SOT_SMD:SOT-23-6 | 1=SW1_FEMA_FEED, 2=GND, 3=FEM_A_EN, 4=SW1_CT_A, 5=VFEM_A, 6=VFEM_A |
| SW1 | R1001 | 100k | Device:R | Resistor_SMD:R_0603_1608Metric | 1=FEM_A_EN, 2=GND |
| SW1 | C1001 | 1nF | Device:C | Capacitor_SMD:C_0603_1608Metric | 1=SW1_CT_A, 2=GND |
| SW1 | C1002 | 10uF 10V | Device:C | Capacitor_SMD:C_0805_2012Metric | 1=SW1_FEMA_FEED, 2=GND |
| SW1 | C1003 | 10uF 10V | Device:C | Capacitor_SMD:C_0805_2012Metric | 1=VFEM_A, 2=GND |
| RADIO | U1101 | LR2021 | Powell_RF:LR2021 | Package_DFN_QFN:QFN-32-1EP_5x5mm_P0.5mm_EP3.7x3.7mm | 1=RFA_VR_PA, 2=RADIO_VPAX, 4=RADIO_XTA, 6=RADIO_VTCXO, 7=RADIO_LR_DIO11, 8=RADIO_LR_DIO10, 9=RADIO_LR_DIO9, 10=RADIO_LR_DIO8, 11=RADIO_LR_DIO7, 12=RADIO_VDCC, 13=RADIO_VPAX, 14=RADIO_LXB, 15=GND, 16=RADIO_LXA, 17=3V3, 18=RADIO_DIO6, 19=RADIO_DIO5, 20=RADIO_LR_NRESET, 21=RADIO_LR_MISO, 22=RADIO_LR_MOSI, 23=RADIO_LR_SCK, 24=RADIO_LR_NSS, 25=RADIO_LR_BUSY, 26=RADIO_VDCC, 27=RFA_RFO_LF, 28=RFA_RFO_LF, 29=RFA_RFI_LF, 30=GND, 31=RFA_RFI_HF, 32=RFA_RFO_HF, 33=GND |
| RADIO | R1101 | 470R | Device:R | Resistor_SMD:R_0402_1005Metric | 1=RADIO_LR_SCK, 2=SPI1_SCK |
| RADIO | R1102 | 470R | Device:R | Resistor_SMD:R_0402_1005Metric | 1=RADIO_LR_MISO, 2=SPI1_MISO |
| RADIO | R1103 | 470R | Device:R | Resistor_SMD:R_0402_1005Metric | 1=RADIO_LR_MOSI, 2=SPI1_MOSI |
| RADIO | R1104 | 470R | Device:R | Resistor_SMD:R_0402_1005Metric | 1=RADIO_LR_NSS, 2=RFA_NSS |
| RADIO | R1105 | 470R | Device:R | Resistor_SMD:R_0402_1005Metric | 1=RADIO_LR_BUSY, 2=RFA_BUSY |
| RADIO | R1106 | 470R | Device:R | Resistor_SMD:R_0402_1005Metric | 1=RADIO_LR_NRESET, 2=RFA_NRESET |
| RADIO | R1107 | 470R | Device:R | Resistor_SMD:R_0402_1005Metric | 1=RADIO_LR_DIO7, 2=RFA_DIO7 |
| RADIO | R1108 | 470R | Device:R | Resistor_SMD:R_0402_1005Metric | 1=RADIO_LR_DIO8, 2=RFA_DIO8 |
| RADIO | R1109 | 470R | Device:R | Resistor_SMD:R_0402_1005Metric | 1=RADIO_LR_DIO9, 2=RFA_DIO9 |
| RADIO | R1110 | 470R | Device:R | Resistor_SMD:R_0402_1005Metric | 1=RADIO_LR_DIO10, 2=RFA_DIO10 |
| RADIO | R1111 | 470R | Device:R | Resistor_SMD:R_0402_1005Metric | 1=RADIO_LR_DIO11, 2=RFA_DIO11 |
| RADIO | R1112 | 10k | Device:R | Resistor_SMD:R_0402_1005Metric | 1=3V3, 2=RFA_NSS |
| RADIO | R1113 | 10k | Device:R | Resistor_SMD:R_0402_1005Metric | 1=3V3, 2=RFA_NRESET |
| RADIO | C1101 | 100nF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=3V3, 2=GND |
| RADIO | C1102 | 4.7uF | Device:C | Capacitor_SMD:C_0805_2012Metric | 1=3V3, 2=GND |
| RADIO | L1101 | 2.2uH LQM18PN2R2MGH | Device:L | Inductor_SMD:L_0603_1608Metric | 1=RADIO_LXA, 2=RADIO_LXB |
| RADIO | C1103 | 1uF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=RADIO_VDCC, 2=GND |
| RADIO | C1104 | 1uF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=RADIO_VDCC, 2=GND |
| RADIO | C1105 | 2.2uF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=RADIO_VPAX, 2=GND |
| RADIO | C1106 | 2.2uF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=RADIO_VPAX, 2=GND |
| RADIO | C1107 | 1nF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=RFA_VR_PA, 2=GND |
| RADIO | TP1101 | RFA_VR_PA | Connector:TestPoint | TestPoint:TestPoint_Pad_D1.0mm | 1=RFA_VR_PA |
| RADIO | TP1102 | RADIO_DIO5 | Connector:TestPoint | TestPoint:TestPoint_Pad_D1.0mm | 1=RADIO_DIO5 |
| RADIO | TP1103 | RADIO_DIO6 | Connector:TestPoint | TestPoint:TestPoint_Pad_D1.0mm | 1=RADIO_DIO6 |
| RADIO | FB1101 | 600R | Device:FerriteBead | Inductor_SMD:L_0603_1608Metric | 1=RADIO_VTCXO, 2=RADIO_TCXO_VCC |
| RADIO | C1108 | 100nF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=RADIO_TCXO_VCC, 2=GND |
| RADIO | Y1101 | TG2520SMN-32.0000M-ECGNNM0 | Oscillator:TG2520SMN-xx.xxxxxxMhz-xxxxNM | Oscillator:Oscillator_SMD_SeikoEpson_TG2520SMN-xxx-xxxxxx-4Pin_2.5x2.0mm | 2=GND, 3=RADIO_TCXO_OUT, 4=RADIO_TCXO_VCC |
| RADIO | R1114 | 220R | Device:R | Resistor_SMD:R_0402_1005Metric | 1=RADIO_TCXO_OUT, 2=RADIO_TCXO_R |
| RADIO | C1109 | 10pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=RADIO_TCXO_R, 2=RADIO_XTA |
| MATCH | L1201 | 47nH | Device:L | Inductor_SMD:L_0402_1005Metric | 1=RFA_RFO_LF, 2=RFA_VR_PA |
| MATCH | C1201 | 47pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=RFA_VR_PA, 2=GND |
| MATCH | C1202 | 10nF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=RFA_VR_PA, 2=GND |
| MATCH | L1202 | 18nH | Device:L | Inductor_SMD:L_0402_1005Metric | 1=RFA_RFO_HF, 2=RFA_VR_PA |
| MATCH | C1203 | 47pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=RFA_VR_PA, 2=GND |
| MATCH | C1204 | 10nF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=RFA_VR_PA, 2=GND |
| MATCH | L1203 | 4.7nH | Device:L | Inductor_SMD:L_0402_1005Metric | 1=RFA_RFO_LF, 2=MATCH_LT1 |
| MATCH | C1205 | 22pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=MATCH_LT1, 2=MATCH_LT2 |
| MATCH | C1206 | 7.5pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=MATCH_LT2, 2=GND |
| MATCH | R1201 | 430R | Device:R | Resistor_SMD:R_0402_1005Metric | 1=MATCH_LT2, 2=GND |
| MATCH | R1202 | 12R | Device:R | Resistor_SMD:R_0402_1005Metric | 1=MATCH_LT2, 2=RFA_PA_IN |
| MATCH | R1203 | 430R | Device:R | Resistor_SMD:R_0402_1005Metric | 1=RFA_PA_IN, 2=GND |
| MATCH | C1207 | DNP | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=RFA_TR, 2=GND |
| MATCH | C1208 | 18pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=RFA_TR, 2=MATCH_LR1 |
| MATCH | C1209 | 2.2pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=MATCH_LR1, 2=GND |
| MATCH | L1204 | 24nH | Device:L | Inductor_SMD:L_0402_1005Metric | 1=MATCH_LR1, 2=RFA_RFI_LF |
| MATCH | L1205 | 1.5nH | Device:L | Inductor_SMD:L_0402_1005Metric | 1=RFA_RFO_HF, 2=MATCH_HT1 |
| MATCH | C1210 | 6.8pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=MATCH_HT1, 2=MATCH_HT2 |
| MATCH | C1211 | 1.5pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=MATCH_HT2, 2=GND |
| MATCH | L1206 | 1.6nH | Device:L | Inductor_SMD:L_0402_1005Metric | 1=MATCH_HT2, 2=MATCH_HN |
| MATCH | C1212 | 1.1pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=MATCH_HT2, 2=MATCH_HN |
| MATCH | C1213 | 1.2pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=MATCH_HN, 2=GND |
| MATCH | L1207 | 1.2nH | Device:L | Inductor_SMD:L_0402_1005Metric | 1=MATCH_HN, 2=MATCH_HANT |
| MATCH | C1214 | 2.4pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=MATCH_HANT, 2=GND |
| MATCH | L1208 | DNP | Device:L | Inductor_SMD:L_0402_1005Metric | 1=MATCH_HANT, 2=GND |
| MATCH | C1215 | DNP | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=MATCH_HANT, 2=GND |
| MATCH | C1216 | 0.5pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=MATCH_HANT, 2=GND |
| MATCH | C1217 | 18pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=MATCH_HN, 2=MATCH_HR1 |
| MATCH | C1218 | DNP | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=MATCH_HR1, 2=GND |
| MATCH | L1209 | 2.4nH | Device:L | Inductor_SMD:L_0402_1005Metric | 1=MATCH_HR1, 2=RFA_RFI_HF |
| MATCH | J1201 | SMA 2G4 | Connector:Conn_Coaxial | Connector_Coaxial:SMA_Amphenol_132289_EdgeMount | 1=MATCH_HANT, 2=GND |
| MATCH | D1201 | DNP | Diode:ESD131-B1-W0201 | Diode_SMD:Infineon_SG-WLL-2-3_0.58x0.28_P0.36mm | 1=MATCH_HANT, 2=GND |
| FEM | U1301 | SKY66122-11 | Powell_Auto:SKY66122-11 | Package_DFN_QFN:QFN-36-1EP_6x6mm_P0.5mm_EP3.7x3.7mm | 1=RFA_DIO10, 2=RFA_DIO11, 3=GND, 4=RFA_PA_IN, 5=GND, 6=GND, 8=GND, 9=RFA_TR, 10=GND, 11=RFA_DIO7, 12=GND, 13=GND, 14=FEM_FEMA_RX, 15=GND, 16=FEM_FEMA_RX, 17=GND, 18=FEM_FEMA_VDET_RAW, 19=GND, 20=FEM_FEMA_ANT, 21=GND, 22=GND, 23=GND, 24=GND, 25=GND, 26=GND, 27=GND, 28=GND, 29=FEM_FEMA_VCC2, 30=GND, 31=FEM_FEMA_VCC0, 32=GND, 33=FEM_FEMA_VCC1, 34=GND, 35=FEM_FEMA_VCC, 36=GND, 37=GND |
| FEM | FB1301 | 600R | Device:FerriteBead | Inductor_SMD:L_0603_1608Metric | 1=VFEM_A, 2=FEM_FEMA_VCC |
| FEM | C1301 | 4.7uF 10V | Device:C | Capacitor_SMD:C_0805_2012Metric | 1=FEM_FEMA_VCC, 2=GND |
| FEM | C1302 | 1nF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=FEM_FEMA_VCC, 2=GND |
| FEM | C1303 | 33pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=FEM_FEMA_VCC, 2=GND |
| FEM | C1304 | 68pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=FEM_FEMA_VCC, 2=GND |
| FEM | L1301 | 3.3nH | Device:L | Inductor_SMD:L_0402_1005Metric | 1=FEM_FEMA_VCC, 2=FEM_FEMA_VCC1 |
| FEM | C1305 | 1.5nF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=FEM_FEMA_VCC1, 2=GND |
| FEM | L1302 | 6.8nH | Device:L | Inductor_SMD:L_0402_1005Metric | 1=FEM_FEMA_VCC, 2=FEM_FEMA_VCC2 |
| FEM | C1306 | 1pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=FEM_FEMA_VCC2, 2=GND |
| FEM | C1307 | 33pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=FEM_FEMA_VCC, 2=GND |
| FEM | C1308 | 1nF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=FEM_FEMA_VCC0, 2=GND |
| FEM | C1309 | 22pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=FEM_FEMA_VCC0, 2=GND |
| FEM | R1301 | 10k | Device:R | Resistor_SMD:R_0402_1005Metric | 1=FEM_FEMA_VDET_RAW, 2=FEM_A_VDET |
| FEM | R1302 | 33k | Device:R | Resistor_SMD:R_0402_1005Metric | 1=FEM_A_VDET, 2=GND |
| FEM | C1310 | 1nF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=FEM_A_VDET, 2=GND |
| FEM | C1311 | 1nF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=RFA_DIO7, 2=GND |
| FEM | TP1301 | RFA_DIO7 | Connector:TestPoint | TestPoint:TestPoint_Pad_D1.0mm | 1=RFA_DIO7 |
| FEM | C1312 | 1nF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=RFA_DIO10, 2=GND |
| FEM | TP1302 | RFA_DIO10 | Connector:TestPoint | TestPoint:TestPoint_Pad_D1.0mm | 1=RFA_DIO10 |
| FEM | C1313 | 1nF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=RFA_DIO11, 2=GND |
| FEM | TP1303 | RFA_DIO11 | Connector:TestPoint | TestPoint:TestPoint_Pad_D1.0mm | 1=RFA_DIO11 |
| FEM | TP1304 | FEM_FEMA_VDET_RAW | Connector:TestPoint | TestPoint:TestPoint_Pad_D1.0mm | 1=FEM_FEMA_VDET_RAW |
| FEM | C1314 | 1.2pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=FEM_FEMA_ANT, 2=GND |
| FEM | L1303 | 6.2nH | Device:L | Inductor_SMD:L_0402_1005Metric | 1=FEM_FEMA_ANT, 2=FEM_ANT1 |
| FEM | C1315 | 1.2pF | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=FEM_ANT1, 2=GND |
| FEM | R1303 | 0R | Device:R | Resistor_SMD:R_0402_1005Metric | 1=FEM_ANT1, 2=FEM_ANT2 |
| FEM | C1316 | DNP | Device:C | Capacitor_SMD:C_0402_1005Metric | 1=FEM_ANT2, 2=GND |
| FEM | J1301 | SMA LF | Connector:Conn_Coaxial | Connector_Coaxial:SMA_Amphenol_132289_EdgeMount | 1=FEM_ANT2, 2=GND |

## Open items to confirm before ordering
- PWR: ready block "Battery input 9 to 50 V with protection": checked on paper, not built and measured yet.
- PWR: the fuse blowing through the TVS is what protects against a reversed battery.
- BUCK: ready block "Buck converter 9 to 50 V to 5.0 V, 2 A": checked on paper, not built and measured yet.
- ORING: ready block "Three supplies joined without back-feed (5 V, USB, 5 to 13 V)": checked on paper, not built and measured yet.
- LV: ready block "Buck converter 5 to 13 V to 3.3 V, 1 A": checked on paper, not built and measured yet.
- USB: ready block "USB-C socket, USB 2.0 device": checked on paper, not built and measured yet.
- DBG: ready block "SWD debug connectors": checked on paper, not built and measured yet.
- LVFEM: ready block "Buck converter 5 to 13 V to 3.3 V, 1 A": checked on paper, not built and measured yet.
- LVFEMB: ready block "Buck converter 5 to 13 V to 3.3 V, 1 A": checked on paper, not built and measured yet.
- SW1: ready block "Load switch for a FEM or other 3 to 5 V load": checked on paper, not built and measured yet.
- RADIO: ready block "LR2021 radio with TCXO": checked on paper, not built and measured yet.
- MATCH: ready block "LR2021 matching for 902 to 928 MHz (into a SKY66122 FEM) and 2.4 GHz": checked on paper, not built and measured yet.
- MATCH: tune the matching on the real board with a VNA; 50 ohm traces on layer 1 above solid ground.
- FEM: ready block "SKY66122-11 front end, 902 to 928 MHz, up to 30 dBm": checked on paper, not built and measured yet.
- FEM: firmware must limit the LR2021 sub-GHz power to +12 dBm; the FEM is destroyed above that.
- FEM: check the SKY66122-11 footprint against the Skyworks land pattern.

## The original request
test
