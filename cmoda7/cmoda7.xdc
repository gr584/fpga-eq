# Cmod A7-35T constraints for cmoda7_top (clock step 1: the board's 12 MHz).
# Pins from Digilent's Cmod-A7-Master.xdc (rev. B), checked against the reference
# manual and schematics rev. B.1 / C.0 (docs/cmod-a7-transition.md, sections 2 and 5).
# All banks are 3.3 V (HR).

## Clock: 12 MHz from the FT2232HQ on L17 (MRCC, bank 14)
set_property -dict {PACKAGE_PIN L17 IOSTANDARD LVCMOS33} [get_ports clk12m]
create_clock -name clk12m -period 83.333 [get_ports clk12m]

## USB-UART (names from the FPGA's side; Digilent: uart_txd_in J17, uart_rxd_out J18)
set_property -dict {PACKAGE_PIN J17 IOSTANDARD LVCMOS33} [get_ports uart_rxd]
set_property -dict {PACKAGE_PIN J18 IOSTANDARD LVCMOS33 DRIVE 8 SLEW SLOW} [get_ports uart_txd]

## XIAO control port on DIP pins (no series resistors on the board; R401/R402 at the XIAO)
set_property -dict {PACKAGE_PIN R3 IOSTANDARD LVCMOS33 DRIVE 4 SLEW SLOW} [get_ports ctl_txd]
set_property -dict {PACKAGE_PIN T3 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports ctl_rxd]

## Pmod JA: both daughter-board rows (200 ohm series resistors on the board).
## Inputs pulled up (a missing board idles high); outputs slow-slew as the starting
## point for the crosstalk check (docs/cmod-a7-transition.md, "Daughter boards").
set_property -dict {PACKAGE_PIN G17 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports spdif_in1]
set_property -dict {PACKAGE_PIN N18 IOSTANDARD LVCMOS33 DRIVE 8 SLEW SLOW} [get_ports spdif_out1]
set_property -dict {PACKAGE_PIN H17 IOSTANDARD LVCMOS33 PULLUP TRUE} [get_ports spdif_in2]
set_property -dict {PACKAGE_PIN J19 IOSTANDARD LVCMOS33 DRIVE 8 SLEW SLOW} [get_ports spdif_out2]

## Button and LEDs
set_property -dict {PACKAGE_PIN A18 IOSTANDARD LVCMOS33} [get_ports btn]
set_property -dict {PACKAGE_PIN A17 IOSTANDARD LVCMOS33} [get_ports led1]
set_property -dict {PACKAGE_PIN C16 IOSTANDARD LVCMOS33} [get_ports led2]
set_property -dict {PACKAGE_PIN C17 IOSTANDARD LVCMOS33} [get_ports led_r]
set_property -dict {PACKAGE_PIN B16 IOSTANDARD LVCMOS33} [get_ports led_g]
set_property -dict {PACKAGE_PIN B17 IOSTANDARD LVCMOS33} [get_ports led_b]

## Oscillator X501 (50 MHz, Abracon ACHL-50.000MHZ-EK) on DIP pin 18 = pio18, N3
## (IO_L12P_T1_MRCC_35), wired 2026-12-11 (docs/cmoda7-wiring.md). Pull-down: the count
## reads 0, not noise, if it is unplugged. Only counted for now (cmoda7_sensors): its
## Gray-coded counter crosses into the core clock through two flip-flops; the delay of
## that crossing is bounded to half an oscillator period, so the sampled bits never
## straddle more than one count.
set_property -dict {PACKAGE_PIN N3 IOSTANDARD LVCMOS33 PULLDOWN TRUE} [get_ports clk50m]
create_clock -name clk50m -period 20.000 [get_ports clk50m]
set_max_delay -datapath_only -from [get_cells u_sens/g50_reg[*]] -to [get_cells u_sens/g_s1_reg[*]] 10.000

## XADC auxiliary inputs on DIP pins 15 (VAUX4) and 16 (VAUX12), through the board's
## 2.32 kohm / 1 kohm dividers (Digilent's xa_p / xa_n). Pin 15 carries the 3.3 V rail
## on the breadboard (2026-12-11).
set_property -dict {PACKAGE_PIN G3 IOSTANDARD LVCMOS33} [get_ports vauxp4]
set_property -dict {PACKAGE_PIN G2 IOSTANDARD LVCMOS33} [get_ports vauxn4]
set_property -dict {PACKAGE_PIN H2 IOSTANDARD LVCMOS33} [get_ports vauxp12]
set_property -dict {PACKAGE_PIN J2 IOSTANDARD LVCMOS33} [get_ports vauxn12]

## Asynchronous I/O: inputs are synchronised in the core, outputs come from registers
## (S/PDIF, UART: in the IOB) or are LEDs.
set_false_path -from [get_ports {uart_rxd ctl_rxd btn spdif_in1 spdif_in2}]
set_false_path -to [get_ports {uart_txd ctl_txd spdif_out1 spdif_out2 led1 led2 led_r led_g led_b}]

## Configuration (not in Digilent's master XDC): CFGBVS is pulled to 3.3 V on the
## board; Quad-SPI flash, x4, within the board's 50 MHz limit.
set_property CONFIG_VOLTAGE 3.3 [current_design]
set_property CFGBVS VCCO [current_design]
set_property BITSTREAM.CONFIG.SPI_BUSWIDTH 4 [current_design]
set_property BITSTREAM.CONFIG.CONFIGRATE 33 [current_design]
set_property BITSTREAM.GENERAL.COMPRESS TRUE [current_design]
