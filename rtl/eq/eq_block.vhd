-- The Cmod A7's IIR EQ as the board core uses it: the command layer eq_ctl and the
-- engine eq_iir (docs/eq-iir-design.md). Its ports are those of the MAX1000's
-- eq_block_m10 (max1000/rtl/eq/), so eq_rx_asrc takes either one.
--
--   commands   one-clock strobes (start 'A', word 'D', commit 'X', set_byp 'Y'), at most
--              one at a time and none while busy; `data` holds while busy; ok or bad one
--              clock after the strobe (eq_ctl)
--   audio      in_valid with in_a / in_b (registered with in_valid) once per output
--              sample; out_a / out_b final at out_valid, 20N + 27 clocks later
--   status     st_bypass / st_bank: the active side; st_change: a change is pending or
--              running (start, commit and bypass are then rejected); st_open, st_crc,
--              st_commits: eq_ctl's
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.eq_pkg.all;

entity eq_block is
  generic (
    G_STAGE_LOG2 : positive := 5          -- 2^G biquads per channel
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

architecture rtl of eq_block is
  signal sw_req, sw_bank, sw_byp, sw_clear : std_logic;
  signal sw_warm  : unsigned(15 downto 0);
  signal sw_fade  : unsigned(3 downto 0);
  signal sw_busy  : std_logic;
  signal cur_bank : std_logic;
  signal cw_en    : std_logic;
  signal cw_addr  : unsigned(G_STAGE_LOG2 + 4 downto 0);
  signal cw_data  : std_logic_vector(47 downto 0);
begin
  u_ctl : entity work.eq_ctl
    generic map (G_STAGE_LOG2 => G_STAGE_LOG2)
    port map (
      clk => clk, rst => rst, start => start, word => word, commit => commit,
      set_byp => set_byp, data => data, busy => busy, ok => ok, bad => bad,
      eng_busy => sw_busy, eng_bank => cur_bank, sw_req => sw_req, sw_bank => sw_bank,
      sw_byp => sw_byp, sw_clear => sw_clear, sw_warm => sw_warm, sw_fade => sw_fade,
      cw_en => cw_en, cw_addr => cw_addr, cw_data => cw_data, st_change => st_change,
      st_crc => st_crc, st_commits => st_commits, st_open => st_open);

  u_iir : entity work.eq_iir
    generic map (G_STAGE_LOG2 => G_STAGE_LOG2, G_BYPASS_RST => '1')
    port map (
      clk => clk, rst => rst, in_valid => in_valid, in_a => in_a, in_b => in_b,
      sw_req => sw_req, sw_bank => sw_bank, sw_byp => sw_byp, sw_clear => sw_clear,
      sw_warm => sw_warm, sw_fade => sw_fade, sw_busy => sw_busy, cur_bank => cur_bank,
      cur_byp => st_bypass, cw_en => cw_en, cw_addr => cw_addr, cw_data => cw_data,
      busy => open, out_valid => out_valid, out_a => out_a, out_b => out_b);

  st_bank <= cur_bank;
end architecture;
