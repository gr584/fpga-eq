# Cmod A7-35T constraints for cmoda7_top (clock plan D: a PLL on the 50 MHz oscillator X501).
# Pins from Digilent's Cmod-A7-Master.xdc (rev. B), checked against the reference
# manual and schematics rev. B.1 / C.0 (docs/cmoda7-board.md, sections 2 and 5).
# All banks are 3.3 V (HR).

## 12 MHz from the FT2232HQ on L17 (MRCC, bank 14). Since clock plan D only counted
## (cmoda7_sensors). Pull-down: without the FT2232HQ's clock the pin sits still.
set_property -dict {PACKAGE_PIN L17 IOSTANDARD LVCMOS33 PULLDOWN TRUE} [get_ports clk12m]
create_clock -name clk12m -period 83.333 [get_ports clk12m]

## USB-UART (names from the FPGA's side; Digilent: uart_txd_in J17, uart_rxd_out J18)
set_property -dict {PACKAGE_PIN J17 IOSTANDARD LVCMOS33} [get_ports uart_rxd]
set_property -dict {PACKAGE_PIN J18 IOSTANDARD LVCMOS33 DRIVE 8 SLEW SLOW} [get_ports uart_txd]

## XIAO control port on DIP pins 4 (pio4, K3) and 5 (pio5, C15) since 2026-12-14 (on
## pio26/pio27, R3/T3, before). No series resistors on the board; R401/R402 at the XIAO.
set_property -dict {PACKAGE_PIN K3 IOSTANDARD LVCMOS33 DRIVE 4 SLEW SLOW} [get_ports ctl_txd]
set_property -dict {PACKAGE_PIN C15 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports ctl_rxd]

## The PLL's LOCKED to the XIAO's D8 (GPIO19) on DIP pin 6 (pio6, H1), through R407 1 kohm
## (2026-12-24). LVCMOS33 as the bank; no register: it has to work without a clock.
set_property -dict {PACKAGE_PIN H1 IOSTANDARD LVCMOS33 DRIVE 4 SLEW SLOW} [get_ports pll_lock_o]

## S/PDIF ports. Inputs pulled up (a missing board idles high); outputs slow-slew as
## the starting point for the crosstalk check (docs/cmoda7-wiring.md, section 5).
## Port 1: the optical modules, on the same breadboard as the Cmod: the input on DIP pin 36
## (pio36, W5), the output on DIP pin 39 (pio39, V5), both bank 34, since 2026-12-29 (on
## Pmod JA-1 and JA-3, G17 and N18, until then). Port 2: the coax circuit, on the breadboard
## since 2026-12-23: its output on DIP pin 43 (pio43, W6, bank 34; on pio22, N2, until
## then), its input (not connected yet) on DIP pin 21 (pio21, N1). The DIP pins have no
## series resistors, which the coax output network needs. JA's signal pins are unused.
set_property -dict {PACKAGE_PIN W5 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports spdif_in1]
set_property -dict {PACKAGE_PIN V5 IOSTANDARD LVCMOS33 DRIVE 8 SLEW SLOW} [get_ports spdif_out1]
set_property -dict {PACKAGE_PIN N1 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports spdif_in2]
set_property -dict {PACKAGE_PIN W6 IOSTANDARD LVCMOS33 DRIVE 8 SLEW SLOW} [get_ports spdif_out2]

## Button and LEDs
set_property -dict {PACKAGE_PIN A18 IOSTANDARD LVCMOS33} [get_ports btn]
set_property -dict {PACKAGE_PIN A17 IOSTANDARD LVCMOS33} [get_ports led1]
set_property -dict {PACKAGE_PIN C16 IOSTANDARD LVCMOS33} [get_ports led2]
set_property -dict {PACKAGE_PIN C17 IOSTANDARD LVCMOS33} [get_ports led_r]
set_property -dict {PACKAGE_PIN B16 IOSTANDARD LVCMOS33} [get_ports led_g]
set_property -dict {PACKAGE_PIN B17 IOSTANDARD LVCMOS33} [get_ports led_b]

## DIP pin 13 (pio13, L1) is tied to GND on the breadboard (the 100 nF supply capacitor's
## ground side): never assign an output to it.

## Oscillator X501 (50 MHz, Abracon ACHL-50.000MHZ-EK) on DIP pin 18 = pio18, N3
## (IO_L12P_T1_MRCC_35), wired 2026-12-11 (docs/cmoda7-wiring.md): the design's clock
## through the PLL in cmoda7_clock (90.625 and 362.5 MHz; Vivado derives both).
## Pull-down: an unplugged pin sits low instead of floating.
set_property -dict {PACKAGE_PIN N3 IOSTANDARD LVCMOS33 PULLDOWN TRUE} [get_ports clk50m]
create_clock -name clk50m -period 20.000 [get_ports clk50m]

## CFGMCLK (STARTUPE2, 65 MHz nominal, +/-50 %): the lock monitor and watchdog
## (cmoda7_clock, lock_monitor), constrained at its fastest.
create_clock -name cfgmclk -period 10.000 [get_pins u_clk/u_startup/CFGMCLK]

## Counters that cross clocks Gray coded (gray_cross): the delays bounded below the fastest
## source clock's period, so the sampled bits never straddle more than one count.
set_max_delay -datapath_only -from [get_cells {u_sens/u_xref/gray_reg[*]}] -to [get_cells {u_sens/u_xref/s1_reg[*]}] 10.000
set_max_delay -datapath_only -from [get_cells {u_sens/u_xmon/gray_reg[*]}] -to [get_cells {u_sens/u_xmon/s1_reg[*]}] 10.000
set_max_delay -datapath_only -from [get_cells {u_clk/u_mon/u_loss/gray_reg[*]}] -to [get_cells {u_clk/u_mon/u_loss/s1_reg[*]}] 10.000
set_max_delay -datapath_only -from [get_cells {u_clk/u_mon/u_wd/gray_reg[*]}] -to [get_cells {u_clk/u_mon/u_wd/s1_reg[*]}] 10.000
set_max_delay -datapath_only -from [get_cells {u_clk/u_mon/u_up/gray_reg[*]}] -to [get_cells {u_clk/u_mon/u_up/s1_reg[*]}] 10.000
## Values that hold still while the other clock takes them (lock_monitor): the longest outage,
## the stored lock losses (LUT RAM, written only while the core is in reset), and the lock test's
## length, whose request (req) passes two more flip-flops after it. The LUT RAM is named by its
## clock pins: its cells are no start points to Vivado (2026-12-26).
set_max_delay -datapath_only -from [get_cells {u_clk/u_mon/max_m_reg[*]}] -to [get_cells {u_clk/u_mon/max_c_reg[*]}] 10.000
set_max_delay -datapath_only -from [get_pins {u_clk/u_mon/mem_reg_0_31_*/*/CLK}] -to [get_clocks -of_objects [get_pins u_clk/u_bufg_core/O]] 10.000
set_max_delay -datapath_only -from [get_cells {u_clk/u_mon/req_len_reg[*]}] -to [get_cells {u_clk/u_mon/hold_reg[*]}] 10.000
set_max_delay -datapath_only -from [get_cells u_clk/u_mon/req_reg] -to [get_cells {u_clk/u_mon/req_s_reg[0]}] 10.000

## The PLL's LOCKED is asynchronous to every clock: it only clears the first flip-flops of
## its two synchronisers (lock_sync: the core's reset, the lock monitor).
set_false_path -to [get_pins {u_clk/u_lk/held_reg[*]/CLR u_clk/u_mon/u_lk/held_reg[*]/CLR}]

## The synchronisers' flip-flops: kept together and left alone by the tools. The portable RTL
## carries no vendor attributes, so they are marked here. build.tcl checks that every name in this file exists.
set_property ASYNC_REG TRUE [get_cells {u_clk/u_lk/held_reg[*] u_clk/u_lk/sy_reg[*] u_clk/u_mon/u_lk/held_reg[*] u_clk/u_mon/u_lk/sy_reg[*]}]
set_property ASYNC_REG TRUE [get_cells {u_clk/u_mon/req_s_reg[0] u_clk/u_mon/req_s_reg[1]}]
set_property ASYNC_REG TRUE [get_cells {u_sens/u_xref/s1_reg[*] u_sens/u_xref/s2_reg[*] u_sens/u_xmon/s1_reg[*] u_sens/u_xmon/s2_reg[*]}]
set_property ASYNC_REG TRUE [get_cells {u_clk/u_mon/u_loss/s1_reg[*] u_clk/u_mon/u_loss/s2_reg[*] u_clk/u_mon/u_wd/s1_reg[*] u_clk/u_mon/u_wd/s2_reg[*] u_clk/u_mon/u_up/s1_reg[*] u_clk/u_mon/u_up/s2_reg[*]}]
set_property ASYNC_REG TRUE [get_cells {u_core/in1_sy_reg[*] u_core/in2_sy_reg[*] u_core/btn_sy_reg[*]}]
set_property ASYNC_REG TRUE [get_cells {u_core/u_p1/sy_reg[0] u_core/u_p1/sy_reg[1] u_core/u_p2/sy_reg[0] u_core/u_p2/sy_reg[1]}]

## XADC auxiliary inputs on DIP pins 15 (VAUX4) and 16 (VAUX12), through the board's
## 2.32 kohm / 1 kohm dividers (Digilent's xa_p / xa_n). Pin 15 carries the 3.3 V rail
## on the breadboard (2026-12-11).
set_property -dict {PACKAGE_PIN G3 IOSTANDARD LVCMOS33} [get_ports vauxp4]
set_property -dict {PACKAGE_PIN G2 IOSTANDARD LVCMOS33} [get_ports vauxn4]
set_property -dict {PACKAGE_PIN H2 IOSTANDARD LVCMOS33} [get_ports vauxp12]
set_property -dict {PACKAGE_PIN J2 IOSTANDARD LVCMOS33} [get_ports vauxn12]

## Asynchronous I/O: inputs are synchronised in the core, outputs come from registers
## (S/PDIF: the OSERDESE2; UART: in the IOB), are LEDs, or are the PLL's LOCKED (LD2,
## DIP pin 6).
set_false_path -from [get_ports {uart_rxd ctl_rxd btn spdif_in1 spdif_in2}]
set_false_path -to [get_ports {uart_txd ctl_txd pll_lock_o spdif_out1 spdif_out2 led1 led2 led_r led_g led_b}]

## Configuration (not in Digilent's master XDC): CFGBVS is pulled to 3.3 V on the
## board; Quad-SPI flash, x4, within the board's 50 MHz limit.
set_property CONFIG_VOLTAGE 3.3 [current_design]
set_property CFGBVS VCCO [current_design]
set_property BITSTREAM.CONFIG.SPI_BUSWIDTH 4 [current_design]
set_property BITSTREAM.CONFIG.CONFIGRATE 33 [current_design]
set_property BITSTREAM.GENERAL.COMPRESS TRUE [current_design]
