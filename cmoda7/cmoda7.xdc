# Cmod A7-35T constraints for cmoda7_top (clock plan D: a PLL on the 50 MHz oscillator X501).
# Pins from Digilent's Cmod-A7-Master.xdc (rev. B), checked against the reference
# manual and schematics rev. B.1 / C.0 (docs/cmoda7-board.md, sections 2 and 5).
# All banks are 3.3 V (HR).

## 12 MHz from the FT2232HQ on L17 (MRCC, bank 14). Since clock plan D only counted
## (cmoda7_sensors): its Gray-coded counter crosses into the core clock through two
## flip-flops, the crossing's delay bounded so the sampled bits never straddle more than
## one count.
set_property -dict {PACKAGE_PIN L17 IOSTANDARD LVCMOS33} [get_ports clk12m]
create_clock -name clk12m -period 83.333 [get_ports clk12m]
set_max_delay -datapath_only -from [get_cells u_sens/gref_reg[*]] -to [get_cells u_sens/g_s1_reg[*]] 10.000

## USB-UART (names from the FPGA's side; Digilent: uart_txd_in J17, uart_rxd_out J18)
set_property -dict {PACKAGE_PIN J17 IOSTANDARD LVCMOS33} [get_ports uart_rxd]
set_property -dict {PACKAGE_PIN J18 IOSTANDARD LVCMOS33 DRIVE 8 SLEW SLOW} [get_ports uart_txd]

## XIAO control port on DIP pins 4 (pio4, K3) and 5 (pio5, C15) since 2026-12-14 (on
## pio26/pio27, R3/T3, before). No series resistors on the board; R401/R402 at the XIAO.
set_property -dict {PACKAGE_PIN K3 IOSTANDARD LVCMOS33 DRIVE 4 SLEW SLOW} [get_ports ctl_txd]
set_property -dict {PACKAGE_PIN C15 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports ctl_rxd]

## S/PDIF ports. Inputs pulled up (a missing board idles high); outputs slow-slew as
## the starting point for the crosstalk check (docs/cmoda7-wiring.md, section 5).
## Port 1: the optical board on Pmod JA's upper row (200 ohm series resistors on the
## board). Port 2: the coax circuit, on the same breadboard as the Cmod since 2026-12-23:
## its output on DIP pin 43 (pio43, W6, bank 34; on pio22, N2, until then), its input
## (not connected yet) on DIP pin 21 (pio21, N1). The DIP pins have no series resistors,
## which the output network needs. JA's lower row (H17, H19, J19, K18) is unused.
set_property -dict {PACKAGE_PIN G17 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports spdif_in1]
set_property -dict {PACKAGE_PIN N18 IOSTANDARD LVCMOS33 DRIVE 8 SLEW SLOW} [get_ports spdif_out1]
set_property -dict {PACKAGE_PIN N1 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports spdif_in2]
set_property -dict {PACKAGE_PIN W6 IOSTANDARD LVCMOS33 DRIVE 8 SLEW SLOW} [get_ports spdif_out2]

## Button and LEDs
set_property -dict {PACKAGE_PIN A18 IOSTANDARD LVCMOS33} [get_ports btn]
set_property -dict {PACKAGE_PIN A17 IOSTANDARD LVCMOS33} [get_ports led1]
set_property -dict {PACKAGE_PIN C16 IOSTANDARD LVCMOS33} [get_ports led2]
set_property -dict {PACKAGE_PIN C17 IOSTANDARD LVCMOS33} [get_ports led_r]
set_property -dict {PACKAGE_PIN B16 IOSTANDARD LVCMOS33} [get_ports led_g]
set_property -dict {PACKAGE_PIN B17 IOSTANDARD LVCMOS33} [get_ports led_b]

## Oscillator X501 (50 MHz, Abracon ACHL-50.000MHZ-EK) on DIP pin 18 = pio18, N3
## (IO_L12P_T1_MRCC_35), wired 2026-12-11 (docs/cmoda7-wiring.md): the design's clock
## through the PLL in cmoda7_clock (90.625 and 362.5 MHz; Vivado derives both).
## Pull-down: an unplugged pin sits low instead of floating.
set_property -dict {PACKAGE_PIN N3 IOSTANDARD LVCMOS33 PULLDOWN TRUE} [get_ports clk50m]
create_clock -name clk50m -period 20.000 [get_ports clk50m]

## CFGMCLK (STARTUPE2, 65 MHz nominal, +/-50 %): the PLL watchdog in cmoda7_clock,
## constrained at its fastest. Its only crossings: the PLL's LOCKED in (two flip-flops)
## and the watchdog's Gray-coded count out, which changes at most every 10 ms.
create_clock -name cfgmclk -period 10.000 [get_pins u_clk/u_startup/CFGMCLK]
set_max_delay -datapath_only -from [get_cells u_clk/wd_gray_reg[*]] -to [get_cells u_clk/wd_s1_reg[*]] 10.000
## The PLL's LOCKED is asynchronous to every clock: the first flip-flop of each of its
## three synchronisers (core reset, watchdog, board sensors).
set_false_path -to [get_cells {u_clk/lock_sync_reg[0] u_clk/wl_s_reg[0] u_sens/lk_s_reg[0]}]

## XADC auxiliary inputs on DIP pins 15 (VAUX4) and 16 (VAUX12), through the board's
## 2.32 kohm / 1 kohm dividers (Digilent's xa_p / xa_n). Pin 15 carries the 3.3 V rail
## on the breadboard (2026-12-11).
set_property -dict {PACKAGE_PIN G3 IOSTANDARD LVCMOS33} [get_ports vauxp4]
set_property -dict {PACKAGE_PIN G2 IOSTANDARD LVCMOS33} [get_ports vauxn4]
set_property -dict {PACKAGE_PIN H2 IOSTANDARD LVCMOS33} [get_ports vauxp12]
set_property -dict {PACKAGE_PIN J2 IOSTANDARD LVCMOS33} [get_ports vauxn12]

## Asynchronous I/O: inputs are synchronised in the core, outputs come from registers
## (S/PDIF: the OSERDESE2; UART: in the IOB) or are LEDs (LD2: the PLL's LOCKED).
set_false_path -from [get_ports {uart_rxd ctl_rxd btn spdif_in1 spdif_in2}]
set_false_path -to [get_ports {uart_txd ctl_txd spdif_out1 spdif_out2 led1 led2 led_r led_g led_b}]

## Configuration (not in Digilent's master XDC): CFGBVS is pulled to 3.3 V on the
## board; Quad-SPI flash, x4, within the board's 50 MHz limit.
set_property CONFIG_VOLTAGE 3.3 [current_design]
set_property CFGBVS VCCO [current_design]
set_property BITSTREAM.CONFIG.SPI_BUSWIDTH 4 [current_design]
set_property BITSTREAM.CONFIG.CONFIGRATE 33 [current_design]
set_property BITSTREAM.GENERAL.COMPRESS TRUE [current_design]
