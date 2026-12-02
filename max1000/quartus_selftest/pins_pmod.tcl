# External pins of the self-test build, Pmod set (alternative): Pmod socket J6, bank 2.
# Used by max1000/build_selftest.sh pmod.
# I/O standards, drive and fast output registers are set by signal name in the .qsf.
#
#   spdif_out  PIO_02  J6-2  -> R101 of the coax network
#   test_out   PIO_03  J6-3  copy of the internal S/PDIF source, for a scope
set_location_assignment PIN_L3 -to spdif_out
set_location_assignment PIN_M2 -to test_out
