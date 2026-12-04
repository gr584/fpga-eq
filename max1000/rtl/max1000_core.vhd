-- MAX1000 board design: everything except the PLL and the reset (see max1000_top).
-- Usage, commands and formats: max1000/README.md, "Test generator and UART link".
--
--   spdif_in1 (J6-1) --2FF--+                         +--> activity bits (status)
--   spdif_in2 (J6-7) --2FF--+--> input selector ------+--> eq_rx_asrc --> spdif_out (48 kHz,
--   internal source --------+    (1 / 2 / 3, gap)          |              both J6 rows)
--     (NCO + spdif_tx + testgen)                           `--> 48 kHz output stream
--                                                                -> UART packets -> PC
--
-- Input selector: input 1 = J6-1, 2 = J6-7, 3 = the internal source (test mode). Set by
-- the 'I' command or USER_BTN (cycles 1 -> 2 -> 3 -> 1). Every switch holds the
-- receiver's line low for 2^G_GAP_LOG2 clocks (41.7 us), so spdif_rx's silence timeout
-- unlocks it: the output mutes (zeros, the S/PDIF output keeps running) and the new
-- input is acquired from scratch; no half-decoded frames of two sources reach the ASRC.
-- Inputs not selected are ignored; their synchronisers run on for the activity bits.
--
-- Internal source: spdif_tx whose ui_tick is the carry of a 32-bit NCO (rate 128 * fs *
-- (1 + ppm) from the system clock; single UIs jitter by one clock, as a real source's
-- would by its own jitter). Its samples come from the test-signal generator
-- (rtl/testgen/testgen.vhd; dual sine after reset, sine, log sweep, white / pink noise,
-- silence; level and per-channel routing). It runs all the time, whatever input is
-- selected. With the dual sine both the source and the output run from the same clock,
-- so the output tone is known exactly: cycles per output sample = k * ui_inc / 2^40
-- (host: f = 48000 * that, in nominal-48 kHz units).
--
-- Control: source rate at reset = G_FS_CODE with G_PPM offset; UART commands select the
-- input, change the source rate (code 0 = source off: its line stays low), the NCO
-- increment, the stream mode, clear the counters, set channel-status bit 1 (non-audio:
-- the output must mute), inject one 2-clock glitch on the source line (a coding
-- violation: must be concealed), and set the generator (letters it handles are
-- forwarded to it).
--
-- Stream (UART 8N1, G_BAUD): packets "A5 5A type seq len payload crc_hi crc_lo", CRC-16/
-- CCITT-FALSE over type..payload.
--   'S' stereo audio: 16 frames x (A, B) 24-bit little-endian, then a flags byte
--   'A'/'B' mono audio: 16 samples of one channel, then flags
--       flags: b0 a sample of this packet was muted, b1 rx locked, b2 tracker locked,
--              b3 internal source on (b1..b3 at the last sample), b4 sweep start (the
--              generator started a sweep since the previous flags byte), b6..5 the
--              selected input
--   'T' status, 57 bytes, every 2^G_STATUS_LOG2 outputs (see the st_arr process).
-- An audio packet is skipped whole (seq still advances, drop counter +1) if the byte
-- FIFO lacks room at its start; a status record likewise (status drop counter).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.eq_pkg.all;
use work.selftest_pkg.all;

entity max1000_core is
  generic (
    G_CLK_HZ      : natural := 98_307_692;
    G_FS_CODE     : natural := 2;     -- internal source after reset: 0 off, 1..5 = 32 .. 96 kHz
    G_PPM         : integer := 150;   -- internal source clock offset (table rates)
    G_BAUD        : natural := 6_000_000;
    G_INPUT       : natural := 1;     -- input after reset: 1 = J6-1, 2 = J6-7, 3 = generator
    G_GAP_LOG2    : natural := 12;    -- input switch: receiver line held low 2^n clocks
    G_ACT_LOG2    : natural := 16;    -- input activity window: 2^n clocks (0.67 ms)
    G_STATUS_LOG2 : natural := 12;    -- status record every 2^n outputs (85 ms)
    G_BTN_LOG2    : natural := 20;    -- button sampled every 2^n clocks (10.7 ms)
    G_HEART_BIT   : natural := 25;    -- input LEDs blink with this bit of a clock counter
    G_KP_LAST     : natural := 13;    -- asrc_track gears (hardware defaults)
    G_DWELL_OFS   : natural := 2;
    G_LOCK_KP     : natural := 6;
    G_PINK        : boolean := true   -- false: the generator has no pink noise
  );
  port (
    clk, rst  : in  std_logic;
    uart_rxd  : in  std_logic;        -- from the PC (asynchronous)
    uart_txd  : out std_logic;        -- to the PC
    btn_n     : in  std_logic;        -- user button, low = pressed (asynchronous)
    spdif_in1 : in  std_logic;        -- J6-1, asynchronous
    spdif_in2 : in  std_logic;        -- J6-7, asynchronous
    spdif_out : out std_logic;        -- eq_rx_asrc S/PDIF output; the top drives both pins from it
    led       : out std_logic_vector(7 downto 0)
  );
end entity;

architecture rtl of max1000_core is

  constant UI_TAB : u32_arr_t := ui_inc_table(G_PPM, G_CLK_HZ);
  constant CS_TAB : cs_arr_t  := cs_table;

  subtype byte_t is std_logic_vector(7 downto 0);

  -- input selection
  signal in1_sy   : std_logic_vector(1 downto 0) := (others => '0');
  signal in2_sy   : std_logic_vector(1 downto 0) := (others => '0');
  signal sel      : unsigned(1 downto 0) := to_unsigned(G_INPUT, 2);
  signal gap      : unsigned(G_GAP_LOG2 - 1 downto 0) := (others => '0');
  signal rx_line  : std_logic := '0';
  signal in1_q    : std_logic := '0';
  signal in2_q    : std_logic := '0';
  signal stk1     : std_logic := '0';     -- an edge on J6-1 in the current window
  signal stk2     : std_logic := '0';
  signal act1     : std_logic := '0';     -- an edge on J6-1 in the last window
  signal act2     : std_logic := '0';
  signal act_cnt  : unsigned(G_ACT_LOG2 - 1 downto 0) := (others => '0');

  -- internal source control
  signal src_code : unsigned(2 downto 0) := to_unsigned(G_FS_CODE, 3);
  signal ui_inc   : unsigned(31 downto 0) := UI_TAB(G_FS_CODE);
  signal src_cs   : std_logic_vector(39 downto 0) := CS_TAB(G_FS_CODE);
  signal mode     : unsigned(1 downto 0) := "00";
  signal src_na   : std_logic := '0';     -- source sends channel-status bit 1 (non-audio)
  signal src_csx  : std_logic_vector(39 downto 0);
  signal gl_req   : std_logic := '0';     -- strobe: one glitch on the source line
  signal gl_pend  : std_logic := '0';     -- glitch requested, waiting for a UI start
  signal gl_sr    : std_logic_vector(4 downto 0) := (others => '0');

  -- internal source
  signal nco      : unsigned(31 downto 0) := (others => '0');
  signal src_tick : std_logic := '0';
  signal src_req  : std_logic;
  signal src_o    : std_logic;
  signal src_line : std_logic := '0';
  signal src_sa   : sample_t;
  signal src_sb   : sample_t;

  -- test-signal generator: command handshake and status
  signal tg_valid : std_logic := '0';
  signal tg_ready : std_logic;
  signal tg_code  : byte_t := (others => '0');
  signal tg_data  : std_logic_vector(31 downto 0) := (others => '0');
  signal tg_ok    : std_logic;
  signal tg_bad   : std_logic;
  signal tg_sync  : std_logic;
  signal g_wave   : unsigned(2 downto 0);
  signal g_route  : std_logic_vector(1 downto 0);
  signal g_atten  : unsigned(6 downto 0);
  signal g_k_a    : unsigned(11 downto 0);
  signal g_k_b    : unsigned(11 downto 0);
  signal g_f_inc  : unsigned(31 downto 0);
  signal g_step   : unsigned(23 downto 0);
  signal g_lo     : unsigned(15 downto 0);
  signal g_hi     : unsigned(15 downto 0);
  signal g_count  : unsigned(7 downto 0);

  -- system under test
  signal out_valid    : std_logic;
  signal out_a, out_b : sample_t;
  signal rx_locked    : std_logic;
  signal rx_rate      : rate_t;
  signal trk_locked   : std_logic;
  signal muted        : std_logic;
  signal par_err      : std_logic;
  signal frm_err      : std_logic;
  signal cs_valid     : std_logic;
  signal cs_bits      : std_logic_vector(39 downto 0);
  signal period       : unsigned(31 downto 0);

  -- commands
  signal rx_valid  : std_logic;
  signal rx_data   : byte_t;
  signal c_st      : natural range 0 to 6 := 0;
  signal c_sum     : unsigned(7 downto 0) := (others => '0');
  signal c_cmd     : byte_t := (others => '0');
  signal c_d0, c_d1, c_d2, c_d3 : byte_t := (others => '0');
  signal c_go      : std_logic := '0';
  signal cmd_ok    : unsigned(7 downto 0) := (others => '0');
  signal cmd_bad   : unsigned(7 downto 0) := (others => '0');
  signal clr       : std_logic := '0';

  -- button
  signal btn_sy    : std_logic_vector(1 downto 0) := (others => '1');
  signal btn_cnt   : unsigned(G_BTN_LOG2 - 1 downto 0) := (others => '0');
  signal btn_q     : std_logic := '1';

  -- monitor counters
  signal out_cnt   : unsigned(31 downto 0) := (others => '0');
  signal n_par     : unsigned(15 downto 0) := (others => '0');
  signal n_frm     : unsigned(15 downto 0) := (others => '0');
  signal n_rxunl   : unsigned(15 downto 0) := (others => '0');
  signal n_trkunl  : unsigned(15 downto 0) := (others => '0');
  signal n_drop    : unsigned(15 downto 0) := (others => '0');
  signal n_sdrop   : unsigned(7 downto 0) := (others => '0');
  signal n_ovf     : unsigned(7 downto 0) := (others => '0');
  signal rxl_q     : std_logic := '0';
  signal trk_q     : std_logic := '0';
  signal cs_q      : std_logic_vector(39 downto 0) := (others => '0');
  signal stat_trig : std_logic := '0';

  -- packetizer
  type q_t is (Q_IDLE, Q_AUD, Q_STAT);
  signal q_st      : q_t := Q_IDLE;
  signal v         : unsigned(5 downto 0) := (others => '0');
  signal aud_pend  : std_logic := '0';
  signal stat_pend : std_logic := '0';
  signal lat_a     : sample_t := (others => '0');
  signal lat_b     : sample_t := (others => '0');
  signal lat_mute  : std_logic := '0';
  signal pkt_idx   : unsigned(3 downto 0) := (others => '0');
  signal pkt_mode  : unsigned(1 downto 0) := "00";
  signal pkt_skip  : std_logic := '0';
  signal pkt_last  : std_logic := '0';
  signal mute_any  : std_logic := '0';
  signal sw_stk    : std_logic := '0';     -- the generator started a sweep since the last flags byte
  signal aud_seq   : unsigned(7 downto 0) := (others => '0');
  signal st_seq    : unsigned(7 downto 0) := (others => '0');
  signal per_snap  : unsigned(31 downto 0) := (others => '0');
  type st_arr_t is array (0 to LEN_STATUS - 1) of byte_t;
  signal st_arr    : st_arr_t;

  constant K_DATA : unsigned(1 downto 0) := "00";
  constant K_SYNC : unsigned(1 downto 0) := "01";
  constant K_CRCH : unsigned(1 downto 0) := "10";
  constant K_CRCL : unsigned(1 downto 0) := "11";
  signal s1_we     : std_logic := '0';
  signal s1_byte   : byte_t := (others => '0');
  signal s1_kind   : unsigned(1 downto 0) := K_DATA;
  signal crc       : std_logic_vector(15 downto 0) := (others => '1');

  -- byte FIFO (1024 x 8, one M9K) -> UART
  constant FIFO_BYTES    : natural := 1024;
  constant AUD_PKT_BYTES : natural := LEN_STEREO + 7;   -- 104, the longest audio packet
  constant ST_PKT_BYTES  : natural := LEN_STATUS + 7;   -- 64
  -- `used` (wp - rp) lags the packetizer by up to 2 bytes (s1_we -> f_we -> wp), so a
  -- packet starts only if it fits with those 2 bytes counted.
  constant PIPE_LAG      : natural := 2;
  type fifo_t is array (0 to FIFO_BYTES - 1) of byte_t;
  signal fifo      : fifo_t;
  signal f_we      : std_logic := '0';
  signal f_din     : byte_t := (others => '0');
  signal wp, rp    : unsigned(10 downto 0) := (others => '0');
  signal used      : unsigned(10 downto 0);
  signal f_q       : byte_t;
  signal take      : std_logic := '0';
  signal tx_ready  : std_logic;

  -- LEDs
  signal heart     : unsigned(G_HEART_BIT downto 0) := (others => '0');
  signal led_r     : std_logic_vector(7 downto 0) := (others => '0');

  function b2sl(b : boolean) return std_logic is
  begin
    if b then return '1'; else return '0'; end if;
  end function;

  function b2u(b : std_logic) return natural is
  begin
    if b = '1' then return 1; else return 0; end if;
  end function;

begin

  ---------------------------------------------------------------------------
  -- Control: commands, button, input selection
  ---------------------------------------------------------------------------
  u_urx : entity work.st_uart_rx
    generic map (G_CLK_HZ => G_CLK_HZ, G_BAUD => G_BAUD)
    port map (clk => clk, rst => rst, rxd => uart_rxd, valid => rx_valid, data => rx_data);

  p_ctrl : process (clk)
    procedure set_rate(code : natural) is
    begin
      src_code <= to_unsigned(code, 3);
      ui_inc   <= UI_TAB(code);
      src_cs   <= CS_TAB(code);
    end procedure;
    variable d      : unsigned(31 downto 0);
    variable n_ok   : natural range 0 to 2;
    variable n_bad  : natural range 0 to 2;
    variable switch : boolean;
  begin
    if rising_edge(clk) then
      c_go   <= '0';
      clr    <= '0';
      gl_req <= '0';
      n_ok   := b2u(tg_ok);               -- the generator's verdicts on forwarded commands
      n_bad  := b2u(tg_bad);
      switch := false;
      -- command frame: 5A cmd d0 d1 d2 d3 chk
      if rx_valid = '1' then
        case c_st is
          when 0 =>
            if rx_data = CMD_SYNC then
              c_st  <= 1;
              c_sum <= (others => '0');
            end if;
          when 6 =>
            c_st <= 0;
            if rx_data = std_logic_vector(not c_sum) then
              c_go <= '1';
            else
              n_bad := n_bad + 1;
            end if;
          when others =>
            case c_st is
              when 1 => c_cmd <= rx_data;
              when 2 => c_d0  <= rx_data;
              when 3 => c_d1  <= rx_data;
              when 4 => c_d2  <= rx_data;
              when others => c_d3 <= rx_data;
            end case;
            c_sum <= c_sum + unsigned(rx_data);
            c_st  <= c_st + 1;
        end case;
      end if;

      -- Forwarded command: taken by the generator when it is ready (applied there on the
      -- transfer clock, verdict one clock later). 'R' changes the source rate on the same
      -- clock as the generator loads that rate's defaults.
      if tg_valid = '1' and tg_ready = '1' then
        tg_valid <= '0';
        if tg_code = CMD_RATE then
          set_rate(to_integer(unsigned(tg_data(2 downto 0))));
        end if;
      end if;

      if c_go = '1' then
        d := unsigned(std_logic_vector'(c_d3 & c_d2 & c_d1 & c_d0));
        if c_cmd = CMD_RATE then
          if unsigned(c_d0) <= 5 then
            tg_valid <= '1';
            tg_code  <= c_cmd;
            tg_data  <= x"000000" & c_d0;
          else
            n_bad := n_bad + 1;
          end if;
        elsif c_cmd = CMD_UIINC then
          ui_inc <= d;
          n_ok   := n_ok + 1;
        elsif c_cmd = CMD_MODE then
          mode   <= unsigned(c_d0(1 downto 0));
          n_ok   := n_ok + 1;
        elsif c_cmd = CMD_CLEAR then
          clr    <= '1';
          n_ok   := n_ok + 1;
        elsif c_cmd = CMD_NONAUD then
          src_na <= c_d0(0);
          n_ok   := n_ok + 1;
        elsif c_cmd = CMD_GLITCH then
          gl_req <= '1';
          n_ok   := n_ok + 1;
        elsif c_cmd = CMD_INPUT then
          if d >= 1 and d <= 3 then
            sel    <= d(1 downto 0);
            switch := true;
            n_ok   := n_ok + 1;
          else
            n_bad := n_bad + 1;
          end if;
        else
          tg_valid <= '1';                -- generator letters (and unknown ones: it rejects them)
          tg_code  <= c_cmd;
          tg_data  <= std_logic_vector(d);
        end if;
      end if;
      cmd_ok  <= cmd_ok + n_ok;
      cmd_bad <= cmd_bad + n_bad;

      -- button: sampled every 2^G_BTN_LOG2 clocks (debounce), press cycles the input
      btn_sy  <= btn_sy(0) & btn_n;
      btn_cnt <= btn_cnt + 1;
      if btn_cnt = 0 then
        btn_q <= btn_sy(1);
        if btn_q = '1' and btn_sy(1) = '0' then
          if sel >= 3 then sel <= "01"; else sel <= sel + 1; end if;
          switch := true;
        end if;
      end if;

      -- input switch gap: the receiver's line is held low while gap /= 0
      if switch then
        gap <= (others => '1');
      elsif gap /= 0 then
        gap <= gap - 1;
      end if;

      if rst = '1' then
        c_st     <= 0;
        c_go     <= '0';
        cmd_ok   <= (others => '0');
        cmd_bad  <= (others => '0');
        mode     <= "00";
        src_na   <= '0';
        tg_valid <= '0';
        sel      <= to_unsigned(G_INPUT, 2);
        gap      <= (others => '0');
        set_rate(G_FS_CODE);
      end if;
    end if;
  end process;

  -- Input synchronisers, selector (one register stage: rx_line is glitch free) and
  -- activity bits (an edge in the last 2^G_ACT_LOG2 clocks).
  p_in : process (clk)
    constant ONES : unsigned(G_ACT_LOG2 - 1 downto 0) := (others => '1');
  begin
    if rising_edge(clk) then
      in1_sy <= in1_sy(0) & spdif_in1;
      in2_sy <= in2_sy(0) & spdif_in2;
      if gap /= 0 then
        rx_line <= '0';
      else
        case sel is
          when "01"   => rx_line <= in1_sy(1);
          when "10"   => rx_line <= in2_sy(1);
          when others => rx_line <= src_line;
        end case;
      end if;

      in1_q <= in1_sy(1);
      in2_q <= in2_sy(1);
      if in1_q /= in1_sy(1) then stk1 <= '1'; end if;
      if in2_q /= in2_sy(1) then stk2 <= '1'; end if;
      act_cnt <= act_cnt + 1;
      if act_cnt = ONES then
        act1 <= stk1;
        act2 <= stk2;
        stk1 <= '0';
        stk2 <= '0';
      end if;

      if rst = '1' then
        in1_sy  <= (others => '0');
        in2_sy  <= (others => '0');
        rx_line <= '0';
        in1_q   <= '0';
        in2_q   <= '0';
        stk1    <= '0';
        stk2    <= '0';
        act1    <= '0';
        act2    <= '0';
        act_cnt <= (others => '0');
      end if;
    end if;
  end process;

  ---------------------------------------------------------------------------
  -- Internal source: NCO -> spdif_tx, samples from the test-signal generator
  ---------------------------------------------------------------------------
  p_nco : process (clk)
    variable s : unsigned(32 downto 0);
  begin
    if rising_edge(clk) then
      s        := ('0' & nco) + ('0' & ui_inc);
      nco      <= s(31 downto 0);
      src_tick <= s(32);
      -- glitch: the line is inverted for 2 clocks (~20 ns) in the middle of a UI
      -- (line edges follow src_tick by 2 clocks; the inversion is at +5, +6), so it
      -- always splits an interval: one coding violation.  (At an edge it would only
      -- move that edge.)
      gl_sr <= gl_sr(3 downto 0) & '0';
      if gl_req = '1' then
        gl_pend <= '1';
      elsif gl_pend = '1' and s(32) = '1' then
        gl_pend <= '0';
        gl_sr   <= "00011";
      end if;
      if src_code = 0 then
        src_line <= '0';
      elsif gl_sr(4) = '1' then
        src_line <= not src_o;
      else
        src_line <= src_o;
      end if;
      if rst = '1' then
        nco      <= (others => '0');
        src_tick <= '0';
        src_line <= '0';
        gl_pend  <= '0';
        gl_sr    <= (others => '0');
      end if;
    end if;
  end process;

  u_src : entity work.spdif_tx
    port map (
      clk => clk, rst => rst, ui_tick => src_tick,
      sample_a => src_sa, sample_b => src_sb, sample_req => src_req,
      cs_bits => src_csx, spdif_o => src_o);

  -- channel-status bit 1 = non-audio on request ('N' command)
  src_csx <= src_cs(39 downto 2) & src_na & src_cs(0);

  u_gen : entity work.testgen
    generic map (G_FS_CODE => G_FS_CODE, G_PINK => G_PINK)
    port map (
      clk => clk, rst => rst,
      req => src_req, smp_a => src_sa, smp_b => src_sb, sync => tg_sync,
      cmd_valid => tg_valid, cmd_ready => tg_ready, cmd_code => tg_code,
      cmd_data => tg_data, cmd_ok => tg_ok, cmd_bad => tg_bad,
      st_wave => g_wave, st_route => g_route, st_atten => g_atten,
      st_k_a => g_k_a, st_k_b => g_k_b, st_f_inc => g_f_inc, st_sw_step => g_step,
      st_sw_lo => g_lo, st_sw_hi => g_hi, st_sw_count => g_count);

  ---------------------------------------------------------------------------
  -- System under test
  ---------------------------------------------------------------------------
  u_sys : entity work.eq_rx_asrc
    generic map (
      G_CLK_HZ => G_CLK_HZ, G_KP_LAST => G_KP_LAST, G_DWELL_OFS => G_DWELL_OFS,
      G_LOCK_KP => G_LOCK_KP)
    port map (
      clk => clk, rst => rst, spdif_i => rx_line, spdif_o => spdif_out,
      out_valid => out_valid, out_a => out_a, out_b => out_b,
      out_tick => open, ui_tick => open,
      rx_locked => rx_locked, rate => rx_rate, track_locked => trk_locked, muted => muted,
      rx_parity_err => par_err, rx_frame_err => frm_err,
      rx_cs_valid => cs_valid, rx_cs_bits => cs_bits, track_period => period);

  ---------------------------------------------------------------------------
  -- Monitor counters
  ---------------------------------------------------------------------------
  p_mon : process (clk)
    constant ONES : unsigned(G_STATUS_LOG2 - 1 downto 0) := (others => '1');
  begin
    if rising_edge(clk) then
      rxl_q     <= rx_locked;
      trk_q     <= trk_locked;
      stat_trig <= '0';
      if out_valid = '1' then
        out_cnt <= out_cnt + 1;
        if out_cnt(G_STATUS_LOG2 - 1 downto 0) = ONES then
          stat_trig <= '1';
        end if;
      end if;
      if par_err = '1' then n_par <= n_par + 1; end if;
      if frm_err = '1' then n_frm <= n_frm + 1; end if;
      if rxl_q = '1' and rx_locked = '0' then n_rxunl <= n_rxunl + 1; end if;
      if trk_q = '1' and trk_locked = '0' then n_trkunl <= n_trkunl + 1; end if;
      if cs_valid = '1' then cs_q <= cs_bits; end if;
      if rx_locked = '0' then cs_q <= (others => '0'); end if;
      if clr = '1' or rst = '1' then
        n_par    <= (others => '0');
        n_frm    <= (others => '0');
        n_rxunl  <= (others => '0');
        n_trkunl <= (others => '0');
      end if;
      if rst = '1' then
        out_cnt   <= (others => '0');
        stat_trig <= '0';
        cs_q      <= (others => '0');
      end if;
    end if;
  end process;

  -- Status record v2 (little-endian fields):
  --   0     flags: b0 rx locked, b1 tracker locked, b2 muted, b3 internal source on,
  --         b5..4 stream mode
  --   1     b2..0 rx rate code, b6..4 internal source rate code
  --   2..5  tracker period (clocks per input sample, UQ16.16, sampled at the record start)
  --   6..7  parity errors     8..9  coding (frame) errors
  --   10..11 rx unlocks       12..13 tracker unlocks
  --   14..15 audio packets dropped (FIFO full)
  --   16..20 received channel status bits 0..39 (0 while unlocked)
  --   21..24 internal source NCO increment (UI rate = inc / 2^32 * clk)
  --   25..26 generator k_a   27..28 k_b  (dual sine: tone = k * fs / 4096)
  --   29..32 output sample counter
  --   33 commands accepted   34 commands rejected
  --   35 status records dropped   36 FIFO overflows (must stay 0)
  --   37 format version (2)   38..41 G_CLK_HZ (nominal system clock, Hz)
  --   42    b1..0 selected input, b4 activity on J6-1, b5 activity on J6-7
  --   43    generator: b2..0 waveform, b4 channel A on, b5 channel B on
  --   44    generator attenuation, dB
  --   45..48 sine phase increment F   49..51 sweep step   52..53 sweep lo (Q5.11)
  --   54..55 sweep hi (Q5.11)         56 sweeps started (mod 256)
  p_star : process (all)
    variable a : st_arr_t;
    constant CLK_U : unsigned(31 downto 0) := to_unsigned(G_CLK_HZ, 32);
  begin
    a(0) := "00" & std_logic_vector(mode) & b2sl(src_code /= 0) & muted & trk_locked & rx_locked;
    a(1) := '0' & std_logic_vector(src_code) & '0' & std_logic_vector(rx_rate);
    for i in 0 to 3 loop
      a(2 + i)  := std_logic_vector(per_snap(8 * i + 7 downto 8 * i));
      a(21 + i) := std_logic_vector(ui_inc(8 * i + 7 downto 8 * i));
      a(29 + i) := std_logic_vector(out_cnt(8 * i + 7 downto 8 * i));
      a(38 + i) := std_logic_vector(CLK_U(8 * i + 7 downto 8 * i));
      a(45 + i) := std_logic_vector(g_f_inc(8 * i + 7 downto 8 * i));
    end loop;
    for i in 0 to 1 loop
      a(6 + i)  := std_logic_vector(n_par(8 * i + 7 downto 8 * i));
      a(8 + i)  := std_logic_vector(n_frm(8 * i + 7 downto 8 * i));
      a(10 + i) := std_logic_vector(n_rxunl(8 * i + 7 downto 8 * i));
      a(12 + i) := std_logic_vector(n_trkunl(8 * i + 7 downto 8 * i));
      a(14 + i) := std_logic_vector(n_drop(8 * i + 7 downto 8 * i));
      a(52 + i) := std_logic_vector(g_lo(8 * i + 7 downto 8 * i));
      a(54 + i) := std_logic_vector(g_hi(8 * i + 7 downto 8 * i));
    end loop;
    for i in 0 to 2 loop
      a(49 + i) := std_logic_vector(g_step(8 * i + 7 downto 8 * i));
    end loop;
    for i in 0 to 4 loop
      a(16 + i) := cs_q(8 * i + 7 downto 8 * i);
    end loop;
    a(25) := std_logic_vector(g_k_a(7 downto 0));
    a(26) := "0000" & std_logic_vector(g_k_a(11 downto 8));
    a(27) := std_logic_vector(g_k_b(7 downto 0));
    a(28) := "0000" & std_logic_vector(g_k_b(11 downto 8));
    a(33) := std_logic_vector(cmd_ok);
    a(34) := std_logic_vector(cmd_bad);
    a(35) := std_logic_vector(n_sdrop);
    a(36) := std_logic_vector(n_ovf);
    a(37) := std_logic_vector(to_unsigned(ST_VERSION, 8));
    a(42) := "00" & act2 & act1 & "00" & std_logic_vector(sel);
    a(43) := "00" & g_route(1) & g_route(0) & '0' & std_logic_vector(g_wave);
    a(44) := '0' & std_logic_vector(g_atten);
    a(56) := std_logic_vector(g_count);
    st_arr <= a;
  end process;

  ---------------------------------------------------------------------------
  -- Packetizer: byte sequencer (stage 1) -> CRC / FIFO write (stage 2)
  ---------------------------------------------------------------------------
  used <= wp - rp;

  p_pkt : process (clk)
    variable bt   : byte_t;
    variable kd   : unsigned(1 downto 0);
    variable s0   : sample_t;
    variable last : boolean;
  begin
    if rising_edge(clk) then
      s1_we <= '0';
      case q_st is
        when Q_IDLE =>
          if aud_pend = '1' then
            aud_pend <= '0';
            if pkt_idx = 0 then
              if mode /= 3 then
                pkt_mode <= mode;
                mute_any <= lat_mute;
                pkt_last <= '0';
                pkt_idx  <= pkt_idx + 1;
                if used > FIFO_BYTES - AUD_PKT_BYTES - PIPE_LAG then
                  pkt_skip <= '1';
                  n_drop   <= n_drop + 1;
                else
                  pkt_skip <= '0';
                  q_st     <= Q_AUD;
                  v        <= (others => '0');
                end if;
              end if;
            else
              mute_any <= mute_any or lat_mute;
              pkt_last <= b2sl(pkt_idx = PK_FRAMES - 1);
              pkt_idx  <= pkt_idx + 1;          -- wraps to 0 after the 16th frame
              if pkt_idx = PK_FRAMES - 1 then
                aud_seq <= aud_seq + 1;
              end if;
              if pkt_skip = '0' then
                q_st <= Q_AUD;
                v    <= to_unsigned(5, 6);
              end if;
            end if;
          elsif stat_pend = '1' and pkt_idx = 0 then
            stat_pend <= '0';
            per_snap  <= period;
            if used > FIFO_BYTES - ST_PKT_BYTES - PIPE_LAG then
              n_sdrop <= n_sdrop + 1;
            else
              q_st <= Q_STAT;
              v    <= (others => '0');
            end if;
          end if;

        when Q_AUD =>
          if pkt_mode = 2 then s0 := lat_b; else s0 := lat_a; end if;
          kd := K_DATA;
          case to_integer(v) is
            when 0 => bt := PK_SYNC0; kd := K_SYNC;
            when 1 => bt := PK_SYNC1; kd := K_SYNC;
            when 2 =>
              case pkt_mode is
                when "00"   => bt := PK_STEREO;
                when "01"   => bt := PK_MONO_A;
                when others => bt := PK_MONO_B;
              end case;
            when 3 => bt := std_logic_vector(aud_seq);
            when 4 =>
              if pkt_mode = 0 then
                bt := std_logic_vector(to_unsigned(LEN_STEREO, 8));
              else
                bt := std_logic_vector(to_unsigned(LEN_MONO, 8));
              end if;
            when 5  => bt := std_logic_vector(s0(7 downto 0));
            when 6  => bt := std_logic_vector(s0(15 downto 8));
            when 7  => bt := std_logic_vector(s0(23 downto 16));
            when 8  => bt := std_logic_vector(lat_b(7 downto 0));
            when 9  => bt := std_logic_vector(lat_b(15 downto 8));
            when 10 => bt := std_logic_vector(lat_b(23 downto 16));
            when 11 =>
              bt := '0' & std_logic_vector(sel) & sw_stk & b2sl(src_code /= 0) & trk_locked
                    & rx_locked & mute_any;
              sw_stk <= '0';                    -- (set again below if a sweep starts now)
            when 12 => bt := (others => '0'); kd := K_CRCH;
            when others => bt := (others => '0'); kd := K_CRCL;
          end case;
          s1_we   <= '1';
          s1_byte <= bt;
          s1_kind <= kd;
          if (v = 7 and pkt_mode /= 0) or v = 10 then
            if pkt_last = '1' then
              v <= to_unsigned(11, 6);
            else
              q_st <= Q_IDLE;
            end if;
          elsif v = 13 then
            q_st <= Q_IDLE;
          else
            v <= v + 1;
          end if;

        when Q_STAT =>
          kd   := K_DATA;
          last := false;
          case to_integer(v) is
            when 0 => bt := PK_SYNC0; kd := K_SYNC;
            when 1 => bt := PK_SYNC1; kd := K_SYNC;
            when 2 => bt := PK_STATUS;
            when 3 => bt := std_logic_vector(st_seq);
            when 4 => bt := std_logic_vector(to_unsigned(LEN_STATUS, 8));
            when 5 + LEN_STATUS => bt := (others => '0'); kd := K_CRCH;
            when 6 + LEN_STATUS => bt := (others => '0'); kd := K_CRCL; last := true;
            when others => bt := st_arr(to_integer(v) - 5);
          end case;
          s1_we   <= '1';
          s1_byte <= bt;
          s1_kind <= kd;
          if last then
            q_st   <= Q_IDLE;
            st_seq <= st_seq + 1;
          else
            v <= v + 1;
          end if;
      end case;

      -- events (after the state machine so a same-clock clear can't lose them)
      if out_valid = '1' then
        lat_a    <= out_a;
        lat_b    <= out_b;
        lat_mute <= muted;
        aud_pend <= '1';
      end if;
      if stat_trig = '1' then
        stat_pend <= '1';
      end if;
      if tg_sync = '1' then
        sw_stk <= '1';
      end if;

      if clr = '1' then
        n_drop  <= (others => '0');
        n_sdrop <= (others => '0');
      end if;
      if rst = '1' then
        q_st      <= Q_IDLE;
        aud_pend  <= '0';
        stat_pend <= '0';
        pkt_idx   <= (others => '0');
        pkt_skip  <= '0';
        aud_seq   <= (others => '0');
        st_seq    <= (others => '0');
        n_drop    <= (others => '0');
        n_sdrop   <= (others => '0');
        s1_we     <= '0';
        sw_stk    <= '0';
      end if;
    end if;
  end process;

  -- Stage 2: CRC and FIFO write data (the CRC bytes follow the last data byte, whose
  -- update has been registered by then).
  p_crc : process (clk)
  begin
    if rising_edge(clk) then
      f_we <= s1_we;
      if s1_we = '1' then
        case s1_kind is
          when K_SYNC =>
            f_din <= s1_byte;
            crc   <= (others => '1');
          when K_DATA =>
            f_din <= s1_byte;
            crc   <= crc16_upd(crc, s1_byte);
          when K_CRCH =>
            f_din <= crc(15 downto 8);
          when others =>
            f_din <= crc(7 downto 0);
        end case;
      end if;
      if rst = '1' then
        f_we <= '0';
      end if;
    end if;
  end process;

  ---------------------------------------------------------------------------
  -- Byte FIFO and UART transmitter
  ---------------------------------------------------------------------------
  p_fifo : process (clk)
  begin
    if rising_edge(clk) then
      if f_we = '1' then
        if used /= FIFO_BYTES then
          fifo(to_integer(wp(9 downto 0))) <= f_din;
          wp <= wp + 1;
        else
          n_ovf <= n_ovf + 1;
        end if;
      end if;
      f_q <= fifo(to_integer(rp(9 downto 0)));
      -- take one byte per UART holding-register slot; f_q shows it the next clock
      take <= '0';
      if tx_ready = '1' and take = '0' and used /= 0 then
        rp   <= rp + 1;
        take <= '1';
      end if;
      if clr = '1' then
        n_ovf <= (others => '0');
      end if;
      if rst = '1' then
        wp    <= (others => '0');
        rp    <= (others => '0');
        take  <= '0';
        n_ovf <= (others => '0');
      end if;
    end if;
  end process;

  u_utx : entity work.st_uart_tx
    generic map (G_CLK_HZ => G_CLK_HZ, G_BAUD => G_BAUD)
    port map (
      clk => clk, rst => rst, in_valid => take, in_data => f_q, in_ready => tx_ready,
      txd => uart_txd);

  ---------------------------------------------------------------------------
  -- LEDs: 1 rx locked, 2 tracker locked, 3 unmuted, 4..6 rx rate code, 7/8 the selected
  -- input (bit 0 / bit 1: input 1 = LED7, 2 = LED8, 3 = both), blinking while the
  -- receiver is not locked
  ---------------------------------------------------------------------------
  p_led : process (clk)
    variable lit : std_logic;
  begin
    if rising_edge(clk) then
      heart <= heart + 1;
      lit   := rx_locked or heart(G_HEART_BIT);
      led_r <= (sel(1) and lit) & (sel(0) and lit) & std_logic_vector(rx_rate)
               & (not muted) & trk_locked & rx_locked;
    end if;
  end process;
  led <= led_r;

end architecture;
