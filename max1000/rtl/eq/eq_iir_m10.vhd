-- The MAX1000's stereo IIR EQ (exploration board only; the Cmod A7 has rtl/eq/eq_iir.vhd):
-- a cascade of 2^G_STAGE_LOG2 biquads per channel, Direct Form I with first-order error
-- feedback, computed by one sequential multiply-accumulate engine.
-- Spec: docs/max1000-eq-iir.md; bit-exact model: model/eq_iir_m10.py (the model wins).
--
-- Formats (integers; a sample is 24-bit, full scale +/-2^23):
--   coefficient word  32-bit Q3.29, stage words k = 0..4: b0, b1, b2, -a1, -a2
--   gain word         word 5 of stage 0 of each channel: output = node * gain / 2^29
--                     (unity = 2^20)
--   node              35-bit, sample * 2^9 (+12 dB headroom), stored with the 12-bit
--                     remainder e of the result that made it (47-bit RAM word)
--   term              (coef * node) >> 17;  accumulator 52 bits
--   result            acc >> 12 saturated to 35 bits (a node) or 24 bits (an output);
--                     e = acc mod 2^12
--
-- Work per input sample (in_valid), as a sequence of "ops" of OP_LEN = 11 clocks each:
--   IN A, IN B          node 0 <- sample << 9 (accumulator loaded with sample << 21)
--   ST A 0..N-1         stage s: acc = e(node s+1, n-1) + sum of 5 terms, in the order
--   ST B 0..N-1           -a1 * node s+1 [n-1], -a2 * node s+1 [n-2],
--                         b0 * node s [n], b1 * node s [n-1], b2 * node s [n-2];
--                       node s+1 [n] <- result, with its remainder
--   OUT A, OUT B        acc = 2^11 + gain * last node [n]; out_x <- result (24 bits)
-- With bypass = '1' OUT reads node 0, so the output is the input times the gain word
-- (exactly the input at unity gain). The stages run anyway, so their history stays in
-- step and bypass can be switched off without a transient. N = 2^G_STAGE_LOG2.
-- A sample takes (2N + 4) * 11 + 1 clocks from in_valid to out_valid (397 for N = 16).
--
-- Clearing: a sample with clear = '1' (or the first one after rst) computes the stages
-- as if their history were zero: the terms of age 1 and 2 and the remainder are left
-- out of the accumulator (in the next sample the terms of age 2). Use it with a bank
-- switch that changes the filters a lot: a low-frequency resonator turns history that
-- belongs to another filter into an oscillation up to ~1/sin(w0) times larger.
--
-- Op timeline (clock c of the op; registers update at the end of the clock):
--   c = 0..4   term c: coefficient and node RAM read addresses (registered in the RAM)
--   c + 1      RAM data -> RAM output registers = multiplier operands (opc, opn; the
--              remainder of term 0 -> e_q)
--   c + 2      four 18 x 18 partial products -> pp_* (multiplier output registers)
--   c + 3      (coef * node) >> 17 from the partial products -> prd
--   c = 2      acc <- start value (IN: sample << 21; ST: e_q; OUT: 2^11)
--   c + 4      acc <- acc + prd (ST: c = 4..8 except cleared terms; OUT: c = 4 only)
--   c = 9      y <- saturated acc >> 12
--   c = 10     IN / ST: node RAM <- (acc mod 2^12, y) (acc holds from c = 9 to the next
--              op's c = 2); OUT: out_a or out_b <- y
-- An op's RAM write (c = 10) comes before the next op's first read (its c = 0).
--
-- The product is split so that each part fits one 18 x 18 multiplier and its output
-- register (a 32 x 35 product with its adder tree does not fit one 10.2 ns clock):
-- coef = ch * 2^17 + cl, node = nh * 2^17 + nl with cl, nl unsigned 17 bits; then
-- (coef * node) >> 17 = ch*nh * 2^17 + ch*nl + cl*nh + (cl*nl >> 17), exactly. As
-- cl*nl < 2^34, the first and last parts are a concatenation (no adder).
--
-- Memories (inferred M9K):
--   coefficient RAM 2^(G_STAGE_LOG2 + 5) x 32, address bank & ch & stage & k; written
--     through cw_*; after configuration every stage is identity (b0 = 1) and every
--     gain unity, in both banks (init function, needs Quartus "SINGLE IMAGE WITH ERAM").
--   node RAM 2^(G_STAGE_LOG2 + 4) x 47, address ch & node & slot; slot = (sample count
--     - age) mod 4 (a ring of the last four values of each node). Zero after
--     configuration.
-- rst clears the control, the sample counter and out_a / out_b, and makes the next
-- sample a clearing one (the ring slots no longer line up); both RAMs keep their
-- contents.
--
-- Interface:
--   * in_valid starts a sample while the engine is idle (busy = '0'); in_valid while
--     busy is ignored. in_a / in_b must hold for 14 clocks after the in_valid clock
--     (in_a is read 3 clocks after it, in_b OP_LEN + 3). bank, bypass and clear are
--     sampled with in_valid.
--   * out_a changes OP_LEN clocks before out_b; both are final when out_valid pulses
--     (one clock) and hold until the next sample's OUT ops.
--   * cw_en writes cw_data to coefficient address cw_addr (bank & ch & stage & k), at
--     any time. A write to the bank in use while a sample is computed takes effect at
--     an undefined point of that sample: write the other bank, then switch `bank`.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.eq_pkg.all;

entity eq_iir_m10 is
  generic (
    G_STAGE_LOG2 : positive := 4          -- 2^G stages per channel
  );
  port (
    clk       : in  std_logic;
    rst       : in  std_logic;
    in_valid  : in  std_logic;
    in_a      : in  sample_t;
    in_b      : in  sample_t;
    bank      : in  std_logic;            -- coefficient bank used (sampled at in_valid)
    bypass    : in  std_logic;            -- output = input * gain (sampled at in_valid)
    clear     : in  std_logic;            -- restart the filters (sampled at in_valid)
    cw_en     : in  std_logic;
    cw_addr   : in  unsigned(G_STAGE_LOG2 + 4 downto 0);
    cw_data   : in  std_logic_vector(31 downto 0);
    busy      : out std_logic;
    out_valid : out std_logic;
    out_a     : out sample_t;
    out_b     : out sample_t
  );
end entity;

architecture rtl of eq_iir_m10 is
  constant NST     : natural := 2**G_STAGE_LOG2;
  constant CW      : natural := 32;               -- coefficient width
  constant SW      : natural := 35;               -- node width
  constant SS      : natural := 9;                -- node fraction bits below the sample LSB
  constant EW      : natural := 12;               -- remainder width (= result shift)
  constant DROP    : natural := 17;               -- product LSBs dropped
  constant PW      : natural := CW + SW - DROP;   -- 50: product width after the drop
  constant AW      : natural := 52;               -- accumulator width
  constant OP_LEN  : natural := 11;
  constant CA_W    : natural := G_STAGE_LOG2 + 5; -- coefficient address width
  constant NA_W    : natural := G_STAGE_LOG2 + 4; -- node address width
  constant K_GAIN  : natural := 5;

  -- coefficient RAM ----------------------------------------------------------------
  type cmem_t is array (0 to 2**CA_W - 1) of std_logic_vector(CW - 1 downto 0);

  function init_coef return cmem_t is
    variable m : cmem_t := (others => (others => '0'));
  begin
    for i in m'range loop
      if i mod 8 = 0 then                                   -- b0 of every stage = 1.0
        m(i) := std_logic_vector(to_signed(2**29, CW));
      elsif i mod 8 = K_GAIN and (i / 8) mod NST = 0 then   -- gain words = unity
        m(i) := std_logic_vector(to_signed(2**20, CW));
      end if;
    end loop;
    return m;
  end function;

  signal cmem : cmem_t := init_coef;
  signal c_ra : natural range 0 to 2**CA_W - 1;
  signal c_q  : std_logic_vector(CW - 1 downto 0);
  signal c_q2 : std_logic_vector(CW - 1 downto 0) := (others => '0');

  -- node RAM ----------------------------------------------------------------------
  type nmem_t is array (0 to 2**NA_W - 1) of std_logic_vector(EW + SW - 1 downto 0);
  signal nmem : nmem_t := (others => (others => '0'));
  signal n_ra : natural range 0 to 2**NA_W - 1;
  signal n_wa : natural range 0 to 2**NA_W - 1;
  signal n_we : std_logic;
  signal n_q  : std_logic_vector(EW + SW - 1 downto 0);
  signal n_q2 : std_logic_vector(EW + SW - 1 downto 0) := (others => '0');

  -- control -----------------------------------------------------------------------
  type ph_t is (P_IDLE, P_IN, P_ST, P_OUT);
  signal ph     : ph_t := P_IDLE;
  signal ch     : std_logic := '0';
  signal stg    : unsigned(G_STAGE_LOG2 - 1 downto 0) := (others => '0');
  signal cyc    : natural range 0 to OP_LEN - 1 := 0;
  signal slot   : unsigned(1 downto 0) := (others => '0');   -- sample count mod 4
  signal bank_s : std_logic := '0';
  signal byp_s  : std_logic := '0';
  signal clr_pd : std_logic := '1';     -- clear the next sample (after config, rst)
  signal z1     : std_logic := '0';     -- this sample: terms of age 1 + remainder = 0
  signal z2     : std_logic := '0';     -- this sample: terms of age 2 = 0
  signal ovld   : std_logic := '0';

  -- datapath ----------------------------------------------------------------------
  signal opc  : signed(CW - 1 downto 0);                     -- multiplier operands
  signal opn  : signed(SW - 1 downto 0);
  signal e_q  : unsigned(EW - 1 downto 0);                    -- e read with term 0
  signal pp_hh : signed(32 downto 0) := (others => '0');      -- ch * nh (15 x 18)
  signal pp_hl : signed(32 downto 0) := (others => '0');      -- ch * nl (15 x 18)
  signal pp_lh : signed(35 downto 0) := (others => '0');      -- cl * nh (18 x 18)
  signal pp_ll : signed(35 downto 0) := (others => '0');      -- cl * nl (18 x 18)
  signal prd  : signed(PW - 1 downto 0) := (others => '0');
  signal acc  : signed(AW - 1 downto 0) := (others => '0');
  signal y    : signed(SW - 1 downto 0) := (others => '0');
  signal oa   : sample_t := (others => '0');
  signal ob   : sample_t := (others => '0');

  signal is_st  : boolean;
  signal is_out : boolean;
  signal acc_ld : signed(AW - 1 downto 0);
begin
  is_st  <= ph = P_ST;
  is_out <= ph = P_OUT;

  ---------------------------------------------------------------------------------
  -- Read addresses (term cyc) and node write address
  ---------------------------------------------------------------------------------
  p_addr : process (all)
    variable k    : unsigned(2 downto 0);
    variable st_f : unsigned(G_STAGE_LOG2 - 1 downto 0);
    variable nd   : unsigned(G_STAGE_LOG2 downto 0);
    variable age  : unsigned(1 downto 0);
    variable ca   : unsigned(CA_W - 1 downto 0);
    variable na   : unsigned(NA_W - 1 downto 0);
  begin
    -- term order: -a1, -a2 (node s+1), b0, b1, b2 (node s)
    case cyc is
      when 0      => k := "011"; age := "01";
      when 1      => k := "100"; age := "10";
      when 2      => k := "000"; age := "00";
      when 3      => k := "001"; age := "01";
      when others => k := "010"; age := "10";
    end case;
    if cyc < 2 then
      nd := resize(stg, G_STAGE_LOG2 + 1) + 1;
    else
      nd := resize(stg, G_STAGE_LOG2 + 1);
    end if;
    st_f := stg;
    if is_out then                    -- gain word; last node (node 0 in bypass)
      k    := to_unsigned(K_GAIN, 3);
      st_f := (others => '0');
      age  := "00";
      if byp_s = '1' then
        nd := (others => '0');
      else
        nd := to_unsigned(NST, G_STAGE_LOG2 + 1);
      end if;
    end if;
    ca   := bank_s & ch & st_f & k;
    na   := ch & nd & (slot - age);
    c_ra <= to_integer(ca);
    n_ra <= to_integer(na);

    -- write: node 0 (IN) or node s+1 (ST), slot of sample n
    if ph = P_IN then
      nd := (others => '0');
    else
      nd := resize(stg, G_STAGE_LOG2 + 1) + 1;
    end if;
    na   := ch & nd & slot;
    n_wa <= to_integer(na);
  end process;

  n_we <= '1' when cyc = 10 and (ph = P_IN or ph = P_ST) else '0';

  ---------------------------------------------------------------------------------
  -- Memories (Quartus simple dual-port templates with the output register, read
  -- latency 2: c_q2 / n_q2 are the M9K output registers and the multiplier operands)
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
        nmem(n_wa) <= std_logic_vector(acc(EW - 1 downto 0)) & std_logic_vector(y);
      end if;
      n_q  <= nmem(n_ra);
      n_q2 <= n_q;
    end if;
  end process;

  opc <= signed(c_q2);
  opn <= signed(n_q2(SW - 1 downto 0));
  e_q <= unsigned(n_q2(EW + SW - 1 downto SW));

  ---------------------------------------------------------------------------------
  -- Accumulator start value: IN sample << 21, ST remainder, OUT 2^11
  ---------------------------------------------------------------------------------
  p_ld : process (all)
    variable v : signed(AW - 1 downto 0);
  begin
    v := (others => '0');
    if ph = P_IN then
      if ch = '0' then
        v := shift_left(resize(in_a, AW), EW + SS);
      else
        v := shift_left(resize(in_b, AW), EW + SS);
      end if;
    elsif is_st then
      if z1 = '0' then
        v(EW - 1 downto 0) := signed(e_q);
      end if;
    else
      v(EW - 1) := '1';
    end if;
    acc_ld <= v;
  end process;

  ---------------------------------------------------------------------------------
  -- Datapath
  ---------------------------------------------------------------------------------
  p_dp : process (clk)
    variable r   : signed(AW - EW - 1 downto 0);
    variable ovf : boolean;
    variable lim : signed(SW - 1 downto 0);
  begin
    if rising_edge(clk) then
      pp_hh <= opc(CW - 1 downto DROP) * opn(SW - 1 downto DROP);
      pp_hl <= opc(CW - 1 downto DROP) * signed('0' & opn(DROP - 1 downto 0));
      pp_lh <= signed('0' & opc(DROP - 1 downto 0)) * opn(SW - 1 downto DROP);
      pp_ll <= signed('0' & opc(DROP - 1 downto 0)) * signed('0' & opn(DROP - 1 downto 0));
      prd   <= (pp_hh & pp_ll(33 downto DROP)) + resize(pp_hl, PW) + resize(pp_lh, PW);

      if cyc = 2 then
        acc <= acc_ld;
      elsif (is_st and (cyc = 6                                   -- age 0
                        or ((cyc = 4 or cyc = 7) and z1 = '0')      -- age 1
                        or ((cyc = 5 or cyc = 8) and z2 = '0')))    -- age 2
            or (is_out and cyc = 4) then
        acc <= acc + prd;
      end if;

      if cyc = 9 then
        -- saturate to SW bits (a node) or SAMPLE_W bits (an output): overflow when a
        -- bit at or above the limit's sign position differs from the sign; the limit
        -- is -2^top or 2^top - 1, sign-extended to SW bits
        r   := acc(AW - 1 downto EW);
        ovf := false;
        for i in r'high - 1 downto SAMPLE_W - 1 loop
          if (i >= SW - 1 or is_out) and r(i) /= r(r'high) then
            ovf := true;
          end if;
        end loop;
        for i in 0 to SW - 1 loop
          if i >= SW - 1 or (is_out and i >= SAMPLE_W - 1) then
            lim(i) := r(r'high);
          else
            lim(i) := not r(r'high);
          end if;
        end loop;
        if ovf then
          y <= lim;
        else
          y <= r(SW - 1 downto 0);
        end if;
      end if;

      if cyc = 10 and is_out then
        if ch = '0' then
          oa <= y(SAMPLE_W - 1 downto 0);
        else
          ob <= y(SAMPLE_W - 1 downto 0);
        end if;
      end if;
      if rst = '1' then                 -- a transmitter fed from out_a / out_b sends 0
        oa <= (others => '0');
        ob <= (others => '0');
      end if;
    end if;
  end process;

  ---------------------------------------------------------------------------------
  -- Op sequencer
  ---------------------------------------------------------------------------------
  p_ctl : process (clk)
  begin
    if rising_edge(clk) then
      ovld <= '0';
      if ph = P_IDLE then
        cyc <= 0;
        if in_valid = '1' then
          ph     <= P_IN;
          ch     <= '0';
          bank_s <= bank;
          byp_s  <= bypass;
          z1     <= clear or clr_pd;
          z2     <= clear or clr_pd or z1;
          clr_pd <= '0';
        end if;
      elsif cyc /= OP_LEN - 1 then
        cyc <= cyc + 1;
      else
        cyc <= 0;
        case ph is
          when P_IN =>
            if ch = '0' then
              ch <= '1';
            else
              ch  <= '0';
              stg <= (others => '0');
              ph  <= P_ST;
            end if;
          when P_ST =>
            if stg /= NST - 1 then
              stg <= stg + 1;
            elsif ch = '0' then
              ch  <= '1';
              stg <= (others => '0');
            else
              ch <= '0';
              ph <= P_OUT;
            end if;
          when others =>                                 -- P_OUT
            if ch = '0' then
              ch <= '1';
            else
              ch   <= '0';
              ph   <= P_IDLE;
              ovld <= '1';
              slot <= slot + 1;
            end if;
        end case;
      end if;
      if rst = '1' then
        ph   <= P_IDLE;
        ch   <= '0';
        stg  <= (others => '0');
        cyc  <= 0;
        slot <= (others => '0');
        ovld <= '0';
        clr_pd <= '1';
      end if;
    end if;
  end process;

  busy      <= '0' when ph = P_IDLE else '1';
  out_valid <= ovld;
  out_a     <= oa;
  out_b     <= ob;
end architecture;
