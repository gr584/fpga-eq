# External pins of eq_max1000 (the one build). Sourced by eq_max1000.qsf.
# Wiring: docs/max1000-wiring.md. I/O standards, drive, pull-ups and fast output
# registers are set by signal name in the .qsf.
#
# Both daughter boards are connected at once, one per row of Pmod J6, each by its own
# 6-way cable (the row 1 cable on J6-1..6, the row 2 cable on J6-7..12). Both rows have
# the same pinout, so either board works on either row. Defaults:
#
#   row 1, optical board:
#   spdif_in1   PIN_M3   Pmod J6-1 (PIO_01), bank 2  <- R202 47 ohm <- U201 PLR135 Vout
#   spdif_out1  PIN_M2   Pmod J6-3 (PIO_03), bank 2  -> R201 220 ohm -> U202 PLT133 Vin
#   row 2, coax board:
#   spdif_in2   PIN_N3   Pmod J6-7 (PIO_05), bank 2  <- R308 47 ohm <- U301 TLV3501 OUT
#                                                      (isolated coax input)
#   spdif_out2  PIN_K2   Pmod J6-9 (PIO_07), bank 2  -> R301 220 ohm -> C301 -> R302 || T301
#                                                      (isolated coax output)
#
# GND J6-5 / J6-11, 3.3 V J6-6 / J6-12 (one pair per row). J6-2, J6-4, J6-8, J6-10 are
# unused (tri-stated inputs).
#
#   control port (XIAO ESP32C6, docs/max1000-wiring.md section 11), cable W401:
#   ctl_txd     PIN_J13  MKR J2-3 (D8), bank 5  -> R402 1 kohm -> XIAO D5 (UART1 RX)
#   ctl_rxd     PIN_K11  MKR J2-4 (D9), bank 5  <- R401 1 kohm <- XIAO D4 (UART1 TX)
#   GND on J2-11. Every other MKR J1/J2 pin is unused (tri-stated inputs).
# Not a port yet: X101 24.576 MHz OUT -> MKR J1-12 (D3, PIN_H4, CLK1p), planned.
# M3 is also PLL_L_CLKOUTn and N3 is DPCLK1; neither matters for an input.
set_location_assignment PIN_M3 -to spdif_in1
set_location_assignment PIN_M2 -to spdif_out1
set_location_assignment PIN_N3 -to spdif_in2
set_location_assignment PIN_K2 -to spdif_out2
set_location_assignment PIN_J13 -to ctl_txd
set_location_assignment PIN_K11 -to ctl_rxd
