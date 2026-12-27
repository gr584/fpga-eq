-- Stereo FIR for the Cmod A7, ahead of the IIR EQ: two coefficient banks F0 and F1 of
-- G_SEGS * 2^G_SEG_LOG2 taps per channel, both always computed from one sample history,
-- and four delay taps of the same history. Direct form, one lane per segment and channel,
-- all lanes in lockstep.
-- Spec: docs/eq-fir-design.md section 4; bit-exact model: model/eq_fir.py `EqFir` (the
-- model wins).
--
-- Numbers (integers): y[n] = sum m[k] x[n - k], k = 0 .. N - 1, with 18-bit taps m and
-- 24-bit samples x. All sums are taken modulo 2^45, so y is exact while sum |m| < 2^21
-- per channel (|y| < 2^44) and wraps otherwise.
--
-- Lanes: SEG = 2^G_SEG_LOG2 taps each; lane j = ch * G_SEGS + s has the taps SEG * s ..
-- SEG * s + SEG - 1 of channel ch, in both banks. Tap t of a bank in upload order (channel
-- A's N taps, then channel B's) is therefore row t mod SEG of lane t div SEG.
--
-- Memories (inferred block RAM, read latency 2: the RAM's own register and one after it):
--   history      SEG x (2 * G_SEGS * 24). Lane s holds x[n - SEG * s - r] in row
--                (base - r) mod SEG. A new sample moves base up by one and writes that
--                row once: segment 0 gets the sample, segment s what segment s - 1 had
--                there (its oldest sample). That row is read ahead, after the MAC run, and
--                waits in the read registers.
--   coefficients one SEG x 18 per lane and bank, written through cw_* at any time; zero
--                after configuration, untouched by rst.
--
-- Work per sample: the clock of in_valid is clock 0.
--   t = 1               history write at the new base
--   t = 2 .. 5          reads for the delay taps d(0) .. d(3); dly(i) is final from t = i + 5
--   t = 6 .. SEG + 5    MAC run: tap k is read at t = 6 + k, together with x[n - k]; its
--                       product is in the lane's accumulator from t = 11 + k
--   t = SEG + 6         read of the next row to leave; the address then stays
--   t = SEG + 10 ..     lane sums, one lane per clock, 4 * G_SEGS clocks; y(3) is final from
--                       t = SEG + 12 + 4 * G_SEGS
--   t = SEG + 66        out_valid (whatever G_SEGS is), busy is '0' again
--
-- Interface:
--   in_valid   starts a sample while busy = '0' (ignored while busy); in_a and in_b are
--              registered with it.
--   d          the delays in samples, below N, one per IIR bank and channel. Read at t =
--              1 .. 7, so registers that change on the clock of in_valid are right.
--   cw_*       tap cw_addr (upload order) of bank cw_bank <- cw_data. A write counts for a
--              sample if it comes before that sample's MAC run (t <= 5). The results of
--              a bank written during the MAC run are undefined for that sample; the other
--              bank and the delay taps are not affected.
--   y, dly     y(k & ch) of FIR bank k; dly(b & ch) = x[n - d(b & ch)]. They hold from
--              out_valid to the next in_valid (y longer, to the next lane sums).
--   rst        stops the sample in work (no out_valid), sets y and dly to 0 and clears the
--              history in the SEG clocks after it. The first sample after it may come at any
--              time; it is not stored, and its y and dly are 0.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.eq_pkg.all;
use work.eq_fir_pkg.all;

entity eq_fir is
  generic (
    G_SEG_LOG2 : positive := 10;                 -- 2^n taps per segment
    G_SEGS     : positive range 2 to 10 := 8     -- segments per channel
  );
  port (
    clk       : in  std_logic;
    rst       : in  std_logic;
    in_valid  : in  std_logic;
    in_a      : in  sample_t;
    in_b      : in  sample_t;
    d         : in  fir_d_arr_t;
    -- coefficient writes
    cw_en     : in  std_logic;
    cw_bank   : in  std_logic;
    cw_addr   : in  unsigned(G_SEG_LOG2 + 4 downto 0);     -- 0 .. 2N - 1
    cw_data   : in  fir_tap_t;
    -- results
    busy      : out std_logic;
    out_valid : out std_logic;
    y         : out fir_sum_arr_t;
    dly       : out fir_dly_arr_t
  );
end entity;

architecture rtl of eq_fir is
  constant SL     : natural := G_SEG_LOG2;
  constant SEG    : natural := 2**SL;
  constant LANES  : natural := 2 * G_SEGS;
  constant HW     : natural := LANES * SAMPLE_W;
  constant T_SUM  : natural := SEG + 10;
  constant T_END  : natural := SEG + 66;
  subtype row_t is unsigned(SL - 1 downto 0);
  constant LAST   : row_t := (others => '1');

  -- history RAM: lane j in bits 24 j + 23 .. 24 j
  type hmem_t is array (0 to SEG - 1) of std_logic_vector(HW - 1 downto 0);
  signal hmem  : hmem_t := (others => (others => '0'));
  signal h_ra  : row_t := (others => '0');
  signal h_q   : std_logic_vector(HW - 1 downto 0) := (others => '0');
  signal h_q2  : std_logic_vector(HW - 1 downto 0) := (others => '0');
  signal base  : row_t := (others => '0');       -- row of x[n]; the write address

  -- control
  signal run   : std_logic := '0';
  signal t     : natural range 0 to T_END := 0;
  signal wr    : std_logic := '0';               -- t = 1 of a sample that is stored
  signal clr   : std_logic := '1';               -- the history is being cleared
  signal first : std_logic := '1';               -- no sample since rst
  signal blank : std_logic := '1';               -- the sample in work is the first
  signal ina_r : sample_t := (others => '0');
  signal inb_r : sample_t := (others => '0');
  signal ovld  : std_logic := '0';

  -- MAC: mac_v, mac_f go with h_ra and c_ra; (i): i + 1 clocks later
  signal c_ra  : row_t := (others => '0');
  signal mac_v : std_logic := '0';
  signal mac_f : std_logic := '0';               -- the run's first tap
  signal mv    : std_logic_vector(0 to 3) := (others => '0');
  signal mf    : std_logic_vector(0 to 3) := (others => '0');
  type acc_arr_t is array (0 to 2 * LANES - 1) of fir_sum_t;     -- bank * LANES + lane
  signal acc   : acc_arr_t := (others => (others => '0'));

  -- lane sums: acc(l) at sv, then lp at s1, then sum at s2
  signal sv    : std_logic := '0';
  signal l     : natural range 0 to 2 * LANES - 1 := 0;
  signal sseg  : natural range 0 to G_SEGS - 1 := 0;
  signal sg    : unsigned(1 downto 0) := "00";   -- result (bank & ch)
  signal lp    : fir_sum_t := (others => '0');
  signal sum   : fir_sum_t := (others => '0');
  signal s1_v, s1_f, s1_l, s2_l : std_logic := '0';
  signal s1_g, s2_g : unsigned(1 downto 0) := "00";
  signal y_r   : fir_sum_arr_t := (others => (others => '0'));
  signal dly_r : fir_dly_arr_t := (others => (others => '0'));

  function lane(w : std_logic_vector; j : natural) return sample_t is
  begin
    return signed(w(SAMPLE_W * j + SAMPLE_W - 1 downto SAMPLE_W * j));
  end function;
begin
  ---------------------------------------------------------------------------------
  -- Sequencer
  ---------------------------------------------------------------------------------
  p_ctl : process (clk)
  begin
    if rising_edge(clk) then
      ovld <= '0';
      wr   <= '0';

      if run = '0' then
        if in_valid = '1' then
          run   <= '1';
          t     <= 1;
          first <= '0';
          blank <= first;
          if first = '0' then
            wr    <= '1';
            base  <= base + 1;
            ina_r <= in_a;
            inb_r <= in_b;
          end if;
        end if;
      else
        t <= t + 1;
        if t >= 1 and t <= 4 then                          -- for t = 2 .. 5
          h_ra <= base - d(t - 1)(SL - 1 downto 0);
        elsif t = 5 then                                   -- for t = 6
          h_ra  <= base;
          c_ra  <= (others => '0');
          mac_v <= '1';
          mac_f <= '1';
        elsif mac_v = '1' then
          mac_f <= '0';
          if c_ra = LAST then
            mac_v <= '0';
            h_ra  <= base + 1;
          else
            h_ra <= h_ra - 1;
            c_ra <= c_ra + 1;
          end if;
        end if;
        if t = T_END - 1 then
          run  <= '0';
          t    <= 0;
          ovld <= '1';
        end if;
      end if;

      -- clear: base runs through all rows once and is 0 again after it. The first
      -- sample may read meanwhile, also a row that is cleared on the same clock, whose
      -- old contents then come out: its results are not taken (blank).
      if clr = '1' then
        base <= base + 1;
        if base = LAST then
          clr <= '0';
        end if;
      end if;

      if rst = '1' then
        run   <= '0';
        t     <= 0;
        ovld  <= '0';
        wr    <= '0';
        mac_v <= '0';
        first <= '1';
        blank <= '1';
        clr   <= '1';
        base  <= (others => '0');
        ina_r <= (others => '0');                          -- the clear writes them, too
        inb_r <= (others => '0');
      end if;
    end if;
  end process;

  ---------------------------------------------------------------------------------
  -- History RAM. The clear needs no zeros of its own on the write port: h_q2 and the
  -- input registers are held at 0 meanwhile.
  ---------------------------------------------------------------------------------
  p_hmem : process (clk)
    variable w : std_logic_vector(HW - 1 downto 0);
  begin
    if rising_edge(clk) then
      if wr = '1' or clr = '1' then
        -- every lane takes the word of the lane before it, the first of a channel the sample
        w := h_q2(HW - SAMPLE_W - 1 downto 0) & std_logic_vector(ina_r);
        w(SAMPLE_W * G_SEGS + SAMPLE_W - 1 downto SAMPLE_W * G_SEGS) := std_logic_vector(inb_r);
        hmem(to_integer(base)) <= w;
      end if;
      h_q <= hmem(to_integer(h_ra));
      if rst = '1' or clr = '1' then
        h_q2 <= (others => '0');
      else
        h_q2 <= h_q;
      end if;
    end if;
  end process;

  -- delay taps: read at t = 2 .. 5, in h_q2 at t = 4 .. 7
  p_dly : process (clk)
    variable v : sample_t;
    variable i : unsigned(1 downto 0);
    variable s : natural range 0 to 2**(FIR_D_W - SL) - 1;
  begin
    if rising_edge(clk) then
      if t >= 4 and t <= 7 and blank = '0' then
        i := to_unsigned(t - 4, 2);
        s := to_integer(d(t - 4)(FIR_D_W - 1 downto SL));
        v := (others => '0');
        for k in 0 to G_SEGS - 1 loop
          if s = k then
            if i(0) = '0' then
              v := lane(h_q2, k);
            else
              v := lane(h_q2, G_SEGS + k);
            end if;
          end if;
        end loop;
        dly_r(t - 4) <= v;
      end if;
      if rst = '1' then
        dly_r <= (others => (others => '0'));
      end if;
    end if;
  end process;

  ---------------------------------------------------------------------------------
  -- Lanes: per bank a coefficient RAM and a multiplier with an accumulator (one DSP).
  -- Addresses at t, RAM registers t + 1 and t + 2, operands t + 3, product t + 4,
  -- accumulator t + 5.
  ---------------------------------------------------------------------------------
  p_mc : process (clk)
  begin
    if rising_edge(clk) then
      mv <= mac_v & mv(0 to 2);
      mf <= mac_f & mf(0 to 2);
      if rst = '1' then
        mv <= (others => '0');
      end if;
    end if;
  end process;

  g_bank : for b in 0 to 1 generate
    g_lane : for j in 0 to LANES - 1 generate
      type cmem_t is array (0 to SEG - 1) of std_logic_vector(FIR_TAP_W - 1 downto 0);
      signal cmem : cmem_t := (others => (others => '0'));
      signal c_we : std_logic;
      signal c_q  : std_logic_vector(FIR_TAP_W - 1 downto 0) := (others => '0');
      signal c_q2 : std_logic_vector(FIR_TAP_W - 1 downto 0) := (others => '0');
      signal opx  : sample_t := (others => '0');
      signal opm  : fir_tap_t := (others => '0');
      signal prd  : signed(SAMPLE_W + FIR_TAP_W - 1 downto 0) := (others => '0');
      signal ac   : fir_sum_t := (others => '0');
    begin
      c_we <= '1' when cw_en = '1' and unsigned'("" & cw_bank) = b
                       and cw_addr(SL + 4 downto SL) = j else '0';

      p_cmem : process (clk)
      begin
        if rising_edge(clk) then
          if c_we = '1' then
            cmem(to_integer(cw_addr(SL - 1 downto 0))) <= std_logic_vector(cw_data);
          end if;
          c_q  <= cmem(to_integer(c_ra));
          c_q2 <= c_q;
        end if;
      end process;

      p_mac : process (clk)
      begin
        if rising_edge(clk) then
          opx <= lane(h_q2, j);
          opm <= signed(c_q2);
          prd <= opx * opm;
          if mv(3) = '1' then
            if mf(3) = '1' then
              ac <= resize(prd, FIR_SUM_W);
            else
              ac <= ac + prd;
            end if;
          end if;
        end if;
      end process;

      acc(b * LANES + j) <= ac;
    end generate;
  end generate;

  ---------------------------------------------------------------------------------
  -- Lane sums: G_SEGS lanes for each of the four results, one lane per clock
  ---------------------------------------------------------------------------------
  p_sum : process (clk)
  begin
    if rising_edge(clk) then
      if t = T_SUM - 1 then
        sv   <= '1';
        l    <= 0;
        sseg <= 0;
        sg   <= "00";
      elsif sv = '1' then
        if sseg = G_SEGS - 1 then
          sseg <= 0;
          sg   <= sg + 1;
        else
          sseg <= sseg + 1;
        end if;
        if l = 2 * LANES - 1 then
          sv <= '0';
        else
          l <= l + 1;
        end if;
      end if;

      lp   <= acc(l);
      s1_v <= sv;
      s1_f <= '0';
      s1_l <= '0';
      if sseg = 0 then
        s1_f <= '1';
      end if;
      if sseg = G_SEGS - 1 then
        s1_l <= '1';
      end if;
      s1_g <= sg;

      if s1_f = '1' then
        sum <= lp;
      else
        sum <= sum + lp;
      end if;
      s2_l <= s1_v and s1_l;
      s2_g <= s1_g;

      if s2_l = '1' and blank = '0' then
        y_r(to_integer(s2_g)) <= sum;
      end if;

      if rst = '1' then
        sv   <= '0';
        s1_v <= '0';
        s2_l <= '0';
        y_r  <= (others => (others => '0'));
      end if;
    end if;
  end process;

  busy      <= run;
  out_valid <= ovld;
  y         <= y_r;
  dly       <= dly_r;

  -- simulation only: the caller keeps the delays below N
  p_chk : process (clk)
  begin
    if rising_edge(clk) then
      if t >= 1 and t <= 4 then
        assert to_integer(d(t - 1)) < G_SEGS * SEG
          report "eq_fir: a delay is not below the number of taps" severity error;
      end if;
    end if;
  end process;
end architecture;
