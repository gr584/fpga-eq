# Timing constraints for max1000_top.

# 12 MHz board oscillator; the PLL output (98.3077 MHz) is derived from it.
create_clock -name clk12m -period 83.333 [get_ports {clk12m}]
derive_pll_clocks
derive_clock_uncertainty

# spdif_in is asynchronous to every clock (2-FF synchroniser in spdif_rx).
set_false_path -from [get_ports {spdif_in}]
# Outputs: the S/PDIF line (registered, its jitter is set by the clock, not by a
# board-level setup/hold window) and the lock LED.
set_false_path -to [get_ports {spdif_out spdif_opt led_lock}]
