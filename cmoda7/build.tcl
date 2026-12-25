# Vivado non-project build of cmoda7_top (run by cmoda7/build.sh, from cmoda7/build/).
# Reads every rtl/ part plus the Cmod's own RTL (top, sensors) and XDC, then synthesis, opt, place,
# phys_opt, route, reports, bitstream and the flash image. Ends with CHECK: lines that
# build.sh evaluates.
#   argv: the build identifier, 8 hex digits (build.sh; cmoda7/rtl/cmoda7_sensors.vhd)
set root [file normalize [file join [file dirname [info script]] ..]]
set part xc7a35tcpg236-1
set build_id [lindex $argv 0]
if {![regexp {^[0-9A-Fa-f]{8}$} $build_id]} { error "expected an 8-digit hex build identifier, got '$build_id'" }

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

# Each UART output register must sit in its pin's OLOGIC (IOB = TRUE); each S/PDIF
# output comes from an OSERDESE2, which is always in its pin's OLOGIC.
foreach r {utx_reg ctx_reg} {
  set c [get_cells ${r}_reg]
  set site [get_property SITE_TYPE [get_sites -of_objects $c]]
  puts "CHECK: register $r in $site"
}
foreach c [get_cells -hierarchical -filter {REF_NAME == OSERDESE2}] {
  set site [get_property SITE_TYPE [get_sites -of_objects $c]]
  puts "CHECK: register $c in $site"
}

# Every cell and pin cmoda7.xdc names must exist in the routed design: a constraint whose
# name matches nothing is only a warning to Vivado. build.sh fails on "matches nothing".
set fh [open [file join $root cmoda7 cmoda7.xdc]]
set xdc [read $fh]
close $fh
set named 0
foreach line [split $xdc "\n"] {
  if {[string match "#*" $line]} { continue }
  foreach {- kind braced plain} [regexp -all -inline {get_(cells|pins) (?:\{([^\}]*)\}|([^\s\]\{]+))} $line] {
    foreach pat [split [string trim "$braced$plain"]] {
      incr named
      if {[llength [get_$kind -quiet $pat]] == 0} { puts "CHECK: constraint on $pat matches nothing" }
    }
  }
}
puts "CHECK: $named cell and pin names in cmoda7.xdc looked up; [llength [get_cells -hierarchical -filter {ASYNC_REG == TRUE}]] synchroniser flip-flops marked"

# PLL as built (clock plan D).
set m [get_cells -hierarchical -filter {REF_NAME == PLLE2_ADV}]
foreach p {DIVCLK_DIVIDE CLKFBOUT_MULT CLKOUT0_DIVIDE CLKOUT1_DIVIDE} {
  puts "CHECK: PLL $p = [get_property $p $m]"
}
foreach clk [get_clocks] {
  puts [format "CHECK: clock %-24s period %8.4f ns = %.6f MHz" $clk [get_property PERIOD $clk] [expr {1000.0 / [get_property PERIOD $clk]}]]
}

# The build identifier: read by the design through USR_ACCESSE2 (cmoda7_sensors).
set_property BITSTREAM.CONFIG.USR_ACCESS 0x$build_id [current_design]
puts "CHECK: build identifier [get_property BITSTREAM.CONFIG.USR_ACCESS [current_design]]"
write_bitstream -force cmoda7_top.bit
# Flash image for the 4 MB Quad-SPI part (either flash part; programmed by program.sh).
write_cfgmem -force -format mcs -size 4 -interface SPIx4 -loadbit "up 0x0 cmoda7_top.bit" -file cmoda7_top.mcs
puts "CHECK: bitstream written"
