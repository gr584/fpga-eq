-- The EQ chain as the board core uses it (inside eq_rx_asrc): FIR (eq_fir), IIR EQ
-- (eq_iir) and the command layer (eq_ctl). Spec: docs/eq-fir-design.md; model: `Chain` in
-- model/eq_fir.py.
--
-- Path: an IIR bank with its source (F0, F1 or the input delayed by D) and a tap (chain,
-- dry, FIR only). After a reset: bank 0, delayed input, tap dry, unity gain: the output is
-- the input G_FIR_D samples later, bit for bit.
--
--   commands   one-clock strobes (start 'A', word 'D', commit 'X', set_tap 'Y', switch 'V',
--              f_open 'H', f_word 'J', f_seal 'Z'), at most one at a time and none while busy; `data`
--              holds while busy; ok or bad one clock after the strobe (eq_ctl)
--   audio      in_valid (T_IN) with in_a / in_b (registered with in_valid) once per output
--              sample; out_a / out_b final at out_valid, eq_lat() clocks later. A change
--              takes effect with a sample. in_valid must be at least eq_gap() clocks apart:
--              the IIR then has read the FIR's results, and is done, before the next
--              sample reaches it (assertion; the FIR's own busy does not say that).
--   status     of the active side: st_bank, st_tap, st_src, st_da, st_db; st_change: a
--              change is pending or running; the rest eq_ctl's
--   sat_node, sat_out   strobes with out_valid (eq_iir)
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.eq_pkg.all;
use work.eq_fir_pkg.all;

entity eq_block is
  generic (
    G_STAGE_LOG2   : positive := 5;       -- 2^G biquads per channel
    G_FIR_SEG_LOG2 : positive := 10;      -- the FIR: 2^n taps per segment,
    G_FIR_SEGS     : positive := 8;       -- segments per channel,
    G_FIR_D        : natural  := 0        -- delay after a reset, samples
  );
  port (
    clk, rst   : in  std_logic;
    start      : in  std_logic;
    word       : in  std_logic;
    commit     : in  std_logic;
    set_tap    : in  std_logic;
    switch     : in  std_logic;
    f_open     : in  std_logic;
    f_word     : in  std_logic;
    f_seal     : in  std_logic;
    data       : in  std_logic_vector(31 downto 0);
    busy       : out std_logic;
    ok, bad    : out std_logic;
    in_valid   : in  std_logic;
    in_a       : in  sample_t;
    in_b       : in  sample_t;
    out_valid  : out std_logic;
    out_a      : out sample_t;
    out_b      : out sample_t;
    sat_node   : out std_logic;
    sat_out    : out std_logic;
    st         : out eq_status_t
  );
end entity;

architecture rtl of eq_block is
  signal src      : src_arr_t;
  signal d        : fir_d_arr_t;
  signal cmt      : std_logic_vector(1 downto 0);
  signal sw_req, sw_bank, sw_clear, sw_keep, sw_stay : std_logic;
  signal sw_tap   : tap_t;
  signal sw_warm  : unsigned(15 downto 0);
  signal sw_fade  : unsigned(3 downto 0);
  signal sw_busy  : std_logic;
  signal cur_bank : std_logic;
  signal cw_en    : std_logic;
  signal cw_addr  : unsigned(G_STAGE_LOG2 + 4 downto 0);
  signal cw_data  : std_logic_vector(47 downto 0);
  signal fw_en, fw_bank : std_logic;
  signal fw_addr  : unsigned(G_FIR_SEG_LOG2 + 4 downto 0);
  signal fw_data  : fir_tap_t;
  signal f_vld    : std_logic;
  signal y        : fir_sum_arr_t;
  signal dly      : fir_dly_arr_t;
  signal n0       : node_arr_t;
  signal i_busy   : std_logic;
begin
  u_ctl : entity work.eq_ctl
    generic map (
      G_STAGE_LOG2 => G_STAGE_LOG2, G_FIR_SEG_LOG2 => G_FIR_SEG_LOG2,
      G_FIR_SEGS => G_FIR_SEGS, G_FIR_D => G_FIR_D)
    port map (
      clk => clk, rst => rst, start => start, word => word, commit => commit,
      set_tap => set_tap, switch => switch, f_open => f_open, f_word => f_word, f_seal => f_seal,
      data => data, busy => busy, ok => ok, bad => bad,
      t_in => in_valid, src => src, d => d, committed => cmt,
      eng_busy => sw_busy, eng_bank => cur_bank, sw_req => sw_req, sw_bank => sw_bank,
      sw_tap => sw_tap, sw_clear => sw_clear, sw_keep => sw_keep, sw_stay => sw_stay,
      sw_warm => sw_warm, sw_fade => sw_fade,
      cw_en => cw_en, cw_addr => cw_addr, cw_data => cw_data,
      fw_en => fw_en, fw_bank => fw_bank, fw_addr => fw_addr, fw_data => fw_data,
      st_change => st.change, st_crc0 => st.crc0, st_crc1 => st.crc1, st_commits => st.commits, st_open => st.opn,
      st_fopen => st.fopen, st_fbank => st.fbank, st_fvalid => st.fvalid,
      st_fcrc0 => st.fcrc0, st_fcrc1 => st.fcrc1, st_seals => st.seals);

  u_fir : entity work.eq_fir
    generic map (G_SEG_LOG2 => G_FIR_SEG_LOG2, G_SEGS => G_FIR_SEGS)
    port map (
      clk => clk, rst => rst, in_valid => in_valid, in_a => in_a, in_b => in_b, d => d,
      cw_en => fw_en, cw_bank => fw_bank, cw_addr => fw_addr, cw_data => fw_data,
      busy => open, out_valid => f_vld, y => y, dly => dly);

  -- node 0 of each stream: its bank's source, as sample * 2^20
  p_n0 : process (all)
    variable ch : natural range 0 to 1;
  begin
    for q in 0 to 3 loop
      ch := q mod 2;
      case src(q / 2) is
        when SRC_F0 => n0(q) <= y(ch) & "000";
        when SRC_F1 => n0(q) <= y(2 + ch) & "000";
        when others => n0(q) <= shift_left(resize(dly(q), NODE_W), 20);
      end case;
    end loop;
  end process;

  u_iir : entity work.eq_iir
    generic map (G_STAGE_LOG2 => G_STAGE_LOG2)
    port map (
      clk => clk, rst => rst, in_valid => f_vld, in_n0 => n0, in_dry => dly,
      committed => cmt, sw_req => sw_req, sw_bank => sw_bank, sw_tap => sw_tap,
      sw_clear => sw_clear, sw_keep => sw_keep, sw_stay => sw_stay, sw_warm => sw_warm,
      sw_fade => sw_fade, sw_busy => sw_busy,
      cur_bank => cur_bank, cur_tap => st.tap,
      cw_en => cw_en, cw_addr => cw_addr, cw_data => cw_data,
      busy => i_busy, out_valid => out_valid, out_a => out_a, out_b => out_b,
      sat_node => sat_node, sat_out => sat_out);

  st.bank <= cur_bank;
  st.src  <= src(1) when cur_bank = '1' else src(0);
  st.d_a  <= d(2) when cur_bank = '1' else d(0);
  st.d_b  <= d(3) when cur_bank = '1' else d(1);

  -- simulation only: samples too close together
  p_chk : process (clk)
    variable n : natural := natural'high;
  begin
    if rising_edge(clk) then
      if n < natural'high then
        n := n + 1;
      end if;
      if rst = '1' then
        n := natural'high;
      elsif in_valid = '1' then
        assert n >= eq_gap(G_STAGE_LOG2, G_FIR_SEG_LOG2)
          report "eq_block: in_valid too close to the last one" severity error;
        n := 0;
      end if;
      assert not (f_vld = '1' and i_busy = '1')
        report "eq_block: the IIR is still busy" severity error;
    end if;
  end process;
end architecture;
