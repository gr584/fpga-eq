-- Test-signal generator: one stereo 24-bit sample per frame for the internal S/PDIF
-- source. Waveforms (command 'W'): 0 dual sine (the old self-test signal: 997/1503 Hz at
-- 44.1 kHz, -1 dBFS, integer table steps), 1 sine at any frequency ('F'), 2 exponential
-- sweep ('E' edges, 'S' step; default 20 Hz - 20 kHz in 5 s), 3 white noise, 4 pink
-- noise, 5 silence, 6 impulses of 2^22 every 64 * 'P' samples, 7 the measurement sequence.
-- 'L' attenuates in 1 dB steps (0..127 dB), 'K' switches channels A/B on or off, 'R' loads a
-- rate code's defaults (k_a, k_b, F, E, S).
--
-- The measurement sequence (docs/eq-fir-design.md section 8): a gap of 64 * 'P' samples before,
-- between and after up to 8 single sweeps, each on the channels its two bits of 'O' name (and
-- 'K' allows), then silence. Each sweep starts at phase 0 and is multiplied by an envelope: a
-- straight line up over 2^13 samples and, past the upper edge, down over 256. While it runs
-- (wave = 7), 'E', 'S', 'K', 'P' and 'O' are rejected, and so is an 'L' below 6 dB unless 'O'
-- b16 allows it. An accepted 'W' ends it, 'R' and `sil` do with silence.
--
-- Silence without a command: a strobe on `sil` (input 3 selected), and 2^G_LIMIT_LOG2 frames
-- without an accepted command, so that a lost connection leaves nothing loud playing.
--
-- BIT-EXACT CONTRACT: model/testgen_model.py (rtl-spec-v2 section 5.5); tables and
-- defaults in the generated testgen_tables_pkg (model/testgen_tables.py).
--
-- Handshake: on `req` (the internal spdif_tx's sample_req) the generator computes the
-- NEXT frame's samples; smp_a, smp_b and the sync strobe update together on one clock,
-- at most TG_LAT_MAX = 400 clocks after req. Commands transfer when cmd_valid = '1' and
-- cmd_ready = '1' (idle and no req); they apply on that clock, so they never change
-- settings during a computation; cmd_ok / cmd_bad pulse on the next clock.
--
-- Clocks from req to the output update, e = TG_LEVEL_E(attenuation) = 0..21 (0 for
-- 0..6 dB), n = sweep octave 14..30: dual and sine 35 + 2e (max 77), sweep
-- 31 + (30 - n) + 2e + 19 (max 108; in a sequence 12 more), white 79 + 2e (max 121), pink
-- 231 + 2e (max 273), silence, gaps and impulses 15 + 2e (max 57).
--
-- Datapath: one sequential engine around a shared, pipelined 26 x 18 signed multiplier
-- and a 45-bit accumulator. The sequencer issues an op (operand selects and op type,
-- registered); the operands are muxed on the next clock:
--
--   selects -> [ma, mb] -> [pp_hi = ma(25:9)*mb, pp_lo = ma(8:0)*mb] -> [prod] -> [acc]
--
-- Each op is "load", "load + 2^16" (rounding) or "accumulate", all through one adder; the
-- result is in acc five clocks after the issue. Right shifts (level: >> e, sweep:
-- >> (30 - n)) are done in the accumulator one bit per clock. Every product of section
-- 5.5 is rewritten so no operand needs a subtraction:
--   sine:  s0 + ((s1 - s0)*dl + 2^16) >> 17   = ((-s0)*(dl - 2^17) + s1*dl + 2^16) >> 17
--   exp2:  e0 + ((e1 - e0)*u + 2^16) >> 17    = ((-e0)*(u - 2^17) + e1*u + 2^16) >> 17
--          (m << n) >> 17 = (m * 2^16) >> (30 - n), then >> 3
--   envelope: (x*g + 2^12) >> 13              = ((4x)*(4g) + 2^16) >> 17
--   level: (x*M + 2^(15+e)) >> (16+e)         = v >> 16 plus bit 15 of v, v = x*M >> e
--   pink:  each section (A*ps + B*x + 2^16) >> 17 (written to the state RAM); the sum
--          = ((C7*x + 2^16) + 2^17 * (pq + ps_0 + .. + ps_5)) >> 17, accumulated in acc
--          (each state read back from the RAM and added twice as ps * 2^16), clamped to
--          +-(2^23 - 1) by tg_pink_clamp (testgen_pkg) into a register (xc) that feeds
--          the level multiply.
-- (dl - 2^17 and u - 2^17 are just the 17-bit fraction with a '1' on top as an 18-bit
-- signed operand.)
--
-- Memories (inferred): sine quarter wave 1024 x 23 and EXP2 512 x 17 ROMs (block RAM
-- in Vivado), level and pink coefficients 256 x 23 ROM and, only with G_PINK, pink
-- states 16 x 26 RAM (these two in LUTs in Vivado, 2026-12-06). Reads have two
-- registers (address and output register). The pink states are not cleared: a flag
-- (pz) makes the first frame after a restart read them as zero.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use work.eq_pkg.all;
use work.testgen_pkg.all;
use work.testgen_tables_pkg.all;

entity testgen is
  generic (
    G_FS_CODE : natural := 2;      -- rate code whose defaults are loaded at reset (0..7)
    G_PINK    : boolean := true;   -- false: no pink noise ('W' 4 is rejected), saves logic
    G_LIMIT_LOG2 : positive := 24  -- silence after 2^n frames without a command (5.8 min)
  );
  port (
    clk, rst    : in  std_logic;
    -- frame handshake with the internal source's spdif_tx
    req         : in  std_logic;                      -- spdif_tx sample_req (one-clock strobe)
    smp_a       : out sample_t;                       -- registered
    smp_b       : out sample_t;                       -- registered
    sync        : out std_logic;                      -- strobe: the samples just put out start a sweep
    -- commands (valid/ready handshake)
    cmd_valid   : in  std_logic;
    cmd_ready   : out std_logic;
    cmd_code    : in  std_logic_vector(7 downto 0);   -- ASCII letter
    cmd_data    : in  std_logic_vector(31 downto 0);  -- d3 & d2 & d1 & d0
    cmd_ok      : out std_logic;                      -- strobe, the clock after the transfer
    cmd_bad     : out std_logic;                      -- strobe, the clock after the transfer
    sil         : in  std_logic := '0';               -- strobe: silence, from the next frame on
    -- settings and state for the status record (registered, valid at all times)
    st_wave     : out unsigned(2 downto 0);
    st_route    : out std_logic_vector(1 downto 0);   -- bit 0 = channel A on, bit 1 = B on
    st_atten    : out unsigned(6 downto 0);           -- dB
    st_k_a      : out unsigned(11 downto 0);
    st_k_b      : out unsigned(11 downto 0);
    st_f_inc    : out unsigned(31 downto 0);
    st_sw_step  : out unsigned(23 downto 0);
    st_sw_lo    : out unsigned(15 downto 0);
    st_sw_hi    : out unsigned(15 downto 0);
    st_sw_count : out unsigned(7 downto 0);
    st_gap      : out unsigned(15 downto 0);          -- 'P'
    st_opt      : out std_logic_vector(16 downto 0);  -- 'O'
    st_seg      : out unsigned(2 downto 0);           -- the sequence's segment (in a gap the next)
    st_seq_count : out unsigned(7 downto 0)
  );
end entity;

architecture rtl of testgen is
  constant ACC_W : natural := 45;

  -- ---- memories --------------------------------------------------------------------
  type srom_t is array (0 to 1023) of std_logic_vector(22 downto 0);
  type erom_t is array (0 to 511) of std_logic_vector(16 downto 0);
  type lrom_t is array (0 to 255) of std_logic_vector(22 downto 0);
  type pram_t is array (0 to 15) of std_logic_vector(25 downto 0);

  function init_srom return srom_t is
    variable r : srom_t;
  begin
    for i in r'range loop
      r(i) := std_logic_vector(to_unsigned(TG_SINE_Q(i), 23));
    end loop;
    return r;
  end function;

  function init_erom return erom_t is     -- TG_EXP2 - 2^17 (bit 17 is always set)
    variable r : erom_t;
  begin
    for i in r'range loop
      r(i) := std_logic_vector(to_unsigned(TG_EXP2(i) - 2**17, 17));
    end loop;
    return r;
  end function;

  -- Level and pink coefficients: word a (0..127) = '0' & M(a) (17 bits) & E(a) (5 bits);
  -- word 128 + j = coefficient (18 bits, signed) & "00000": j = 2k: TG_PINK_A(k),
  -- j = 2k + 1: TG_PINK_B(k) (k = 0..5), j = 12: TG_PINK_C6, j = 13: TG_PINK_C7.
  function init_lrom return lrom_t is
    variable r : lrom_t := (others => (others => '0'));
  begin
    for i in 0 to 127 loop
      r(i) := std_logic_vector(to_unsigned(TG_LEVEL_M(i), 18))
            & std_logic_vector(to_unsigned(TG_LEVEL_E(i), 5));
    end loop;
    for k in 0 to 5 loop
      r(128 + 2 * k)     := std_logic_vector(to_signed(TG_PINK_A(k), 18)) & "00000";
      r(128 + 2 * k + 1) := std_logic_vector(to_signed(TG_PINK_B(k), 18)) & "00000";
    end loop;
    r(140) := std_logic_vector(to_signed(TG_PINK_C6, 18)) & "00000";
    r(141) := std_logic_vector(to_signed(TG_PINK_C7, 18)) & "00000";
    return r;
  end function;

  signal srom : srom_t := init_srom;
  signal erom : erom_t := init_erom;
  signal lrom : lrom_t := init_lrom;

  signal saddr : natural range 0 to 1023 := 0;
  signal eaddr : natural range 0 to 511 := 0;
  signal laddr : natural range 0 to 255 := 0;
  signal sq1, sq : std_logic_vector(22 downto 0) := (others => '0');
  signal eq1, eq : std_logic_vector(16 downto 0) := (others => '0');
  signal lq1, lq : std_logic_vector(22 downto 0) := (others => '0');

  signal raddr, waddr : natural range 0 to 15 := 0;
  signal we    : std_logic := '0';
  signal wdata : std_logic_vector(25 downto 0) := (others => '0');
  signal rq    : std_logic_vector(25 downto 0) := (others => '0');

  -- ---- settings ----------------------------------------------------------------------
  signal wave    : unsigned(2 downto 0) := (others => '0');
  signal route   : std_logic_vector(1 downto 0) := "11";
  signal atten   : unsigned(6 downto 0) := (others => '0');
  signal k_a     : unsigned(11 downto 0) := to_unsigned(TG_DEF_KA(G_FS_CODE), 12);
  signal k_b     : unsigned(11 downto 0) := to_unsigned(TG_DEF_KB(G_FS_CODE), 12);
  signal f_inc   : unsigned(30 downto 0) := to_unsigned(TG_DEF_FINC(G_FS_CODE), 31);
  signal sw_step : unsigned(23 downto 0) := to_unsigned(TG_DEF_SWSTEP(G_FS_CODE), 24);
  signal sw_lo   : unsigned(15 downto 0) := to_unsigned(TG_DEF_SWLO(G_FS_CODE), 16);
  signal sw_hi   : unsigned(15 downto 0) := to_unsigned(TG_DEF_SWHI(G_FS_CODE), 16);
  signal count   : unsigned(7 downto 0) := (others => '0');
  signal gap     : unsigned(15 downto 0) := to_unsigned(TG_GAP_DEF, 16);
  signal opt     : std_logic_vector(16 downto 0) := '0' & TG_PAT_DEF;

  -- ---- per-frame state ---------------------------------------------------------------
  signal p_a   : unsigned(31 downto 0) := (others => '0');
  signal p_b   : unsigned(11 downto 0) := x"400";   -- phase B bits 31..20 (its low bits stay 0)
  signal lam   : unsigned(39 downto 0) := (others => '0');   -- sweep position, Q5.35
  signal lfsr  : std_logic_vector(31 downto 0) := TG_LFSR_SEED;
  signal fresh : std_logic := '1';     -- the next sweep frame starts a sweep
  signal pz    : std_logic := '1';     -- pink states are zero (the RAM is not read)

  -- impulses and the measurement sequence; all of it moves on at the end of a frame
  signal gcnt    : unsigned(21 downto 0) := (others => '0');  -- frames left in the gap, or
                                                              -- until the next impulse
  signal seg     : unsigned(2 downto 0) := (others => '0');
  signal nseq    : unsigned(7 downto 0) := (others => '0');
  signal swp     : std_logic := '0';     -- in a segment's sweep, not in a gap
  signal rel     : std_logic := '0';     -- its sweep position has reached the edge: fading out
  signal last    : std_logic := '0';     -- no segment follows
  signal genv    : unsigned(TG_FADE_LOG2 downto 0) := (others => '0');   -- the envelope

  -- silence without a 'W'
  signal sil_p   : std_logic := '0';     -- `sil` came during a frame
  signal idle    : unsigned(G_LIMIT_LOG2 downto 0) := (others => '0');   -- frames since the last
                                         -- accepted command; the top bit: too many

  -- ---- sequencer ---------------------------------------------------------------------
  type st_t is (S_IDLE,
                S_EXP, S_EXSH, S_WRAP,     -- sweep: phase increment, lam update
                S_SIN,                     -- interpolated sine of the channel's phase
                S_ENV,                     -- sequence: times the envelope
                S_LFSR,                    -- 32 LFSR steps (white / pink)
                S_PK, S_PKT,               -- pink: six sections, then direct terms + sum
                S_LV, S_LVSH);             -- level, then store the channel's sample
  signal st     : st_t := S_IDLE;
  signal sc     : unsigned(4 downto 0) := (others => '0');   -- step within a state
  signal kk     : unsigned(2 downto 0) := (others => '0');   -- pink section
  signal chb    : std_logic := '0';                          -- '0' channel A, '1' channel B
  signal shc    : unsigned(4 downto 0) := (others => '0');   -- right shifts still to do
  signal sync_p : std_logic := '0';

  -- ---- multiplier and accumulator ----------------------------------------------------
  type op_t is (OP_NONE, OP_LOAD, OP_LOADR, OP_ACC);
  type asel_t is (A_ZERO, A_ROMS, A_X, A_X4, A_IMP, A_W, A_PX, A_PS, A_XC);
  type bsel_t is (B_ZERO, B_PF, B_UF, B_M, B_P16, B_G);   -- B_M: level or pink coefficient
  signal a_sel_r : asel_t := A_ZERO;     -- operand selects, registered (issued one clock
  signal b_sel_r : bsel_t := B_ZERO;     -- before the operands are muxed)
  signal iss_r   : op_t := OP_NONE;
  signal zg_r    : std_logic := '1';     -- A_PS reads an old pink state (zero while pz = '1')
  signal op1, op2, op3 : op_t := OP_NONE;
  signal ma    : signed(25 downto 0) := (others => '0');
  signal mb    : signed(17 downto 0) := (others => '0');
  signal pp_hi : signed(34 downto 0) := (others => '0');
  signal pp_lo : signed(27 downto 0) := (others => '0');
  signal prod  : signed(ACC_W - 1 downto 0) := (others => '0');
  signal acc   : signed(ACC_W - 1 downto 0) := (others => '0');

  signal rom_s : signed(23 downto 0) := (others => '0');     -- table value with its sign
  signal sgn_d : std_logic_vector(2 downto 0) := (others => '0');  -- sine sign, ROM-aligned
  signal top_d : std_logic_vector(2 downto 0) := (others => '0');  -- EXP2 index 512
  signal res_a : sample_t := (others => '0');                -- channel A result
  signal xc    : signed(23 downto 0) := (others => '0');     -- clamped pink sum

  signal smp_a_r, smp_b_r : sample_t := (others => '0');
  signal sync_r, ok_r, bad_r : std_logic := '0';

begin
  -- ---- memories ----------------------------------------------------------------------
  p_srom : process (clk)
  begin
    if rising_edge(clk) then
      sq1 <= srom(saddr);
      sq  <= sq1;
    end if;
  end process;

  p_erom : process (clk)
  begin
    if rising_edge(clk) then
      eq1 <= erom(eaddr);
      eq  <= eq1;
    end if;
  end process;

  -- The level ROM word is read two clocks before the operand mux uses it (lq): the pink
  -- section coefficients A_kk at sc 1 and B_kk at sc 2 of S_PK, C6 / C7 at sc 0 / 1 of
  -- S_PKT; the level M and E otherwise.
  laddr <= 128 + to_integer(kk & sc(1)) when st = S_PK else
           140 + to_integer(sc(0 downto 0)) when st = S_PKT and sc < 2 else
           to_integer(atten);
  p_lrom : process (clk)
  begin
    if rising_edge(clk) then
      lq1 <= lrom(laddr);
      lq  <= lq1;
    end if;
  end process;

  gen_pram : if G_PINK generate
    signal pram : pram_t;
    signal rq1  : std_logic_vector(25 downto 0) := (others => '0');
  begin
    p_pram : process (clk)
    begin
      if rising_edge(clk) then
        if we = '1' then
          pram(waddr) <= wdata;
        end if;
        rq1 <= pram(raddr);
        rq  <= rq1;
      end if;
    end process;
  end generate;

  -- ---- outputs -----------------------------------------------------------------------
  smp_a       <= smp_a_r;
  smp_b       <= smp_b_r;
  sync        <= sync_r;
  cmd_ok      <= ok_r;
  cmd_bad     <= bad_r;
  cmd_ready   <= '1' when st = S_IDLE and req = '0' else '0';
  st_wave     <= wave;
  st_route    <= route;
  st_atten    <= atten;
  st_k_a      <= k_a;
  st_k_b      <= k_b;
  st_f_inc    <= '0' & f_inc;
  st_sw_step  <= sw_step;
  st_sw_lo    <= sw_lo;
  st_sw_hi    <= sw_hi;
  st_sw_count <= count;
  st_gap      <= gap;
  st_opt      <= opt;
  st_seg      <= seg;
  st_seq_count <= nseq;

  -- ---- sequencer and datapath --------------------------------------------------------
  process (clk)
    variable a_sel : asel_t;
    variable b_sel : bsel_t;
    variable iss   : op_t;
    variable shr   : boolean;
    variable pa_en : boolean;
    variable pinc  : unsigned(31 downto 0);
    variable d     : unsigned(31 downto 0);
    variable ok    : boolean;
    variable p     : unsigned(31 downto 0);     -- phase of the current channel
    variable ii    : unsigned(11 downto 0);     -- sine table index (i or i + 1)
    variable ek    : unsigned(9 downto 0);      -- EXP2 index (k or k + 1)
    variable tv    : signed(23 downto 0);
    variable neg   : std_logic;
    variable y     : sample_t;
    variable zg    : std_logic;
    variable addend : signed(ACC_W - 1 downto 0);
    variable seq    : boolean;                  -- the sequence is the waveform
    variable quiet  : boolean;                  -- go to silence now
    variable at_top : boolean;                  -- the sweep position has reached the upper edge
    variable gap0   : boolean;                  -- the gap or the impulse period is over
    variable gapn   : unsigned(21 downto 0);    -- a whole one
    variable on_now, on_next : std_logic_vector(1 downto 0);   -- this and the next segment's bits

    procedure restart is
    begin
      p_a   <= (others => '0');
      p_b   <= x"400";
      lam   <= sw_lo & x"000000";
      lfsr  <= TG_LFSR_SEED;
      fresh <= '1';
      pz    <= '1';
      gcnt  <= (others => '0');
      swp   <= '0';
      last  <= '0';
    end procedure;

    procedure issue(a : asel_t; b : bsel_t; o : op_t) is
    begin
      a_sel := a;
      b_sel := b;
      iss   := o;
    end procedure;
  begin
    if rising_edge(clk) then
      a_sel := A_ZERO;
      b_sel := B_ZERO;
      iss   := OP_NONE;
      shr   := false;
      pa_en := false;
      zg    := '1';
      ok_r   <= '0';
      bad_r  <= '0';
      sync_r <= '0';
      we     <= '0';

      seq    := wave = TG_WAVE_SEQ;
      quiet  := false;
      at_top := lam(39 downto 24) >= sw_hi;
      gap0   := gcnt = 0;
      gapn   := (gap & "000000") - 1;
      on_now := opt(2 * to_integer(seg) + 1 downto 2 * to_integer(seg));
      if seg = 7 then
        on_next := "00";
      else
        on_next := opt(2 * to_integer(seg) + 3 downto 2 * to_integer(seg) + 2);
      end if;
      if sil = '1' then
        sil_p <= '1';
      end if;

      if (wave = TG_WAVE_DUAL) and chb = '1' then
        p := p_b & x"00000";
      else
        p := p_a;
      end if;

      if rst = '1' then
        wave    <= (others => '0');
        route   <= "11";
        atten   <= (others => '0');
        k_a     <= to_unsigned(TG_DEF_KA(G_FS_CODE), 12);
        k_b     <= to_unsigned(TG_DEF_KB(G_FS_CODE), 12);
        f_inc   <= to_unsigned(TG_DEF_FINC(G_FS_CODE), 31);
        sw_step <= to_unsigned(TG_DEF_SWSTEP(G_FS_CODE), 24);
        sw_lo   <= to_unsigned(TG_DEF_SWLO(G_FS_CODE), 16);
        sw_hi   <= to_unsigned(TG_DEF_SWHI(G_FS_CODE), 16);
        count   <= (others => '0');
        gap     <= to_unsigned(TG_GAP_DEF, 16);
        opt     <= '0' & TG_PAT_DEF;
        gcnt    <= (others => '0');
        seg     <= (others => '0');
        nseq    <= (others => '0');
        swp     <= '0';
        rel     <= '0';
        last    <= '0';
        genv    <= (others => '0');
        sil_p   <= '0';
        idle    <= (others => '0');
        p_a     <= (others => '0');
        p_b     <= x"400";
        lam     <= to_unsigned(TG_DEF_SWLO(G_FS_CODE), 16) & x"000000";
        lfsr    <= TG_LFSR_SEED;
        fresh   <= '1';
        pz      <= '1';
        st      <= S_IDLE;
        sc      <= (others => '0');
        chb     <= '0';
        sync_p  <= '0';
        smp_a_r <= (others => '0');
        smp_b_r <= (others => '0');
      else
        sc <= sc + 1;
        case st is
          when S_IDLE =>
            sc  <= (others => '0');
            chb <= '0';
            if req = '0' and (sil = '1' or sil_p = '1') then
              quiet := true;                       -- (after a command of the same clock)
            end if;
            if req = '1' then
              sync_p <= '0';
              if idle(G_LIMIT_LOG2) = '0' then
                idle <= idle + 1;
              end if;
              case to_integer(wave) is
                when TG_WAVE_DUAL =>
                  pa_en := true;
                  p_b   <= p_b + k_b;
                  st    <= S_SIN;
                when TG_WAVE_SINE =>
                  pa_en := true;
                  st    <= S_SIN;
                when TG_WAVE_SWEEP | TG_WAVE_SEQ =>
                  if seq and swp = '0' then
                    st <= S_LV;                    -- a gap: zeros
                  else
                    if fresh = '1' then
                      sync_p <= '1';
                      count  <= count + 1;
                      fresh  <= '0';
                    end if;
                    st <= S_EXP;
                  end if;
                when TG_WAVE_WHITE | TG_WAVE_PINK =>
                  st <= S_LFSR;
                when others =>
                  st <= S_LV;
              end case;
            elsif cmd_valid = '1' then
              -- command transfer (cmd_ready = '1')
              d  := unsigned(cmd_data);
              ok := false;
              case cmd_code is
                when TG_CMD_RATE =>
                  if d <= 7 then
                    k_a     <= to_unsigned(TG_DEF_KA(to_integer(d(2 downto 0))), 12);
                    k_b     <= to_unsigned(TG_DEF_KB(to_integer(d(2 downto 0))), 12);
                    f_inc   <= to_unsigned(TG_DEF_FINC(to_integer(d(2 downto 0))), 31);
                    sw_step <= to_unsigned(TG_DEF_SWSTEP(to_integer(d(2 downto 0))), 24);
                    sw_lo   <= to_unsigned(TG_DEF_SWLO(to_integer(d(2 downto 0))), 16);
                    sw_hi   <= to_unsigned(TG_DEF_SWHI(to_integer(d(2 downto 0))), 16);
                    if seq then
                      quiet := true;
                    end if;
                    ok := true;
                  end if;
                when TG_CMD_WAVE =>
                  if d <= 7 and (d /= TG_WAVE_PINK or G_PINK)
                     and (d /= TG_WAVE_SEQ or opt(16) = '1' or atten >= TG_SEQ_ATTEN) then
                    wave <= d(2 downto 0);
                    restart;
                    if d = TG_WAVE_SEQ then
                      gcnt <= gapn;
                      seg  <= (others => '0');
                      nseq <= nseq + 1;
                    end if;
                    ok := true;
                  end if;
                when TG_CMD_FREQ =>
                  if d(31) = '0' then
                    f_inc <= d(30 downto 0);
                    ok := true;
                  end if;
                when TG_CMD_LEVEL =>
                  if d <= 127 and (d >= TG_SEQ_ATTEN or opt(16) = '1' or not seq) then
                    atten <= d(6 downto 0);
                    ok := true;
                  end if;
                when TG_CMD_STEP =>
                  if d(31 downto 24) = 0 and d(23 downto 0) /= 0 and not seq then
                    sw_step <= d(23 downto 0);
                    ok := true;
                  end if;
                when TG_CMD_EDGES =>
                  if d(15 downto 0) >= TG_SW_LO_MIN and d(31 downto 16) <= TG_SW_HI_MAX
                     and d(15 downto 0) < d(31 downto 16) and not seq then
                    sw_lo <= d(15 downto 0);
                    sw_hi <= d(31 downto 16);
                    ok := true;
                  end if;
                when TG_CMD_ROUTE =>
                  if d <= 3 and not seq then
                    route <= std_logic_vector(d(1 downto 0));
                    ok := true;
                  end if;
                when TG_CMD_GAP =>
                  if d(31 downto 16) = 0 and d(15 downto 0) /= 0 and not seq then
                    gap <= d(15 downto 0);
                    ok := true;
                  end if;
                when TG_CMD_OPT =>
                  if d(31 downto 17) = 0 and d(1 downto 0) /= 0 and not seq then
                    opt <= std_logic_vector(d(16 downto 0));
                    ok := true;
                  end if;
                when others =>
                  null;
              end case;
              if ok then
                ok_r <= '1';
                idle <= (others => '0');
              else
                bad_r <= '1';
              end if;
            end if;

          -- sweep: m = interpolated 2^(k/512) (ROM reads at sc 0/1), inc = m*2^16 >> (30-n) >> 3.
          -- An op issued at sc muxes its operands at sc + 1; its result is in acc at sc + 5.
          when S_EXP =>
            if sc = 3 then
              issue(A_ROMS, B_UF, OP_LOADR);       -- (-e0) * (u - 2^17) + 2^16
            elsif sc = 4 then
              issue(A_ROMS, B_UF, OP_ACC);         -- + e1 * u
            elsif sc = 8 then
              issue(A_X, B_P16, OP_LOAD);          -- m * 2^16
              shc <= 30 - lam(39 downto 35);
            elsif sc = 13 then
              st <= S_EXSH;
            end if;

          when S_EXSH =>
            if shc /= 0 then
              shr := true;
              shc <= shc - 1;
            else
              pa_en := true;                       -- p_a += inc
              if rel = '0' or not seq then
                lam <= lam + sw_step;
              end if;
              st    <= S_WRAP;
            end if;

          when S_WRAP =>
            if at_top and not seq then
              lam   <= sw_lo & x"000000";
              fresh <= '1';
            end if;
            sc <= (others => '0');
            st <= S_SIN;

          -- sine(p): ROM reads at sc 0/1 (i, i + 1), signed values in rom_s at sc 4/5
          when S_SIN =>
            if sc = 3 then
              issue(A_ROMS, B_PF, OP_LOADR);       -- (-s0) * (dl - 2^17) + 2^16
            elsif sc = 4 then
              issue(A_ROMS, B_PF, OP_ACC);         -- + s1 * dl
            elsif sc = 9 then
              sc <= (others => '0');
              if seq then
                st <= S_ENV;
              else
                st <= S_LV;
              end if;
            end if;

          -- the sweep's sample times the envelope: (4x * 4g + 2^16) >> 17
          when S_ENV =>
            if sc = 0 then
              issue(A_X4, B_G, OP_LOADR);
            elsif sc = 5 then
              sc <= (others => '0');
              st <= S_LV;
            end if;

          when S_LFSR =>
            if lfsr(0) = '1' then
              lfsr <= ('0' & lfsr(31 downto 1)) xor TG_LFSR_MASK;
            else
              lfsr <= '0' & lfsr(31 downto 1);
            end if;
            if sc = 31 then
              sc <= (others => '0');
              kk <= (others => '0');
              if G_PINK and wave = TG_WAVE_PINK then
                st <= S_PK;
              else
                st <= S_LV;
              end if;
            end if;

          -- pink section kk: state read at sc 0 (raddr, in rq at sc 3), result at sc 8
          when S_PK =>
            if G_PINK then
              if sc = 2 then
                issue(A_PS, B_M, OP_LOADR);        -- A_k * ps + 2^16
              elsif sc = 3 then
                issue(A_PX, B_M, OP_ACC);          -- + B_k * x
              elsif sc = 8 then
                we       <= '1';
                waddr    <= to_integer(chb & kk);
                wdata    <= std_logic_vector(acc(42 downto 17));
                kk <= kk + 1;
                sc <= (others => '0');
                if kk = 5 then
                  st <= S_PKT;
                end if;
              end if;
            end if;

          -- pink tail: new pq = (C6*x + 2^16) >> 17 (written to RAM word 7 at sc 6, after
          -- the old pq is read), then in acc: (C7*x + 2^16) + 2^17 * (old pq + ps_0..ps_5),
          -- each RAM word added twice as rq * 2^16 (RAM reads in the order 7, 0 .. 5, two
          -- clocks each). The sum, acc(44 downto 17), is complete at sc 22; S_LV clamps it.
          when S_PKT =>
            if G_PINK then
              if sc = 1 then
                issue(A_PX, B_M, OP_LOADR);        -- C6 * x + 2^16, result at sc 6
              elsif sc = 2 then
                issue(A_PX, B_M, OP_LOADR);        -- C7 * x + 2^16, result at sc 7
              elsif sc >= 4 and sc <= 17 then
                issue(A_PS, B_P16, OP_ACC);        -- rq at sc + 1: word 7 (old pq), 0 .. 5
                if sc >= 6 then
                  zg := '0';                       -- the new section states
                end if;
              end if;
              if sc = 6 then
                we    <= '1';
                waddr <= to_integer(unsigned'(chb & "111"));
                wdata <= std_logic_vector(acc(42 downto 17));
              end if;
              if sc = 21 then
                sc <= (others => '0');
                st <= S_LV;
              end if;
            end if;

          -- level: v = x * M (in acc at sc 5), v >> e, then y = round(v / 2^16). M is taken from
          -- lq at sc 1, and e with it: after an 'L' on the clock before req, lq is new only then.
          when S_LV =>
            if sc = 0 then
              case to_integer(wave) is
                when TG_WAVE_DUAL | TG_WAVE_SINE | TG_WAVE_SWEEP =>
                  issue(A_X, B_M, OP_LOAD);
                when TG_WAVE_WHITE =>
                  issue(A_W, B_M, OP_LOAD);
                when TG_WAVE_PINK =>
                  issue(A_XC, B_M, OP_LOAD);       -- the pink sum, clamped (xc)
                when TG_WAVE_SEQ =>
                  if swp = '1' then
                    issue(A_X, B_M, OP_LOAD);
                  else
                    issue(A_ZERO, B_M, OP_LOAD);
                  end if;
                when TG_WAVE_IMP =>
                  if gap0 then
                    issue(A_IMP, B_M, OP_LOAD);
                  else
                    issue(A_ZERO, B_M, OP_LOAD);
                  end if;
                when others =>
                  issue(A_ZERO, B_M, OP_LOAD);
              end case;
            elsif sc = 1 then
              shc <= unsigned(lq(4 downto 0));
            elsif sc = 5 then
              st <= S_LVSH;
            end if;

          when S_LVSH =>
            if shc /= 0 then
              shr := true;
              shc <= shc - 1;
            else
              -- (v + 2^15) >> 16 = (v >> 16) + bit 15 of v
              y  := acc(39 downto 16) + ("0" & acc(15));
              sc <= (others => '0');
              if chb = '0' then
                if route(0) = '1' and (on_now(0) = '1' or not seq) then
                  res_a <= y;
                else
                  res_a <= (others => '0');
                end if;
                chb <= '1';
                case to_integer(wave) is
                  when TG_WAVE_DUAL | TG_WAVE_SINE | TG_WAVE_SWEEP =>
                    st <= S_SIN;
                  when TG_WAVE_WHITE | TG_WAVE_PINK =>
                    st <= S_LFSR;
                  when TG_WAVE_SEQ =>
                    if swp = '1' then
                      st <= S_SIN;
                    else
                      st <= S_LV;
                    end if;
                  when others =>
                    st <= S_LV;
                end case;
              else
                smp_a_r <= res_a;
                if route(1) = '1' and (on_now(1) = '1' or not seq) then
                  smp_b_r <= y;
                else
                  smp_b_r <= (others => '0');
                end if;
                sync_r <= sync_p;
                if wave = TG_WAVE_PINK then
                  pz <= '0';
                end if;
                st <= S_IDLE;

                -- the frame is done: impulses and the sequence move on
                if wave = TG_WAVE_IMP or (seq and swp = '0') then
                  gcnt <= gcnt - 1;
                  if gap0 then
                    gcnt <= gapn;                  -- (of no use to the sequence)
                  end if;
                end if;
                if seq and swp = '0' and gap0 then
                  if last = '1' then
                    quiet := true;
                  else
                    swp   <= '1';                  -- a sweep, from phase 0
                    rel   <= '0';
                    genv  <= (others => '0');
                    fresh <= '1';
                    p_a   <= (others => '0');
                    lam   <= sw_lo & x"000000";
                  end if;
                elsif seq and swp = '1' then
                  if rel = '1' and genv = 0 then   -- that was its last sample
                    swp  <= '0';
                    gcnt <= gapn;
                    if on_next = "00" then
                      last <= '1';
                    else
                      seg <= seg + 1;
                    end if;
                  elsif rel = '1' or at_top then
                    rel <= '1';
                    if genv < TG_FADE_OUT then
                      genv <= (others => '0');
                    else
                      genv <= genv - TG_FADE_OUT;
                    end if;
                  elsif genv(TG_FADE_LOG2) = '0' then
                    genv <= genv + 1;
                  end if;
                end if;
                if sil = '1' or sil_p = '1' or idle(G_LIMIT_LOG2) = '1' then
                  quiet := true;
                end if;
              end if;
            end if;
        end case;

        if quiet then
          wave  <= to_unsigned(TG_WAVE_SILENCE, 3);
          restart;
          sil_p <= '0';
        end if;
      end if;

      -- simulation check: frames must be longer than a computation
      assert not (req = '1' and st /= S_IDLE and rst = '0')
        report "testgen: req while computing (ignored)" severity error;

      -- phase A adder (shared by dual, sine and sweep)
      if st = S_IDLE then
        if wave = TG_WAVE_DUAL then
          pinc := k_a & x"00000";
        else
          pinc := '0' & f_inc;
        end if;
      else
        pinc := unsigned(acc(34 downto 3));     -- (up to 2^31, in a fade-out at the highest edge)
      end if;
      if pa_en then
        p_a <= p_a + pinc;
      end if;

      -- ROM addresses: step 0 reads index i (k), step 1 reads i + 1 (k + 1)
      ii := p(31 downto 20);
      ek := '0' & lam(34 downto 26);
      if sc(0) = '1' then
        ii := ii + 1;
        ek := ek + 1;
      end if;
      if ii(10) = '1' then
        saddr <= to_integer(not ii(9 downto 0));
      else
        saddr <= to_integer(ii(9 downto 0));
      end if;
      sgn_d <= sgn_d(1 downto 0) & ii(11);
      eaddr <= to_integer(ek(8 downto 0));
      top_d <= top_d(1 downto 0) & ek(9);

      -- signed table value: step 3 = -(first value), step 4 = +(second value)
      if st = S_EXP then
        if top_d(2) = '1' then
          tv := to_signed(2**18, 24);
        else
          tv := (17 => '1', others => '0');         -- 2^17 + EXP2 ROM value
          tv(16 downto 0) := signed(eq);
        end if;
        neg := sc(0);
      else
        tv  := signed('0' & sq);
        neg := sgn_d(2) xor sc(0);
      end if;
      if neg = '1' then
        rom_s <= -tv;
      else
        rom_s <= tv;
      end if;

      -- pink state RAM read address: section kk (stable during a section); in the tail
      -- word 7, 0, 1 .. 5 for sc / 2 = 1, 2 .. 7
      if st = S_PKT then
        raddr <= to_integer(chb & (sc(3 downto 1) - 2));
      else
        raddr <= to_integer(chb & kk);
      end if;

      -- the pink sum acc(44 downto 17) clamped to +-(2^23 - 1); used by S_LV at sc 0
      xc <= tg_pink_clamp(acc(44 downto 17));

      -- multiplier operands (selects issued on the previous clock)
      a_sel_r <= a_sel;
      b_sel_r <= b_sel;
      iss_r   <= iss;
      zg_r    <= zg;
      case a_sel_r is
        when A_ROMS => ma <= resize(rom_s, 26);
        when A_X    => ma <= resize(acc(40 downto 17), 26);
        when A_X4   => ma <= acc(40 downto 17) & "00";
        when A_IMP  => ma <= to_signed(2**22, 26);
        when A_W    => ma <= resize(signed(lfsr(22 downto 0)), 26);
        when A_PX   => ma <= resize(signed(lfsr(22 downto 3)), 26);
        when A_PS   =>
          if pz = '1' and zg_r = '1' then
            ma <= (others => '0');
          else
            ma <= signed(rq);
          end if;
        when A_XC   => ma <= resize(xc, 26);
        when A_ZERO => ma <= (others => '0');
      end case;
      case b_sel_r is
        when B_UF   => mb <= signed(not sc(0) & lam(25 downto 9));   -- sc 4: u - 2^17, sc 5: u
        when B_PF   => mb <= signed(not sc(0) & p(19 downto 3));     -- dl - 2^17, dl
        when B_M    => mb <= signed(lq(22 downto 5));
        when B_P16  => mb <= to_signed(2**16, 18);
        when B_G    => mb <= signed("00" & genv & "00");             -- 4g
        when B_ZERO => mb <= (others => '0');
      end case;
      op1 <= iss_r;

      -- partial products, product, accumulator
      pp_hi <= ma(25 downto 9) * mb;
      pp_lo <= signed('0' & std_logic_vector(ma(8 downto 0))) * mb;
      op2   <= op1;
      prod  <= shift_left(resize(pp_hi, ACC_W), 9) + resize(pp_lo, ACC_W);
      op3   <= op2;
      -- one adder for load, load + 2^16 and accumulate
      addend := (others => '0');
      if op3 = OP_ACC then
        addend := acc;
      elsif op3 = OP_LOADR then
        addend(16) := '1';
      end if;
      if op3 /= OP_NONE then
        acc <= addend + prod;
      elsif shr then
        acc <= shift_right(acc, 1);
      end if;
    end if;
  end process;
end architecture;
