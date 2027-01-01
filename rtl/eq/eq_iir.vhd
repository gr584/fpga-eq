-- Stereo IIR EQ for the Cmod A7: two coefficient banks of 2^G_STAGE_LOG2 biquads per
-- channel, Direct Form I with first-order error feedback, click-free changes by
-- crossfading between the banks.
-- Spec: docs/eq-iir-design.md, for the inputs, taps and commits docs/eq-fir-design.md
-- section 5; bit-exact model: model/eq_iir.py and `ChainIir` in model/eq_fir.py (the model
-- wins).
--
-- Formats (integers; a sample is 24-bit, full scale +/-2^23):
--   coefficient  48-bit Q4.44; stage words k = 0..4: b0, b1, b2, -a1, -a2; of stage 0 of
--                each channel word 5 is the gain word (unity 2^44) and word 7 the gain
--                word of the dry tap (word 6 is eq_ctl's: source and delay)
--   node         48-bit, sample * 2^20 (+24 dB headroom), stored with the 44-bit
--                remainder e of the sum that made it (92-bit node RAM word)
--   stage        acc = e(node s+1, n-1) + five exact 48 x 48 products (98-bit
--                accumulator); node s+1 <- acc >> 44 saturated to 48 bits,
--                e <- acc mod 2^44
--   output       acc = 2^63 + v_cur * w_cur + v_nxt * w_nxt; out <- acc >> 64 saturated
--                to 24 bits; weights w = (gain * f) >> 16, f = 2^16 - g (cur), g (nxt)
--
-- Both banks always run, each with its own input (node 0) and history: four streams (bank
-- 0 ch A, bank 0 ch B, bank 1 ch A, bank 1 ch B). Each stream also has a dry value, which
-- only the output reads. The output is the active side, or during a change a crossfade from
-- the active side (cur) to the next one; a side is a bank and a tap: 0 chain (node N), 1
-- dry (the dry value, kept as node N + 1), 2 FIR only (node 0). It is multiplied by the
-- bank's gain word, dry by the dry gain word; by unity as long as the bank is not
-- `committed`: after a reset the RAM still holds the words of an earlier upload.
--
-- Changes (sw_req, one-clock strobe with sw_*, ignored while sw_busy): taken at the next
-- in_valid at which no change is running (a change never starts in the sample in which
-- the previous one ends), never on the clock of sw_req itself.
--   sw_bank = '1'  switch to the other bank, same tap; its filters restart in the first
--                  sample: sw_clear = '1' cleared (history terms and remainder count as
--                  0: age 1 and 2 in that sample, age 2 in the next), '0' from the active
--                  bank's history (the same terms are read from the active bank)
--                  sw_keep = '1': they go on with their own history (sw_clear: no matter), for
--                  a bank that has run on its coefficients since its last restart
--   sw_stay = '1'  (with sw_bank = '1') only the restart of the other bank: no change follows
--   sw_bank = '0'  same bank, tap = sw_tap
--   then sw_warm * 16 samples with the output all cur, then g rises by 2^(16 - sw_fade)
--   per sample (the output reaches the next side in 2^sw_fade samples); in the sample
--   after g reached 2^16 the next side becomes cur (cur_bank, cur_tap) and sw_busy
--   drops. After configuration and rst: bank 0, tap dry, no change, and the first sample
--   clears both banks.
--
-- Work per sample: the clock of in_valid is clock 0.
--   t = 1 .. 8      IN: node 0 of the four streams <- in_n0, then node N + 1 <- in_dry << 20
--   t = 1 .. 4      W: gain words of (cur, A), (nxt, A), (cur, B), (nxt, B) read; the
--                   weight multiplier makes w_r(0..3) by t = 9
--   t = T_ST ..     ST: for each stage s, for each stream q, five terms on five clocks,
--     + 20N - 1       one term per clock: -a1 * node s+1 [n-1] (with its remainder),
--                   -a2 * node s+1 [n-2], b1 * node s [n-1], b2 * node s [n-2],
--                   b0 * node s [n] (the previous stage's result, 20 clocks later)
--   t = T_OUT .. +3 OUT: per channel v_cur * w_cur, v_nxt * w_nxt
--   t = T_END       out_valid (LAT = 20N + 27 clocks after in_valid; 667 for N = 32)
-- Term pipeline (issue at t): RAM address at t, RAM output register t + 1, operands
-- t + 2, multiplier t + 3 .. t + 6, accumulator t + 7. After an op's last term: result
-- and remainder registered at t + 8, node written (or output registered) at t + 9. A
-- stream's next op reads that node at its last term, 20 clocks after the previous last
-- term, so the write is always there 10 clocks early.
--
-- Memories:
--   coefficient RAM 2^(G + 5) x 48, address bank & ch & stage & k, written through cw_*
--     (eq_ctl writes only the bank no output uses); after configuration every stage is
--     identity (b0 = 1) and every gain unity, in both banks.
--   node RAM 2^(G + 5) x 92, address bank & ch & node & slot; slot = (sample count - age)
--     mod 4 (each node keeps its last four values). Zero after configuration.
--
-- Interface: in_valid starts a sample while busy = '0' (ignored while busy); in_n0 and
-- in_dry (index bank & ch) are not registered: they must hold for the 8 clocks after it.
-- out_a / out_b are final at out_valid and hold until the next sample's OUT; rst sets them
-- to 0. sat_node and sat_out come with out_valid: in this sample a node of a committed bank
-- that the output used saturated, an output sample saturated. The idle bank does not count,
-- since an upload may be writing its coefficients.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.eq_pkg.all;
use work.eq_fir_pkg.all;

entity eq_iir is
  generic (
    G_STAGE_LOG2 : positive  := 5         -- 2^G stages per channel
  );
  port (
    clk       : in  std_logic;
    rst       : in  std_logic;
    in_valid  : in  std_logic;
    in_n0     : in  node_arr_t;           -- node 0 (sample * 2^20)
    in_dry    : in  fir_dly_arr_t;        -- the dry tap's sample
    committed : in  std_logic_vector(1 downto 0);   -- per bank, see above
    -- change request (eq_ctl)
    sw_req    : in  std_logic;            -- strobe, ignored while sw_busy
    sw_bank   : in  std_logic;            -- '1' to the other bank, '0' same bank
    sw_tap    : in  tap_t;                -- the next tap for sw_bank = '0'
    sw_clear  : in  std_logic;            -- sw_bank = '1': restart cleared, else handoff,
    sw_keep   : in  std_logic;            -- or no restart,
    sw_stay   : in  std_logic;            -- or nothing but the restart
    sw_warm   : in  unsigned(15 downto 0);    -- warm-up, x 16 samples
    sw_fade   : in  unsigned(3 downto 0);     -- crossfade over 2^sw_fade samples
    sw_busy   : out std_logic;            -- a request is pending or a change running
    cur_bank  : out std_logic;            -- the active side
    cur_tap   : out tap_t;
    -- coefficient writes
    cw_en     : in  std_logic;
    cw_addr   : in  unsigned(G_STAGE_LOG2 + 4 downto 0);
    cw_data   : in  std_logic_vector(47 downto 0);
    -- output
    busy      : out std_logic;
    out_valid : out std_logic;
    out_a     : out sample_t;
    out_b     : out sample_t;
    sat_node  : out std_logic;
    sat_out   : out std_logic
  );
end entity;

architecture rtl of eq_iir is
  constant SL     : natural := G_STAGE_LOG2;
  constant NST    : natural := 2**SL;
  constant CW     : natural := 48;              -- coefficient width
  constant CF     : natural := 44;              -- coefficient fraction bits
  constant VW     : natural := 48;              -- node width
  constant VF     : natural := 20;              -- node fraction bits below the sample LSB
  constant EW     : natural := CF;              -- remainder width
  constant PW     : natural := CW + VW;         -- 96
  constant AW     : natural := 98;              -- accumulator
  constant OSH    : natural := CF + VF;         -- 64: output shift
  constant FADE_F : natural := 16;
  constant CA_W   : natural := SL + 5;          -- bank, ch, stage, k (3)
  constant NA_W   : natural := SL + 5;          -- bank, ch, node (SL + 1), slot (2)
  constant K_GAIN : natural := 5;
  constant K_DRY  : natural := 7;
  constant T_ST   : natural := 5;
  constant T_OUT  : natural := T_ST + 20 * NST + 9;
  constant T_END  : natural := T_OUT + 13;
  constant FULL   : unsigned(FADE_F downto 0) := (FADE_F => '1', others => '0');

  -- coefficient RAM -----------------------------------------------------------------
  type cmem_t is array (0 to 2**CA_W - 1) of std_logic_vector(CW - 1 downto 0);

  function init_coef return cmem_t is
    variable m : cmem_t := (others => (others => '0'));
  begin
    for i in m'range loop
      if i mod 8 = 0 then                                   -- b0 of every stage = 1.0
        m(i) := (CF => '1', others => '0');
      elsif (i mod 8 = K_GAIN or i mod 8 = K_DRY) and (i / 8) mod NST = 0 then
                                                            -- gain words = unity
        m(i) := (CF => '1', others => '0');
      end if;
    end loop;
    return m;
  end function;

  signal cmem : cmem_t := init_coef;
  signal c_ra : natural range 0 to 2**CA_W - 1;
  signal c_q  : std_logic_vector(CW - 1 downto 0) := (others => '0');
  signal c_q2 : std_logic_vector(CW - 1 downto 0) := (others => '0');

  -- node RAM ----------------------------------------------------------------------
  type nmem_t is array (0 to 2**NA_W - 1) of std_logic_vector(EW + VW - 1 downto 0);
  signal nmem : nmem_t := (others => (others => '0'));
  signal n_ra : natural range 0 to 2**NA_W - 1;
  signal n_wa : natural range 0 to 2**NA_W - 1;
  signal n_we : std_logic;
  signal n_wd : std_logic_vector(EW + VW - 1 downto 0);
  signal n_q  : std_logic_vector(EW + VW - 1 downto 0) := (others => '0');
  signal n_q2 : std_logic_vector(EW + VW - 1 downto 0) := (others => '0');

  -- sample control ------------------------------------------------------------------
  signal run    : std_logic := '0';
  signal t      : natural range 0 to T_END := 0;
  signal kk     : natural range 0 to 4 := 0;        -- ST: term
  signal qq     : unsigned(1 downto 0) := "00";     -- ST: stream (bank & ch)
  signal ss     : unsigned(SL - 1 downto 0) := (others => '0');   -- ST: stage
  signal slot   : unsigned(1 downto 0) := "00";     -- sample count mod 4
  signal ovld   : std_logic := '0';

  -- changes ---------------------------------------------------------------------------
  signal pend    : std_logic := '0';
  signal p_bank  : std_logic := '0';
  signal p_tap   : tap_t := TAP_DRY;
  signal p_clear : std_logic := '0';
  signal p_keep  : std_logic := '0';
  signal p_stay  : std_logic := '0';
  signal p_warm  : unsigned(15 downto 0) := (others => '0');
  signal p_fade  : unsigned(3 downto 0) := (others => '0');
  signal trans   : std_logic := '0';
  signal cur_b   : std_logic := '0';
  signal cur_y   : tap_t := TAP_DRY;
  signal nxt_b   : std_logic := '0';
  signal nxt_y   : tap_t := TAP_DRY;
  signal warm    : unsigned(19 downto 0) := (others => '0');
  signal step    : unsigned(FADE_F downto 0) := FULL;
  signal g       : unsigned(FADE_F downto 0) := (others => '0');
  signal clr_pd  : std_logic := '1';
  signal zc_p    : std_logic_vector(1 downto 0) := "00";     -- per bank: cleared before
  signal xc_p    : std_logic_vector(1 downto 0) := "00";     -- handed off last sample
  signal z1, z2  : std_logic_vector(1 downto 0) := "00";     -- this sample: age 1 / 2 = 0
  signal x1, x2  : std_logic_vector(1 downto 0) := "00";     -- age 1 / 2 from other bank

  -- weights -----------------------------------------------------------------------
  type w_arr_t is array (0 to 3) of signed(CW - 1 downto 0);
  signal w_r   : w_arr_t := (others => (others => '0'));     -- (cur A, nxt A, cur B, nxt B)
  signal wg    : signed(CW - 1 downto 0) := (others => '0');
  signal wf    : signed(FADE_F + 1 downto 0) := (others => '0');
  signal wm1   : signed(CW + FADE_F + 1 downto 0) := (others => '0');
  signal wm2   : signed(CW + FADE_F + 1 downto 0) := (others => '0');

  -- term pipeline -----------------------------------------------------------------
  type tctl_t is record
    vld   : std_logic;                    -- a MAC term
    first : std_logic;                    -- the op's first term (start value)
    last  : std_logic;                    -- the op's last term (result)
    use_p : std_logic;                    -- accumulate the product
    use_e : std_logic;                    -- start from the remainder read with this term
    isout : std_logic;                    -- an output op (else a stage)
    wsel  : unsigned(1 downto 0);         -- output op: weight (ch & side)
    dst   : unsigned(NA_W - 1 downto 0);  -- stage op: node write address
  end record;
  constant TCTL_0 : tctl_t := ('0', '0', '0', '0', '0', '0', "00", (others => '0'));
  type tctl_arr_t is array (0 to 8) of tctl_t;
  signal cd    : tctl_arr_t := (others => TCTL_0);   -- cd(i): term issued i + 1 clocks ago
  signal iss   : tctl_t;

  type e_arr_t is array (0 to 4) of std_logic_vector(EW - 1 downto 0);
  signal e_d   : e_arr_t := (others => (others => '0'));
  signal opc   : signed(CW - 1 downto 0) := (others => '0');
  signal opn   : signed(VW - 1 downto 0) := (others => '0');
  signal p1, p2, p3, p4 : signed(PW - 1 downto 0) := (others => '0');
  signal acc   : signed(AW - 1 downto 0) := (others => '0');
  signal y_r   : signed(VW - 1 downto 0) := (others => '0');
  signal e_r   : std_logic_vector(EW - 1 downto 0) := (others => '0');
  signal oa    : sample_t := (others => '0');
  signal ob    : sample_t := (others => '0');
  signal ovn   : std_logic := '0';                  -- y_r: a saturated node, output
  signal ovo   : std_logic := '0';
  signal sn, so : std_logic := '0';                 -- one in this sample so far

  function bi(b : std_logic) return natural is            -- a bank bit as an index
  begin
    if b = '1' then return 1; else return 0; end if;
  end function;

  -- r does not fit into w bits
  function over(r : signed; w : positive) return std_logic is
    variable v : signed(r'length - 1 downto 0) := r;
  begin
    for i in v'high - 1 downto w - 1 loop
      if v(i) /= v(v'high) then
        return '1';
      end if;
    end loop;
    return '0';
  end function;

  -- r saturated to w bits (r: any width > w, descending range)
  function sat(r : signed; w : positive) return signed is
    variable v   : signed(r'length - 1 downto 0) := r;
    variable o   : signed(w - 1 downto 0);
  begin
    if over(r, w) = '1' then
      o := (others => not v(v'high));
      o(w - 1) := v(v'high);
    else
      o := v(w - 1 downto 0);
    end if;
    return o;
  end function;
begin
  ---------------------------------------------------------------------------------
  -- Term issue: read addresses and the control of the term issued this clock
  ---------------------------------------------------------------------------------
  p_issue : process (all)
    variable ci   : unsigned(2 downto 0);           -- coefficient index
    variable nd   : unsigned(SL downto 0);          -- node
    variable age  : unsigned(1 downto 0);
    variable b    : std_logic;                      -- the stream's bank
    variable rb   : std_logic;                      -- the bank read
    variable chn  : std_logic;
    variable side : std_logic;
    variable y    : tap_t;                          -- the side's tap
    variable ca   : unsigned(CA_W - 1 downto 0);
    variable na   : unsigned(NA_W - 1 downto 0);
    variable c    : tctl_t;
    variable wi   : natural range 0 to 3;
  begin
    c    := TCTL_0;
    ca   := (others => '0');
    na   := (others => '0');
    ci   := "000";
    nd   := (others => '0');
    age  := "00";
    b    := '0';
    rb   := '0';
    chn  := '0';
    side := '0';
    y    := TAP_CHAIN;
    wi   := 0;
    if run = '1' and t >= 1 and t <= 4 then          -- W: the gain words
      wi   := t - 1;
      chn  := to_unsigned(wi, 2)(1);
      side := to_unsigned(wi, 2)(0);
      if side = '0' then
        b := cur_b;
        y := cur_y;
      else
        b := nxt_b;
        y := nxt_y;
      end if;
      if y = TAP_DRY then ci := to_unsigned(K_DRY, 3); else ci := to_unsigned(K_GAIN, 3); end if;
      ca := b & chn & to_unsigned(0, SL) & ci;
    elsif run = '1' and t >= T_ST and t < T_ST + 20 * NST then   -- ST
      b   := qq(1);
      chn := qq(0);
      case kk is
        when 0      => ci := "011"; age := "01";
        when 1      => ci := "100"; age := "10";
        when 2      => ci := "001"; age := "01";
        when 3      => ci := "010"; age := "10";
        when others => ci := "000"; age := "00";
      end case;
      if kk <= 1 then
        nd := resize(ss, SL + 1) + 1;
      else
        nd := resize(ss, SL + 1);
      end if;
      rb := b;
      if age = "01" then
        rb := b xor x1(bi(b));
      elsif age = "10" then
        rb := b xor x2(bi(b));
      end if;
      ca := b & chn & ss & ci;
      na := rb & chn & nd & (slot - age);
      c.vld   := '1';
      if kk = 0 then
        c.first := '1';
        c.use_e := not z1(bi(b));
      end if;
      if kk = 4 then
        c.last := '1';
      end if;
      c.use_p := '1';
      if (age = "01" and z1(bi(b)) = '1') or (age = "10" and z2(bi(b)) = '1') then
        c.use_p := '0';
      end if;
      c.dst   := b & chn & (resize(ss, SL + 1) + 1) & slot;
    elsif run = '1' and t >= T_OUT and t <= T_OUT + 3 then       -- OUT
      wi   := t - T_OUT;
      chn  := to_unsigned(wi, 2)(1);
      side := to_unsigned(wi, 2)(0);
      if side = '0' then
        b := cur_b;
        y := cur_y;
      else
        b := nxt_b;
        y := nxt_y;
      end if;
      if y = TAP_CHAIN then
        nd := to_unsigned(NST, SL + 1);
      elsif y = TAP_DRY then
        nd := to_unsigned(NST + 1, SL + 1);
      end if;                                        -- FIR only: node 0
      na := b & chn & nd & slot;
      c.vld   := '1';
      c.first := not side;
      c.last  := side;
      c.use_p := '1';
      c.isout := '1';
      c.wsel  := to_unsigned(wi, 2);
    end if;
    c_ra <= to_integer(ca);
    n_ra <= to_integer(na);
    iss  <= c;
  end process;

  -- node writes: IN at t = 1 .. 8; stage results 9 clocks after an op's last term
  p_wr : process (all)
    variable d  : signed(VW - 1 downto 0);
    variable nd : unsigned(SL downto 0);
    variable q  : unsigned(1 downto 0);              -- stream (bank & ch)
  begin
    if run = '1' and t >= 1 and t <= 8 then
      q := to_unsigned((t - 1) mod 4, 2);
      if t <= 4 then
        d  := in_n0(to_integer(q));
        nd := (others => '0');
      else
        d  := shift_left(resize(in_dry(to_integer(q)), VW), VF);
        nd := to_unsigned(NST + 1, SL + 1);
      end if;
      n_we <= '1';
      n_wa <= to_integer(unsigned'(q & nd & slot));
      n_wd <= (EW - 1 downto 0 => '0') & std_logic_vector(d);
    else
      n_we <= cd(8).vld and cd(8).last and not cd(8).isout;
      n_wa <= to_integer(cd(8).dst);
      n_wd <= e_r & std_logic_vector(y_r);
    end if;
  end process;

  ---------------------------------------------------------------------------------
  -- Memories: simple dual port, read latency 2 (data register and output register)
  ---------------------------------------------------------------------------------
  p_cmem : process (clk)
  begin
    if rising_edge(clk) then
      if cw_en = '1' then
        cmem(to_integer(cw_addr)) <= cw_data;
      end if;
      c_q  <= cmem(c_ra);
      c_q2 <= c_q;
    end if;
  end process;

  p_nmem : process (clk)
  begin
    if rising_edge(clk) then
      if n_we = '1' then
        nmem(n_wa) <= n_wd;
      end if;
      n_q  <= nmem(n_ra);
      n_q2 <= n_q;
    end if;
  end process;

  ---------------------------------------------------------------------------------
  -- Datapath
  ---------------------------------------------------------------------------------
  p_dp : process (clk)
    variable base : signed(AW - 1 downto 0);
    variable prd  : signed(AW - 1 downto 0);
    variable r    : signed(AW - 1 downto 0);
  begin
    if rising_edge(clk) then
      cd <= iss & cd(0 to 7);

      -- operands (t + 2): the coefficient, or for an output op its weight
      if cd(1).isout = '1' then
        opc <= w_r(to_integer(cd(1).wsel));
      else
        opc <= signed(c_q2);
      end if;
      opn   <= signed(n_q2(VW - 1 downto 0));
      e_d   <= n_q2(EW + VW - 1 downto VW) & e_d(0 to 3);

      -- multiplier (t + 3 .. t + 6), registers for the DSP pipeline
      p1 <= opc * opn;
      p2 <= p1;
      p3 <= p2;
      p4 <= p3;

      -- accumulator (t + 7)
      if cd(6).use_p = '1' then
        prd := resize(p4, AW);
      else
        prd := (others => '0');
      end if;
      if cd(6).vld = '1' then
        if cd(6).first = '1' then
          base := (others => '0');
          if cd(6).isout = '1' then
            base(OSH - 1) := '1';                   -- round half up
          elsif cd(6).use_e = '1' then
            base(EW - 1 downto 0) := signed(e_d(4));
          end if;
          acc <= base + prd;
        else
          acc <= acc + prd;
        end if;
      end if;

      -- result (t_last + 8): a node with its remainder, or an output sample
      ovn <= '0';
      ovo <= '0';
      if cd(7).vld = '1' and cd(7).last = '1' then
        if cd(7).isout = '1' then
          r   := shift_right(acc, OSH);
          y_r <= resize(sat(r(AW - OSH - 1 downto 0), SAMPLE_W), VW);
          ovo <= over(r(AW - OSH - 1 downto 0), SAMPLE_W);
        else
          r   := shift_right(acc, CF);
          y_r <= sat(r(AW - CF - 1 downto 0), VW);
          ovn <= over(r(AW - CF - 1 downto 0), VW);
        end if;
        e_r <= std_logic_vector(acc(EW - 1 downto 0));
      end if;

      -- output registers (t_last + 9)
      if cd(8).vld = '1' and cd(8).last = '1' and cd(8).isout = '1' then
        if cd(8).wsel(1) = '0' then
          oa <= y_r(SAMPLE_W - 1 downto 0);
        else
          ob <= y_r(SAMPLE_W - 1 downto 0);
        end if;
      end if;

      -- saturation in this sample
      if t = 1 then
        sn <= '0';
        so <= '0';
      end if;
      if ovn = '1' and (cd(8).dst(NA_W - 1) = cur_b or cd(8).dst(NA_W - 1) = nxt_b)
         and committed(bi(cd(8).dst(NA_W - 1))) = '1' then
        sn <= '1';
      end if;
      if ovo = '1' then
        so <= '1';
      end if;

      -- weights: gain word (read at t = 1..4, here at t = 3..6) x fade factor
      if run = '1' and t >= 3 and t <= 6 then
        wg <= signed(c_q2);
        if (to_unsigned(t - 3, 2)(0) = '0' and committed(bi(cur_b)) = '0')
           or (to_unsigned(t - 3, 2)(0) = '1' and committed(bi(nxt_b)) = '0') then
          wg <= (CF => '1', others => '0');                -- not committed: unity
        end if;
        if to_unsigned(t - 3, 2)(0) = '0' then
          wf <= signed(resize(FULL - g, FADE_F + 2));    -- cur
        else
          wf <= signed(resize(g, FADE_F + 2));           -- nxt
        end if;
      end if;
      wm1 <= wg * wf;
      wm2 <= wm1;
      if run = '1' and t >= 6 and t <= 9 then
        w_r(t - 6) <= wm2(CW + FADE_F - 1 downto FADE_F);
      end if;

      if rst = '1' then
        cd <= (others => TCTL_0);
        sn <= '0';
        so <= '0';
        oa <= (others => '0');
        ob <= (others => '0');
      end if;
    end if;
  end process;

  ---------------------------------------------------------------------------------
  -- Sample sequencer and changes
  ---------------------------------------------------------------------------------
  p_ctl : process (clk)
    variable v_trans : std_logic;
    variable v_cb, v_nb : std_logic;
    variable v_cy, v_ny : tap_t;
    variable v_warm  : unsigned(19 downto 0);
    variable v_step  : unsigned(FADE_F downto 0);
    variable v_g     : unsigned(FADE_F downto 0);
    variable start   : boolean;
    variable zc, xc  : std_logic_vector(1 downto 0);
  begin
    if rising_edge(clk) then
      ovld <= '0';

      -- a request waits for the next sample (ignored while one is pending or running)
      if sw_req = '1' and pend = '0' and trans = '0' then
        pend    <= '1';
        p_bank  <= sw_bank;
        p_tap   <= sw_tap;
        p_clear <= sw_clear;
        p_keep  <= sw_keep;
        p_stay  <= sw_stay;
        p_warm  <= sw_warm;
        p_fade  <= sw_fade;
      end if;

      if run = '0' then
        if in_valid = '1' then
          run   <= '1';
          t     <= 1;

          v_trans := trans;
          v_cb    := cur_b;
          v_cy    := cur_y;
          v_nb    := nxt_b;
          v_ny    := nxt_y;
          v_warm  := warm;
          v_step  := step;
          v_g     := g;
          if trans = '1' and g = FULL then         -- the change is over
            v_cb    := nxt_b;
            v_cy    := nxt_y;
            v_trans := '0';
            v_g     := (others => '0');
          end if;
          start := trans = '0' and pend = '1';
          if start then
            pend    <= '0';
            v_trans := not p_stay;
            if p_bank = '1' then
              v_nb := not v_cb;
              v_ny := v_cy;
            else
              v_nb := v_cb;
              v_ny := p_tap;
            end if;
            v_warm := p_warm & "0000";
            v_step := shift_right(FULL, to_integer(p_fade));
            v_g    := (others => '0');
          end if;
          if v_trans = '0' then
            v_nb := v_cb;
            v_ny := v_cy;
          elsif v_warm /= 0 then
            v_warm := v_warm - 1;
          else
            v_g := v_g + v_step;
          end if;
          for bk in 0 to 1 loop
            zc(bk) := clr_pd;
            xc(bk) := '0';
            if start and p_bank = '1' and p_keep = '0' and bi(not v_cb) = bk then
              if p_clear = '1' then
                zc(bk) := '1';
              else
                xc(bk) := '1';
              end if;
            end if;
          end loop;
          z1     <= zc;
          z2     <= zc or zc_p;
          zc_p   <= zc;
          x1     <= xc;
          x2     <= xc or xc_p;
          xc_p   <= xc;
          clr_pd <= '0';
          trans  <= v_trans;
          cur_b  <= v_cb;
          cur_y  <= v_cy;
          nxt_b  <= v_nb;
          nxt_y  <= v_ny;
          warm   <= v_warm;
          step   <= v_step;
          g      <= v_g;
        end if;
      else
        t <= t + 1;
        -- stage term counters: valid from T_ST
        if t = T_ST - 1 then
          kk <= 0;
          qq <= "00";
          ss <= (others => '0');
        elsif kk = 4 then
          kk <= 0;
          qq <= qq + 1;
          if qq = 3 then
            ss <= ss + 1;
          end if;
        else
          kk <= kk + 1;
        end if;
        if t = T_END - 1 then
          run  <= '0';
          t    <= 0;
          ovld <= '1';
          slot <= slot + 1;
        end if;
      end if;

      if rst = '1' then
        run    <= '0';
        t      <= 0;
        ovld   <= '0';
        slot   <= (others => '0');
        pend   <= '0';
        trans  <= '0';
        cur_b  <= '0';
        cur_y  <= TAP_DRY;
        nxt_b  <= '0';
        nxt_y  <= TAP_DRY;
        warm   <= (others => '0');
        g      <= (others => '0');
        clr_pd <= '1';
        zc_p   <= "00";
        xc_p   <= "00";
      end if;
    end if;
  end process;

  busy      <= run;
  out_valid <= ovld;
  out_a     <= oa;
  out_b     <= ob;
  sw_busy   <= pend or trans;
  cur_bank  <= cur_b;
  cur_tap   <= cur_y;
  sat_node  <= ovld and sn;
  sat_out   <= ovld and so;
end architecture;
