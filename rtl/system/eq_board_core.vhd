-- The board design that the board top (cmoda7/rtl/cmoda7_top.vhd) wraps: everything
-- except the clock tile, the reset and the output serializers. The pin names below are
-- the Cmod A7's (cmoda7/cmoda7.xdc): input 1 = Pmod JA-1 (the optical board), input 2 =
-- DIP pin 21 (the coax input), the button = BTN0.
-- Usage, commands and formats: docs/uart-link.md; host parser host/selftest_proto.py.
--
--   spdif_in1 (JA-1)   --2FF--+                       +--> activity bits (status)
--   spdif_in2 (DIP 21) --2FF--+--> input selector ----+--> eq_rx_asrc --> spdif_out (48 kHz,
--   internal source ----------+    (1 / 2 / 3, gap)          ^        JA-3 and DIP 43)
--     (NCO + spdif_tx + testgen)                             | EQ commands A D X Y
--                                                            |
--   uart_rxd (USB) --> command port 1 --+                    |      status records --> txd
--   ctl_rxd (XIAO) --> command port 2 --+--> arbiter --> command decoder        (top: both
--                                                                               TX pins)
--
-- Input selector: input 1 = JA-1, 2 = DIP 21, 3 = the internal source (test mode). Set by
-- the 'I' command or the button (cycles 1 -> 2 -> 3 -> 1). Every switch holds the
-- receiver's line low for 2^G_GAP_LOG2 clocks (45.2 us at 90.625 MHz), so spdif_rx's
-- silence timeout unlocks it: the output mutes (zeros, the S/PDIF output keeps running)
-- and the new input is acquired from scratch; no half-decoded frames of two sources
-- reach the ASRC.
-- Inputs not selected are ignored; their synchronisers run on for the activity bits.
--
-- Internal source: spdif_tx whose ui_tick is the carry of a 32-bit NCO (rate 128 * fs *
-- (1 + ppm) from the system clock; single UIs jitter by one clock, as a real source's
-- would by its own jitter). Its samples come from the test-signal generator
-- (rtl/testgen/testgen.vhd; dual sine after reset, sine, log sweep, white / pink noise,
-- silence; level and per-channel routing). It runs all the time, whatever input is
-- selected. With the dual sine both the source and the output run from the same clock,
-- so the output tone is known exactly: cycles per output sample = k * ui_inc * out_div /
-- 2^51 (k * ui_inc / 2^40 at out_div 2048; host: f = 48000 * that, in nominal-48 kHz
-- units; docs/uart-link.md#test-signals).
--
-- Control: two command ports with equal rights, the USB UART (uart_rxd, FT2232H) and
-- the control port for the XIAO ESP32C6 (ctl_rxd); docs/control-design.md. Each port
-- has its own receiver and frame assembler (selftest_uart.vhd); the arbiter hands one
-- checked frame per clock to the one decoder, port 1 first when both have one, the
-- other on the next clock. Source rate at reset = G_FS_CODE with G_PPM offset; commands
-- select the input, change the source rate (code 0 = source off: its line stays low),
-- the NCO increment, clear the counters, set channel-status bit 1 (non-audio: the
-- output must mute), inject one 2-clock glitch on the source line (a coding violation:
-- must be concealed), ask for a status record now ('T'), set the generator (letters it
-- handles are forwarded to it), and load the EQ: 'A' starts an upload of a whole
-- coefficient bank ('D' words) into the bank not in use, 'X' commits it if its CRC-32
-- matches (then it goes live, crossfaded, with the restart, warm-up and fade that 'A'
-- asked for), 'Y' sets the bypass (on after reset). The EQ is rtl/eq/eq_block.vhd
-- (docs/eq-iir-design.md), inside eq_rx_asrc.
--
-- Output (UART 8N1, G_BAUD, the same bytes on both TX pins: one transmitter, so both
-- ports run at one baud rate): status records only, "A5 5A 54 seq 63 payload crc_hi
-- crc_lo", CRC-16/CCITT-FALSE over type..payload; every 2^G_STATUS_LOG2 outputs (see
-- the st_arr process) and after each 'T' command (then flagged). A record is written
-- into a byte FIFO in 70 clocks, so its fields are one snapshot; it is skipped whole
-- (status drop counter +1) if the FIFO lacks room. (Format versions 1 and 2 also
-- carried the 48 kHz output as audio packets; since version 3 the audio is checked on a
-- recording of the S/PDIF output.)
--
-- Board sensors (G_SENSORS, on in cmoda7_top): 'V' asks for one sensor packet, "A5 5A
-- 56 seq 28 payload crc_hi crc_lo" with its own sequence counter, sent after any pending
-- status record. The payload is the `sens` port's LEN_SENS bytes (byte i = sens(8i+7
-- downto 8i)), taken in one clock as the packet starts; the board top fills them
-- (supply voltages, temperature, oscillator count, PLL lock and the build identifier:
-- cmoda7/rtl/cmoda7_sensors.vhd). Without G_SENSORS 'V' goes to the generator like any
-- unknown letter and is rejected.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.eq_pkg.all;
use work.selftest_pkg.all;

entity eq_board_core is
  generic (
    G_CLK_HZ      : natural := 98_307_692;  -- the clock, Hz (status record bytes 38..41):
                                            -- cmoda7_top sets 90_625_000; the default
                                            -- goes with G_OUT_DIV's default 2048
    G_FS_CODE     : natural := 2;     -- internal source after reset: 0 off, 1..5 = 32 .. 96 kHz
    G_PPM         : integer := 150;   -- internal source clock offset (table rates)
    G_BAUD        : natural := 1_000_000;  -- both ports
    G_INPUT       : natural := 1;     -- input after reset: 1 = JA-1, 2 = DIP 21, 3 = generator
    G_GAP_LOG2    : natural := 12;    -- input switch: receiver line held low 2^n clocks
    G_ACT_LOG2    : natural := 16;    -- input activity window: 2^n clocks (0.72 ms)
    G_STATUS_LOG2 : natural := 12;    -- status record every 2^n outputs (85 ms)
    G_BTN_LOG2    : natural := 20;    -- button sampled every 2^n clocks (11.6 ms)
    G_HEART_BIT   : natural := 25;    -- input LEDs blink with this bit of a clock counter
    G_KP_LAST     : natural := 13;    -- asrc_track gears (hardware defaults)
    G_DWELL_OFS   : natural := 2;
    G_LOCK_KP     : natural := 6;
    G_PINK        : boolean := true;  -- false: the generator has no pink noise
    G_EQ_STAGE_LOG2 : positive := 5;  -- the EQ: 2^n biquads per channel
    G_SENSORS     : boolean := false; -- true: 'V' sends the sens bytes (board sensors)
    G_OUT_DIV     : positive := OUT_DIV;  -- clocks per output sample: 1888 at 90.625 MHz
                                          -- (clock plan D, cmoda7_top); default 2048
    G_LANES       : positive := 1     -- output bits per clock: 1, or 4 (spdif_out4 to a
                                      -- 4:1 serializer in the top, eq_rx_asrc)
  );
  port (
    clk, rst  : in  std_logic;
    uart_rxd  : in  std_logic;        -- command port 1: USB UART from the PC (asynchronous)
    ctl_rxd   : in  std_logic;        -- command port 2: from the XIAO (asynchronous)
    txd       : out std_logic;        -- status records; the top drives both TX pins from it
    btn_n     : in  std_logic;        -- user button, low = pressed (asynchronous)
    spdif_in1 : in  std_logic;        -- JA-1 (optical board), asynchronous
    spdif_in2 : in  std_logic;        -- DIP pin 21 (coax input), asynchronous
    spdif_out : out std_logic;        -- eq_rx_asrc S/PDIF output, one bit per clock
    spdif_out4 : out std_logic_vector(G_LANES - 1 downto 0);  -- the same, G_LANES bits per
                                      -- clock, bit 0 first: cmoda7_top drives both output
                                      -- pins from it through OSERDESE2s
    led       : out std_logic_vector(7 downto 0);
    sens      : in  std_logic_vector(8 * LEN_SENS - 1 downto 0) := (others => '0')
  );
end entity;

architecture rtl of eq_board_core is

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
  signal stk1     : std_logic := '0';     -- an edge on input 1 in the current window
  signal stk2     : std_logic := '0';
  signal act1     : std_logic := '0';     -- an edge on input 1 in the last window
  signal act2     : std_logic := '0';
  signal act_cnt  : unsigned(G_ACT_LOG2 - 1 downto 0) := (others => '0');

  -- internal source control
  signal src_code : unsigned(2 downto 0) := to_unsigned(G_FS_CODE, 3);
  signal ui_inc   : unsigned(31 downto 0) := UI_TAB(G_FS_CODE);
  signal src_cs   : std_logic_vector(39 downto 0) := CS_TAB(G_FS_CODE);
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

  -- EQ commands A D X Y (the EQ is in eq_rx_asrc)
  -- status byte 62: the EQ's kind (always 1, rtl/eq's EQ) and log2 of its biquads per
  -- channel (the upload is 2^(n + 5) words)
  constant EQ_KIND    : natural := 1;
  constant EQ_SL      : natural := G_EQ_STAGE_LOG2;
  signal e_start, e_word, e_commit, e_byp : std_logic;   -- decoded strobes (with c_go)
  signal e_busy       : std_logic;
  signal e_ok, e_bad  : std_logic;
  signal eq_bank      : std_logic;
  signal eq_bypass    : std_logic;
  signal eq_change    : std_logic;
  signal eq_crc       : std_logic_vector(31 downto 0);
  signal eq_commits   : unsigned(7 downto 0);
  signal eq_open      : std_logic;

  -- command ports and decoder
  signal bd_tick   : std_logic;           -- 16 x baud, all UART parts
  signal p1_vld, p2_vld   : std_logic;
  signal p1_cmd, p2_cmd   : byte_t;
  signal p1_dat, p2_dat   : std_logic_vector(31 downto 0);
  signal p1_take, p2_take : std_logic;
  signal dec_free  : std_logic;
  signal p1_bad, p2_bad   : std_logic;
  signal n_fr1, n_fr2     : unsigned(7 downto 0) := (others => '0');  -- frames taken per port
  signal c_cmd     : byte_t := (others => '0');
  signal c_dat     : std_logic_vector(31 downto 0) := (others => '0');
  signal c_go      : std_logic := '0';
  signal cmd_ok    : unsigned(7 downto 0) := (others => '0');
  signal cmd_bad   : unsigned(7 downto 0) := (others => '0');
  signal clr       : std_logic := '0';
  signal st_req    : std_logic := '0';     -- strobe: 'T', a status record now
  signal sn_req    : std_logic := '0';     -- strobe: 'V', a sensor packet now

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
  signal n_sdrop   : unsigned(7 downto 0) := (others => '0');
  signal n_ovf     : unsigned(7 downto 0) := (others => '0');
  signal rxl_q     : std_logic := '0';
  signal trk_q     : std_logic := '0';
  signal cs_q      : std_logic_vector(39 downto 0) := (others => '0');
  signal stat_trig : std_logic := '0';

  -- packetizer
  type q_t is (Q_IDLE, Q_STAT);
  signal q_st      : q_t := Q_IDLE;
  signal v         : unsigned(6 downto 0) := (others => '0');
  signal stat_pend : std_logic := '0';
  signal req_pend  : std_logic := '0';     -- a 'T' since the last record started
  signal st_rq     : std_logic := '0';     -- the record being written answers a 'T'
  signal st_seq    : unsigned(7 downto 0) := (others => '0');
  signal per_snap  : unsigned(31 downto 0) := (others => '0');
  signal sens_pend : std_logic := '0';     -- a 'V' waits for its packet
  signal sn_pk   : std_logic := '0';     -- the packet being written is a sensor packet
  signal sn_seq    : unsigned(7 downto 0) := (others => '0');
  type sn_arr_t is array (0 to LEN_SENS - 1) of byte_t;
  signal sens_snap : sn_arr_t := (others => (others => '0'));
  constant SN_PKT_BYTES : natural := LEN_SENS + 7;      -- 35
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

  -- byte FIFO (256 x 8: three records) -> UART
  constant FIFO_BYTES    : natural := 256;
  constant ST_PKT_BYTES  : natural := LEN_STATUS + 7;   -- 70
  -- `used` (wp - rp) lags the packetizer by up to 2 bytes (s1_we -> f_we -> wp), so a
  -- packet starts only if it fits with those 2 bytes counted.
  constant PIPE_LAG      : natural := 2;
  type fifo_t is array (0 to FIFO_BYTES - 1) of byte_t;
  signal fifo      : fifo_t;
  signal f_we      : std_logic := '0';
  signal f_din     : byte_t := (others => '0');
  signal wp, rp    : unsigned(8 downto 0) := (others => '0');
  signal used      : unsigned(8 downto 0);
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
  u_tick : entity work.st_uart_tick
    generic map (G_CLK_HZ => G_CLK_HZ, G_BAUD => G_BAUD)
    port map (clk => clk, rst => rst, tick => bd_tick);

  u_p1 : entity work.st_cmd_port
    port map (
      clk => clk, rst => rst, tick => bd_tick, rxd => uart_rxd, f_valid => p1_vld,
      f_cmd => p1_cmd, f_data => p1_dat, f_take => p1_take, f_bad => p1_bad);

  u_p2 : entity work.st_cmd_port
    port map (
      clk => clk, rst => rst, tick => bd_tick, rxd => ctl_rxd, f_valid => p2_vld,
      f_cmd => p2_cmd, f_data => p2_dat, f_take => p2_take, f_bad => p2_bad);

  -- Arbiter: a frame is taken only while the decoder is free (no frame being decoded,
  -- no forwarded command waiting for the generator, which can take up to ~400 clocks,
  -- no EQ word in work: its CRC, 32 clocks), port 1 first. A waiting frame stays in its
  -- port: the port's next frame is at least two byte times (20 us at 1 Mbaud) away.
  dec_free <= not c_go and not tg_valid and not e_busy;
  p1_take  <= p1_vld and dec_free;
  p2_take  <= p2_vld and dec_free and not p1_vld;

  p_ctrl : process (clk)
    procedure set_rate(code : natural) is
    begin
      src_code <= to_unsigned(code, 3);
      ui_inc   <= UI_TAB(code);
      src_cs   <= CS_TAB(code);
    end procedure;
    variable d      : unsigned(31 downto 0);
    variable n_ok   : natural range 0 to 3;
    variable n_bad  : natural range 0 to 5;
    variable switch : boolean;
  begin
    if rising_edge(clk) then
      c_go   <= '0';
      clr    <= '0';
      gl_req <= '0';
      st_req <= '0';
      sn_req <= '0';
      -- the verdicts of the generator (forwarded commands) and the EQ control, and
      -- checksum errors
      n_ok   := b2u(tg_ok) + b2u(e_ok);
      n_bad  := b2u(tg_bad) + b2u(e_bad) + b2u(p1_bad) + b2u(p2_bad);
      switch := false;

      -- the next checked frame (decoded on the next clock)
      if p1_take = '1' then
        c_go  <= '1';
        c_cmd <= p1_cmd;
        c_dat <= p1_dat;
        n_fr1 <= n_fr1 + 1;
      elsif p2_take = '1' then
        c_go  <= '1';
        c_cmd <= p2_cmd;
        c_dat <= p2_dat;
        n_fr2 <= n_fr2 + 1;
      end if;

      -- Forwarded command: taken by the generator when it is ready (applied there on the
      -- transfer clock, verdict one clock later). The generator reads c_cmd / c_dat
      -- directly: the arbiter takes no frame while tg_valid = '1', so they hold still.
      -- 'R' changes the source rate on the same clock as the generator loads that rate's
      -- defaults.
      if tg_valid = '1' and tg_ready = '1' then
        tg_valid <= '0';
        if c_cmd = CMD_RATE then
          set_rate(to_integer(unsigned(c_dat(2 downto 0))));
        end if;
      end if;

      if c_go = '1' then
        d := unsigned(c_dat);
        if c_cmd = CMD_RATE then
          if d <= 5 then
            tg_valid <= '1';
          else
            n_bad := n_bad + 1;
          end if;
        elsif c_cmd = CMD_UIINC then
          ui_inc <= d;
          n_ok   := n_ok + 1;
        elsif c_cmd = CMD_STATUS then
          st_req <= '1';
          n_ok   := n_ok + 1;
        elsif G_SENSORS and c_cmd = CMD_SENS then
          sn_req <= '1';
          n_ok   := n_ok + 1;
        elsif c_cmd = CMD_CLEAR then
          clr    <= '1';
          n_ok   := n_ok + 1;
        elsif c_cmd = CMD_NONAUD then
          src_na <= c_dat(0);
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
        elsif c_cmd = CMD_EQ_START or c_cmd = CMD_EQ_WORD or c_cmd = CMD_EQ_COMMIT
              or c_cmd = CMD_EQ_BYPASS then
          null;                           -- the EQ (e_* strobes), verdict on e_ok / e_bad
        else
          tg_valid <= '1';                -- generator letters (and unknown ones: it rejects them)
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
        c_go     <= '0';
        st_req   <= '0';
        sn_req   <= '0';
        cmd_ok   <= (others => '0');
        cmd_bad  <= (others => '0');
        n_fr1    <= (others => '0');
        n_fr2    <= (others => '0');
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
      cmd_valid => tg_valid, cmd_ready => tg_ready, cmd_code => c_cmd,
      cmd_data => c_dat, cmd_ok => tg_ok, cmd_bad => tg_bad,
      st_wave => g_wave, st_route => g_route, st_atten => g_atten,
      st_k_a => g_k_a, st_k_b => g_k_b, st_f_inc => g_f_inc, st_sw_step => g_step,
      st_sw_lo => g_lo, st_sw_hi => g_hi, st_sw_count => g_count);

  ---------------------------------------------------------------------------
  -- System under test
  ---------------------------------------------------------------------------
  u_sys : entity work.eq_rx_asrc
    generic map (
      G_CLK_HZ => G_CLK_HZ, G_OUT_DIV => G_OUT_DIV, G_LANES => G_LANES,
      G_KP_LAST => G_KP_LAST, G_DWELL_OFS => G_DWELL_OFS,
      G_LOCK_KP => G_LOCK_KP, G_EQ_STAGE_LOG2 => G_EQ_STAGE_LOG2)
    port map (
      clk => clk, rst => rst, spdif_i => rx_line, spdif_o => spdif_out, spdif_o4 => spdif_out4,
      eq_start => e_start, eq_word => e_word, eq_commit => e_commit, eq_set_byp => e_byp,
      eq_data => c_dat, eq_busy => e_busy, eq_ok => e_ok, eq_bad => e_bad,
      eq_st_bypass => eq_bypass, eq_st_bank => eq_bank, eq_st_open => eq_open,
      eq_st_change => eq_change, eq_st_crc => eq_crc, eq_st_commits => eq_commits,
      out_valid => out_valid, out_a => out_a, out_b => out_b,
      out_tick => open, ui_tick => open,
      rx_locked => rx_locked, rate => rx_rate, track_locked => trk_locked, muted => muted,
      rx_parity_err => par_err, rx_frame_err => frm_err,
      rx_cs_valid => cs_valid, rx_cs_bits => cs_bits, track_period => period);

  ---------------------------------------------------------------------------
  -- EQ commands: coefficient uploads into the shadow bank, checked commit, bypass. The
  -- strobes come with c_go; c_dat holds while e_busy (the arbiter takes no frame).
  ---------------------------------------------------------------------------
  e_start  <= c_go when c_cmd = CMD_EQ_START  else '0';
  e_word   <= c_go when c_cmd = CMD_EQ_WORD   else '0';
  e_commit <= c_go when c_cmd = CMD_EQ_COMMIT else '0';
  e_byp    <= c_go when c_cmd = CMD_EQ_BYPASS else '0';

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

  -- Status record v5 (little-endian fields):
  --   0     flags: b0 rx locked, b1 tracker locked, b2 muted, b3 internal source on,
  --         b4 this record answers a 'T' command, b5 EQ bypass, b6 EQ active bank,
  --         b7 an EQ upload is open
  --   1     b2..0 rx rate code, b6..4 internal source rate code
  --   2..5  tracker period (clocks per input sample, UQ16.16, sampled at the record start)
  --   6..7  parity errors     8..9  coding (frame) errors
  --   10..11 rx unlocks       12..13 tracker unlocks
  --   14    frames taken from port 1 (USB)   15 from port 2 (XIAO); mod 256, checksum good
  --   16..20 received channel status bits 0..39 (0 while unlocked)
  --   21..24 internal source NCO increment (UI rate = inc / 2^32 * clk)
  --   25..26 generator k_a   27..28 k_b  (dual sine: tone = k * fs / 4096)
  --   29..32 output sample counter
  --   33 commands accepted   34 commands rejected
  --   35 packets dropped for lack of FIFO room (status records; with G_SENSORS also
  --      sensor packets)   36 FIFO overflows (must stay 0)
  --   37 format version (5)   38..41 G_CLK_HZ (nominal system clock, Hz)
  --   42    b1..0 selected input, b4 activity on input 1, b5 activity on input 2
  --   43    generator: b2..0 waveform, b4 channel A on, b5 channel B on
  --   44    generator attenuation, dB
  --   45..48 sine phase increment F   49..51 sweep step   52..53 sweep lo (Q5.11)
  --   54..55 sweep hi (Q5.11)         56 sweeps started (mod 256)
  --   57..60 EQ: CRC-32 of the active bank's upload (0: none since reset)
  --   61    EQ commits accepted (mod 256)
  --   62    EQ: b2..0 log2 of the biquads per channel, b3 kind (always 1 = the Cmod
  --         A7's EQ), b4 a change (crossfade) is pending or running
  p_star : process (all)
    variable a : st_arr_t;
    constant CLK_U : unsigned(31 downto 0) := to_unsigned(G_CLK_HZ, 32);
  begin
    a(0) := eq_open & eq_bank & eq_bypass & st_rq & b2sl(src_code /= 0) & muted & trk_locked
            & rx_locked;
    a(1) := '0' & std_logic_vector(src_code) & '0' & std_logic_vector(rx_rate);
    for i in 0 to 3 loop
      a(2 + i)  := std_logic_vector(per_snap(8 * i + 7 downto 8 * i));
      a(21 + i) := std_logic_vector(ui_inc(8 * i + 7 downto 8 * i));
      a(29 + i) := std_logic_vector(out_cnt(8 * i + 7 downto 8 * i));
      a(38 + i) := std_logic_vector(CLK_U(8 * i + 7 downto 8 * i));
      a(45 + i) := std_logic_vector(g_f_inc(8 * i + 7 downto 8 * i));
      a(57 + i) := eq_crc(8 * i + 7 downto 8 * i);
    end loop;
    for i in 0 to 1 loop
      a(6 + i)  := std_logic_vector(n_par(8 * i + 7 downto 8 * i));
      a(8 + i)  := std_logic_vector(n_frm(8 * i + 7 downto 8 * i));
      a(10 + i) := std_logic_vector(n_rxunl(8 * i + 7 downto 8 * i));
      a(12 + i) := std_logic_vector(n_trkunl(8 * i + 7 downto 8 * i));
      a(52 + i) := std_logic_vector(g_lo(8 * i + 7 downto 8 * i));
      a(54 + i) := std_logic_vector(g_hi(8 * i + 7 downto 8 * i));
    end loop;
    for i in 0 to 2 loop
      a(49 + i) := std_logic_vector(g_step(8 * i + 7 downto 8 * i));
    end loop;
    for i in 0 to 4 loop
      a(16 + i) := cs_q(8 * i + 7 downto 8 * i);
    end loop;
    a(14) := std_logic_vector(n_fr1);
    a(15) := std_logic_vector(n_fr2);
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
    a(61) := std_logic_vector(eq_commits);
    a(62) := "000" & eq_change & std_logic_vector(to_unsigned(EQ_KIND, 1))
             & std_logic_vector(to_unsigned(EQ_SL, 3));
    st_arr <= a;
  end process;

  ---------------------------------------------------------------------------
  -- Packetizer: byte sequencer (stage 1) -> CRC / FIFO write (stage 2)
  ---------------------------------------------------------------------------
  used <= wp - rp;

  p_pkt : process (clk)
    variable bt   : byte_t;
    variable kd   : unsigned(1 downto 0);
    variable last : boolean;
    variable n    : natural range 0 to 127;
    variable sp   : boolean;              -- the packet being written is a sensor packet
  begin
    if rising_edge(clk) then
      s1_we <= '0';
      case q_st is
        when Q_IDLE =>
          if stat_pend = '1' then
            stat_pend <= '0';
            per_snap  <= period;
            st_rq     <= req_pend;
            req_pend  <= '0';
            sn_pk   <= '0';
            if used > FIFO_BYTES - ST_PKT_BYTES - PIPE_LAG then
              n_sdrop <= n_sdrop + 1;
            else
              q_st <= Q_STAT;
              v    <= (others => '0');
            end if;
          elsif G_SENSORS and sens_pend = '1' then
            sens_pend <= '0';
            for i in 0 to LEN_SENS - 1 loop
              sens_snap(i) <= sens(8 * i + 7 downto 8 * i);
            end loop;
            sn_pk   <= '1';
            if used > FIFO_BYTES - SN_PKT_BYTES - PIPE_LAG then
              n_sdrop <= n_sdrop + 1;
            else
              q_st <= Q_STAT;
              v    <= (others => '0');
            end if;
          end if;

        when Q_STAT =>                    -- a status record, or a sensor packet (sn_pk)
          sp   := G_SENSORS and (sn_pk = '1');
          kd   := K_DATA;
          last := false;
          if sp then n := LEN_SENS; else n := LEN_STATUS; end if;
          if to_integer(v) = 0 then
            bt := PK_SYNC0; kd := K_SYNC;
          elsif to_integer(v) = 1 then
            bt := PK_SYNC1; kd := K_SYNC;
          elsif to_integer(v) = 2 then
            if sp then bt := PK_SENS; else bt := PK_STATUS; end if;
          elsif to_integer(v) = 3 then
            if sp then
              bt := std_logic_vector(sn_seq);
            else
              bt := std_logic_vector(st_seq);
            end if;
          elsif to_integer(v) = 4 then
            bt := std_logic_vector(to_unsigned(n, 8));
          elsif to_integer(v) = 5 + n then
            bt := (others => '0'); kd := K_CRCH;
          elsif to_integer(v) = 6 + n then
            bt := (others => '0'); kd := K_CRCL; last := true;
          elsif sp then
            bt := sens_snap(to_integer(v) - 5);
          else
            bt := st_arr(to_integer(v) - 5);
          end if;
          s1_we   <= '1';
          s1_byte <= bt;
          s1_kind <= kd;
          if last then
            q_st <= Q_IDLE;
            if sp then
              sn_seq <= sn_seq + 1;
            else
              st_seq <= st_seq + 1;
            end if;
          else
            v <= v + 1;
          end if;
      end case;

      -- events (after the state machine so a same-clock clear can't lose them)
      if stat_trig = '1' or st_req = '1' then
        stat_pend <= '1';
      end if;
      if st_req = '1' then
        req_pend <= '1';
      end if;
      if G_SENSORS and sn_req = '1' then
        sens_pend <= '1';
      end if;

      if clr = '1' then
        n_sdrop <= (others => '0');
      end if;
      if rst = '1' then
        q_st      <= Q_IDLE;
        stat_pend <= '0';
        req_pend  <= '0';
        st_rq     <= '0';
        st_seq    <= (others => '0');
        sens_pend <= '0';
        sn_pk   <= '0';
        sn_seq    <= (others => '0');
        n_sdrop   <= (others => '0');
        s1_we     <= '0';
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
  -- Byte FIFO and UART transmitter (one for both TX pins)
  ---------------------------------------------------------------------------
  p_fifo : process (clk)
  begin
    if rising_edge(clk) then
      if f_we = '1' then
        if used /= FIFO_BYTES then
          fifo(to_integer(wp(7 downto 0))) <= f_din;
          wp <= wp + 1;
        else
          n_ovf <= n_ovf + 1;
        end if;
      end if;
      f_q <= fifo(to_integer(rp(7 downto 0)));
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
    port map (
      clk => clk, rst => rst, tick => bd_tick, in_valid => take, in_data => f_q,
      in_ready => tx_ready, txd => txd);

  ---------------------------------------------------------------------------
  -- LEDs (the board top maps them; cmoda7_top: LD1 and the RGB LED): led(0) rx locked,
  -- led(1) tracker locked, led(2) unmuted, led(5..3) rx rate code, led(7..6) the selected
  -- input (bit 1 / bit 0: input 1 = led(6), 2 = led(7), 3 = both), blinking while the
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
