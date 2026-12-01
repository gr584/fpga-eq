-- Helpers shared by the S/PDIF testbenches.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use work.eq_pkg.all;

package tb_spdif_pkg is

  -- Deterministic test sample for frame n, channel ch (0 = A, 1 = B).  Every 16th
  -- frame carries +full scale, -full scale or zero; the rest are a 32-bit hash.
  function gen_sample(n : natural; ch : natural) return sample_t;

  -- Channel-status pattern sent by the testbenches (bit k = CS bit k).
  constant TB_CS : std_logic_vector(39 downto 0) := x"A5_3C_0F_96_C1";

  function rate_code(fs_hz : real) return rate_t;

end package;

package body tb_spdif_pkg is

  function mul32(a : unsigned(31 downto 0); b : unsigned(31 downto 0)) return unsigned is
    variable p : unsigned(63 downto 0);
  begin
    p := a * b;
    return p(31 downto 0);
  end function;

  function gen_sample(n : natural; ch : natural) return sample_t is
    variable x : unsigned(31 downto 0);
  begin
    case (n + 5 * ch) mod 16 is
      when 3 => return to_signed(2 ** 23 - 1, 24);
      when 7 => return to_signed(-2 ** 23, 24);
      when 11 => return to_signed(0, 24);
      when others => null;
    end case;
    x := to_unsigned(n, 32) xor to_unsigned(ch * 16#5bd1e995#, 32);
    x := mul32(x, x"9E3779B1");
    x := x xor shift_right(x, 15);
    x := mul32(x, x"85EBCA6B");
    x := x xor shift_right(x, 13);
    return signed(x(23 downto 0));
  end function;

  function rate_code(fs_hz : real) return rate_t is
  begin
    if fs_hz > 31000.0 and fs_hz < 33000.0 then
      return RATE_32K;
    elsif fs_hz > 43000.0 and fs_hz < 45500.0 then
      return RATE_44K1;
    elsif fs_hz > 46500.0 and fs_hz < 49500.0 then
      return RATE_48K;
    elsif fs_hz > 86000.0 and fs_hz < 91000.0 then
      return RATE_88K2;
    elsif fs_hz > 93000.0 and fs_hz < 99000.0 then
      return RATE_96K;
    end if;
    return RATE_UNKNOWN;
  end function;

end package body;
