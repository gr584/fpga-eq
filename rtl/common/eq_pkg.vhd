-- Shared types and constants for the FPGA room-correction design.
-- Portable VHDL-2008 subset (must stay accepted by Vivado: tools/vivado_check.sh).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

package eq_pkg is

  -- Audio samples: signed two's complement, full scale = +/-2^23.
  constant SAMPLE_W : natural := 24;
  subtype sample_t is signed(SAMPLE_W - 1 downto 0);

  -- Free-running system-clock counter used to timestamp events.
  -- Compare timestamps only by modular subtraction (it wraps every ~43 s).
  constant TIME_W : natural := 32;
  subtype time_t is unsigned(TIME_W - 1 downto 0);

  -- Input sample-rate classes reported by the S/PDIF receiver.
  subtype rate_t is unsigned(2 downto 0);
  constant RATE_UNKNOWN : rate_t := "000";
  constant RATE_32K     : rate_t := "001";
  constant RATE_44K1    : rate_t := "010";
  constant RATE_48K     : rate_t := "011";
  constant RATE_88K2    : rate_t := "100";
  constant RATE_96K     : rate_t := "101";

  -- System clock: the default of the G_CLK_HZ generics (spdif_rx, eq_rx_asrc) and the
  -- clock most testbenches run at, 2048 x 48 kHz. The Cmod A7 runs at 90.625 MHz (clock
  -- plan D: 50 MHz * 29 / 16), set by cmoda7_top; logic must not depend on the exact
  -- value.
  constant CLK_HZ_NOMINAL : natural := 98_304_000;

  -- Output sample rate = clk / OUT_DIV = 48 kHz nominal: the default of eq_rx_asrc's
  -- G_OUT_DIV, for 98.304 MHz. The Cmod A7 (clock plan D, 90.625 MHz) uses 1888, set
  -- by cmoda7_top.
  constant OUT_DIV : natural := 2048;

  -- Resampler buffer and position formats (shared by asrc_datapath and asrc_track).
  constant IDX_W  : natural := 8;   -- buffer index width: 256 samples per channel
  constant FRAC_W : natural := 24;  -- fractional read position, unsigned 0.24
  subtype idx_t  is unsigned(IDX_W - 1 downto 0);
  subtype frac_t is unsigned(FRAC_W - 1 downto 0);

end package;
