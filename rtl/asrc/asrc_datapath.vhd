-- ASRC datapath: decimator (88.2/96 kHz), 256-sample-per-channel buffer, polyphase
-- interpolator. Interface per docs/rx-asrc-design.md; implementation, behaviour and
-- timing are described in asrc_dp_core.vhd, numerics in docs/asrc-numerics.md.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.eq_pkg.all;

entity asrc_datapath is
  port (
    clk, rst  : in  std_logic;
    in_valid  : in  std_logic;                      -- from spdif_rx frame_valid
    in_time   : in  time_t;
    in_a      : in  sample_t;
    in_b      : in  sample_t;
    in_rate   : in  rate_t;                         -- selects 2:1 decimation for 88.2/96 kHz
    s_valid   : out std_logic;                      -- to tracker: sample written
    s_time    : out time_t;
    s_idx     : out idx_t;
    rd_valid  : in  std_logic;                      -- from tracker
    rd_idx    : in  idx_t;
    rd_frac   : in  frac_t;
    mute      : in  std_logic;                      -- '1': output zeros
    out_valid : out std_logic;                      -- strobe, one per rd_valid
    out_a     : out sample_t;
    out_b     : out sample_t
  );
end entity;

architecture rtl of asrc_datapath is
begin
  u_core : entity work.asrc_dp_core
    port map (
      clk => clk, rst => rst,
      in_valid => in_valid, in_time => in_time, in_a => in_a, in_b => in_b, in_rate => in_rate,
      s_valid => s_valid, s_time => s_time, s_idx => s_idx, s_a => open, s_b => open,
      rd_valid => rd_valid, rd_idx => rd_idx, rd_frac => rd_frac, mute => mute,
      out_valid => out_valid, out_a => out_a, out_b => out_b);
end architecture;
