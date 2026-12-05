# Timing constraints for max1000_top.

# 12 MHz board oscillator; the PLL output (98.3077 MHz) is derived from it.
create_clock -name clk12m -period 83.333 [get_ports {clk12m}]
derive_pll_clocks
derive_clock_uncertainty

# Asynchronous inputs (synchronisers in the core) and registered outputs whose timing
# is set by the clock, not by a board-level setup/hold window (the S/PDIF lines' jitter
# is set by the clock).
set_false_path -from [get_ports {uart_rxd ctl_rxd btn_n spdif_in1 spdif_in2}]
set_false_path -to [get_ports {uart_txd ctl_txd spdif_out1 spdif_out2 led[*]}]
