-- Simulation of the board core (rtl/system/eq_board_core.vhd; the clock tile, the
-- reset and the output serializers of cmoda7_top replaced by the testbench clock and
-- reset). The core's EQ is rtl/eq's, 2^G_EQ_STAGE_LOG2 biquads per channel (default 5,
-- as built) behind a small FIR (G_FIR_SEGS * 2^G_FIR_SEG_LOG2 taps, delay after a reset
-- G_FIR_D), on its dry tap except in the tests 'eq', 'bypass' and 'fir'.
--
-- The core's UART output is received here with ideal bit timing (1 Mbaud, sampled in
-- the middle of each bit, stop bit checked) and written to uart.txt, one byte per line
-- (decimal). The 48 kHz output is read inside the core (VHDL-2008 external names: the
-- UART carries no audio) and written to audio.txt, one output
-- per line: "A B flags", flags b0 muted, b1 rx locked, b2 tracker locked, b3 internal
-- source on, b4 the generator started a sweep since the previous output, b6..5 the
-- selected input. The VUnit post_check (vunit_cfg.py) parses uart.txt with the host's
-- parser (host/selftest_proto.py) and checks the status records and the audio.
--
-- External sources (G_EXT_ON): two spdif_tx here, on spdif_in1 (optical) and spdif_in2
-- (DIP pin 21), each with its own NCO (128 * fs * (1 + ppm), as the core's internal
-- source) and consumer PCM channel status; channels A and B carry -1 dBFS sines with an
-- integer phase step k per frame on 4096 points (B 90 degrees later), so the post_check
-- knows each output tone exactly: cycles per output sample = k * ui_inc / 2^40. With
-- G_EXT_ON = false both lines stay '0'.
--
-- Commands go to port 1 (uart_rxd, USB) unless a test says port 2 (ctl_rxd, XIAO).
-- Tests (the core starts with input G_INPUT; default 1 = optical, idle here). In all but
-- 'inputs' 'I' 3 (the internal generator) comes at 20 us, then at G_W0_US 'W' 0, because
-- selecting the generator silences it; these two are not repeated below:
--   default    the dual sine at G_FS_CODE / G_PPM, no other command
--   commands   at 0.2 ms a command with a bad checksum, then 'R' G_CMD_RATE, then
--              nine commands that must be rejected and change nothing: 'Q' 0 (unknown
--              letter), 'L' 128 and 'W' 8 (rejected by the generator), 'I' 0, 'I' 4,
--              'R' 6, 'B' 0 and 'B' 2^24 (rejected by the core), 'V' 0 (a command of
--              older formats, gone); then 'B' 12345678, which must give one
--              tst_go strobe with that length (what the board does with it is the board
--              top's, tb_lock_monitor)
--   robust     3 x 'G' (one glitch each) 0.6 ms apart from G_GL_US; 'N' 1
--              (non-audio) at G_NA_ON_US, 'N' 0 at G_NA_OFF_US
--   inputs     both external sources on; input 1 from reset; 'I' 2 at G_SW2_US; 'I' 3 and
--              'W' 0 at G_SW3_US; the button pressed at G_BTN_US (cycles 3 -> 1)
--   generator  at G_T_SINE_US 'W' 1, 'F' G_F_INC, 'L' 6; at G_T_K1_US 'K' 1; at
--              G_T_SIL_US 'K' 3, 'W' 5; at G_T_SWP_US 'E' G_SW_LO/G_SW_HI, 'S' 2^24 - 1,
--              'W' 2; at G_T_WHT_US 'W' 3
--   ports      both command ports: at G_P_T1_US 'L' 6 on port 1 and 'K' 1
--              on port 2 with identical timing (both frames complete on the same clock,
--              both go to the generator); at G_P_T2_US 'W' 1 (port 1) and 'F' G_F_INC
--              (port 2) half a byte later; at G_P_T3_US 'N' 0 (port 1) and a frame with a
--              bad checksum (port 2) at the same time; 'T' on port 2 at G_P_T4_US and on
--              port 1 at G_P_T5_US (status records on request)
--   eq         at G_EQ_T1_US 'Y' 0, which must be rejected before the first commit,
--              and an EQ upload from G_EQ_FILE (written by the pre_config: one "letter data"
--              per line): 'A', the 'D's, 'X'; then 'T'; then a short upload whose commit must
--              be rejected ('A' 0, 'D', 'X'); 'Y' 0 with a fade, when the commit's change is
--              over; 'Y' 1 at G_EQ_T2_US. G_EQ_STAGE_LOG2 sets the EQ's size
--   measure    'I' 16#13#, which must silence the dual sine; from G_BY_T1_US on the commands of
--              G_EQ_FILE: a measurement sequence, others refused meanwhile, impulses, a
--              sequence ended by 'I' 16#13#. With other commands also 'slots' (vunit_cfg.py): two
--              sets loaded, switched to and fro with 'V'
--   fir        'I' 16#13#, silence; at G_BY_T1_US the commands of G_EQ_FILE up to its first 'Y':
--              a FIR upload, an EQ upload with the FIR as its source, 'Y' 0; at G_BY_T2_US
--              white noise; at G_BY_T3_US the rest of the file, an upload of F1, and a long
--              press of the button (the dry tap): with G_BTN_IN_CHG during a tap change ('Y' 2
--              with a fade, sent first), else so that it becomes due while a 'J' is in work;
--              'T' at the end
--   saturate   'I' 16#13#; the commands of G_EQ_FILE in five parts, each up to a 'T', from
--              G_BY_T1_US on, G_SAT_US apart: two EQs that saturate, with noise and silence; a
--              late sample (forced into the core); 'C'
--   mute       the reset's mute until 'M' 0 at G_MT_T0_US; 'M' with mute on at G_MT_T1_US and
--              off at G_MT_T2_US, both with fade code G_MT_CODE, each followed by a 'T' whose record must show it at once
--   optical    auto idle, here after G_OPT_OFF_MS = 2: the source off ('R' 0) from 2 ms until 'R' 2 at
--              6 ms without it, the optical output stays on; 'i' 2 rejected, 'i' 1; the source off from
--              G_OP_T1_US for 1 ms (too short), then from G_OP_T2_US to G_OP_T3_US, 'R' 2 brings it
--              back; off again from G_OP_T4_US: idle, 'i' 0 wakes it, 'i' 1 3 ms after that starts
--              the time afresh, 'R' 2. spdif_opt4 is checked on every clock of all tests
--   records    'T' twice back to back at G_RQ_T1_US, while a periodic record is
--              being sent (one record right after it answers both); 'T' at G_RQ_T2_US
--              with the line idle
-- The core is muted after its reset: every test but 'mute' begins with 'M' 0.
-- In every test the core's `sens` port carries a byte pattern, with the number of `snap`
-- strobes so far in bytes 6 and 7: record n must carry n.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;
use std.textio.all;

library vunit_lib;
context vunit_lib.vunit_context;

library eq;
use eq.eq_pkg.all;
use eq.selftest_pkg.all;

entity tb_selftest is
  generic (
    runner_cfg  : string;
    output_path : string;
    G_FS_CODE   : natural := 2;
    G_PPM       : integer := 150;
    G_INPUT     : natural := 1;
    G_CMD_RATE  : natural := 5;
    G_RUN_US    : natural := 11000;
    G_W0_US     : natural := 20;
    G_GL_US     : natural := 6000;
    G_NA_ON_US  : natural := 8000;
    G_NA_OFF_US : natural := 14000;
    G_KP_LAST   : natural := 10;
    G_DWELL_OFS : natural := 1;
    -- external sources ('inputs')
    G_EXT_ON    : boolean := false;
    G_IN1_CODE  : natural := 3;
    G_IN1_PPM   : integer := -200;
    G_IN1_K     : natural := 101;
    G_IN2_CODE  : natural := 5;
    G_IN2_PPM   : integer := 300;
    G_IN2_K     : natural := 61;
    G_SW2_US    : natural := 9000;
    G_SW3_US    : natural := 18000;
    G_BTN_US    : natural := 27000;
    -- generator commands ('generator')
    G_T_SINE_US : natural := 7000;
    G_T_K1_US   : natural := 10500;
    G_T_SIL_US  : natural := 14000;
    G_T_SWP_US  : natural := 17500;
    G_T_WHT_US  : natural := 21000;
    G_F_INC     : natural := 194783098;   -- 2 kHz at 44.1 kHz
    G_SW_LO     : natural := 59392;
    G_SW_HI     : natural := 59456;
    -- both command ports ('ports')
    G_P_T1_US   : natural := 4000;
    G_P_T2_US   : natural := 5000;
    G_P_T3_US   : natural := 6000;
    G_P_T4_US   : natural := 9100;
    G_P_T5_US   : natural := 12300;
    -- EQ commands ('eq')
    G_EQ_FILE   : string := "eq_upload.txt";
    G_EQ_STAGE_LOG2 : positive := 5;
    G_EQ_T1_US  : natural := 3000;
    G_EQ_T2_US  : natural := 30000;
    -- requested records ('records')
    G_RQ_T1_US  : natural := 2800;
    G_RQ_T2_US  : natural := 7000;
    -- optical output off ('optical')
    G_OPT_OFF_MS : positive := 60_000;
    G_OP_T1_US  : natural := 9000;
    G_OP_T2_US  : natural := 13000;
    G_OP_T3_US  : natural := 20000;
    G_OP_T4_US  : natural := 23000;
    -- mute ('mute')
    G_MT_T0_US  : natural := 0;             -- 0: 'M' 0 is the first command
    G_MT_T1_US  : natural := 12000;
    G_MT_T2_US  : natural := 17000;
    -- 'bypass': white noise, silence and an EQ upload, white noise again, input 3 without
    -- the bypass
    G_BY_T1_US  : natural := 9000;
    G_BY_T2_US  : natural := 12000;
    G_BY_T3_US  : natural := 17500;
    G_BY_T4_US  : natural := 21500;
    G_MT_CODE   : natural := 6;
    G_BTN_IN_CHG : boolean := false;
    G_SAT_US    : natural := 8000;
    G_FIR_SEG_LOG2 : positive := 5;
    G_FIR_SEGS  : positive := 2;
    G_FIR_D     : natural := 16;
    -- the Cmod A7's clock plan D: 90.624 MHz (1888 * 48 kHz), 1888 clocks per output,
    -- four output bits per clock (the status record's clock tells the host the divider)
    G_PLAN_D    : boolean := false
  );
end entity;

architecture tb of tb_selftest is
  function sel(c : boolean; a, b : natural) return natural is
  begin
    if c then return a; else return b; end if;
  end function;
  constant CLK_HZ  : natural := sel(G_PLAN_D, 90_624_000, 98_304_000);
  constant T_CLK   : real := 1.0e15 / real(CLK_HZ);   -- fs
  constant BAUD    : natural := 1_000_000;
  constant T_BIT   : time := 1 sec / BAUD;
  constant BTN_LOG2 : natural := 4;
  constant BTN_LONG : natural := 8;
  constant SINE_AMP : real := 7476354.0;               -- -1 dBFS, as the generator's

  signal clk       : std_logic := '0';
  signal rst       : std_logic := '1';
  signal uart_rxd  : std_logic := '1';
  signal ctl_rxd   : std_logic := '1';
  signal txd       : std_logic;
  signal ports_on  : boolean := false;     -- 'ports': p_ctl drives port 2
  signal btn_n     : std_logic := '1';
  signal in1, in2  : std_logic := '0';
  signal spdif_out : std_logic;
  signal out4, opt4 : std_logic_vector(sel(G_PLAN_D, 4, 1) - 1 downto 0);
  signal n_off, n_on : natural := 0;       -- times the optical output went off, came back
  signal t_unl, t_off, t_lck, t_on : time := 0 ns;   -- the receiver's last unlock and lock, those two
  signal led       : std_logic_vector(7 downto 0);
  signal done      : boolean := false;
  signal n_bytes   : natural := 0;
  signal n_ferr    : natural := 0;

  -- sensor bytes: byte i = (37 i + 139) mod 256 (vunit_cfg.py checks the same); byte 0
  -- b7 is 1: sensors present
  function sens_pattern return std_logic_vector is
    variable s : std_logic_vector(8 * LEN_SENS - 1 downto 0);
  begin
    for i in 0 to LEN_SENS - 1 loop
      s(8 * i + 7 downto 8 * i) := std_logic_vector(to_unsigned((37 * i + 139) mod 256, 8));
    end loop;
    return s;
  end function;
  constant SENS_TB : std_logic_vector(8 * LEN_SENS - 1 downto 0) := sens_pattern;
  signal sens      : std_logic_vector(8 * LEN_SENS - 1 downto 0);
  signal snap      : std_logic;
  signal n_snap    : unsigned(15 downto 0) := (others => '0');
  signal tst_go    : std_logic;
  signal tst_len   : unsigned(23 downto 0);
  signal n_tst     : natural := 0;
  signal press_at  : time := 0 ns;         -- 'fir': p_press, which drives btn_p
  signal btn_p     : std_logic := '1';
  signal byp_dist  : natural := 0;         -- clocks from a received frame to T_IN
begin

  p_clk : process
    variable k : real := 0.0;
  begin
    k := k + 1.0;
    wait for (1 fs * (k * T_CLK)) - now;
    clk <= '1';
    wait for (1 fs * ((k + 0.5) * T_CLK)) - now;
    clk <= '0';
  end process;

  dut : entity eq.eq_board_core
    generic map (
      G_CLK_HZ => CLK_HZ, G_FS_CODE => G_FS_CODE, G_PPM => G_PPM, G_BAUD => BAUD,
      G_INPUT => G_INPUT, G_STATUS_LOG2 => 7, G_BTN_LOG2 => BTN_LOG2, G_HEART_BIT => 4,
      G_KP_LAST => G_KP_LAST, G_DWELL_OFS => G_DWELL_OFS, G_LOCK_KP => 6,
      G_EQ_STAGE_LOG2 => G_EQ_STAGE_LOG2, G_BTN_LONG => BTN_LONG,
      G_FIR_SEG_LOG2 => G_FIR_SEG_LOG2, G_FIR_SEGS => G_FIR_SEGS, G_FIR_D => G_FIR_D,
      G_OPT_OFF_MS => G_OPT_OFF_MS, G_OUT_DIV => sel(G_PLAN_D, 1888, 2048), G_LANES => sel(G_PLAN_D, 4, 1))
    port map (
      clk => clk, rst => rst, uart_rxd => uart_rxd, ctl_rxd => ctl_rxd, txd => txd, btn_n => btn_n and btn_p,
      spdif_in1 => in1, spdif_in2 => in2, spdif_out => spdif_out,
      spdif_out4 => out4, spdif_opt4 => opt4, led => led,
      sens => sens, snap => snap, tst_go => tst_go, tst_len => tst_len);

  sens <= SENS_TB(8 * LEN_SENS - 1 downto 64) & std_logic_vector(n_snap)
          & SENS_TB(47 downto 0);

  p_snap : process (clk)
  begin
    if rising_edge(clk) then
      if snap = '1' then n_snap <= n_snap + 1; end if;
      if tst_go = '1' then
        n_tst <= n_tst + 1;
        check_equal(tst_len, 12345678, "length of the lock test");
      end if;
    end if;
  end process;

  -- External S/PDIF sources on inputs 1 (optical) and 2 (coax)
  p_dist : process (clk)
    alias fr is << signal .tb_selftest.dut.u_sys.fr_valid : std_logic >>;
    alias dp is << signal .tb_selftest.dut.u_sys.t_in : std_logic >>;
    variable n : natural := 0;
  begin
    if rising_edge(clk) then
      n := n + 1;
      if dp = '1' then byp_dist <= n; end if;
      if fr = '1' then n := 0; end if;
    end if;
  end process;

  g_ext : if G_EXT_ON generate
    type int_arr_t  is array (1 to 2) of natural;
    type code_arr_t is array (1 to 2) of natural;
    constant CODE : code_arr_t := (G_IN1_CODE, G_IN2_CODE);
    constant KS   : int_arr_t := (G_IN1_K, G_IN2_K);
    type inc_arr_t is array (1 to 2) of unsigned(31 downto 0);
    constant INC  : inc_arr_t := (ui_inc_table(G_IN1_PPM, CLK_HZ)(G_IN1_CODE),
                                  ui_inc_table(G_IN2_PPM, CLK_HZ)(G_IN2_CODE));
    constant CS   : cs_arr_t := cs_table;
    signal ext_o  : std_logic_vector(1 to 2);
  begin
    g_src : for s in 1 to 2 generate
      signal nco  : unsigned(31 downto 0) := (others => '0');
      signal tick : std_logic := '0';
      signal req  : std_logic;
      signal sa, sb : sample_t := (others => '0');
    begin
      p_nco : process (clk)
        variable t : unsigned(32 downto 0);
      begin
        if rising_edge(clk) then
          t    := ('0' & nco) + ('0' & INC(s));
          nco  <= t(31 downto 0);
          tick <= t(32);
        end if;
      end process;

      p_smp : process (clk)
        variable ph : natural := 0;
        function smp(p : natural) return sample_t is
        begin
          return to_signed(integer(round(SINE_AMP * sin(MATH_2_PI * real(p mod 4096) / 4096.0))),
                           SAMPLE_W);
        end function;
      begin
        if rising_edge(clk) then
          if req = '1' then
            ph := (ph + KS(s)) mod 4096;
            sa <= smp(ph);
            sb <= smp(ph + 1024);
          end if;
        end if;
      end process;

      u_tx : entity eq.spdif_tx
        port map (
          clk => clk, rst => rst, ui_tick => tick, sample_a => sa, sample_b => sb,
          sample_req => req, cs_bits => CS(CODE(s)), spdif_o => ext_o(s));
    end generate;
    in1 <= ext_o(1);
    in2 <= ext_o(2);
  end generate;

  -- The core's 48 kHz output -> audio.txt (see the header)
  -- the optical output: the coax one's bits a clock later, or low while it is off; the coax one
  -- never stands still for 4 UI (its longest pulse is a preamble's 3 UI)
  p_opt : process (clk)
    alias core_off  is << signal .tb_selftest.dut.opt_off : std_logic >>;
    alias core_lock is << signal .tb_selftest.dut.rx_locked : std_logic >>;
    variable out_q  : std_logic_vector(out4'range) := (others => '0');
    variable off_q, lock_q : std_logic := '0';
    variable first  : boolean := true;
    variable quiet  : natural := 0;         -- clocks since the coax output's last edge
  begin
    if rising_edge(clk) then
      if not first then
        if off_q = '1' then
          check(unsigned(opt4) = 0, "the optical output is low while off", level => failure);
        else
          check(opt4 = out_q, "the optical output follows the coax one", level => failure);
        end if;
      end if;
      if rst = '1' or out4 /= out_q then quiet := 0; else quiet := quiet + 1; end if;
      check(quiet < 64, "the coax output always runs", level => failure);
      if lock_q = '1' and core_lock = '0' then t_unl <= now; end if;
      if lock_q = '0' and core_lock = '1' then t_lck <= now; end if;
      if off_q = '0' and core_off = '1' then t_off <= now; n_off <= n_off + 1; end if;
      if off_q = '1' and core_off = '0' then t_on <= now; n_on <= n_on + 1; end if;
      first  := false;
      out_q  := out4;
      off_q  := core_off;
      lock_q := core_lock;
    end if;
  end process;

  p_audio : process
    alias o_valid is << signal .tb_selftest.dut.out_valid  : std_logic >>;
    alias o_a     is << signal .tb_selftest.dut.out_a      : sample_t >>;
    alias o_b     is << signal .tb_selftest.dut.out_b      : sample_t >>;
    alias o_muted is << signal .tb_selftest.dut.muted      : std_logic >>;
    alias o_rxl   is << signal .tb_selftest.dut.rx_locked  : std_logic >>;
    alias o_trk   is << signal .tb_selftest.dut.trk_locked : std_logic >>;
    alias o_src   is << signal .tb_selftest.dut.src_code   : unsigned(2 downto 0) >>;
    alias o_sel   is << signal .tb_selftest.dut.sel        : unsigned(1 downto 0) >>;
    alias o_sync  is << signal .tb_selftest.dut.tg_sync    : std_logic >>;
    file f      : text;
    variable l  : line;
    variable sw : boolean := false;
    variable fl : natural;
  begin
    file_open(f, output_path & "audio.txt", write_mode);
    loop
      wait until rising_edge(clk) or done;
      exit when done;
      if o_sync = '1' then
        sw := true;
      end if;
      if o_valid = '1' then
        fl := 0;
        if o_muted = '1' then fl := fl + 1; end if;
        if o_rxl = '1' then fl := fl + 2; end if;
        if o_trk = '1' then fl := fl + 4; end if;
        if o_src /= 0 then fl := fl + 8; end if;
        if sw then fl := fl + 16; end if;
        fl := fl + 32 * to_integer(o_sel);
        sw := false;
        write(l, to_integer(o_a));
        write(l, ' ');
        write(l, to_integer(o_b));
        write(l, ' ');
        write(l, fl);
        writeline(f, l);
      end if;
    end loop;
    file_close(f);
    wait;
  end process;

  -- Port 2 (ctl_rxd) in the 'ports' test
  p_ctl : process
    procedure send_byte(v : natural) is
      variable b : std_logic_vector(7 downto 0) := std_logic_vector(to_unsigned(v, 8));
    begin
      ctl_rxd <= '0';
      wait for T_BIT;
      for i in 0 to 7 loop
        ctl_rxd <= b(i);
        wait for T_BIT;
      end loop;
      ctl_rxd <= '1';
      wait for T_BIT;
    end procedure;
    procedure send_cmd(cmd : character; d : natural; bad : boolean := false) is
      variable dv : std_logic_vector(31 downto 0) := std_logic_vector(to_unsigned(d, 32));
      variable s  : natural := character'pos(cmd);
    begin
      for i in 0 to 3 loop
        s := s + to_integer(unsigned(dv(8 * i + 7 downto 8 * i)));
      end loop;
      s := s mod 256;
      send_byte(16#5A#);
      send_byte(character'pos(cmd));
      for i in 0 to 3 loop
        send_byte(to_integer(unsigned(dv(8 * i + 7 downto 8 * i))));
      end loop;
      if bad then send_byte(s); else send_byte(255 - s); end if;
    end procedure;
    procedure wait_until(t : time) is
    begin
      if now < t then
        wait for t - now;
      end if;
    end procedure;
  begin
    wait until ports_on;
    wait_until(G_P_T1_US * 1 us);
    send_cmd('K', 1);
    wait_until(G_P_T2_US * 1 us + 5 * T_BIT);
    send_cmd('F', G_F_INC);
    wait_until(G_P_T3_US * 1 us);
    send_cmd('C', 0, bad => true);
    wait_until(G_P_T4_US * 1 us);
    send_cmd('T', 0);
    wait;
  end process;

  -- UART receiver (ideal timing) -> uart.txt
  p_urx : process
    file f       : text;
    variable l   : line;
    variable b   : std_logic_vector(7 downto 0);
  begin
    file_open(f, output_path & "uart.txt", write_mode);
    loop
      wait until txd = '0' or done;
      exit when done;
      wait for T_BIT / 2;
      if txd /= '0' then
        n_ferr <= n_ferr + 1;              -- glitch
      else
        for i in 0 to 7 loop
          wait for T_BIT;
          b(i) := txd;
        end loop;
        wait for T_BIT;
        if txd /= '1' then
          n_ferr <= n_ferr + 1;            -- framing error: byte not logged
        else
          write(l, to_integer(unsigned(b)));
          writeline(f, l);
          n_bytes <= n_bytes + 1;
        end if;
      end if;
    end loop;
    file_close(f);
    wait;
  end process;

  p_main : process
    procedure send_byte(v : natural) is
      variable b : std_logic_vector(7 downto 0) := std_logic_vector(to_unsigned(v, 8));
    begin
      uart_rxd <= '0';
      wait for T_BIT;
      for i in 0 to 7 loop
        uart_rxd <= b(i);
        wait for T_BIT;
      end loop;
      uart_rxd <= '1';
      wait for T_BIT;
    end procedure;
    -- 5A cmd d0 d1 d2 d3 chk (d = d3 & d2 & d1 & d0)
    procedure send_cmd(cmd : character; d : std_logic_vector(31 downto 0);
                       bad : boolean := false) is
      variable s : natural;
    begin
      s := character'pos(cmd);
      for i in 0 to 3 loop
        s := s + to_integer(unsigned(d(8 * i + 7 downto 8 * i)));
      end loop;
      s := s mod 256;
      send_byte(16#5A#);
      send_byte(character'pos(cmd));
      for i in 0 to 3 loop
        send_byte(to_integer(unsigned(d(8 * i + 7 downto 8 * i))));
      end loop;
      if bad then
        send_byte(s);
      else
        send_byte(255 - s);
      end if;
    end procedure;
    procedure send_cmd(cmd : character; d : natural; bad : boolean := false) is
    begin
      send_cmd(cmd, std_logic_vector(to_unsigned(d, 32)), bad);
    end procedure;
    procedure wait_until_us(t : natural) is
    begin
      if now < t * 1 us then
        wait for (t * 1 us) - now;
      end if;
    end procedure;
    variable t0, t_cmd : time;
    file fe     : text;
    variable le : line;
    variable c, w : integer;

    -- the commands of G_EQ_FILE, up to the next `last` (sent too); ' ' 0 waits d microseconds
    procedure send_part(last : character) is
    begin
      while not endfile(fe) loop
        readline(fe, le);
        read(le, c);
        read(le, w);
        if c = 32 then
          wait for w * 1 us;
        else
          send_cmd(character'val(c), std_logic_vector(to_signed(w, 32)));
        end if;
        exit when character'val(c) = last;
      end loop;
    end procedure;
    procedure send_file is
    begin
      file_open(fe, output_path & G_EQ_FILE, read_mode);
      send_part(NUL);
      file_close(fe);
    end procedure;

    alias core_late   is << signal .tb_selftest.dut.late : std_logic >>;
  begin
    test_runner_setup(runner, runner_cfg);
    rst <= '1';
    wait for 1 us;
    wait until rising_edge(clk);
    rst <= '0';
    t0 := now;
    if run("inputs") then
      wait_until_us(20);
      send_cmd('M', 0);
      wait_until_us(G_SW2_US);
      send_cmd('I', 2);
      wait_until_us(G_SW3_US);
      send_cmd('I', 3);
      send_cmd('W', 0);
      wait_until_us(G_BTN_US);
      btn_n <= '0';
      for i in 1 to 3 * 2 ** BTN_LOG2 loop
        wait until rising_edge(clk);
      end loop;
      btn_n <= '1';
      wait_until_us(G_RUN_US);
      -- input 1 again (button), locked: led(6) steady on, led(7) off
      check_equal(led(0), '1', "led(0) rx locked");
      check_equal(led(6), '1', "led(6) (input bit 0)");
      check_equal(led(7), '0', "led(7) (input bit 1)");
    else
      wait_until_us(20);
      if G_MT_T0_US = 0 then
        send_cmd('M', 0);
      end if;
      send_cmd('I', 3);
      wait_until_us(G_W0_US);
      send_cmd('W', 0);
      if run("default") then
        wait_until_us(G_RUN_US);
      elsif run("commands") then
        wait_until_us(200);
        send_cmd('R', G_CMD_RATE, bad => true);
        send_cmd('R', G_CMD_RATE);
        send_cmd('Q', 0);
        send_cmd('L', 128);
        send_cmd('W', 8);
        send_cmd('I', 0);
        send_cmd('I', 4);
        send_cmd('R', 6);
        send_cmd('V', 0);
        send_cmd('B', 0);
        send_cmd('B', 2 ** 24);
        send_cmd('B', 12345678);
        wait_until_us(G_RUN_US);
        check_equal(n_tst, 1, "lock tests started");
      elsif run("robust") then
        wait_until_us(G_GL_US);
        for i in 1 to 3 loop
          send_cmd('G', 0);
          wait for 600 us;
        end loop;
        wait_until_us(G_NA_ON_US);
        send_cmd('N', 1);
        wait_until_us(G_NA_OFF_US);
        send_cmd('N', 0);
        wait_until_us(G_RUN_US);
      elsif run("generator") then
        wait_until_us(G_T_SINE_US);
        send_cmd('W', 1);
        send_cmd('F', G_F_INC);
        send_cmd('L', 6);
        wait_until_us(G_T_K1_US);
        send_cmd('K', 1);
        wait_until_us(G_T_SIL_US);
        send_cmd('K', 3);
        send_cmd('W', 5);
        wait_until_us(G_T_SWP_US);
        send_cmd('E', std_logic_vector(to_unsigned(G_SW_HI, 16)) &
                      std_logic_vector(to_unsigned(G_SW_LO, 16)));
        send_cmd('S', 2 ** 24 - 1);
        send_cmd('W', 2);
        wait_until_us(G_T_WHT_US);
        send_cmd('W', 3);
        wait_until_us(G_RUN_US);
      elsif run("eq") then
        wait_until_us(G_EQ_T1_US);
        send_cmd('Y', 0);                  -- rejected: nothing committed yet
        send_file;                         -- (w is the last command's data: the 'X')
        send_cmd('T', 0);
        send_cmd('A', 0);
        send_cmd('D', 0);
        send_cmd('X', std_logic_vector(to_signed(w, 32)));   -- incomplete: rejected
        wait for 7 ms;                     -- the commit's fade (256 samples)
        send_cmd('Y', 16#40#);
        wait_until_us(G_EQ_T2_US);
        send_cmd('Y', 1);
        wait_until_us(G_RUN_US);
      elsif run("bypass") then
        send_cmd('W', 5);
        send_cmd('I', 16#13#);
        send_cmd('I', 16#11#);             -- rejected, like the next three
        send_cmd('I', 16#12#);
        send_cmd('I', 16#10#);
        send_cmd('I', 16#33#);
        wait_until_us(G_BY_T1_US);
        send_cmd('W', 3);
        wait_until_us(G_BY_T2_US);
        send_cmd('W', 5);
        send_file;
        send_cmd('Y', 0);
        wait_until_us(G_BY_T3_US);
        check(byp_dist > 32 and byp_dist < 1888 - 32,
              "bypass: the source's frames arrive " & integer'image(byp_dist)
              & " clocks before the EQ takes them");
        info("bypass: frames arrive " & integer'image(byp_dist)
             & " clocks before the EQ takes them");
        send_cmd('W', 3);
        wait_until_us(G_BY_T4_US);
        send_cmd('I', 3);
        send_cmd('W', 0);
        send_cmd('Y', 1);
        wait_until_us(G_RUN_US);
      elsif run("measure") then
        send_cmd('I', 16#13#);
        wait_until_us(G_BY_T1_US);
        send_file;
        wait_until_us(G_RUN_US);
      elsif run("fir") then
        send_cmd('W', 5);
        send_cmd('I', 16#13#);
        wait_until_us(G_BY_T1_US);
        file_open(fe, output_path & G_EQ_FILE, read_mode);
        send_part('Y');
        wait_until_us(G_BY_T2_US);
        send_cmd('W', 3);
        wait_until_us(G_BY_T3_US);
        if G_BTN_IN_CHG then
          send_cmd('Y', 16#62#);
        end if;
        press_at <= now + 700 us;            -- (p_press waits for a 'J' from then on)
        send_part(NUL);
        file_close(fe);
        wait_until_us(G_BY_T4_US);
        send_cmd('T', 0);
        wait_until_us(G_RUN_US);
      elsif run("saturate") then
        send_cmd('W', 5);
        send_cmd('I', 16#13#);
        file_open(fe, output_path & G_EQ_FILE, read_mode);
        for i in 0 to 4 loop
          wait_until_us(G_BY_T1_US + i * G_SAT_US);
          if i = 2 then
            wait until rising_edge(clk);
            core_late <= force '1';
            wait until rising_edge(clk);
            core_late <= release;
          end if;
          send_part('T');
        end loop;
        file_close(fe);
        wait_until_us(G_RUN_US);
      elsif run("mute") then
        wait_until_us(G_MT_T0_US);
        check_equal(led(1), '1', "led(1) tracker locked before 'M' 0");
        check_equal(led(2), '0', "led(2) muted by the reset");
        send_cmd('M', 0);
        wait_until_us(G_MT_T1_US);
        send_cmd('M', 1 + 16 * G_MT_CODE);
        send_cmd('T', 0);
        wait_until_us(G_MT_T2_US);
        send_cmd('M', 16 * G_MT_CODE);
        send_cmd('T', 0);
        wait_until_us(G_RUN_US);
      elsif run("optical") then
        wait_until_us(2000);
        send_cmd('R', 0);
        wait_until_us(6000);
        check_equal(led(0), '0', "unlocked for longer than the limit");
        check_equal(n_off, 0, "without auto idle it stays on");
        send_cmd('R', 2);
        send_cmd('i', 2);
        send_cmd('i', 1);
        wait_until_us(G_OP_T1_US);
        send_cmd('R', 0);
        wait for 1 ms;
        check_equal(led(0), '0', "unlocked by the short outage");
        send_cmd('R', 2);
        wait_until_us(G_OP_T2_US);
        check_equal(led(0), '1', "locked again");
        check_equal(n_off, 0, "a short outage does not switch it off");
        send_cmd('R', 0);
        wait_until_us(G_OP_T3_US);
        check_equal(n_off, 1, "off");
        check_equal(n_on, 0, "and still off");
        check(abs (t_off - t_unl - G_OPT_OFF_MS * 1 ms) <= 2 fs * T_CLK,
              "off " & time'image(t_off - t_unl) & " after the unlock");
        send_cmd('R', 2);
        wait_until_us(G_OP_T4_US);
        check_equal(n_off, 1, "off once");
        check_equal(n_on, 1, "on again");
        check(t_on - t_lck <= 2 fs * T_CLK, "on " & time'image(t_on - t_lck) & " after the lock");
        send_cmd('R', 0);
        wait for 3 ms;
        check_equal(n_off, 2, "off again");
        send_cmd('i', 0);
        wait for 10 us;
        check_equal(n_on, 2, "auto idle off wakes it");
        check_equal(led(0), '0', "without a lock");
        wait for 3 ms;
        check_equal(n_off, 2, "and it stays on");
        send_cmd('i', 1);
        t_cmd := now;
        wait for 3 ms;
        check_equal(n_off, 3, "auto idle on without a lock: off");
        check(abs (t_off - t_cmd - G_OPT_OFF_MS * 1 ms) < 20 us,
              "off " & time'image(t_off - t_cmd) & " after the 'i' 1");
        send_cmd('R', 2);
        wait_until_us(G_RUN_US);
        check_equal(n_on, 3, "on with the lock");
      elsif run("records") then
        wait_until_us(G_RQ_T1_US);
        send_cmd('T', 0);
        send_cmd('T', 0);
        wait_until_us(G_RQ_T2_US);
        send_cmd('T', 0);
        wait_until_us(G_RUN_US);
      elsif run("ports") then
        ports_on <= true;
        wait_until_us(G_P_T1_US);
        send_cmd('L', 6);
        wait_until_us(G_P_T2_US);
        send_cmd('W', 1);
        wait_until_us(G_P_T3_US);
        send_cmd('N', 0);
        wait_until_us(G_P_T5_US);
        send_cmd('T', 0);
        wait_until_us(G_RUN_US);
      end if;
      -- LEDs: rx locked, tracker locked, unmuted, input 3 (led(6) and led(7) steady on)
      check_equal(led(0), '1', "led(0) rx locked");
      check_equal(led(1), '1', "led(1) tracker locked");
      check_equal(led(2), '1', "led(2) unmuted");
      check_equal(led(6), '1', "led(6) (input bit 0)");
      check_equal(led(7), '1', "led(7) (input bit 1)");
    end if;
    info("UART bytes received: " & integer'image(n_bytes) & ", framing errors: "
         & integer'image(n_ferr) & ", run time " & time'image(now - t0));
    check_equal(n_ferr, 0, "UART framing errors");
    done <= true;
    wait for 10 ns;
    test_runner_cleanup(runner);
  end process;

  -- 'fir': the long press, BTN_LONG samples of the button long. During a tap change, or so that
  -- the request comes about 16 clocks into the 33 in which the EQ works on a 'J': the frames
  -- come 70 us apart, the button is sampled every 16 clocks, 2 clocks late.
  p_press : process
    alias core_e_busy  is << signal .tb_selftest.dut.e_busy : std_logic >>;
    alias core_btn_dry is << signal .tb_selftest.dut.btn_dry : std_logic >>;
    alias core_b_go    is << signal .tb_selftest.dut.b_go : std_logic >>;
    constant CK : time := 1 fs * T_CLK;
    constant HELD : natural := BTN_LONG * 2 ** BTN_LOG2;
  begin
    wait until press_at > 0 ns;
    if not G_BTN_IN_CHG then
      wait for press_at - now;
      wait until rising_edge(core_e_busy);
      wait for 70 us - (HELD - 21) * CK;
    end if;
    btn_p <= '0';
    wait until rising_edge(clk) and core_btn_dry = '1';
    if not G_BTN_IN_CHG then
      check_equal(core_e_busy, '1', "the button's request comes while a word is in work");
    end if;
    check_equal(core_b_go, '0', "the button's request waits");
    btn_p <= '1';
    wait until rising_edge(clk) and core_b_go = '1';
    info("the button's request waited until " & time'image(now));
    wait;
  end process;

  test_runner_watchdog(runner, 100 ms);

end architecture;
