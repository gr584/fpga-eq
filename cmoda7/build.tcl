# Vivado non-project build of cmoda7_top (run by cmoda7/build.sh, from cmoda7/build/).
# Reads every rtl/ part plus the Cmod's own RTL (top, sensors) and XDC, then synthesis, opt, place,
# phys_opt, route, reports, bitstream and the flash image. Ends with CHECK: lines that
# build.sh evaluates.
set root [file normalize [file join [file dirname [info script]] ..]]
set part xc7a35tcpg236-1

foreach f [lsort [glob [file join $root rtl * *.vhd]]] { read_vhdl -vhdl2008 $f }
foreach f [lsort [glob [file join $root cmoda7 rtl *.vhd]]] { read_vhdl -vhdl2008 $f }
read_xdc [file join $root cmoda7 cmoda7.xdc]

synth_design -top cmoda7_top -part $part
report_utilization -file synth_util.txt
opt_design
place_design
phys_opt_design
route_design

report_utilization -file util.txt
report_utilization -hierarchical -hierarchical_depth 3 -file util_hier.txt
report_timing_summary -max_paths 10 -file timing.txt
report_clocks -file clocks.txt
report_io -file io.txt
report_drc -file drc.txt
report_methodology -file methodology.txt

# --- checks ---------------------------------------------------------------------------
set wns [get_property SLACK [get_timing_paths -max_paths 1 -nworst 1 -setup]]
set whs [get_property SLACK [get_timing_paths -max_paths 1 -nworst 1 -hold]]
puts "CHECK: setup WNS $wns ns, hold WHS $whs ns"

# Each output register must sit in its pin's OLOGIC (IOB = TRUE).
foreach r {out1_reg out2_reg utx_reg ctx_reg} {
  set c [get_cells ${r}_reg]
  set site [get_property SITE_TYPE [get_sites -of_objects $c]]
  puts "CHECK: register $r in $site"
}

# MMCM as built (proves the fractional settings are legal).
set m [get_cells -hierarchical -filter {REF_NAME == MMCME2_ADV}]
foreach p {DIVCLK_DIVIDE CLKFBOUT_MULT_F CLKOUT0_DIVIDE_F} {
  puts "CHECK: MMCM $p = [get_property $p $m]"
}
foreach clk [get_clocks] {
  puts [format "CHECK: clock %-24s period %8.4f ns = %.6f MHz" $clk [get_property PERIOD $clk] [expr {1000.0 / [get_property PERIOD $clk]}]]
}

write_bitstream -force cmoda7_top.bit
# Flash image for the 4 MB Quad-SPI part (either flash part; programmed by program.sh).
write_cfgmem -force -format mcs -size 4 -interface SPIx4 -loadbit "up 0x0 cmoda7_top.bit" -file cmoda7_top.mcs
puts "CHECK: bitstream written"
