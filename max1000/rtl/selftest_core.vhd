-- MAX1000 self-test core (everything except the PLL and the reset; see
-- max1000_selftest_top). Format and usage: max1000/README.md, "Self-test".
--
--   internal S/PDIF source -> eq_rx_asrc -> 48 kHz output stream -> UART packets -> PC
--          |                      `-> spdif_out (S/PDIF, 48 kHz)
--          `-> test_out (copy of the source line, for a scope)
--
-- Source: spdif_tx whose ui_tick is the carry of a 32-bit NCO (rate 128 * fs * (1 + ppm)
-- from the system clock; single UIs jitter by one clock, as a real source's would by
-- its own jitter). Channel A/B carry -1 dBFS sines from a quarter-wave table
-- (selftest_sine_pkg) with integer phase steps k_a/k_b per frame on a 4096-point
-- period: tone = k * fs / 4096, exactly periodic, no phase-truncation spurs. k is the
-- odd number nearest to 997 Hz (A) / 1503 Hz (B) at the selected rate.
-- Both the source and the output run from the same clock, so the output tone is known
-- exactly: cycles per output sample = k * ui_inc / 2^40 (host: f = 48000 * that, in
-- nominal-48 kHz units).
--
-- Control: rate at reset = G_FS_CODE with G_PPM offset; UART commands change the rate
-- (code 0 = source off: the line stays low), the NCO increment, the stream mode, and
-- clear the counters, set channel-status bit 1 (non-audio: the output must mute), or
-- inject one 2-clock glitch on the source line (a coding violation: must be concealed);
-- USER_BTN cycles 32 -> 44.1 -> 48 -> 88.2 -> 96 kHz -> off.
--
-- Stream (UART 8N1, G_BAUD): packets "A5 5A type seq len payload crc_hi crc_lo", CRC-16/
-- CCITT-FALSE over type..payload.
--   'S' stereo audio: 16 frames x (A, B) 24-bit little-endian, then a flags byte
--   'A'/'B' mono audio: 16 samples of one channel, then flags
--       flags: b0 a sample of this packet was muted, b1 rx locked, b2 tracker locked,
--              b3 source on (b1..b3 at the last sample)
--   'T' status, 42 bytes, every 2^G_STATUS_LOG2 outputs (see the st_arr process).
-- An audio packet is skipped whole (seq still advances, drop counter +1) if the byte
-- FIFO lacks room at its start; a status record likewise (status drop counter).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.eq_pkg.all;
use work.selftest_pkg.all;
use work.selftest_sine_pkg.all;

entity selftest_core is
  generic (
    G_CLK_HZ      : natural := 98_307_692;
    G_FS_CODE     : natural := 2;           -- source after reset: 0 off, 1..5 = 32 .. 96 kHz
    G_PPM         : integer := 150;         -- source clock offset (table rates)
    G_BAUD        : natural := 6_000_000;
    G_STATUS_LOG2 : natural := 12;          -- status record every 2^n outputs (85 ms)
    G_BTN_LOG2    : natural := 20;          -- button sampled every 2^n clocks (10.7 ms)
    G_HEART_BIT   : natural := 25;          -- heartbeat LED = this bit of a clock counter
    G_KP_LAST     : natural := 13;          -- asrc_track gears (hardware defaults)
    G_DWELL_OFS   : natural := 2;
    G_LOCK_KP     : natural := 6
  );
  port (
    clk, rst  : in  std_logic;
    uart_rxd  : in  std_logic;              -- from the PC (asynchronous)
    uart_txd  : out std_logic;              -- to the PC
    btn_n     : in  std_logic;              -- user button, low = pressed (asynchronous)
    spdif_out : out std_logic;              -- eq_rx_asrc S/PDIF output
    test_out  : out std_logic;              -- copy of the internal source line
    led       : out std_logic_vector(7 downto 0)
  );
end entity;

architecture rtl of selftest_core is

  constant UI_TAB : u32_arr_t := ui_inc_table(G_PPM, G_CLK_HZ);
  constant KA_TAB : u12_arr_t := tone_k_table(997);
  constant KB_TAB : u12_arr_t := tone_k_table(1503);
  constant CS_TAB : cs_arr_t  := cs_table;

  subtype byte_t is std_logic_vector(7 downto 0);

  -- source control
  signal src_code : unsigned(2 downto 0) := to_unsigned(G_FS_CODE, 3);
  signal ui_inc   : unsigned(31 downto 0) := UI_TAB(G_FS_CODE);
  signal k_a      : unsigned(11 downto 0) := KA_TAB(G_FS_CODE);
  signal k_b      : unsigned(11 downto 0) := KB_TAB(G_FS_CODE);
  signal src_cs   : std_logic_vector(39 downto 0) := CS_TAB(G_FS_CODE);
  signal mode     : unsigned(1 downto 0) := "00";
  signal src_na   : std_logic := '0';     -- source sends channel-status bit 1 (non-audio)
  signal src_csx  : std_logic_vector(39 downto 0);
  signal gl_req   : std_logic := '0';     -- strobe: one glitch on the source line
  signal gl_pend  : std_logic := '0';     -- glitch requested, waiting for a UI start
  signal gl_sr    : std_logic_vector(4 downto 0) := (others => '0');

  -- source
  signal nco      : unsigned(31 downto 0) := (others => '0');
  signal src_tick : std_logic := '0';
  signal src_req  : std_logic;
  signal src_o    : std_logic;
  signal src_line : std_logic := '0';
  signal src_sa   : sample_t := (others => '0');
  signal src_sb   : sample_t := (others => '0');
  signal ph_a     : unsigned(11 downto 0) := (others => '0');
  signal ph_b     : unsigned(11 downto 0) := to_unsigned(1024, 12);   -- B starts 90 deg later
  signal sg_st    : natural range 0 to 5 := 0;
  signal sg_neg   : std_logic := '0';

  type rom_t is array (0 to SINE_Q_N - 1) of std_logic_vector(SINE_W - 1 downto 0);
  function init_rom return rom_t is
    variable r : rom_t;
  begin
    for i in r'range loop
      r(i) := std_logic_vector(to_unsigned(SINE_Q(i), SINE_W));
    end loop;
    return r;
  end function;
  signal rom      : rom_t := init_rom;
  signal rom_addr : natural range 0 to SINE_Q_N - 1 := 0;
  signal rom_q    : std_logic_vector(SINE_W - 1 downto 0) := (others => '0');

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
  type fifo_t is array (0 to 1023) of byte_t;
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

begin

  ---------------------------------------------------------------------------
  -- Control: commands, button
  ---------------------------------------------------------------------------
  u_urx : entity work.st_uart_rx
    generic map (G_CLK_HZ => G_CLK_HZ, G_BAUD => G_BAUD)
    port map (clk => clk, rst => rst, rxd => uart_rxd, valid => rx_valid, data => rx_data);

  p_ctrl : process (clk)
    procedure set_rate(code : natural) is
    begin
      src_code <= to_unsigned(code, 3);
      ui_inc   <= UI_TAB(code);
      k_a      <= KA_TAB(code);
      k_b      <= KB_TAB(code);
      src_cs   <= CS_TAB(code);
    end procedure;
    variable nxt : natural range 0 to 7;
  begin
    if rising_edge(clk) then
      c_go   <= '0';
      clr    <= '0';
      gl_req <= '0';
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
              cmd_bad <= cmd_bad + 1;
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

      if c_go = '1' then
        if c_cmd = CMD_RATE and unsigned(c_d0) <= 5 then
          set_rate(to_integer(unsigned(c_d0(2 downto 0))));
          cmd_ok <= cmd_ok + 1;
        elsif c_cmd = CMD_UIINC then
          ui_inc <= unsigned(std_logic_vector'(c_d3 & c_d2 & c_d1 & c_d0));
          cmd_ok <= cmd_ok + 1;
        elsif c_cmd = CMD_MODE then
          mode   <= unsigned(c_d0(1 downto 0));
          cmd_ok <= cmd_ok + 1;
        elsif c_cmd = CMD_CLEAR then
          clr    <= '1';
          cmd_ok <= cmd_ok + 1;
        elsif c_cmd = CMD_NONAUD then
          src_na <= c_d0(0);
          cmd_ok <= cmd_ok + 1;
        elsif c_cmd = CMD_GLITCH then
          gl_req <= '1';
          cmd_ok <= cmd_ok + 1;
        else
          cmd_bad <= cmd_bad + 1;
        end if;
      end if;

      -- button: sampled every 2^G_BTN_LOG2 clocks (debounce), press cycles the rate
      btn_sy  <= btn_sy(0) & btn_n;
      btn_cnt <= btn_cnt + 1;
      if btn_cnt = 0 then
        btn_q <= btn_sy(1);
        if btn_q = '1' and btn_sy(1) = '0' then
          if src_code >= 5 then nxt := 0; else nxt := to_integer(src_code) + 1; end if;
          set_rate(nxt);
        end if;
      end if;

      if rst = '1' then
        c_st    <= 0;
        c_go    <= '0';
        cmd_ok  <= (others => '0');
        cmd_bad <= (others => '0');
        mode    <= "00";
        src_na  <= '0';
        set_rate(G_FS_CODE);
      end if;
    end if;
  end process;

  ---------------------------------------------------------------------------
  -- Source: NCO -> spdif_tx, sine generator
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

  p_rom : process (clk)
  begin
    if rising_edge(clk) then
      rom_q <= rom(rom_addr);
    end if;
  end process;

  -- After each frame start: advance both phases, then look up A and B (the samples are
  -- latched at the next frame start, a whole frame later).
  p_sine : process (clk)
    procedure lookup(ph : unsigned(11 downto 0)) is
      variable j : unsigned(9 downto 0);
    begin
      j := ph(9 downto 0);
      if ph(10) = '1' then
        j := not j;                       -- 1023 - j
      end if;
      rom_addr <= to_integer(j);
      sg_neg   <= ph(11);
    end procedure;
    variable s : sample_t;
  begin
    if rising_edge(clk) then
      s := signed(std_logic_vector'('0' & rom_q));
      if sg_neg = '1' then
        s := -s;
      end if;
      case sg_st is
        when 0 =>
          if src_req = '1' then
            ph_a  <= ph_a + k_a;
            ph_b  <= ph_b + k_b;
            sg_st <= 1;
          end if;
        when 1 =>
          lookup(ph_a);
          sg_st <= 2;
        when 2 =>
          sg_st <= 3;                     -- rom_q valid next clock
        when 3 =>
          src_sa <= s;
          lookup(ph_b);
          sg_st  <= 4;
        when 4 =>
          sg_st <= 5;
        when 5 =>
          src_sb <= s;
          sg_st  <= 0;
      end case;
      if rst = '1' then
        sg_st <= 0;
        ph_a  <= (others => '0');
        ph_b  <= to_unsigned(1024, 12);
      end if;
    end if;
  end process;

  test_out <= src_line;

  ---------------------------------------------------------------------------
  -- System under test
  ---------------------------------------------------------------------------
  u_sys : entity work.eq_rx_asrc
    generic map (
      G_CLK_HZ => G_CLK_HZ, G_KP_LAST => G_KP_LAST, G_DWELL_OFS => G_DWELL_OFS,
      G_LOCK_KP => G_LOCK_KP)
    port map (
      clk => clk, rst => rst, spdif_i => src_line, spdif_o => spdif_out,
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

  -- Status record (little-endian fields):
  --   0     flags: b0 rx locked, b1 tracker locked, b2 muted, b3 source on, b5..4 mode
  --   1     b2..0 rx rate code, b6..4 source rate code
  --   2..5  tracker period (clocks per input sample, UQ16.16, sampled at the record start)
  --   6..7  parity errors     8..9  coding (frame) errors
  --   10..11 rx unlocks       12..13 tracker unlocks
  --   14..15 audio packets dropped (FIFO full)
  --   16..20 received channel status bits 0..39 (0 while unlocked)
  --   21..24 source NCO increment (UI rate = inc / 2^32 * clk)
  --   25..26 k_a   27..28 k_b  (tone = k * fs / 4096)
  --   29..32 output sample counter
  --   33 commands accepted   34 commands rejected
  --   35 status records dropped   36 FIFO overflows (must stay 0)
  --   37 format version   38..41 G_CLK_HZ (nominal system clock, Hz)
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
    end loop;
    for i in 0 to 1 loop
      a(6 + i)  := std_logic_vector(n_par(8 * i + 7 downto 8 * i));
      a(8 + i)  := std_logic_vector(n_frm(8 * i + 7 downto 8 * i));
      a(10 + i) := std_logic_vector(n_rxunl(8 * i + 7 downto 8 * i));
      a(12 + i) := std_logic_vector(n_trkunl(8 * i + 7 downto 8 * i));
      a(14 + i) := std_logic_vector(n_drop(8 * i + 7 downto 8 * i));
    end loop;
    for i in 0 to 4 loop
      a(16 + i) := cs_q(8 * i + 7 downto 8 * i);
    end loop;
    a(25) := std_logic_vector(k_a(7 downto 0));
    a(26) := "0000" & std_logic_vector(k_a(11 downto 8));
    a(27) := std_logic_vector(k_b(7 downto 0));
    a(28) := "0000" & std_logic_vector(k_b(11 downto 8));
    a(33) := std_logic_vector(cmd_ok);
    a(34) := std_logic_vector(cmd_bad);
    a(35) := std_logic_vector(n_sdrop);
    a(36) := std_logic_vector(n_ovf);
    a(37) := std_logic_vector(to_unsigned(ST_VERSION, 8));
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
                if used > 1024 - 128 then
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
            if used > 1024 - 64 then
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
            when 11 => bt := "0000" & b2sl(src_code /= 0) & trk_locked & rx_locked & mute_any;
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
        if used /= 1024 then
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
  -- LEDs: 1 rx locked, 2 tracker locked, 3 unmuted, 4..6 rx rate code, 7 source on,
  -- 8 heartbeat
  ---------------------------------------------------------------------------
  p_led : process (clk)
  begin
    if rising_edge(clk) then
      heart <= heart + 1;
      led_r <= heart(G_HEART_BIT) & b2sl(src_code /= 0) & std_logic_vector(rx_rate)
               & (not muted) & trk_locked & rx_locked;
    end if;
  end process;
  led <= led_r;

end architecture;
