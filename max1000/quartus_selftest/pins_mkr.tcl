# External pins of the self-test build, MKR set (default): MKR header J2, bank 5, 3.3 V.
# Sourced by eq_selftest.qsf; max1000/build_selftest.sh pmod uses pins_pmod.tcl instead.
# I/O standards, drive and fast output registers are set by signal name in the .qsf.
#
#   spdif_out  D14  J2-9  -> R101 of the coax network
#   test_out   D9   J2-4  copy of the internal S/PDIF source, for a scope
set_location_assignment PIN_G12 -to spdif_out
set_location_assignment PIN_K11 -to test_out
