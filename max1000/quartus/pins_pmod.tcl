# External S/PDIF pins, Pmod set (alternative): Pmod socket J6, bank 2, 3.3 V.
# Used by max1000/build.sh pmod (docs/max1000-wiring.md, section 3).
# I/O standards, drive and fast output registers are set by signal name in the .qsf.
#
#   spdif_in   PIO_01  J6-1  <- U101 PLR135 Vout
#   spdif_out  PIO_02  J6-2  -> R101 of the coax network
#   spdif_opt  PIO_04  J6-4  -> U102 PLT133 Vin
#   (spare)    PIO_05  J6-7  reserved for the proposed coax input (no port yet)
set_location_assignment PIN_M3 -to spdif_in
set_location_assignment PIN_L3 -to spdif_out
set_location_assignment PIN_M1 -to spdif_opt
