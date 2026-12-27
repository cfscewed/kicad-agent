#!/usr/bin/env python3
"""Dry run of the MCU pin assignment for the industrial gateway, on the real KiCad symbol.
    cd ~/kicad-agent && PYTHONPATH=. .venv/bin/python tools/pin_check.py"""
from kicad_agent import planner as P

nets = ["RMII_REF_CLK", "RMII_MDIO", "RMII_MDC", "RMII_CRS_DV", "RMII_RXD0", "RMII_RXD1", "RMII_TX_EN", "RMII_TXD0",
        "RMII_TXD1", "USB_D+", "USB_D-", "CAN1_TX", "CAN1_RX", "CAN2_TX", "CAN2_RX", "USART3_TX", "USART3_RX",
        "RS485_DE", "SDMMC1_CK", "SDMMC1_CMD", "SDMMC1_D0", "SDMMC1_D1", "SDMMC1_D2", "SDMMC1_D3", "QSPI_SCK",
        "QSPI_IO0", "QSPI_IO1", "QSPI_IO2", "QSPI_IO3", "QSPI_NCS", "SPI1_SCK", "SPI1_MISO", "SPI1_MOSI", "IMU_CS",
        "IMU_INT", "I2C1_SCL", "I2C1_SDA", "USART1_TX", "USART1_RX", "3V3", "GND", "NRST"]
m = {"name": "MCU", "prompt": "STM32H743VIT6 with 8 MHz HSE, 32.768 kHz LSE, SWD header with SWO",
     "parts": ["STM32H743VIT6"], "provides": nets, "uses": [], "ref_base": 300}
text, got = P.pin_plan_text(m)
print(text or "no pin assignment: the symbol was not found or has no alternate-function data")
print(f"\n{len(got)} function nets placed")
