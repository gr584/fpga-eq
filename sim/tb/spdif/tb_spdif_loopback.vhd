-- spdif_tx -> channel model -> spdif_rx loopback.
--
-- The transmitter runs on its own clock at exactly 128 * fs * (1 + ppm) (ui_tick = '1');
-- the receiver at 98.304 MHz.  The channel adds a fixed delay, uniform random edge
-- jitter (+/- jitter_ps per edge) and duty-cycle distortion (rising edges delayed by
-- dcd_pct % of a UI plus dcd_ps against falling edges; a negative total delays the
-- falling edges instead).  It can also flip biphase cells (bit errors), inject short
-- glitches (line inverted for glitch_ps) and kill the line.
--
-- Tests:
--   loopback         samples, V/U, block_start, cs_bits, rate, frame_time spacing
--   parity_vu        injected bit errors -> parity_err + repeated sample; V/U = 1
--   glitch           single short glitches (coding violations) at several places in
--                    the frame: no frame lost (the damaged frame is concealed with the
--                    previous / partially received samples), frame_time spacing kept,
--                    no unlock
--   loss_relock      line dead -> unlock within ~1 us, relock after it returns
--   rate_change      tx clock switches rate while running -> relock at the new rate
--   unsupported_rate 176.4 / 192 kHz -> never locked, rate stays RATE_UNKNOWN
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;

library vunit_lib;
context vunit_lib.vunit_context;

library eq;
use eq.eq_pkg.all;
use eq.tb_spdif_pkg.all;

entity tb_spdif_loopback is
  generic (
    runner_cfg : string;
    fs_hz      : natural := 48000;
    ppm        : integer := 0;
    jitter_ps  : natural := 2000;
    dcd_pct    : natural := 20;
    dcd_ps     : integer := 0;      -- extra duty-cycle distortion (absolute, signed)
    glitch_ps  : natural := 20000;  -- glitch test: width of each glitch
    n_frames   : natural := 400;    -- frames to verify (loopback test)
    seed       : positive := 1
  );
end entity;

architecture tb of tb_spdif_loopback is
  constant RX_HZ     : real := 98.304e6;
  constant T_RX_FS   : real := 1.0e15 / RX_HZ;
  constant BASE_DLY  : time := 30 ns;
  constant HIST      : natural := 1024;

  type real_arr is array (0 to HIST - 1) of real;
  type sl_arr is array (0 to HIST - 1) of std_logic;

  signal clk_rx, clk_tx : std_logic := '0';
  signal rst_rx, rst_tx : std_logic := '1';
  signal timebase       : time_t := (others => '0');
  signal tx_freq        : real := 128.0 * real(fs_hz) * (1.0 + real(ppm) * 1.0e-6);

  -- tx
  signal tx_sa, tx_sb   : sample_t := (others => '0');
  signal tx_req         : std_logic;
  signal tx_out         : std_logic;
  signal tx_n           : integer := -1;          -- newest frame started on the line
  signal t_start        : real_arr := (others => 0.0);  -- fs, tx edge emitting UI 0
  signal f_start        : real_arr := (others => 0.0);  -- tx_freq at frame start
  signal pol            : sl_arr := (others => '0');    -- inversion state at frame start

  -- channel
  signal inv            : std_logic := '0';
  signal kill           : std_logic := '0';
  signal parity_mode    : boolean := false;
  signal glitch_mode    : boolean := false;
  signal glitch         : std_logic := '0';
  signal line_in        : std_logic;
  signal rx_in          : std_logic := '0';
  signal rx_pin         : std_logic;

  -- rx
  signal locked         : std_logic;
  signal rate           : rate_t;
  signal frame_valid    : std_logic;
  signal frame_time     : time_t;
  signal sample_a       : sample_t;
  signal sample_b       : sample_t;
  signal v_a, v_b, u_a, u_b : std_logic;
  signal block_start    : std_logic;
  signal cs_valid       : std_logic;
  signal cs_bits        : std_logic_vector(39 downto 0);
  signal parity_err     : std_logic;
  signal frame_err      : std_logic;

  -- checker results
  signal checked        : natural := 0;    -- frames verified since start
  signal synced         : boolean := false;
  signal last_m         : integer := -1;
  signal n_pe, n_fe     : natural := 0;
  signal n_fv           : natural := 0;
  signal n_csv, n_bs    : natural := 0;
  signal n_unlock       : natural := 0;
  signal n_err          : natural := 0;    -- checker mismatches
  signal n_conc         : natural := 0;    -- glitch test: channels replaced by the previous sample
  signal n_glf          : natural := 0;    -- glitch test: glitch frames checked
  signal ever_locked    : boolean := false;
  signal ever_rate      : boolean := false;  -- rate /= RATE_UNKNOWN seen
  signal ft_dev_max     : real := 0.0;     -- max |frame_time diff - true period|, clocks
  signal off_min, off_max : real := 0.0;   -- frame_time - tx preamble time, ns
  signal lat_min, lat_max : real := 0.0;   -- frame_valid - (tx preamble + 128 UI), ns

  -- Bit-error / V-U injection plan (parity_vu test): UI positions in the frame where
  -- the channel inverts the rest of the stream (adds/removes one mid-cell transition).
  function flip_at(n : integer; pos : natural) return boolean is
  begin
    case n is
      when 60  => return pos = 19 or pos = 127;   -- A sample bit 5, B parity bit
      when 70  => return pos = 57 or pos = 59;    -- A: V and U
      when 80  => return pos = 121 or pos = 123;  -- B: V and U
      when 90  => return pos = 55;                -- A sample MSB (stream inverted after)
      when 93  => return pos = 73;                -- B sample LSB (inversion undone)
      when 100 => return pos = 61;                -- A C bit
      when others => return false;
    end case;
  end function;
  function perr_a(n : integer) return boolean is
  begin
    return n = 60 or n = 90 or n = 100;
  end function;
  function perr_b(n : integer) return boolean is
  begin
    return n = 60 or n = 93;
  end function;
  constant N_PERR : natural := 5;

  -- Glitch plan (glitch test): frame -> UI position of a short glitch (mid-UI),
  -- frames 100, 120, .. 240 (lock is reached well before frame 100).
  function glitch_at(n : integer; pos : natural) return boolean is
  begin
    case n - 40 is
      when 60  => return pos = 31;    -- A audio data
      when 80  => return pos = 95;    -- B audio data
      when 100 => return pos = 1;     -- A preamble, first (3 UI) interval
      when 120 => return pos = 66;    -- B preamble, first interval
      when 140 => return pos = 126;   -- B parity cell (last cell before the next preamble)
      when 160 => return pos = 57;    -- A V/U cells
      when 180 => return pos = 4;     -- A preamble, second interval
      when 200 => return pos = 69;    -- B preamble, third interval
      when others => return false;
    end case;
  end function;
  function glitch_frame(n : integer) return boolean is
  begin
    return n >= 100 and n <= 240 and n mod 20 = 0;
  end function;
  constant N_GLITCH : natural := 8;

  -- time -> real femtoseconds without integer overflow
  function to_fs(t : time) return real is
    variable n_ns : integer;
  begin
    n_ns := t / 1 ns;
    return real(n_ns) * 1.0e6 + real((t - n_ns * 1 ns) / 1 fs);
  end function;

begin

  ---------------------------------------------------------------------------
  -- Clocks (absolute edge times: no accumulated rounding)
  ---------------------------------------------------------------------------
  p_clk_rx : process
    variable k : real := 0.0;
  begin
    k := k + 1.0;
    wait for (1 fs * (k * T_RX_FS)) - now;
    clk_rx <= '1';
    wait for (1 fs * ((k + 0.5) * T_RX_FS)) - now;
    clk_rx <= '0';
  end process;

  p_clk_tx : process
    variable t : real := 0.0;
  begin
    t := t + 0.5e15 / tx_freq;
    wait for (1 fs * t) - now;
    clk_tx <= not clk_tx;
  end process;

  p_tb : process (clk_rx)
  begin
    if rising_edge(clk_rx) then
      timebase <= timebase + 1;
    end if;
  end process;

  ---------------------------------------------------------------------------
  -- Transmitter and its sample source
  ---------------------------------------------------------------------------
  dut_tx : entity eq.spdif_tx
    port map (
      clk => clk_tx, rst => rst_tx, ui_tick => '1',
      sample_a => tx_sa, sample_b => tx_sb, sample_req => tx_req,
      cs_bits => TB_CS, spdif_o => tx_out);

  p_txsrc : process (clk_tx)
    variable n      : natural := 0;
    variable cur    : integer := -1;
    variable pos    : natural := 0;
    variable t_prev : real := 0.0;
  begin
    if rising_edge(clk_tx) then
      if rst_tx = '1' then
        n     := 0;
        tx_sa <= gen_sample(0, 0);
        tx_sb <= gen_sample(0, 1);
      else
        if tx_req = '1' then
          -- frame n started (UI 0 emitted) at the previous edge
          t_start(n mod HIST) <= t_prev;
          f_start(n mod HIST) <= tx_freq;
          pol(n mod HIST)     <= inv;
          tx_n  <= n;
          cur   := n;
          n     := n + 1;
          tx_sa <= gen_sample(n, 0);
          tx_sb <= gen_sample(n, 1);
          pos   := 1;
        else
          pos := pos + 1;
        end if;
        if parity_mode and flip_at(cur, pos) then
          inv <= not inv;
        end if;
        -- UI `pos` goes onto the line at this edge: glitch in the middle of it
        if glitch_mode and glitch_at(cur, pos) then
          glitch <= transport '1' after BASE_DLY + (1 fs * (0.5e15 / tx_freq)),
                              '0' after BASE_DLY + (1 fs * (0.5e15 / tx_freq)) + glitch_ps * 1 ps;
        end if;
      end if;
      t_prev := to_fs(now);
    end if;
  end process;

  ---------------------------------------------------------------------------
  -- Channel: delay + jitter + duty-cycle distortion
  ---------------------------------------------------------------------------
  line_in <= (tx_out xor inv) and not kill;

  p_chan : process
    variable s1, s2 : positive := seed;
    variable r      : real;
    variable d      : time;
    variable dcd    : real;
    variable cur    : std_logic := '0';
  begin
    s2 := seed + 17;
    loop
      wait on line_in;
      -- ignore zero-width (delta-cycle) glitches when inv and tx_out change together
      wait for 1 ps;
      next when line_in = cur;
      cur := line_in;
      uniform(s1, s2, r);
      d := BASE_DLY + (1 fs * ((2.0 * r - 1.0) * real(jitter_ps) * 1000.0));
      dcd := real(dcd_pct) * 0.01 * 1.0e15 / tx_freq + real(dcd_ps) * 1000.0;  -- fs
      if line_in = '1' and dcd > 0.0 then
        d := d + 1 fs * dcd;
      elsif line_in = '0' and dcd < 0.0 then
        d := d - 1 fs * dcd;
      end if;
      rx_in <= transport cur after d - 1 ps;
    end loop;
  end process;

  rx_pin <= rx_in xor glitch;

  ---------------------------------------------------------------------------
  -- Receiver
  ---------------------------------------------------------------------------
  dut_rx : entity eq.spdif_rx
    generic map (G_CLK_HZ => 98_304_000)
    port map (
      clk => clk_rx, rst => rst_rx, timebase => timebase, spdif_i => rx_pin,
      locked => locked, rate => rate, frame_valid => frame_valid,
      frame_time => frame_time, sample_a => sample_a, sample_b => sample_b,
      v_a => v_a, v_b => v_b, u_a => u_a, u_b => u_b, block_start => block_start,
      cs_valid => cs_valid, cs_bits => cs_bits, parity_err => parity_err,
      frame_err => frame_err);

  ---------------------------------------------------------------------------
  -- Checker
  ---------------------------------------------------------------------------
  p_check : process (clk_rx)
    variable m        : integer := -1;
    variable sync_v   : boolean := false;
    variable lock_d   : std_logic := '0';
    variable ea, eb   : sample_t;
    variable last_a, last_b : sample_t;
    variable prev_ft  : time_t;
    variable prev_ok  : boolean := false;
    variable dev, per : real;
    variable off, lat : real;
    variable first_off, first_lat : boolean := true;
    variable found    : boolean;
    variable nerr     : natural := 0;
    variable gl       : boolean;
    variable nconc, nglf : natural := 0;

    procedure fail(msg : string) is
    begin
      nerr  := nerr + 1;
      n_err <= nerr;
      if nerr <= 20 then
        error("frame " & integer'image(m) & ": " & msg);
      end if;
    end procedure;
  begin
    if rising_edge(clk_rx) then
      if parity_err = '1' then
        n_pe <= n_pe + 1;
      end if;
      if frame_err = '1' then
        n_fe <= n_fe + 1;
      end if;
      if locked = '1' then
        ever_locked <= true;
      end if;
      if rate /= RATE_UNKNOWN then
        ever_rate <= true;
      end if;
      if lock_d = '1' and locked = '0' then
        n_unlock <= n_unlock + 1;
        sync_v   := false;
        prev_ok  := false;
      end if;
      lock_d := locked;

      if frame_valid = '1' then
        n_fv <= n_fv + 1;
        if locked = '0' then
          fail("frame_valid while unlocked");
        end if;
        if not sync_v then
          -- find which transmitted frame this is
          found := false;
          for k in 0 to 8 loop
            if tx_n - k >= 1 and sample_a = gen_sample(tx_n - k, 0) and
               sample_b = gen_sample(tx_n - k, 1) then
              m := tx_n - k;
              found := true;
              exit;
            end if;
          end loop;
          if found then
            sync_v := true;
            last_a := gen_sample(m - 1, 0);
            last_b := gen_sample(m - 1, 1);
          else
            fail("first frame after lock matches no transmitted frame");
          end if;
          prev_ok := false;
        else
          m := m + 1;
        end if;

        if sync_v then
          -- samples (a parity error repeats the channel's previous sample)
          ea := gen_sample(m, 0);
          eb := gen_sample(m, 1);
          if parity_mode and perr_a(m) then
            ea := last_a;
          end if;
          if parity_mode and perr_b(m) then
            eb := last_b;
          end if;
          -- a frame hit by a glitch is concealed: each channel is either the received
          -- sample or the previous one (at most one channel per glitch is lost)
          gl := glitch_mode and glitch_frame(m);
          if gl then
            if sample_a /= ea and sample_a = last_a then
              ea    := last_a;
              nconc := nconc + 1;
            end if;
            if sample_b /= eb and sample_b = last_b then
              eb    := last_b;
              nconc := nconc + 1;
            end if;
            nglf   := nglf + 1;
            n_conc <= nconc;
            n_glf  <= nglf;
          end if;
          last_a := ea;
          last_b := eb;
          if sample_a /= ea then
            fail("sample_a " & to_hstring(std_logic_vector(sample_a)) & " /= " &
                 to_hstring(std_logic_vector(ea)));
          end if;
          if sample_b /= eb then
            fail("sample_b " & to_hstring(std_logic_vector(sample_b)) & " /= " &
                 to_hstring(std_logic_vector(eb)));
          end if;
          -- V / U
          if (v_a = '1') /= (parity_mode and m = 70) or (u_a = '1') /= (parity_mode and m = 70) then
            fail("v_a/u_a wrong");
          end if;
          if (v_b = '1') /= (parity_mode and m = 80) or (u_b = '1') /= (parity_mode and m = 80) then
            fail("v_b/u_b wrong");
          end if;
          -- block start / channel status (a concealed frame never has block_start)
          if (block_start = '1') /= (m mod 192 = 0) and not gl then
            fail("block_start wrong");
          end if;
          if block_start = '1' then
            n_bs <= n_bs + 1;
          end if;
          if cs_valid = '1' then
            n_csv <= n_csv + 1;
            if m mod 192 /= 39 then
              fail("cs_valid at frame " & integer'image(m mod 192) & " of the block");
            end if;
            if cs_bits /= TB_CS then
              fail("cs_bits " & to_hstring(cs_bits));
            end if;
          end if;
          -- rate
          -- (the first frame after a rate switch may carry the old code: its start
          -- was at the new rate, its preceding frame ended partly at the old one)
          if rate /= rate_code(f_start(m mod HIST) / 128.0) and not
             (f_start(m mod HIST) /= f_start((m - 1) mod HIST) and
              rate = rate_code(f_start((m - 1) mod HIST) / 128.0)) then
            fail("rate code " & to_string(std_logic_vector(rate)));
          end if;
          -- timestamps: spacing and offset against the transmitted preamble
          if prev_ok and f_start(m mod HIST) = f_start((m - 1) mod HIST) and
             pol(m mod HIST) = pol((m - 1) mod HIST) then
            per := RX_HZ * 128.0 / f_start(m mod HIST);
            dev := abs (real(to_integer(frame_time - prev_ft)) - per);
            if dev > ft_dev_max then
              ft_dev_max <= dev;
            end if;
            -- 1 clock quantization per timestamp + the channel jitter on both edges
            if dev > 2.0 + 2.0 * real(jitter_ps) * 1.0e-12 * RX_HZ then
              fail("frame_time spacing off by " & real'image(dev) & " clocks");
            end if;
          end if;
          if pol(m mod HIST) = '0' then
            off := (real(to_integer(frame_time) + 1) * T_RX_FS - t_start(m mod HIST)) * 1.0e-6;
            lat := (to_fs(now) - t_start(m mod HIST) -
                    128.0e15 / f_start(m mod HIST)) * 1.0e-6;
            if first_off then
              off_min <= off; off_max <= off; lat_min <= lat; lat_max <= lat;
              first_off := false;
            else
              if off < off_min then off_min <= off; end if;
              if off > off_max then off_max <= off; end if;
              if lat < lat_min then lat_min <= lat; end if;
              if lat > lat_max then lat_max <= lat; end if;
            end if;
          end if;
          prev_ft := frame_time;
          prev_ok := true;
          checked <= checked + 1;
          last_m  <= m;
        end if;
      end if;
      synced <= sync_v;
    end if;
  end process;

  ---------------------------------------------------------------------------
  -- Test sequencer
  ---------------------------------------------------------------------------
  main : process
    variable t0   : time;
    variable nfv0 : natural;

    procedure wait_checked(n : natural; tmax : time) is
      variable target : natural;
    begin
      target := checked + n;
      wait until checked >= target for tmax;
      check(checked >= target, "only " & integer'image(checked) & " of " &
            integer'image(target) & " frames verified");
    end procedure;

    procedure wait_lock(tmax : time; what : string) is
    begin
      t0 := now;
      if locked /= '1' then
        wait until locked = '1' for tmax;
      end if;
      check(locked = '1', what & ": no lock within " & time'image(tmax));
      info(what & ": locked after " & time'image(now - t0) & ", rate code " &
           to_string(std_logic_vector(rate)));
    end procedure;

    procedure set_rate(fs : real) is
    begin
      tx_freq <= 128.0 * fs * (1.0 + real(ppm) * 1.0e-6);
    end procedure;

    procedure change_rate(fs : real; code : rate_t; what : string) is
      variable t1 : time;
    begin
      t1 := now;
      set_rate(fs);
      wait until locked = '0' for 2 ms;
      check(locked = '0', what & ": lock not dropped");
      info(what & ": unlocked after " & time'image(now - t1));
      wait_lock(5 ms, what);
      info(what & ": " & time'image(now - t1) & " from rate change to lock");
      check(rate = code, what & ": rate code");
      wait_checked(30, 10 ms);
    end procedure;

    procedure report_stats is
    begin
      info("frames verified " & integer'image(checked) & ", parity_err " & integer'image(n_pe) &
           ", frame_err " & integer'image(n_fe) & ", unlocks " & integer'image(n_unlock) &
           ", cs_valid " & integer'image(n_csv) & ", block_start " & integer'image(n_bs));
      info("frame_time spacing max dev " & real'image(ft_dev_max) & " clocks; " &
           "frame_time - tx preamble edge: " & real'image(off_min) & " .. " &
           real'image(off_max) & " ns (incl. " & time'image(BASE_DLY) & " channel delay)");
      info("frame_valid - (tx preamble edge + 128 UI): " & real'image(lat_min) & " .. " &
           real'image(lat_max) & " ns");
    end procedure;
  begin
    test_runner_setup(runner, runner_cfg);
    rst_rx <= '1';
    rst_tx <= '1';
    wait for 200 ns;
    wait until rising_edge(clk_rx);
    rst_rx <= '0';
    wait until rising_edge(clk_tx);
    rst_tx <= '0';

    while test_suite loop
      if run("loopback") then
        info("fs " & integer'image(fs_hz) & " Hz, " & integer'image(ppm) & " ppm, jitter +/-" &
             integer'image(jitter_ps) & " ps, DCD " & integer'image(dcd_pct) & " %");
        wait_lock(5 ms, "initial");
        wait_checked(n_frames, 50 ms);
        report_stats;
        check_equal(n_err, 0, "checker mismatches");
        check_equal(n_pe, 0, "parity errors");
        check_equal(n_fe, 0, "frame errors");
        check_equal(n_unlock, 0, "unlocks");
        if last_m >= 192 + 40 then
          check(n_csv >= 1, "no cs_valid");
        end if;
        if last_m >= 2 * 192 then
          check(n_bs >= 2, "fewer than 2 block starts");
        end if;

      elsif run("parity_vu") then
        parity_mode <= true;
        wait_lock(5 ms, "initial");
        wait until last_m >= 110 for 20 ms;
        report_stats;
        check_equal(n_err, 0, "checker mismatches");
        check_equal(n_pe, N_PERR, "parity_err strobes");
        check_equal(n_fe, 0, "frame errors");
        check_equal(n_unlock, 0, "unlocks");

      elsif run("glitch") then
        info("fs " & integer'image(fs_hz) & " Hz, " & integer'image(ppm) & " ppm, " &
             integer'image(N_GLITCH) & " glitches of " & integer'image(glitch_ps) & " ps");
        glitch_mode <= true;
        wait_lock(5 ms, "initial");
        wait until last_m >= 270 for 20 ms;
        report_stats;
        info("glitch frames checked " & integer'image(n_glf) & ", channels concealed with " &
             "the previous sample " & integer'image(n_conc));
        check_equal(n_err, 0, "checker mismatches (a lost frame shows up here)");
        check_equal(n_glf, N_GLITCH, "glitch frames delivered");
        check(n_conc <= N_GLITCH, "more than one channel lost per glitch");
        check(n_fe >= N_GLITCH and n_fe <= 3 * N_GLITCH, "frame_err strobes: " & integer'image(n_fe));
        check_equal(n_pe, 0, "parity errors");
        check_equal(n_unlock, 0, "unlocks");

      elsif run("loss_relock") then
        wait_lock(5 ms, "initial");
        wait_checked(40, 10 ms);
        wait until rising_edge(clk_tx);
        kill <= '1';
        t0 := now;
        wait until locked = '0' for 10 us;
        check(locked = '0', "still locked 10 us after loss of signal");
        info("unlocked " & time'image(now - t0) & " after the line went dead");
        check(now - t0 < 2 us, "unlock took too long");
        nfv0 := n_fv;
        wait for 300 us;
        check_equal(n_fv, nfv0, "frame_valid strobes while the line was dead");
        check(locked = '0' and rate = RATE_UNKNOWN, "locked / rate while the line was dead");
        kill <= '0';
        wait_lock(5 ms, "relock");
        wait_checked(40, 10 ms);
        report_stats;
        check_equal(n_err, 0, "checker mismatches");
        check_equal(n_unlock, 1, "unlocks");

      elsif run("rate_change") then
        wait_lock(5 ms, "initial");
        wait_checked(30, 10 ms);
        change_rate(44100.0, RATE_44K1, "48 -> 44.1 kHz");
        change_rate(96000.0, RATE_96K, "44.1 -> 96 kHz");
        change_rate(32000.0, RATE_32K, "96 -> 32 kHz");
        change_rate(88200.0, RATE_88K2, "32 -> 88.2 kHz");
        change_rate(48000.0, RATE_48K, "88.2 -> 48 kHz");
        report_stats;
        check_equal(n_err, 0, "checker mismatches");
        check_equal(n_unlock, 5, "unlocks");

      elsif run("unsupported_rate") then
        info("fs " & integer'image(fs_hz) & " Hz");
        wait for 2 ms;
        report_stats;
        check(not ever_locked, "locked to an unsupported rate");
        check(not ever_rate, "reported a rate for an unsupported input");
        check_equal(n_fv, 0, "frame_valid strobes");
      end if;
    end loop;

    test_runner_cleanup(runner);
  end process;

  test_runner_watchdog(runner, 200 ms);

end architecture;
