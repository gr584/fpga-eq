-- The MAX1000's IIR EQ as the board core uses it: the command layer eq_ctl_m10 and the
-- engine eq_iir_m10 (docs/max1000-eq-iir.md), with the ports of the Cmod A7's eq_block
-- (rtl/eq/eq_block.vhd), so eq_rx_asrc takes either one. No crossfades here: a commit
-- switches banks between two samples, st_change is always '0', and the 'A' / 'Y' data
-- bits other than bit 0 are ignored.
--
-- in_a / in_b must hold for 14 clocks after in_valid (eq_iir_m10); out_a / out_b are
-- final at out_valid, 397 clocks after in_valid.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.eq_pkg.all;

entity eq_block_m10 is
  generic (
    G_STAGE_LOG2 : positive := 4          -- 2^G biquads per channel
  );
  port (
    clk, rst   : in  std_logic;
    start      : in  std_logic;
    word       : in  std_logic;
    commit     : in  std_logic;
    set_byp    : in  std_logic;
    data       : in  std_logic_vector(31 downto 0);
    busy       : out std_logic;
    ok, bad    : out std_logic;
    in_valid   : in  std_logic;
    in_a       : in  sample_t;
    in_b       : in  sample_t;
    out_valid  : out std_logic;
    out_a      : out sample_t;
    out_b      : out sample_t;
    st_bypass  : out std_logic;
    st_bank    : out std_logic;
    st_open    : out std_logic;
    st_change  : out std_logic;
    st_crc     : out std_logic_vector(31 downto 0);
    st_commits : out unsigned(7 downto 0)
  );
end entity;

architecture rtl of eq_block_m10 is
  signal eng_busy : std_logic;
  signal bank     : std_logic;
  signal bypass   : std_logic;
  signal clear    : std_logic;
  signal cw_en    : std_logic;
  signal cw_addr  : unsigned(G_STAGE_LOG2 + 4 downto 0);
  signal cw_data  : std_logic_vector(31 downto 0);
begin
  u_ctl : entity work.eq_ctl_m10
    generic map (G_STAGE_LOG2 => G_STAGE_LOG2)
    port map (
      clk => clk, rst => rst, start => start, word => word, commit => commit,
      set_byp => set_byp, data => data, busy => busy, ok => ok, bad => bad,
      eng_busy => eng_busy, bank => bank, bypass => bypass, clear => clear,
      cw_en => cw_en, cw_addr => cw_addr, cw_data => cw_data,
      st_crc => st_crc, st_commits => st_commits, st_open => st_open);

  u_iir : entity work.eq_iir_m10
    generic map (G_STAGE_LOG2 => G_STAGE_LOG2)
    port map (
      clk => clk, rst => rst, in_valid => in_valid, in_a => in_a, in_b => in_b,
      bank => bank, bypass => bypass, clear => clear, cw_en => cw_en, cw_addr => cw_addr,
      cw_data => cw_data, busy => eng_busy, out_valid => out_valid, out_a => out_a,
      out_b => out_b);

  st_bypass <= bypass;
  st_bank   <= bank;
  st_change <= '0';
end architecture;
