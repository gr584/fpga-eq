-- The board design that the board top (cmoda7/rtl/cmoda7_top.vhd) wraps: everything
-- except the clock tile, the reset and the output serializers. The pin names below are
-- the Cmod A7's (cmoda7/cmoda7.xdc): input 1 = DIP pin 36 (the optical input), input 2 =
-- DIP pin 21 (the coax input), the button = BTN0.
-- Usage, commands and formats: docs/uart-link.md; host parser host/selftest_proto.py.
--
--   spdif_in1 (DIP 36) --2FF--+                       +--> activity bits (status)
--   spdif_in2 (DIP 21) --2FF--+--> input selector ----+--> eq_rx_asrc --> spdif_out (48 kHz,
--   internal source ----------+    (1 / 2 / 3, gap)          ^        DIP 39 and 43)
--     (NCO + spdif_tx + testgen)                             | EQ A D X Y H J Z, mute M
--                                                            |
--   uart_rxd (USB) --> command port 1 --+                    |      status records --> txd
--   ctl_rxd (XIAO) --> command port 2 --+--> arbiter --> command decoder        (top: both
--                                                                               TX pins)
--
-- Input selector: input 1 = DIP 36, 2 = DIP 21, 3 = the internal source (test mode). Set by
-- the 'I' command or a short press of the button (cycles 1 -> 2 -> 3 -> 1, on release;
-- a press of about a second asks for the dry tap instead). Every switch holds the
-- receiver's line low for 2^G_GAP_LOG2 clocks (45.2 us at 90.625 MHz), so spdif_rx's
-- silence timeout unlocks it: the output mutes (zeros, the S/PDIF output keeps running)
-- and the new input is acquired from scratch; no half-decoded frames of two sources
-- reach the ASRC.
-- Inputs not selected are ignored; their synchronisers run on for the activity bits.
--
-- Auto idle: spdif_opt4, the optical output (DIP 39), is spdif_out4 one clock later. With auto
-- idle on ('i' 1; byte 3 b7) it goes low (dark; b6) once the selected input's receiver has been
-- unlocked for G_OPT_OFF_MS without a break, counted from the 'i' 1 at the earliest, and comes back
-- as soon as the receiver locks (rtl/common/idle_off.vhd). Silence on a locked input changes
-- nothing. Off, as after a reset, it always runs, as the coax output (spdif_out4, DIP 43) does.
--
-- Resampler bypass ('I' 16#13#, tests; docs/eq-fir-design.md section 8): input 3 with its
-- samples taken past the resampler, so the EQ's input is the generator's output bit for bit.
-- The source then runs from the output's own ui_tick instead of the NCO, so at exactly
-- 48 kHz, and its transmitter is held in reset from the switch until the first out_tick after
-- the gap, so its frames always lie the same way in the output period. Every other 'I', the
-- button and a reset end the bypass. Inputs 1 and 2 cannot have it: their sources have
-- clocks of their own.
--
-- Selecting input 3, with or without the bypass, silences the generator (its waveform becomes 5):
-- its first waveform after a reset is a loud tone. So a host selects the input, then sets the
-- level and the waveform.
--
-- Internal source: spdif_tx whose ui_tick is the carry of a 32-bit NCO (rate 128 * fs *
-- (1 + ppm) from the system clock; single UIs jitter by one clock, as a real source's
-- would by its own jitter). Its samples come from the test-signal generator
-- (rtl/testgen/testgen.vhd; dual sine after reset, sine, log sweep, white / pink noise,
-- silence, impulses, the measurement sequence; level and per-channel routing). It runs all the time, whatever input is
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
-- must be concealed), ask for a status record now ('T'), hold the board's PLL in reset for
-- a set time ('B', a test of what happens when it loses lock: the board top does it, tst_go
-- and tst_len, and then resets this core), set the generator (letters it handles are
-- forwarded to it), and load the EQ: 'A' starts an upload of a whole IIR
-- coefficient bank ('D' words) into the bank not in use, 'X' commits it if its CRC-32
-- matches (then it goes live, crossfaded, with the restart, warm-up and fade that 'A'
-- asked for, and with the source and the delays in its path words); 'H', 'J', 'Z' load a
-- FIR bank; 'Y' selects the tap: the chain, dry (after a reset) or the FIR only. The EQ is
-- rtl/eq/eq_block.vhd (docs/eq-fir-design.md), inside eq_rx_asrc. 'M' mutes the output or lets it sound again,
-- with a short fade (rtl/common/soft_mute.vhd, also there); after a reset the output is muted until
-- the first 'M', so that nothing plays before a host has restored the settings (byte 3 b3 says so).
--
-- Output (UART 8N1, G_BAUD, the same bytes on both TX pins: one transmitter, so both
-- ports run at one baud rate): status records only, "A5 5A 54 seq 232 payload crc_hi
-- crc_lo", CRC-16/CCITT-FALSE over type..payload; every 2^G_STATUS_LOG2 outputs (see
-- the st_arr process) and after each 'T' command (then flagged). The whole payload is
-- copied in one clock into a shift register that feeds the transmitter, so all its
-- fields are from the same instant. A trigger or 'T' that comes while a record is being
-- sent (2.35 ms at 1 Mbaud) is answered by one more record, taken when that one is out:
-- no record is ever dropped, and several such requests share the one record. (The audio
-- is checked on a recording of the S/PDIF output.)
--
-- Board sensors: the last LEN_SENS bytes of the record are the `sens` port (byte i =
-- sens(8i+7 downto 8i)), which the board top fills (supply voltages, temperature,
-- clock counts, build identifier, uptime, lock losses and one of the last 32 of them:
-- cmoda7/rtl/cmoda7_sensors.vhd). Left open it is all zeros, which means "no sensors". snap is high in the cycle that ends with
-- the clock edge that copies the payload: what is gathered per record starts again there.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.eq_pkg.all;
use work.eq_fir_pkg.all;
use work.selftest_pkg.all;
use work.testgen_pkg.all;

entity eq_board_core is
  generic (
    G_CLK_HZ      : natural := 98_307_692;  -- the clock, Hz (status record bytes 4..7):
                                            -- cmoda7_top sets 90_625_000; the default
                                            -- goes with G_OUT_DIV's default 2048
    G_FS_CODE     : natural := 2;     -- internal source after reset: 0 off, 1..5 = 32 .. 96 kHz
    G_PPM         : integer := 150;   -- internal source clock offset (table rates)
    G_BAUD        : natural := 1_000_000;  -- both ports
    G_INPUT       : natural := 1;     -- input after reset: 1 = DIP 36, 2 = DIP 21, 3 = generator
    G_GAP_LOG2    : natural := 12;    -- input switch: receiver line held low 2^n clocks
    G_ACT_LOG2    : natural := 16;    -- input activity window: 2^n clocks (0.72 ms)
    G_STATUS_LOG2 : natural := 10;    -- status record every 2^n outputs (21.3 ms)
    G_BTN_LOG2    : natural := 20;    -- button sampled every 2^n clocks (11.6 ms)
    G_BTN_LONG    : positive := 87;   -- a long press: low in this many samples (1.0 s)
    G_HEART_BIT   : natural := 25;    -- input LEDs blink with this bit of a clock counter
    G_KP_LAST     : natural := 13;    -- asrc_track gears (hardware defaults)
    G_DWELL_OFS   : natural := 2;
    G_LOCK_KP     : natural := 6;
    G_PINK        : boolean := true;  -- false: the generator has no pink noise
    G_EQ_STAGE_LOG2 : positive := 5;  -- the EQ: 2^n biquads per channel,
    G_FIR_SEG_LOG2 : positive := 10;  -- FIR: 2^n taps per segment,
    G_FIR_SEGS    : positive := 8;    -- segments per channel,
    G_FIR_D       : natural := 0;     -- delay after a reset, samples
    G_OPT_OFF_MS  : positive := 60_000;   -- auto idle: optical output off after so long without lock, ms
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
    spdif_in1 : in  std_logic;        -- DIP pin 36 (optical input), asynchronous
    spdif_in2 : in  std_logic;        -- DIP pin 21 (coax input), asynchronous
    spdif_out : out std_logic;        -- eq_rx_asrc S/PDIF output, one bit per clock
    spdif_out4 : out std_logic_vector(G_LANES - 1 downto 0);  -- the same, G_LANES bits per
                                      -- clock, bit 0 first: cmoda7_top drives the coax
                                      -- output's pin from it through an OSERDESE2,
    spdif_opt4 : out std_logic_vector(G_LANES - 1 downto 0);  -- and the optical output's from
                                      -- this: a clock later, low while opt_off
    led       : out std_logic_vector(7 downto 0);
    sens      : in  std_logic_vector(8 * LEN_SENS - 1 downto 0) := (others => '0');
    snap      : out std_logic;        -- the record is copied on the next clock edge
    tst_go    : out std_logic;        -- strobe ('B'): hold the PLL in reset ...
    tst_len   : out unsigned(23 downto 0)   -- ... for this many cycles (held until the next)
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
  signal byp      : std_logic := '0';     -- resampler bypass (input 3 only)
  signal src_hold : std_logic := '0';     -- the source waits for an out_tick (bypass)
  signal src_rst  : std_logic;
  signal sys_out_tick : std_logic;        -- the output's timing, from eq_rx_asrc
  signal sys_ui_tick  : std_logic;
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
  signal g_sil    : std_logic := '0';     -- strobe: input 3 was selected
  signal g_gap    : unsigned(15 downto 0);
  signal g_opt    : std_logic_vector(16 downto 0);
  signal g_seg    : unsigned(2 downto 0);
  signal g_nseq   : unsigned(7 downto 0);

  -- system under test
  signal out_valid    : std_logic;
  signal out_a, out_b : sample_t;
  signal rx_locked    : std_logic;
  signal rx_rate      : rate_t;
  signal trk_locked   : std_logic;
  signal muted        : std_logic;
  signal out4         : std_logic_vector(G_LANES - 1 downto 0);
  signal auto_idle    : std_logic := '0'; -- 'i'
  signal opt_keep     : std_logic;        -- no reason for the optical output to go dark
  signal opt_off      : std_logic;        -- it is dark
  signal par_err      : std_logic;
  signal frm_err      : std_logic;
  signal cs_valid     : std_logic;
  signal cs_bits      : std_logic_vector(39 downto 0);
  signal period       : unsigned(31 downto 0);

  -- EQ commands A D X Y H J Z (the EQ is in eq_rx_asrc)
  -- status byte 75: the EQ's kind (always 1, rtl/eq's EQ) and log2 of its biquads per
  -- channel (the upload is 2^(n + 5) words)
  constant EQ_KIND    : natural := 1;
  constant EQ_SL      : natural := G_EQ_STAGE_LOG2;
  constant LAT_PERIODS : natural := eq_periods(G_EQ_STAGE_LOG2, G_FIR_SEG_LOG2, G_OUT_DIV);
  constant N_TAPS     : natural := G_FIR_SEGS * 2 ** G_FIR_SEG_LOG2;
  signal e_start, e_word, e_commit, e_tap, e_switch : std_logic;   -- decoded strobes (with c_go)
  signal e_fopen, e_fword, e_fseal : std_logic;
  signal e_dat        : std_logic_vector(31 downto 0);
  signal e_busy       : std_logic;
  signal e_ok, e_bad  : std_logic;
  signal eq_st        : eq_status_t;
  signal sat_node, sat_out : std_logic;
  signal late         : std_logic;
  signal pk_in_a, pk_in_b, pk_out_a, pk_out_b : unsigned(SAMPLE_W - 1 downto 0);

  -- mute 'M' (soft_mute, in eq_rx_asrc)
  signal m_set        : std_logic;
  signal m_on, m_fade, m_rst : std_logic;

  -- command ports and decoder
  signal bd_tick   : std_logic;           -- 16 x baud, all UART parts
  signal p1_vld, p2_vld   : std_logic;
  signal p1_cmd, p2_cmd   : byte_t;
  signal p1_dat, p2_dat   : std_logic_vector(31 downto 0);
  signal p1_take, p2_take : std_logic;
  signal dec_free  : std_logic;
  signal p1_bad, p2_bad   : std_logic;
  signal n_fr1, n_fr2     : unsigned(31 downto 0) := (others => '0');  -- frames taken per port
  signal c_cmd     : byte_t := (others => '0');
  signal c_dat     : std_logic_vector(31 downto 0) := (others => '0');
  signal c_go      : std_logic := '0';
  signal cmd_ok    : unsigned(31 downto 0) := (others => '0');
  signal cmd_bad   : unsigned(31 downto 0) := (others => '0');
  signal clr       : std_logic := '0';
  signal st_req    : std_logic := '0';     -- strobe: 'T', a status record now
  signal tst_go_r  : std_logic := '0';     -- strobe: 'B', the lock test
  signal tst_len_r : unsigned(23 downto 0) := (others => '0');

  -- button
  signal btn_sy    : std_logic_vector(1 downto 0) := (others => '1');
  signal btn_cnt   : unsigned(G_BTN_LOG2 - 1 downto 0) := (others => '0');
  signal btn_q     : std_logic := '1';
  signal btn_held  : natural range 0 to G_BTN_LONG := 0;   -- samples it has been low for
  signal btn_dry   : std_logic := '0';     -- a long press waits for the EQ
  signal b_go      : std_logic;            -- it goes to the EQ on this clock
  signal b_go_q    : std_logic := '0';

  -- monitor counters
  signal out_cnt   : unsigned(31 downto 0) := (others => '0');
  signal n_par     : unsigned(31 downto 0) := (others => '0');
  signal n_frm     : unsigned(31 downto 0) := (others => '0');
  signal n_rxunl   : unsigned(31 downto 0) := (others => '0');
  signal n_trkunl  : unsigned(31 downto 0) := (others => '0');
  signal n_satout  : unsigned(31 downto 0) := (others => '0');
  signal n_satnode : unsigned(31 downto 0) := (others => '0');
  signal late_q    : std_logic := '0';     -- a late sample since 'C'
  signal rxl_q     : std_logic := '0';
  signal trk_q     : std_logic := '0';
  signal cs_q      : std_logic_vector(39 downto 0) := (others => '0');
  signal stat_trig : std_logic := '0';

  -- status record sender
  type rec_t is array (0 to LEN_STATUS - 1) of byte_t;
  signal st_arr    : rec_t;                -- the record's payload as it would be now
  signal rec       : rec_t := (others => (others => '0'));  -- the record being sent
  signal rec_on    : std_logic := '0';
  signal rec_pos   : natural range 0 to LEN_STATUS + 6 := 0;    -- the packet's next byte
  signal stat_pend : std_logic := '0';     -- a record is due
  signal req_pend  : std_logic := '0';     -- a 'T' since the last record was taken
  signal st_seq    : unsigned(7 downto 0) := (others => '0');
  signal crc       : std_logic_vector(15 downto 0) := (others => '1');
  signal take      : std_logic := '0';     -- tx_byte goes to the transmitter
  signal tx_byte   : byte_t := (others => '0');
  signal tx_ready  : std_logic;
  signal snap_i    : std_logic;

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
  p1_take  <= p1_vld and dec_free and not b_go;
  p2_take  <= p2_vld and dec_free and not b_go and not p1_vld;

  -- A long press of the button goes to the EQ between two frames and while no change runs, so it
  -- is always accepted; it counts as no command.
  b_go <= btn_dry and dec_free and not eq_st.change;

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
    variable hold   : boolean;            -- a switch into the resampler bypass
  begin
    if rising_edge(clk) then
      c_go   <= '0';
      clr    <= '0';
      gl_req <= '0';
      st_req <= '0';
      tst_go_r <= '0';
      g_sil  <= '0';
      -- the verdicts of the generator (forwarded commands) and the EQ control, and
      -- checksum errors
      n_ok   := b2u(tg_ok) + b2u(e_ok and not b_go_q);
      n_bad  := b2u(tg_bad) + b2u(e_bad) + b2u(p1_bad) + b2u(p2_bad);
      switch := false;
      hold   := false;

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
        elsif c_cmd = CMD_CLEAR then
          clr    <= '1';
          n_ok   := n_ok + 1;
        elsif c_cmd = CMD_NONAUD then
          src_na <= c_dat(0);
          n_ok   := n_ok + 1;
        elsif c_cmd = CMD_GLITCH then
          gl_req <= '1';
          n_ok   := n_ok + 1;
        elsif c_cmd = CMD_IDLE then
          if d <= 1 then
            auto_idle <= d(0);
            n_ok      := n_ok + 1;
          else
            n_bad := n_bad + 1;
          end if;
        elsif c_cmd = CMD_LOCKTST then
          if d >= 1 and d < 2 ** 24 then
            tst_go_r  <= '1';
            tst_len_r <= d(23 downto 0);
            n_ok      := n_ok + 1;
          else
            n_bad := n_bad + 1;
          end if;
        elsif c_cmd = CMD_INPUT then
          if (d >= 1 and d <= 3) or d = 16#13# then
            sel    <= d(1 downto 0);
            byp    <= d(4);
            g_sil  <= d(1) and d(0);
            hold   := d(4) = '1';
            switch := true;
            n_ok   := n_ok + 1;
          else
            n_bad := n_bad + 1;
          end if;
        elsif c_cmd = CMD_EQ_START or c_cmd = CMD_EQ_WORD or c_cmd = CMD_EQ_COMMIT
              or c_cmd = CMD_EQ_TAP or c_cmd = CMD_EQ_SWITCH or c_cmd = CMD_FIR_OPEN
              or c_cmd = CMD_FIR_WORD or c_cmd = CMD_FIR_SEAL then
          null;                           -- the EQ (e_* strobes), verdict on e_ok / e_bad
        elsif c_cmd = CMD_MUTE then       -- soft_mute (m_set), which always takes it
          n_ok := n_ok + 1;
        else
          tg_valid <= '1';                -- generator letters (and unknown ones: it rejects them)
        end if;
      end if;
      assert not (b_go_q = '1' and e_ok = '0' and rst = '0')
        report "eq_board_core: the EQ refused the button's dry tap" severity error;
      cmd_ok  <= cmd_ok + n_ok;
      cmd_bad <= cmd_bad + n_bad;

      -- button: sampled every 2^G_BTN_LOG2 clocks (debounce). Low in G_BTN_LONG samples: the
      -- dry tap; released before that: the next input
      b_go_q <= b_go;
      if b_go = '1' then
        btn_dry <= '0';
      end if;
      btn_sy  <= btn_sy(0) & btn_n;
      btn_cnt <= btn_cnt + 1;
      if btn_cnt = 0 then
        btn_q <= btn_sy(1);
        if btn_sy(1) = '0' then
          if btn_held = G_BTN_LONG - 1 then
            btn_dry <= '1';
          end if;
          if btn_held < G_BTN_LONG then
            btn_held <= btn_held + 1;
          end if;
        else
          btn_held <= 0;
          if btn_q = '0' and btn_held < G_BTN_LONG then
            if sel >= 3 then sel <= "01"; else sel <= sel + 1; end if;
            g_sil  <= b2sl(sel = 2);
            byp    <= '0';
            switch := true;
          end if;
        end if;
      end if;

      -- input switch gap: the receiver's line is held low while gap /= 0
      if switch then
        gap <= (others => '1');
      elsif gap /= 0 then
        gap <= gap - 1;
      end if;

      -- bypass: the source starts again on the first out_tick after the gap
      if hold then
        src_hold <= '1';
      elsif byp = '0' or (gap = 0 and sys_out_tick = '1') then
        src_hold <= '0';
      end if;

      if rst = '1' then
        c_go     <= '0';
        st_req   <= '0';
        tst_go_r <= '0';
        cmd_ok   <= (others => '0');
        cmd_bad  <= (others => '0');
        n_fr1    <= (others => '0');
        n_fr2    <= (others => '0');
        src_na   <= '0';
        auto_idle <= '0';
        btn_dry  <= '0';
        b_go_q   <= '0';
        tg_valid <= '0';
        g_sil    <= '0';
        sel      <= to_unsigned(G_INPUT, 2);
        byp      <= '0';
        src_hold <= '0';
        gap      <= (others => '0');
        set_rate(G_FS_CODE);
      end if;
    end if;
  end process;

  tst_go  <= tst_go_r;
  tst_len <= tst_len_r;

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
      if byp = '1' then
        src_tick <= sys_ui_tick;              -- in step with the output
      else
        src_tick <= s(32);
      end if;
      -- glitch: the line is inverted for 2 clocks (~20 ns) in the middle of a UI
      -- (line edges follow src_tick by 2 clocks; the inversion is at +5, +6), so it
      -- always splits an interval: one coding violation.  (At an edge it would only
      -- move that edge.)
      gl_sr <= gl_sr(3 downto 0) & '0';     -- (loaded one clock after src_tick)
      if gl_req = '1' then
        gl_pend <= '1';
      elsif gl_pend = '1' and src_tick = '1' then
        gl_pend <= '0';
        gl_sr   <= "00110";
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

  src_rst <= rst or src_hold;

  u_src : entity work.spdif_tx
    port map (
      clk => clk, rst => src_rst, ui_tick => src_tick,
      sample_a => src_sa, sample_b => src_sb, sample_req => src_req,
      cs_bits => src_csx, spdif_o => src_o);

  -- channel-status bit 1 = non-audio on request ('N' command); with the bypass the rate
  -- is 48 kHz whatever 'R' says
  src_csx <= CS_TAB(3)(39 downto 2) & src_na & CS_TAB(3)(0) when byp = '1' else
             src_cs(39 downto 2) & src_na & src_cs(0);

  u_gen : entity work.testgen
    generic map (G_FS_CODE => G_FS_CODE, G_PINK => G_PINK)
    port map (
      clk => clk, rst => rst,
      req => src_req, smp_a => src_sa, smp_b => src_sb, sync => tg_sync,
      cmd_valid => tg_valid, cmd_ready => tg_ready, cmd_code => c_cmd,
      cmd_data => c_dat, cmd_ok => tg_ok, cmd_bad => tg_bad, sil => g_sil,
      st_wave => g_wave, st_route => g_route, st_atten => g_atten,
      st_k_a => g_k_a, st_k_b => g_k_b, st_f_inc => g_f_inc, st_sw_step => g_step,
      st_sw_lo => g_lo, st_sw_hi => g_hi, st_sw_count => g_count,
      st_gap => g_gap, st_opt => g_opt, st_seg => g_seg, st_seq_count => g_nseq);

  ---------------------------------------------------------------------------
  -- System under test
  ---------------------------------------------------------------------------
  u_sys : entity work.eq_rx_asrc
    generic map (
      G_CLK_HZ => G_CLK_HZ, G_OUT_DIV => G_OUT_DIV, G_LANES => G_LANES,
      G_KP_LAST => G_KP_LAST, G_DWELL_OFS => G_DWELL_OFS,
      G_LOCK_KP => G_LOCK_KP, G_EQ_STAGE_LOG2 => G_EQ_STAGE_LOG2,
      G_FIR_SEG_LOG2 => G_FIR_SEG_LOG2, G_FIR_SEGS => G_FIR_SEGS, G_FIR_D => G_FIR_D)
    port map (
      clk => clk, rst => rst, spdif_i => rx_line, spdif_o => spdif_out, spdif_o4 => out4,
      asrc_byp => byp,
      eq_start => e_start, eq_word => e_word, eq_commit => e_commit, eq_set_tap => e_tap,
      eq_switch => e_switch,
      eq_fopen => e_fopen, eq_fword => e_fword, eq_fseal => e_fseal,
      eq_data => e_dat, eq_busy => e_busy, eq_ok => e_ok, eq_bad => e_bad, eq_st => eq_st,
      eq_sat_node => sat_node, eq_sat_out => sat_out, eq_late => late,
      pk_snap => snap_i, pk_in_a => pk_in_a, pk_in_b => pk_in_b, pk_out_a => pk_out_a,
      pk_out_b => pk_out_b,
      mt_set => m_set, mt_data => c_dat, mt_st_on => m_on, mt_st_fade => m_fade, mt_st_rst => m_rst,
      out_valid => out_valid, out_a => out_a, out_b => out_b,
      out_tick => sys_out_tick, ui_tick => sys_ui_tick,
      rx_locked => rx_locked, rate => rx_rate, track_locked => trk_locked, muted => muted,
      rx_parity_err => par_err, rx_frame_err => frm_err,
      rx_cs_valid => cs_valid, rx_cs_bits => cs_bits, track_period => period);

  spdif_out4 <= out4;

  opt_keep <= rx_locked or not auto_idle;

  u_opt : entity work.idle_off
    generic map (G_CLK_HZ => G_CLK_HZ, G_OFF_MS => G_OPT_OFF_MS)
    port map (clk => clk, rst => rst, active => opt_keep, off => opt_off);

  p_opt : process (clk)
  begin
    if rising_edge(clk) then
      if opt_off = '1' then
        spdif_opt4 <= (others => '0');
      else
        spdif_opt4 <= out4;
      end if;
    end if;
  end process;

  ---------------------------------------------------------------------------
  -- EQ commands. The strobes come with c_go; c_dat holds while e_busy (the arbiter takes no
  -- frame). A long press of the button is a 'Y' of its own: dry, faded over 2^10 samples.
  ---------------------------------------------------------------------------
  e_start  <= c_go when c_cmd = CMD_EQ_START  else '0';
  e_word   <= c_go when c_cmd = CMD_EQ_WORD   else '0';
  e_commit <= c_go when c_cmd = CMD_EQ_COMMIT else '0';
  e_tap    <= b_go or c_go when c_cmd = CMD_EQ_TAP else b_go;
  e_switch <= c_go when c_cmd = CMD_EQ_SWITCH else '0';
  e_fopen  <= c_go when c_cmd = CMD_FIR_OPEN  else '0';
  e_fword  <= c_go when c_cmd = CMD_FIR_WORD  else '0';
  e_fseal  <= c_go when c_cmd = CMD_FIR_SEAL  else '0';
  e_dat    <= x"000000A" & "00" & TAP_DRY when b_go = '1' else c_dat;
  m_set    <= c_go when c_cmd = CMD_MUTE      else '0';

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
      if sat_out = '1' then n_satout <= n_satout + 1; end if;
      if sat_node = '1' then n_satnode <= n_satnode + 1; end if;
      if late = '1' then late_q <= '1'; end if;
      if cs_valid = '1' then cs_q <= cs_bits; end if;
      if rx_locked = '0' then cs_q <= (others => '0'); end if;
      if clr = '1' or rst = '1' then
        n_par    <= (others => '0');
        n_frm    <= (others => '0');
        n_rxunl  <= (others => '0');
        n_trkunl <= (others => '0');
        n_satout  <= (others => '0');
        n_satnode <= (others => '0');
        late_q    <= '0';
      end if;
      if rst = '1' then
        out_cnt   <= (others => '0');
        stat_trig <= '0';
        cs_q      <= (others => '0');
      end if;
    end if;
  end process;

  -- Status record, format 12 (little-endian; 16- and 32-bit fields on multiples of 2 / 4):
  --   0      format version (12)
  --   1      b0 rx locked, b1 tracker locked, b2 muted, b3 internal source on, b4 this
  --          record answers a 'T' command, b5 mute on ('M'), b6 its fade runs (b2 is the
  --          automatic mute: no valid input), b7 a late resampler sample since 'C'
  --   2      b2..0 rx rate code, b6..4 internal source rate code
  --   3      b1..0 selected input, b2 resampler bypass, b3 the mute is the reset's (no 'M'
  --          since), b4 activity on input 1, b5 activity on input 2, b6 the optical output is
  --          idle (dark), b7 auto idle is on ('i')
  --   4..7   G_CLK_HZ (nominal system clock, Hz)
  --   8..11  output sample counter
  --   12..15 tracker period (clocks per input sample, UQ16.16)
  --   16..19 parity errors    20..23 coding (frame) errors
  --   24..27 rx unlocks       28..31 tracker unlocks
  --   32..35 frames taken from port 1 (USB)   36..39 from port 2 (XIAO); checksum good
  --   40..43 commands accepted   44..47 commands rejected
  --   48..52 received channel status bits 0..39 (0 while unlocked)
  --   53     generator: b3..0 waveform, b4 channel A on, b5 channel B on
  --   54     generator attenuation, dB   55 sweeps started (mod 256)
  --   56..59 internal source NCO increment (UI rate = inc / 2^32 * clk)
  --   60..63 sine phase increment F
  --   64..65 generator k_a   66..67 k_b  (dual sine: tone = k * fs / 4096)
  --   68..69 sweep lo   70..71 sweep hi (Q5.11)   72..74 sweep step
  --   75     EQ: b2..0 log2 of the biquads per channel, b3 kind (always 1 = the Cmod
  --          A7's EQ)
  --   76..79, 80..83 EQ: CRC-32 of slot 0's, slot 1's upload (0: empty)
  --   84..87 EQ commits accepted
  --   88     path: b1..0 tap (0 chain, 1 dry, 2 FIR only), b2 the active slot, b3 a change is
  --          pending or running, b5..4 source (1 F0, 2 F1, 3 delayed input), b6 an IIR upload
  --          is open, b7 a FIR upload is open
  --   89     FIR: b0 F0 valid, b1 F1 valid, b2 bank of the open (or last) upload, b7..4 the
  --          processing's latency in output periods
  --   90..91 FIR taps per channel   92..93, 94..95 the path's delays D_A, D_B
  --   96..99, 100..103 CRC-32 that sealed F0, F1 (0 while invalid)   104..107 seals accepted
  --   108..111, 112..115 peak |sample| of A, B at the EQ's input since the last record
  --   116..119, 120..123 the same at its output, before the mute
  --   124..127 samples with a saturated output   128..131 with a saturated node in use (both
  --          cleared by 'C', like the counters at 16..31)
  --   132..133 generator gap 'P'
  --   134    measurement sequence: b2..0 segment (in a gap the next one; after the last sweep it
  --          stays), b3 running, to the end of the last gap, b4 loud ('O' b16)
  --   135    sequences started (mod 256)   136..137 pattern ('O' b15..0)
  --   138..231 board sensors: the `sens` port (cmoda7_sensors.vhd), 0 without them
  p_star : process (all)
    variable a : rec_t;
    constant CLK_U : unsigned(31 downto 0) := to_unsigned(G_CLK_HZ, 32);
    constant TAPS_U : unsigned(15 downto 0) := to_unsigned(N_TAPS, 16);
  begin
    a(0) := std_logic_vector(to_unsigned(ST_VERSION, 8));
    a(1) := late_q & m_fade & m_on & req_pend & b2sl(src_code /= 0) & muted & trk_locked & rx_locked;
    a(2) := '0' & std_logic_vector(src_code) & '0' & std_logic_vector(rx_rate);
    a(3) := auto_idle & opt_off & act2 & act1 & m_rst & byp & std_logic_vector(sel);
    for i in 0 to 3 loop
      a(4 + i)  := std_logic_vector(CLK_U(8 * i + 7 downto 8 * i));
      a(8 + i)  := std_logic_vector(out_cnt(8 * i + 7 downto 8 * i));
      a(12 + i) := std_logic_vector(period(8 * i + 7 downto 8 * i));
      a(16 + i) := std_logic_vector(n_par(8 * i + 7 downto 8 * i));
      a(20 + i) := std_logic_vector(n_frm(8 * i + 7 downto 8 * i));
      a(24 + i) := std_logic_vector(n_rxunl(8 * i + 7 downto 8 * i));
      a(28 + i) := std_logic_vector(n_trkunl(8 * i + 7 downto 8 * i));
      a(32 + i) := std_logic_vector(n_fr1(8 * i + 7 downto 8 * i));
      a(36 + i) := std_logic_vector(n_fr2(8 * i + 7 downto 8 * i));
      a(40 + i) := std_logic_vector(cmd_ok(8 * i + 7 downto 8 * i));
      a(44 + i) := std_logic_vector(cmd_bad(8 * i + 7 downto 8 * i));
      a(56 + i) := std_logic_vector(ui_inc(8 * i + 7 downto 8 * i));
      a(60 + i) := std_logic_vector(g_f_inc(8 * i + 7 downto 8 * i));
      a(76 + i) := eq_st.crc0(8 * i + 7 downto 8 * i);
      a(80 + i) := eq_st.crc1(8 * i + 7 downto 8 * i);
      a(84 + i) := std_logic_vector(eq_st.commits(8 * i + 7 downto 8 * i));
      a(96 + i) := eq_st.fcrc0(8 * i + 7 downto 8 * i);
      a(100 + i) := eq_st.fcrc1(8 * i + 7 downto 8 * i);
      a(104 + i) := std_logic_vector(eq_st.seals(8 * i + 7 downto 8 * i));
      a(111 + 4 * i) := (others => '0');                      -- top bytes of the peaks
      a(124 + i) := std_logic_vector(n_satout(8 * i + 7 downto 8 * i));
      a(128 + i) := std_logic_vector(n_satnode(8 * i + 7 downto 8 * i));
    end loop;
    for i in 0 to 1 loop
      a(68 + i) := std_logic_vector(g_lo(8 * i + 7 downto 8 * i));
      a(70 + i) := std_logic_vector(g_hi(8 * i + 7 downto 8 * i));
      a(90 + i) := std_logic_vector(TAPS_U(8 * i + 7 downto 8 * i));
      a(92 + i) := std_logic_vector(eq_st.d_a(8 * i + 7 downto 8 * i));
      a(94 + i) := std_logic_vector(eq_st.d_b(8 * i + 7 downto 8 * i));
      a(132 + i) := std_logic_vector(g_gap(8 * i + 7 downto 8 * i));
      a(136 + i) := g_opt(8 * i + 7 downto 8 * i);
    end loop;
    for i in 0 to 4 loop
      a(48 + i) := cs_q(8 * i + 7 downto 8 * i);
    end loop;
    a(53) := "00" & g_route(1) & g_route(0) & '0' & std_logic_vector(g_wave);
    a(54) := '0' & std_logic_vector(g_atten);
    a(55) := std_logic_vector(g_count);
    a(64) := std_logic_vector(g_k_a(7 downto 0));
    a(65) := "0000" & std_logic_vector(g_k_a(11 downto 8));
    a(66) := std_logic_vector(g_k_b(7 downto 0));
    a(67) := "0000" & std_logic_vector(g_k_b(11 downto 8));
    for i in 0 to 2 loop
      a(72 + i) := std_logic_vector(g_step(8 * i + 7 downto 8 * i));
      a(108 + i) := std_logic_vector(pk_in_a(8 * i + 7 downto 8 * i));
      a(112 + i) := std_logic_vector(pk_in_b(8 * i + 7 downto 8 * i));
      a(116 + i) := std_logic_vector(pk_out_a(8 * i + 7 downto 8 * i));
      a(120 + i) := std_logic_vector(pk_out_b(8 * i + 7 downto 8 * i));
    end loop;
    a(75) := "0000" & std_logic_vector(to_unsigned(EQ_KIND, 1))
             & std_logic_vector(to_unsigned(EQ_SL, 3));
    a(88) := eq_st.fopen & eq_st.opn & eq_st.src & eq_st.change & eq_st.bank & eq_st.tap;
    a(89) := std_logic_vector(to_unsigned(LAT_PERIODS, 4)) & '0' & eq_st.fbank & eq_st.fvalid;
    a(134) := "000" & g_opt(16) & b2sl(g_wave = TG_WAVE_SEQ) & std_logic_vector(g_seg);
    a(135) := std_logic_vector(g_nseq);
    for i in 0 to LEN_SENS - 1 loop
      a(LEN_STATUS - LEN_SENS + i) := sens(8 * i + 7 downto 8 * i);
    end loop;
    st_arr <= a;
  end process;

  ---------------------------------------------------------------------------
  -- Record sender: snapshot -> shift register -> UART transmitter (one for both TX pins)
  ---------------------------------------------------------------------------
  snap_i <= stat_pend and not rec_on and not rst;
  snap   <= snap_i;

  p_rec : process (clk)
    variable b : byte_t;
  begin
    if rising_edge(clk) then
      take <= '0';
      if rec_on = '0' then
        if stat_pend = '1' then
          rec       <= st_arr;
          rec_on    <= '1';
          rec_pos   <= 0;
          stat_pend <= '0';
          req_pend  <= '0';
        end if;
      elsif tx_ready = '1' and take = '0' then
        -- one byte per slot of the transmitter's holding register
        case rec_pos is
          when 0              => b := PK_SYNC0;
          when 1              => b := PK_SYNC1;
          when 2              => b := PK_STATUS;
          when 3              => b := std_logic_vector(st_seq);
          when 4              => b := std_logic_vector(to_unsigned(LEN_STATUS, 8));
          when LEN_STATUS + 5 => b := crc(15 downto 8);
          when LEN_STATUS + 6 => b := crc(7 downto 0);
          when others         => b := rec(0);
        end case;
        if rec_pos < 2 then
          crc <= (others => '1');
        elsif rec_pos < LEN_STATUS + 5 then
          crc <= crc16_upd(crc, b);
        end if;
        if rec_pos >= 5 then
          rec(0 to LEN_STATUS - 2) <= rec(1 to LEN_STATUS - 1);
        end if;
        tx_byte <= b;
        take    <= '1';
        if rec_pos = LEN_STATUS + 6 then
          rec_on <= '0';
          st_seq <= st_seq + 1;
        else
          rec_pos <= rec_pos + 1;
        end if;
      end if;

      -- requests (after the sender, so one on the clock of a snapshot isn't lost: the
      -- next record answers it)
      if stat_trig = '1' or st_req = '1' then
        stat_pend <= '1';
      end if;
      if st_req = '1' then
        req_pend <= '1';
      end if;

      if rst = '1' then
        rec_on    <= '0';
        take      <= '0';
        stat_pend <= '0';
        req_pend  <= '0';
        st_seq    <= (others => '0');
      end if;
    end if;
  end process;

  u_utx : entity work.st_uart_tx
    port map (
      clk => clk, rst => rst, tick => bd_tick, in_valid => take, in_data => tx_byte,
      in_ready => tx_ready, txd => txd);

  ---------------------------------------------------------------------------
  -- LEDs (the board top maps them; cmoda7_top: LD1 and the RGB LED): led(0) rx locked,
  -- led(1) tracker locked, led(2) not muted in any way, led(5..3) rx rate code, led(7..6) the selected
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
               & (not muted and not m_on) & trk_locked & rx_locked;
    end if;
  end process;
  led <= led_r;

end architecture;
