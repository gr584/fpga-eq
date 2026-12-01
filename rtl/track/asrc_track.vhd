-- ASRC rate and phase tracker.
--
-- Turns input-sample timestamps (s_valid/s_time/s_idx) into a read position for
-- every output tick:  rd_idx + rd_frac/2^24 = p(t_o) - G_DELAY  (mod 256).
-- See docs/rx-asrc-design.md (interface) and docs/asrc-tracker.md (algorithm,
-- numbers). model/track_model.py is the bit-exact reference.
--
-- Loop: 2nd-order DPLL on the timestamps, kept relative to the newest raw
-- timestamp s_last so all arithmetic is narrow:
--   d      = s - s_last                 (32-bit modular, must be < 2^15)
--   e      = d - tau - P                (Q.24 clocks: arrival vs. prediction)
--   tau'   = floor(e/2^kp) - e          (smoothed time of this sample - s)
--   p_acc' = p_acc + floor(e*2^16/2^ki) (UQ12.40 clocks, ki = 2kp + G_KI_OFS)
-- Gear shifting: kp = G_KP_FIRST .. G_KP_LAST, one step after 2^(kp+G_DWELL_OFS)
-- good samples (|e| <= P/2^G_E_LOCK_SH). Period initialised from 2^G_INIT_LOG2
-- sample intervals. locked rises at kp >= G_LOCK_KP after G_GOOD_N good samples
-- in a row; G_BAD_N bad samples in a row while locked unlock and re-widen.
-- Gains are applied with a serial shifter (no multipliers, no barrel shifter).
--
-- Position: N = (t_o - s_last) - tau + P16;  Q = floor(N*2^24/P16) by a
-- 29-step restoring divider;  rd = n_last - 1 - G_DELAY + Q/2^24.
--
-- Latencies (fixed): the state commits L_UPD = 8 + 2*G_KP_LAST + G_KI_OFS clocks
-- after the s_valid edge; rd_valid rises 33 clocks after the out_tick edge.
-- Every step is one add/compare/shift per clock (no multipliers); the commit
-- only uses decisions registered in earlier steps (timing at ~98 MHz).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use work.eq_pkg.all;

entity asrc_track is
  generic (
    G_DELAY     : natural := 40;  -- read point, in input samples behind the newest
    G_KP_FIRST  : natural := 2;   -- widest gear: Kp = 2^-G_KP_FIRST
    G_KP_LAST   : natural := 13;  -- final gear:  Kp = 2^-G_KP_LAST (-3 dB 1.4 Hz at 48 kHz)
    G_KI_OFS    : natural := 1;   -- Ki = 2^-(2*kp + G_KI_OFS); 1 = damping ~0.71
    G_LOCK_KP   : natural := 6;   -- locked once the gear reaches this kp
    G_DWELL_OFS : natural := 2;   -- gear kp lasts 2^(kp + G_DWELL_OFS) input samples
    G_INIT_LOG2 : natural := 4;   -- initial period from 2^G_INIT_LOG2 sample intervals
    G_MARGIN    : natural := 26;  -- read point kept >= G_MARGIN samples behind the newest
                                  -- (= interpolator N/2: x[rd_idx + N/2] must be written)
    G_E_LOCK_SH : natural := 8;   -- |phase error| > period / 2^G_E_LOCK_SH is a "bad" sample
    G_BAD_N     : natural := 2;   -- G_BAD_N bad samples in a row: unlock, back to widest gear
    G_GOOD_N    : natural := 16   -- locking also needs G_GOOD_N samples in a row with |e| <= G_E_LOCK
  );
  port (
    clk, rst  : in  std_logic;
    timebase  : in  time_t;
    enable    : in  std_logic;                      -- '0' = input not usable: unlock and reset
    s_valid   : in  std_logic;                      -- strobe per sample written to the buffer
    s_time    : in  time_t;                         -- timestamp of that sample
    s_idx     : in  idx_t;                          -- buffer index it was written at
    out_tick  : in  std_logic;                      -- strobe per output sample
    rd_valid  : out std_logic;                      -- strobe: rd_idx/rd_frac for the latest out_tick
    rd_idx    : out idx_t;
    rd_frac   : out frac_t;
    locked    : out std_logic;
    period    : out unsigned(31 downto 0)           -- debug: input sample period, clocks, UQ16.16
  );
end entity;

architecture rtl of asrc_track is

  function min_nat(a, b : integer) return natural is
  begin
    if a < b then return a; else return b; end if;
  end function;

  constant FT       : natural := 24;              -- fraction bits of tau, e
  constant FP       : natural := 40;              -- fraction bits of p_acc
  constant KI_MAX   : natural := 2 * G_KP_LAST + G_KI_OFS;
  constant U_COMMIT : natural := 7 + KI_MAX;      -- update step that commits
  constant D_ITER   : natural := 29;              -- quotient bits (5 int + 24 frac)
  constant D_DONE   : natural := 3 + D_ITER;      -- divider step that outputs
  constant Q_LIM    : natural := min_nat(32, G_DELAY + 1 - G_MARGIN);
  constant DW_W     : natural := G_KP_LAST + G_DWELL_OFS + 1;
  -- accepted initial interval range: 512 .. 4095 clocks per sample
  constant INIT_MIN : unsigned(31 downto 0) := shift_left(to_unsigned(512, 32), G_INIT_LOG2);
  constant INIT_MAX : unsigned(31 downto 0) := shift_left(to_unsigned(4096, 32), G_INIT_LOG2);

  type mode_t is (M_IDLE, M_INIT, M_TRACK);

  -- loop state
  signal mode     : mode_t := M_IDLE;
  signal n_last   : idx_t := (others => '0');
  signal s_last   : time_t := (others => '0');
  signal t0       : time_t := (others => '0');
  signal init_cnt : unsigned(7 downto 0) := (others => '0');
  signal tau      : signed(33 downto 0) := (others => '0');     -- Q10.24
  signal p_acc    : unsigned(51 downto 0) := (others => '0');   -- UQ12.40
  signal kp       : natural range 0 to 63 := G_KP_FIRST;
  signal dwell    : unsigned(DW_W - 1 downto 0) := (others => '0');
  signal bad      : natural range 0 to 15 := 0;
  signal good     : natural range 0 to 255 := 0;
  signal locked_r : std_logic := '0';
  signal req      : std_logic := '0';                           -- recentre request from the divider

  -- update unit
  signal ubusy    : std_logic := '0';
  signal ustep    : natural range 0 to U_COMMIT := 0;
  signal s_r      : time_t := (others => '0');
  signal idx_r    : idx_t := (others => '0');
  signal d        : time_t := (others => '0');                  -- s - s_last, later s - t0
  signal dbig     : std_logic := '0';
  signal init_ok  : std_logic := '0';
  signal e        : signed(41 downto 0) := (others => '0');     -- Q18.24
  signal ebig     : std_logic := '0';
  signal elock_p  : std_logic := '0';                           -- e > +threshold
  signal elock_n  : std_logic := '0';                           -- e < -threshold
  signal idx_ok_r : std_logic := '0';                           -- s_idx = n_last + 1
  signal p_bad_r  : std_logic := '0';                           -- updated period out of range
  signal thr_p    : signed(41 downto 0) := (others => '0');     -- +/- P / 2^G_E_LOCK_SH, Q.24
  signal thr_n    : signed(41 downto 0) := (others => '0');
  signal sh       : signed(49 downto 0) := (others => '0');     -- e * 2^16, shifted ki times
  signal scnt     : natural range 0 to 63 := 0;
  signal kterm    : signed(33 downto 0) := (others => '0');     -- floor(e / 2^kp)
  signal p_n      : signed(53 downto 0) := (others => '0');

  -- divider unit
  signal dbusy    : std_logic := '0';
  signal dstep    : natural range 0 to D_DONE := 0;
  signal sn_track : std_logic := '0';
  signal sn_tau   : signed(33 downto 0) := (others => '0');
  signal sn_p16   : unsigned(27 downto 0) := (others => '0');   -- UQ12.16
  signal sn_n     : idx_t := (others => '0');
  signal dt       : time_t := (others => '0');                  -- t_o - s_last
  signal dtbig    : std_logic := '0';
  signal delta    : signed(41 downto 0) := (others => '0');     -- Q18.24
  signal nn       : signed(34 downto 0) := (others => '0');     -- Q19.16
  signal derr     : std_logic := '0';
  signal rem_r    : unsigned(32 downto 0) := (others => '0');
  signal q        : unsigned(D_ITER - 1 downto 0) := (others => '0');

  signal rd_valid_r : std_logic := '0';
  signal rd_idx_r   : idx_t := (others => '0');
  signal rd_frac_r  : frac_t := (others => '0');

  function dwell_load(k : natural) return unsigned is
    variable v : unsigned(DW_W - 1 downto 0);
  begin
    for i in v'range loop
      if i < k + G_DWELL_OFS then v(i) := '1'; else v(i) := '0'; end if;
    end loop;
    return v;
  end function;

begin

  assert G_KP_FIRST >= 1 and G_KP_FIRST <= G_KP_LAST and KI_MAX <= 40
    report "asrc_track: bad gear generics" severity failure;
  assert G_MARGIN > 0 and G_DELAY + 1 + G_MARGIN <= 256 and Q_LIM >= 2
    report "asrc_track: bad G_DELAY/G_MARGIN" severity failure;
  assert G_INIT_LOG2 >= 1 and G_INIT_LOG2 <= 8 and G_BAD_N >= 1 and G_BAD_N <= 15
    and G_GOOD_N >= 1 and G_GOOD_N <= 255 and G_E_LOCK_SH >= 4 and G_E_LOCK_SH <= 12
    report "asrc_track: bad generics" severity failure;

  process (clk)
    procedure start_init(s : time_t) is
    begin
      mode     <= M_INIT;
      t0       <= s;
      init_cnt <= (others => '0');
      locked_r <= '0';
      bad      <= 0;
      good     <= 0;
      req      <= '0';
    end procedure;
    variable ki      : natural range 0 to 127;
    variable elock   : std_logic;
    variable rewiden : boolean;
    variable good_n  : natural range 0 to 255;
    variable kp_n    : natural range 0 to 63;
    variable qi      : unsigned(4 downto 0);
    variable dv      : unsigned(32 downto 0);
  begin
    if rising_edge(clk) then
      rd_valid_r <= '0';

      ---------------------------------------------------------------- update unit
      if ubusy = '0' then
        if s_valid = '1' then
          s_r   <= s_time;
          idx_r <= s_idx;
          ubusy <= '1';
          ustep <= 0;
        end if;
      else
        if ustep /= U_COMMIT then
          ustep <= ustep + 1;
        end if;
        ki := 2 * kp + G_KI_OFS;
        if ustep = 0 then
          d <= s_r - s_last;
          if idx_r = n_last + 1 then idx_ok_r <= '1'; else idx_ok_r <= '0'; end if;
        elsif ustep = 1 then
          if d(31 downto 15) /= 0 then dbig <= '1'; else dbig <= '0'; end if;
          e <= signed('0' & d(16 downto 0) & to_unsigned(0, FT)) - resize(tau, 42);
        elsif ustep = 2 then
          e <= e - signed(resize(p_acc(51 downto FP - FT), 42));
          thr_p <= signed(resize(p_acc(51 downto FP - FT + G_E_LOCK_SH), 42));
          thr_n <= -signed(resize(p_acc(51 downto FP - FT + G_E_LOCK_SH), 42));
          d <= s_r - t0;
        elsif ustep = 3 then
          if d >= INIT_MIN and d < INIT_MAX then init_ok <= '1'; else init_ok <= '0'; end if;
          if e(41 downto 33) = "000000000" or e(41 downto 33) = "111111111" then
            ebig <= '0';
          else
            ebig <= '1';
          end if;
          if e > thr_p then elock_p <= '1'; else elock_p <= '0'; end if;
          if e < thr_n then elock_n <= '1'; else elock_n <= '0'; end if;
          sh   <= e(33 downto 0) & to_signed(0, 16);
          scnt <= 0;
        elsif ustep <= 4 + KI_MAX then
          -- after scnt shifts sh = floor(e * 2^16 / 2^scnt); stops at scnt = ki
          if scnt = kp then kterm <= sh(49 downto 16); end if;
          if scnt < ki then sh <= shift_right(sh, 1); end if;
          scnt <= scnt + 1;
        elsif ustep = 5 + KI_MAX then
          p_n <= signed(resize(p_acc, 54)) + resize(sh, 54);
        elsif ustep = 6 + KI_MAX then
          -- accepted period range 512 .. 4095 clocks (UQ12.40)
          if p_n(53 downto 52) /= "00" or p_n(51 downto 49) = "000" then
            p_bad_r <= '1';
          else
            p_bad_r <= '0';
          end if;
        else -- U_COMMIT
          ubusy <= '0';
          elock := elock_p or elock_n;
          if req = '1' or mode = M_IDLE then
            start_init(s_r);
          elsif mode = M_INIT then
            if idx_ok_r = '0' then
              start_init(s_r);
            elsif init_cnt = to_unsigned(2 ** G_INIT_LOG2 - 1, 8) then
              if init_ok = '1' then
                mode     <= M_TRACK;
                p_acc    <= resize(shift_left(resize(d, 52), FP - G_INIT_LOG2), 52);
                tau      <= (others => '0');
                kp       <= G_KP_FIRST;
                dwell    <= dwell_load(G_KP_FIRST);
                locked_r <= '0';
                bad      <= 0;
                good     <= 0;
              else
                start_init(s_r);
              end if;
            else
              init_cnt <= init_cnt + 1;
            end if;
          else -- M_TRACK
            if idx_ok_r = '0' or dbig = '1' or ebig = '1' or p_bad_r = '1' then
              start_init(s_r);
            else
              tau   <= kterm - e(33 downto 0);
              p_acc <= unsigned(p_n(51 downto 0));
              rewiden := false;
              if elock = '1' then
                good_n := 0;
              elsif good < G_GOOD_N then
                good_n := good + 1;
              else
                good_n := good;
              end if;
              good <= good_n;
              if locked_r = '1' and elock = '1' then
                if bad = G_BAD_N - 1 then
                  rewiden := true;
                else
                  bad <= bad + 1;
                end if;
              else
                bad <= 0;
              end if;
              if rewiden then
                kp       <= G_KP_FIRST;
                dwell    <= dwell_load(G_KP_FIRST);
                bad      <= 0;
                locked_r <= '0';
              else
                kp_n := kp;
                if elock = '0' then        -- the gear only advances on good samples
                  if dwell /= 0 then
                    dwell <= dwell - 1;
                  elsif kp < G_KP_LAST then
                    kp_n  := kp + 1;
                    dwell <= dwell_load(kp + 1);
                  end if;
                end if;
                kp <= kp_n;
                if locked_r = '0' and kp_n >= G_LOCK_KP and good_n = G_GOOD_N then
                  locked_r <= '1';
                end if;
              end if;
            end if;
          end if;
          n_last <= idx_r;
          s_last <= s_r;
        end if;
      end if;

      ---------------------------------------------------------------- divider unit
      if dbusy = '0' then
        if out_tick = '1' then
          if mode = M_TRACK then sn_track <= '1'; else sn_track <= '0'; end if;
          dt     <= timebase - s_last;
          sn_tau <= tau;
          sn_p16 <= p_acc(51 downto FP - 16);
          sn_n   <= n_last;
          dbusy  <= '1';
          dstep  <= 0;
        end if;
      else
        if dstep /= D_DONE then
          dstep <= dstep + 1;
        end if;
        dv := resize(sn_p16 & "0000", 33);
        if dstep = 0 then
          if dt(31 downto 15) /= 0 then dtbig <= '1'; else dtbig <= '0'; end if;
          delta <= signed('0' & dt(16 downto 0) & to_unsigned(0, FT)) - resize(sn_tau, 42);
        elsif dstep = 1 then
          nn <= resize(delta(41 downto FT - 16), 35) + signed(resize(sn_p16, 35));
        elsif dstep = 2 then
          if dtbig = '1' or nn < 0 or nn >= signed(resize(sn_p16 & "00000", 35)) then
            derr <= '1';
          else
            derr <= '0';
          end if;
          rem_r <= unsigned(nn(32 downto 0));
          q     <= (others => '0');
        elsif dstep < D_DONE then
          if rem_r >= dv then
            rem_r <= shift_left(rem_r - dv, 1);
            q     <= q(D_ITER - 2 downto 0) & '1';
          else
            rem_r <= shift_left(rem_r, 1);
            q     <= q(D_ITER - 2 downto 0) & '0';
          end if;
        else -- D_DONE
          dbusy      <= '0';
          rd_valid_r <= '1';
          qi := q(D_ITER - 1 downto 24);
          if sn_track = '1' and derr = '0' and qi < Q_LIM then
            rd_idx_r  <= sn_n - 1 - G_DELAY + qi;
            rd_frac_r <= q(23 downto 0);
          else
            rd_idx_r  <= sn_n - G_DELAY;
            rd_frac_r <= (others => '0');
            if sn_track = '1' then
              req <= '1';               -- overrides a commit clearing it at this edge
            end if;
          end if;
        end if;
      end if;

      ---------------------------------------------------------------- enable / reset
      if enable = '0' then
        mode     <= M_IDLE;
        locked_r <= '0';
        req      <= '0';
        bad      <= 0;
        good     <= 0;
      end if;

      if rst = '1' then
        mode       <= M_IDLE;
        n_last     <= (others => '0');
        s_last     <= (others => '0');
        t0         <= (others => '0');
        init_cnt   <= (others => '0');
        tau        <= (others => '0');
        p_acc      <= (others => '0');
        kp         <= G_KP_FIRST;
        dwell      <= (others => '0');
        bad        <= 0;
        good       <= 0;
        locked_r   <= '0';
        req        <= '0';
        ubusy      <= '0';
        ustep      <= 0;
        dbusy      <= '0';
        dstep      <= 0;
        rd_valid_r <= '0';
        rd_idx_r   <= (others => '0');
        rd_frac_r  <= (others => '0');
      end if;
    end if;
  end process;

  rd_valid <= rd_valid_r;
  rd_idx   <= rd_idx_r;
  rd_frac  <= rd_frac_r;
  locked   <= locked_r and not req;
  period   <= resize(p_acc(51 downto FP - 16), 32);

end architecture;
