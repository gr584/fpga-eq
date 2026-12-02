# External pins of the self-test build (the one pin set). Sourced by eq_selftest.qsf.
# Wiring: docs/max1000-wiring.md (sections 2 and 6). I/O standards, drive and fast
# output registers are set by signal name in the .qsf.
#
#   spdif_out  PIN_G12  MKR J2-9 (D14), bank 5  -> R101 of the coax output network on the
#                                                  carrier (T101, J101, J103)
#   test_out   PIN_K11  MKR J2-4 (D9), bank 5   -> test point TP101 on the carrier (TP102 =
#                                                  GND): copy of the internal S/PDIF source,
#                                                  for a scope
set_location_assignment PIN_G12 -to spdif_out
set_location_assignment PIN_K11 -to test_out
