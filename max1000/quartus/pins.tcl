# External pins of eq_max1000 (the one pin set). Sourced by eq_max1000.qsf.
# Wiring: docs/max1000-wiring.md (sections 2, 3 and 6). I/O standards, drive and fast
# output registers are set by signal name in the .qsf.
#
#   spdif_in   PIN_M3   Pmod J6-1 (PIO_01), bank 2  <- R202 47 ohm <- U201 PLR135 Vout,
#                                                      optical daughter board, through
#                                                      ribbon W201
#   spdif_opt  PIN_M1   Pmod J6-4 (PIO_04), bank 2  -> R201 220 ohm -> U202 PLT133 Vin,
#                                                      optical daughter board, through
#                                                      ribbon W201
#   spdif_out  PIN_G12  MKR J2-9 (D14), bank 5      -> R101 of the coax output network on
#                                                      the carrier (T101, J101, J103)
#   (spare)    PIN_J13  MKR J2-3 (D8), bank 5       reserved for the proposed coax input
#                                                      (U103 TLV3501), no port yet
#
# Not a port yet: X101 24.576 MHz OUT -> MKR J1-12 (D3, PIN_H4, CLK1p), planned.
# M3 is also PLL_L_CLKOUTn; that does not matter for an input.
set_location_assignment PIN_M3 -to spdif_in
set_location_assignment PIN_M1 -to spdif_opt
set_location_assignment PIN_G12 -to spdif_out
