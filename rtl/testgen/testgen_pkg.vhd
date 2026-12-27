-- Constants of the test-signal generator (rtl/testgen/testgen.vhd): waveform codes,
-- command letters, timing and noise constants. The tables and per-rate defaults are in
-- the generated testgen_tables_pkg.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

package testgen_pkg is
  -- Waveforms ('W' command, st_wave)
  constant TG_WAVE_DUAL    : natural := 0;   -- two sines, integer table steps (old self-test)
  constant TG_WAVE_SINE    : natural := 1;   -- one sine at phase increment 'F', both channels
  constant TG_WAVE_SWEEP   : natural := 2;   -- exponential sweep between the 'E' edges
  constant TG_WAVE_WHITE   : natural := 3;
  constant TG_WAVE_PINK    : natural := 4;
  constant TG_WAVE_SILENCE : natural := 5;
  constant TG_WAVE_IMP     : natural := 6;   -- impulses, one every 64 * 'P' samples
  constant TG_WAVE_SEQ     : natural := 7;   -- the measurement sequence ('P', 'O')

  -- Command letters (ASCII)
  constant TG_CMD_RATE  : std_logic_vector(7 downto 0) := x"52";  -- 'R' load rate defaults
  constant TG_CMD_WAVE  : std_logic_vector(7 downto 0) := x"57";  -- 'W'
  constant TG_CMD_FREQ  : std_logic_vector(7 downto 0) := x"46";  -- 'F'
  constant TG_CMD_LEVEL : std_logic_vector(7 downto 0) := x"4C";  -- 'L'
  constant TG_CMD_STEP  : std_logic_vector(7 downto 0) := x"53";  -- 'S'
  constant TG_CMD_EDGES : std_logic_vector(7 downto 0) := x"45";  -- 'E'
  constant TG_CMD_ROUTE : std_logic_vector(7 downto 0) := x"4B";  -- 'K'
  constant TG_CMD_GAP   : std_logic_vector(7 downto 0) := x"50";  -- 'P'
  constant TG_CMD_OPT   : std_logic_vector(7 downto 0) := x"4F";  -- 'O'

  constant TG_GAP_DEF   : natural := 1500;       -- 'P' after a reset: 2 s at 48 kHz
  constant TG_PAT_DEF   : std_logic_vector(15 downto 0) := x"0079";   -- 'O': A, B, both, A
  constant TG_SEQ_ATTEN : natural := 6;          -- least 'L' of a sequence without 'O' b16, dB
  constant TG_FADE_LOG2 : natural := 13;         -- the envelope reaches 1 in 2^13 samples ...
  constant TG_FADE_OUT  : natural := 32;         -- ... and falls by 32 / 2^13 a sample

  constant TG_LAT_MAX   : natural := 400;   -- clocks from req to the output update (max)
  constant TG_LFSR_MASK : std_logic_vector(31 downto 0) := x"80200003";
  constant TG_LFSR_SEED : std_logic_vector(31 downto 0) := x"9E3779B9";
  constant TG_SW_LO_MIN : natural := 28672;  -- 14.0 in Q5.11
  constant TG_SW_HI_MAX : natural := 63487;  -- 31.0 - 2^-11

  -- Pink noise output clamp: the 28-bit filter sum limited to +-(2^23 - 1)
  -- (model: testgen_model.pink_clamp). A function so that tb_testgen can check it
  -- directly: the clamp never triggers in normal pink noise.
  function tg_pink_clamp(s : signed(27 downto 0)) return signed;
end package;

package body testgen_pkg is
  function tg_pink_clamp(s : signed(27 downto 0)) return signed is
    variable r : signed(23 downto 0);
  begin
    if s(27) = '0' and s(26 downto 23) /= "0000" then              -- s >= 2^23
      r := to_signed(2**23 - 1, 24);
    elsif s(27) = '1' and (s(26 downto 23) /= "1111" or s(22 downto 0) = 0) then
      r := to_signed(-(2**23 - 1), 24);                            -- s <= -2^23
    else
      r := s(23 downto 0);
    end if;
    return r;
  end function;
end package body;
