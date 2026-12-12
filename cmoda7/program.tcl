# Vivado hardware-manager script for cmoda7/program.sh (sram works on the board, 2026-12-11; flash not run yet).
#   argv: sram <file.bit>
#         flash <micron|macronix> <file.bit> <file.mcs>
# The flash is programmed indirectly: Vivado first loads its own SPI-programming
# bitstream into the FPGA, writes the .mcs, then reboots the FPGA from the flash.
set mode [lindex $argv 0]

open_hw_manager
connect_hw_server -allow_non_jtag
open_hw_target
set devs [get_hw_devices xc7a35t*]
if {[llength $devs] != 1} { error "expected one xc7a35t on the JTAG chain, found: $devs" }
set dev [lindex $devs 0]
current_hw_device $dev
refresh_hw_device -update_hw_probes false $dev

if {$mode eq "sram"} {
  set_property PROGRAM.FILE [lindex $argv 1] $dev
  program_hw_devices $dev
  puts "PROGRAM: SRAM loaded, DONE = [get_property REGISTER.CONFIG_STATUS.BIT14_DONE_PIN $dev]"
} elseif {$mode eq "flash"} {
  # Vivado 2026.2 part names; the manual's mx25l3233f is an alias of mx25l3273f.
  switch -- [lindex $argv 1] {
    micron   { set part n25q32-3.3v-spi-x1_x2_x4 }
    macronix { set part mx25l3273f-spi-x1_x2_x4 }
    default  { error "flash part must be micron or macronix" }
  }
  create_hw_cfgmem -hw_device $dev [lindex [get_cfgmem_parts $part] 0]
  set mem [get_property PROGRAM.HW_CFGMEM $dev]
  set_property PROGRAM.ADDRESS_RANGE  {use_file} $mem
  set_property PROGRAM.FILES          [list [lindex $argv 3]] $mem
  set_property PROGRAM.PRM_FILE       {} $mem
  set_property PROGRAM.UNUSED_PIN_TERMINATION {pull-none} $mem
  set_property PROGRAM.BLANK_CHECK 0 $mem
  set_property PROGRAM.ERASE       1 $mem
  set_property PROGRAM.CFG_PROGRAM 1 $mem
  set_property PROGRAM.VERIFY      1 $mem
  set_property PROGRAM.CHECKSUM    0 $mem
  create_hw_bitstream -hw_device $dev [get_property PROGRAM.HW_CFGMEM_BITFILE $dev]
  program_hw_devices $dev
  refresh_hw_device $dev
  program_hw_cfgmem -hw_cfgmem $mem
  puts "PROGRAM: flash written and verified ($part); rebooting from flash"
  boot_hw_device $dev
} else {
  error "mode must be sram or flash"
}
close_hw_target
disconnect_hw_server
close_hw_manager
