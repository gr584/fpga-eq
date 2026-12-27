-- Types of the FIR engine's ports (rtl/eq/eq_fir.vhd; docs/eq-fir-design.md).
-- The arrays have one element per bank and channel: index = bank & ch, so 0 = bank 0 ch A,
-- 1 = bank 0 ch B, 2 = bank 1 ch A, 3 = bank 1 ch B (eq_iir's stream numbers).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.eq_pkg.all;

package eq_fir_pkg is

  constant FIR_TAP_W : natural := 18;     -- h = m * 2^-17
  constant FIR_SUM_W : natural := 45;     -- the whole result while sum |m| < 2^21
  constant FIR_D_W   : natural := 16;     -- a delay as the path words carry it

  subtype fir_tap_t is signed(FIR_TAP_W - 1 downto 0);
  subtype fir_sum_t is signed(FIR_SUM_W - 1 downto 0);
  type fir_sum_arr_t is array (0 to 3) of fir_sum_t;                        -- FIR bank & ch
  type fir_dly_arr_t is array (0 to 3) of sample_t;                         -- IIR bank & ch
  type fir_d_arr_t   is array (0 to 3) of unsigned(FIR_D_W - 1 downto 0);   -- IIR bank & ch

end package;
