# External S/PDIF pins, MKR set (default): MKR header J2, bank 5, 3.3 V.
# The S/PDIF parts sit on a perfboard carrier under the MAX1000 (docs/max1000-wiring.md,
# section 2). Sourced by eq_max1000.qsf; max1000/build.sh pmod uses pins_pmod.tcl instead.
# I/O standards, drive and fast output registers are set by signal name in the .qsf.
#
#   spdif_in   D13  J2-8  <- U101 PLR135 Vout
#   spdif_out  D14  J2-9  -> R101 of the coax network
#   spdif_opt  D10  J2-5  -> U102 PLT133 Vin
#   (spare)    D8   J2-3  reserved for the proposed coax input (no port yet)
set_location_assignment PIN_H13 -to spdif_in
set_location_assignment PIN_G12 -to spdif_out
set_location_assignment PIN_K12 -to spdif_opt
