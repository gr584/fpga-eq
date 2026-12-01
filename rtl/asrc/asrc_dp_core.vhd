-- ASRC datapath core: 2:1 half-band decimator (88.2/96 kHz), 256-sample-per-channel
-- buffer, sequential polyphase interpolator. Bit-exact to model/asrc_model.py
-- (algorithm: docs/asrc-numerics.md). asrc_datapath is this entity minus the test
-- ports s_a/s_b.
--
-- Structure
--   * One token pipeline T0..T11 shared by both kinds of job. A token is one product:
--     a data sample x (one channel) times an 18-bit mantissa m, shifted left by s and
--     added into that channel's 49-bit accumulator. Tokens alternate channel A, B.
--       read (interpolator) job: 52 taps x 2 channels = 104 tokens. The coefficient
--         path (dual-port ROM -> align -> delta*mu on the 18x18 multiplier -> c -> m)
--         runs for every token (channel B recomputes channel A's coefficient).
--       decimation job: 65 products x 2 channels = 130 tokens; m/s come from
--         ASRC_HB_COEF/ASRC_HB_SHL, the centre tap is m = 2^16, s = 7 (= x << 23).
--     Multipliers: one 18x18 (coefficient interpolation) and one 24x18 (data).
--   * Memories (inferred M9K): buffer RAM 512 x 24 (address = channel & index),
--     decimator delay-line RAM 256 x 24 (channel & 7-bit position), coefficient ROM
--     2560 x 18 dual port (asrc_coef_rom).
--   * Job sequencer: a pending decimation runs before a pending read. Jobs never
--     overlap in the pipeline (each ends with a fixed drain). Measured in simulation:
--     rd_valid -> out_valid = 120 clocks when idle (clock of rd_valid = 0); odd decimator
--     input -> s_valid = 148 clocks; direct input -> s_valid = 3 clocks. A read that
--     waits for a decimation (or the reverse) adds up to ~160 clocks, so rd_valid ->
--     out_valid is always < 300 clocks, far below the 2048 clocks per output.
--
-- Behaviour
--   * in_rate selects the mode of each in_valid: 32/44.1/48 kHz -> written to the
--     buffer directly; 88.2/96 kHz -> decimator; any other value -> ignored (no buffer
--     write, no s_valid).
--   * Any change of in_rate restarts the decimator: input counter and fill count are
--     cleared (the delay line then reads as zeros, exactly like the model after reset)
--     and a pending or running decimation is discarded. The buffer write index just
--     continues; a running interpolation is not disturbed.
--   * Buffer writes: the j-th sample written after reset goes to index j mod 256
--     (A at RAM address j, B at 256 + j, in two clocks). s_valid strobes in the clock
--     after the second write, with s_idx = that index, s_time = in_time of that frame
--     or, for a decimated sample m, the in_time of its odd input n = 2m+1.
--     s_a/s_b = the values written.
--   * Decimator: output m is computed after input n = 2m+1 (counted from reset or the
--     last restart) from inputs n-126 .. n; inputs before the first count as zero.
--   * rd_valid: position and mute are captured; each read that is started produces one
--     out_valid. A rd_valid while a read is pending (not yet started) replaces it (the
--     replaced one produces no out_valid). A rd_valid during a running job waits (one
--     deep) and runs afterwards; it never disturbs the running job.
--   * mute = '1' at rd_valid or in the output clock: out_a = out_b = 0 (out_valid still
--     strobes).
--   * Input frames closer than 3 clocks apart may be dropped (real ones are >= 1000
--     clocks apart).
--   * Reset (synchronous): pipeline, pending requests, counters and indices cleared.
--     RAM contents are not cleared (not needed: the delay line is masked by the fill
--     count, and the tracker only reads written samples).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.eq_pkg.all;
use work.asrc_coef_pkg.all;

entity asrc_dp_core is
  port (
    clk, rst  : in  std_logic;
    in_valid  : in  std_logic;
    in_time   : in  time_t;
    in_a      : in  sample_t;
    in_b      : in  sample_t;
    in_rate   : in  rate_t;
    s_valid   : out std_logic;
    s_time    : out time_t;
    s_idx     : out idx_t;
    s_a       : out sample_t;   -- test port: sample A written with this s_valid
    s_b       : out sample_t;   -- test port: sample B
    rd_valid  : in  std_logic;
    rd_idx    : in  idx_t;
    rd_frac   : in  frac_t;
    mute      : in  std_logic;
    out_valid : out std_logic;
    out_a     : out sample_t;
    out_b     : out sample_t
  );
end entity;

architecture rtl of asrc_dp_core is

  -- ---- constants ----------------------------------------------------------------------
  constant NTAP     : natural := ASRC_N;            -- 52
  constant KMIN     : integer := -(ASRC_N / 2) + 1; -- -25
  constant NPROD    : natural := 2 * ASRC_HB_K + 1; -- 65 decimator products per channel
  constant HB_CTR   : natural := (ASRC_HB_LEN - 1) / 2;  -- 63
  constant ACC_W    : natural := ASRC_ACC_W;        -- 49 (>= ASRC_HB_ACC_W)
  constant PROD_W   : natural := ASRC_PROD_W;       -- 42
  constant MW       : natural := ASRC_M_W;          -- 18
  constant CW       : natural := ASRC_C_W;          -- 24
  constant AW       : natural := 13;                -- a = 96k - p: -2495 .. 2592
  constant LS       : natural := 11;                -- last stage (accumulator written)
  constant DRAIN_N  : natural := LS + 2;

  subtype a_t   is signed(AW - 1 downto 0);
  subtype ix_t  is unsigned(11 downto 0);           -- ROM index 0 .. 2496
  subtype sh_t  is unsigned(2 downto 0);            -- left shift 0 .. 7
  subtype acc_t is signed(ACC_W - 1 downto 0);

  function is_dec(r : rate_t) return boolean is
  begin
    return r = RATE_88K2 or r = RATE_96K;
  end function;

  function is_direct(r : rate_t) return boolean is
  begin
    return r = RATE_32K or r = RATE_44K1 or r = RATE_48K;
  end function;

  function to_sl(b : boolean) return std_logic is
  begin
    if b then
      return '1';
    end if;
    return '0';
  end function;

  -- 12 LSBs of a non-negative a_t value as an unsigned ROM index
  function to_ix(v : a_t) return ix_t is
  begin
    return unsigned(v(11 downto 0));
  end function;

  -- ASRC_ROM_SHL of the segment holding ROM index i
  function rom_shl(i : ix_t) return sh_t is
    variable seg : natural range 0 to 31;
  begin
    seg := to_integer(i(11 downto ASRC_SEG_BITS));
    if seg < ASRC_N_SEG then
      return to_unsigned(ASRC_ROM_SHL(seg), 3);
    end if;
    return "000";
  end function;

  -- round half up and saturate: sat((acc + 2^(sh-1)) >> sh)
  function round_sat(acc : acc_t; sh : natural) return sample_t is
    variable t : acc_t;
  begin
    t := shift_right(acc + to_signed(2**(sh - 1), ACC_W), sh);
    if t > to_signed(2**(SAMPLE_W - 1) - 1, ACC_W) then
      return to_signed(2**(SAMPLE_W - 1) - 1, SAMPLE_W);
    elsif t < to_signed(-2**(SAMPLE_W - 1), ACC_W) then
      return to_signed(-2**(SAMPLE_W - 1), SAMPLE_W);
    end if;
    return resize(t, SAMPLE_W);
  end function;

  -- ---- input side ---------------------------------------------------------------------
  signal rate_r   : rate_t := RATE_UNKNOWN;
  signal restart  : std_logic;

  -- buffer write sequencer (0 idle, 1 write A, 2 write B)
  signal bw_st    : natural range 0 to 2 := 0;
  signal bw_a     : sample_t := (others => '0');
  signal bw_b     : sample_t := (others => '0');
  signal bw_t     : time_t := (others => '0');
  signal widx     : idx_t := (others => '0');
  signal buf_we   : std_logic;
  signal buf_wad  : unsigned(8 downto 0);
  signal buf_wdat : std_logic_vector(SAMPLE_W - 1 downto 0);
  signal buf_rad  : unsigned(8 downto 0);
  signal buf_q    : std_logic_vector(SAMPLE_W - 1 downto 0);

  -- decimator delay-line write sequencer
  signal dw_st    : natural range 0 to 2 := 0;
  signal dw_a     : sample_t := (others => '0');
  signal dw_b     : sample_t := (others => '0');
  signal dw_t     : time_t := (others => '0');
  signal dw_pos   : unsigned(6 downto 0) := (others => '0');
  signal dn       : unsigned(6 downto 0) := (others => '0');  -- position of the next input
  signal dcnt     : unsigned(7 downto 0) := (others => '0');  -- inputs since restart, sat. 128
  signal dl_we    : std_logic;
  signal dl_wad   : unsigned(7 downto 0);
  signal dl_wdat  : std_logic_vector(SAMPLE_W - 1 downto 0);
  signal dl_rad   : unsigned(7 downto 0);
  signal dl_q     : std_logic_vector(SAMPLE_W - 1 downto 0);

  -- pending requests
  signal dec_pend : std_logic := '0';
  signal dec_n    : unsigned(6 downto 0) := (others => '0');
  signal dec_cnt  : unsigned(7 downto 0) := (others => '0');
  signal dec_time : time_t := (others => '0');
  signal rd_pend  : std_logic := '0';
  signal pend_idx : idx_t := (others => '0');
  signal pend_p   : unsigned(6 downto 0) := (others => '0');
  signal pend_mu  : unsigned(ASRC_MU_W - 1 downto 0) := (others => '0');
  signal pend_mute: std_logic := '0';

  -- ---- job sequencer ------------------------------------------------------------------
  type jst_t is (J_IDLE, J_ISSUE, J_DRAIN);
  signal j_st     : jst_t := J_IDLE;
  signal j_dcnt  : natural range 0 to DRAIN_N := 0;
  signal job_dec  : std_logic := '0';
  signal job_kill : std_logic := '0';
  signal job_mute : std_logic := '0';
  signal job_mu   : unsigned(ASRC_MU_W - 1 downto 0) := (others => '0');
  signal job_n    : unsigned(6 downto 0) := (others => '0');
  signal job_cnt  : unsigned(7 downto 0) := (others => '0');
  signal job_time : time_t := (others => '0');
  -- token generator
  signal g_k      : unsigned(6 downto 0) := (others => '0');
  signal g_ch     : std_logic := '0';
  signal g_a      : a_t := (others => '0');
  signal g_bidx   : idx_t := (others => '0');

  -- ---- token pipeline -----------------------------------------------------------------
  -- T0 (written by the generator)
  signal t0_vld   : std_logic := '0';
  signal t0_ch    : std_logic := '0';
  signal t0_first : std_logic := '0';
  signal t0_last  : std_logic := '0';
  signal t0_mask  : std_logic := '0';
  signal t0_ctr   : std_logic := '0';
  signal t0_xa    : unsigned(7 downto 0) := (others => '0');
  signal t0_hbi   : unsigned(4 downto 0) := (others => '0');
  signal t0_a     : a_t := (others => '0');
  -- control of stages 1 .. LS (index = stage)
  signal vld_p    : std_logic_vector(1 to LS) := (others => '0');
  signal ch_p     : std_logic_vector(1 to LS) := (others => '0');
  signal first_p  : std_logic_vector(1 to LS) := (others => '0');
  signal last_p   : std_logic_vector(1 to LS) := (others => '0');
  signal mask_p   : std_logic_vector(1 to 7) := (others => '0');
  signal ctr_p    : std_logic_vector(1 to 6) := (others => '0');
  type xa_arr_t is array (1 to 6) of unsigned(7 downto 0);
  type hbi_arr_t is array (1 to 6) of unsigned(4 downto 0);
  signal xa_p     : xa_arr_t := (others => (others => '0'));
  signal hbi_p    : hbi_arr_t := (others => (others => '0'));
  -- T1
  signal t1_s     : sh_t := (others => '0');
  signal rom_aa   : natural range 0 to ASRC_ROM_DEPTH - 1 := 0;  -- T1: ROM index |a|
  signal rom_ab   : natural range 0 to ASRC_ROM_DEPTH - 1 := 0;  -- T1: ROM index |a-1|
  signal rom_qa   : std_logic_vector(ASRC_ROM_W - 1 downto 0);
  signal rom_qb   : std_logic_vector(ASRC_ROM_W - 1 downto 0);
  -- T2 (ROM output)
  signal t2_sha   : sh_t := (others => '0');
  signal t2_shb   : sh_t := (others => '0');
  signal t2_s     : sh_t := (others => '0');
  -- T3 (ROM words registered after the M9K slice multiplexer)
  signal t3_qa    : signed(ASRC_ROM_W - 1 downto 0) := (others => '0');
  signal t3_qb    : signed(ASRC_ROM_W - 1 downto 0) := (others => '0');
  signal t3_sha   : sh_t := (others => '0');
  signal t3_shb   : sh_t := (others => '0');
  signal t3_s     : sh_t := (others => '0');
  -- T4
  signal t4_ha    : signed(ASRC_ALIGN_W - 1 downto 0) := (others => '0');
  signal t4_dl    : signed(ASRC_DELTA_W - 1 downto 0) := (others => '0');
  signal t4_s     : sh_t := (others => '0');
  -- T5
  signal t5_ha    : signed(ASRC_ALIGN_W - 1 downto 0) := (others => '0');
  signal t5_pm    : signed(2 * ASRC_DELTA_W - 1 downto 0) := (others => '0');
  signal t5_s     : sh_t := (others => '0');
  -- T6
  signal t6_c     : signed(CW - 1 downto 0) := (others => '0');
  signal t6_s     : sh_t := (others => '0');
  -- T7 (data RAM output)
  signal t7_m     : signed(MW - 1 downto 0) := (others => '0');
  signal t7_s     : sh_t := (others => '0');
  -- T8
  signal t8_x     : signed(SAMPLE_W - 1 downto 0) := (others => '0');
  signal t8_m     : signed(MW - 1 downto 0) := (others => '0');
  signal t8_s     : sh_t := (others => '0');
  -- T9
  signal t9_p     : signed(PROD_W - 1 downto 0) := (others => '0');
  signal t9_s     : sh_t := (others => '0');
  -- T10
  signal t10_sp   : acc_t := (others => '0');
  -- T11
  signal acc_a    : acc_t := (others => '0');
  signal acc_b    : acc_t := (others => '0');

  -- Keep the short pipeline shift registers in flip-flops (Quartus would otherwise
  -- move e.g. ch_p into an altshift_taps M9K block).
  attribute altera_attribute : string;
  attribute altera_attribute of rtl : architecture is "-name AUTO_SHIFT_REGISTER_RECOGNITION OFF";

begin

  restart <= '1' when in_rate /= rate_r else '0';

  -- ---- memories -----------------------------------------------------------------------
  u_buf : entity work.asrc_ram
    generic map (G_AW => 9, G_DW => SAMPLE_W)
    port map (clk => clk, we => buf_we, waddr => buf_wad, wdata => buf_wdat,
              raddr => buf_rad, rdata => buf_q);

  u_dl : entity work.asrc_ram
    generic map (G_AW => 8, G_DW => SAMPLE_W)
    port map (clk => clk, we => dl_we, waddr => dl_wad, wdata => dl_wdat,
              raddr => dl_rad, rdata => dl_q);

  u_rom : entity work.asrc_coef_rom
    port map (clk => clk, addr_a => rom_aa, addr_b => rom_ab, q_a => rom_qa, q_b => rom_qb);

  buf_we   <= '1' when bw_st /= 0 else '0';
  buf_wad  <= ('1' & widx) when bw_st = 2 else ('0' & widx);
  buf_wdat <= std_logic_vector(bw_b) when bw_st = 2 else std_logic_vector(bw_a);

  dl_we    <= '1' when dw_st /= 0 else '0';
  dl_wad   <= ('1' & dw_pos) when dw_st = 2 else ('0' & dw_pos);
  dl_wdat  <= std_logic_vector(dw_b) when dw_st = 2 else std_logic_vector(dw_a);

  -- data read addresses from stage T6 -> data valid in T7
  buf_rad  <= ch_p(6) & xa_p(6);
  dl_rad   <= ch_p(6) & xa_p(6)(6 downto 0);

  -- ---- control: results, job sequencer, token generator, input sequencers, requests ---
  p_ctrl : process (clk)
    variable v_n    : unsigned(6 downto 0);
    variable v_cnt  : unsigned(7 downto 0);
    variable v_age  : unsigned(6 downto 0);
    variable v_pl   : unsigned(30 downto 0);
    variable v_last : boolean;
    variable v_fin  : boolean;
    variable v_dreq : boolean;
  begin
    if rising_edge(clk) then
      s_valid   <= '0';
      out_valid <= '0';
      rate_r    <= in_rate;

      -- ---- results (the clock after the last accumulation) ----
      v_fin  := vld_p(LS) = '1' and last_p(LS) = '1' and ch_p(LS) = '1';
      v_dreq := v_fin and job_dec = '1' and job_kill = '0' and restart = '0';
      if v_fin and job_dec = '0' then
        out_valid <= '1';
        if job_mute = '1' or mute = '1' then
          out_a <= (others => '0');
          out_b <= (others => '0');
        else
          out_a <= round_sat(acc_a, ASRC_OUT_SHIFT);
          out_b <= round_sat(acc_b, ASRC_OUT_SHIFT);
        end if;
      end if;

      -- ---- job sequencer ----
      case j_st is
        when J_IDLE =>
          job_kill <= '0';
          g_k      <= (others => '0');
          g_ch     <= '0';
          if dec_pend = '1' and restart = '0' then
            dec_pend <= '0';
            job_dec  <= '1';
            job_n    <= dec_n;
            job_cnt  <= dec_cnt;
            job_time <= dec_time;
            j_st     <= J_ISSUE;
          elsif rd_pend = '1' then
            rd_pend  <= '0';
            job_dec  <= '0';
            job_mute <= pend_mute;
            job_mu   <= pend_mu;
            g_a      <= to_signed(KMIN * ASRC_L, AW) - signed(resize(pend_p, AW));
            g_bidx   <= pend_idx + to_unsigned(2**IDX_W + KMIN, IDX_W);
            j_st     <= J_ISSUE;
          end if;
        when J_ISSUE =>
          null;                         -- the generator below ends the issue phase
        when J_DRAIN =>
          if j_dcnt = 0 then
            j_st <= J_IDLE;
          else
            j_dcnt <= j_dcnt - 1;
          end if;
      end case;

      -- ---- token generator (loads T0) ----
      t0_vld <= '0';
      if j_st = J_ISSUE then
        t0_vld <= '1';
        t0_ch  <= g_ch;
        if job_dec = '0' then
          v_last   := g_k = NTAP - 1;
          t0_a     <= g_a;
          t0_xa    <= g_bidx;
          t0_mask  <= '0';
          t0_ctr   <= '0';
        else
          -- product q = g_k: 0 = centre, odd q at offset +q, even q at offset -(q-1);
          -- age = 63 - offset (0 = newest input)
          v_last := g_k = NPROD - 1;
          if g_k = 0 then
            v_age := to_unsigned(HB_CTR, 7);
          elsif g_k(0) = '1' then
            v_age := to_unsigned(HB_CTR, 7) - g_k;
          else
            v_age := to_unsigned(HB_CTR - 1, 7) + g_k;
          end if;
          t0_xa   <= '0' & (job_n - v_age);
          t0_mask <= to_sl(('0' & v_age) >= job_cnt);
          t0_ctr  <= to_sl(g_k = 0);
          t0_hbi  <= resize(shift_right(g_k - 1, 1), 5);
        end if;
        t0_first <= to_sl(g_k = 0);
        t0_last  <= to_sl(v_last);
        g_ch     <= not g_ch;
        if g_ch = '1' then
          g_k    <= g_k + 1;
          g_a    <= g_a + ASRC_L;
          g_bidx <= g_bidx + 1;
          if v_last then
            j_st    <= J_DRAIN;
            j_dcnt <= DRAIN_N;
          end if;
        end if;
      end if;

      -- ---- buffer write sequencer ----
      case bw_st is
        when 1 =>
          bw_st <= 2;
        when 2 =>
          bw_st   <= 0;
          s_valid <= '1';
          s_idx   <= widx;
          s_time  <= bw_t;
          s_a     <= bw_a;
          s_b     <= bw_b;
          widx    <= widx + 1;
        when others =>
          null;
      end case;
      if bw_st /= 1 then
        if v_dreq then
          bw_a  <= round_sat(acc_a, ASRC_HB_FRAC);
          bw_b  <= round_sat(acc_b, ASRC_HB_FRAC);
          bw_t  <= job_time;
          bw_st <= 1;
        elsif in_valid = '1' and is_direct(in_rate) then
          bw_a  <= in_a;
          bw_b  <= in_b;
          bw_t  <= in_time;
          bw_st <= 1;
        end if;
      end if;

      -- ---- decimator delay-line write sequencer ----
      v_n   := dn;
      v_cnt := dcnt;
      case dw_st is
        when 1 =>
          dw_st <= 2;
        when 2 =>
          dw_st <= 0;
          v_n   := dw_pos + 1;
          if dcnt(7) = '0' then
            v_cnt := dcnt + 1;
          end if;
          if dw_pos(0) = '1' then          -- odd input n = 2m+1: request output m
            dec_pend <= '1';
            dec_n    <= dw_pos;
            dec_cnt  <= v_cnt;
            dec_time <= dw_t;
          end if;
        when others =>
          null;
      end case;

      -- ---- in_rate change: restart the decimator ----
      if restart = '1' then
        v_n      := (others => '0');
        v_cnt    := (others => '0');
        dw_st    <= 0;
        dec_pend <= '0';
        if j_st /= J_IDLE and job_dec = '1' then
          job_kill <= '1';
          if j_st = J_ISSUE then
            j_st    <= J_DRAIN;
            j_dcnt <= DRAIN_N;
          end if;
        end if;
      end if;

      if in_valid = '1' and is_dec(in_rate) and (dw_st /= 1 or restart = '1') then
        dw_a   <= in_a;
        dw_b   <= in_b;
        dw_t   <= in_time;
        dw_pos <= v_n;
        dw_st  <= 1;
      end if;
      dn   <= v_n;
      dcnt <= v_cnt;

      -- ---- read request (after the job start, so a new request stays pending) ----
      if rd_valid = '1' then
        v_pl      := resize(rd_frac & "000000", 31) + resize(rd_frac & "00000", 31);  -- * 96
        rd_pend   <= '1';
        pend_idx  <= rd_idx;
        pend_p    <= v_pl(30 downto 24);
        pend_mu   <= v_pl(23 downto 24 - ASRC_MU_W);
        pend_mute <= mute;
      end if;

      if rst = '1' then
        s_valid   <= '0';
        out_valid <= '0';
        out_a     <= (others => '0');
        out_b     <= (others => '0');
        s_idx     <= (others => '0');
        s_time    <= (others => '0');
        s_a       <= (others => '0');
        s_b       <= (others => '0');
        rate_r    <= in_rate;
        bw_st     <= 0;
        widx      <= (others => '0');
        dw_st     <= 0;
        dn        <= (others => '0');
        dcnt      <= (others => '0');
        dec_pend  <= '0';
        rd_pend   <= '0';
        j_st      <= J_IDLE;
        job_kill  <= '0';
        job_dec   <= '0';
        t0_vld    <= '0';
      end if;
    end if;
  end process;

  -- ---- datapath pipeline T1 .. T11 ------------------------------------------------------
  p_pipe : process (clk)
    variable v_abs : a_t;
    variable v_am1 : a_t;
    variable v_i0  : a_t;
    variable v_ha  : signed(ASRC_ALIGN_W - 1 downto 0);
    variable v_hb  : signed(ASRC_ALIGN_W - 1 downto 0);
    variable v_m   : signed(CW - 1 downto 0);
    variable v_sum : acc_t;
  begin
    if rising_edge(clk) then
      -- Clock enable: nothing moves while no token is in flight (also keeps simulation fast).
      if t0_vld = '1' or vld_p /= (vld_p'range => '0') then
        vld_p   <= t0_vld & vld_p(1 to LS - 1);
        ch_p    <= t0_ch & ch_p(1 to LS - 1);
        first_p <= t0_first & first_p(1 to LS - 1);
        last_p  <= t0_last & last_p(1 to LS - 1);
        mask_p  <= t0_mask & mask_p(1 to 6);
        ctr_p   <= t0_ctr & ctr_p(1 to 5);
        xa_p    <= t0_xa & xa_p(1 to 5);
        hbi_p   <= t0_hbi & hbi_p(1 to 5);

        -- T1: ROM indices ia = |a|, ib = |a-1|; shift s of min(ia, ib)
        v_am1 := t0_a - 1;
        if t0_a > 0 then
          v_i0 := v_am1;
        else
          v_i0 := -t0_a;
        end if;
        v_abs := abs(t0_a);
        rom_aa <= to_integer(to_ix(v_abs));
        v_abs := abs(v_am1);
        rom_ab <= to_integer(to_ix(v_abs));
        t1_s  <= rom_shl(to_ix(v_i0));

        -- T2: ROM data arrives; segment shifts of both indices
        t2_sha <= rom_shl(to_unsigned(rom_aa, 12));
        t2_shb <= rom_shl(to_unsigned(rom_ab, 12));
        t2_s   <= t1_s;

        -- T3: register the ROM words (timing: M9K read + slice multiplexer)
        t3_qa  <= signed(rom_qa);
        t3_qb  <= signed(rom_qb);
        t3_sha <= t2_sha;
        t3_shb <= t2_shb;
        t3_s   <= t2_s;

        -- T4: aligned values ha, hb (scale 2^23) and delta = hb - ha
        v_ha  := shift_left(resize(t3_qa, ASRC_ALIGN_W), to_integer(t3_sha));
        v_hb  := shift_left(resize(t3_qb, ASRC_ALIGN_W), to_integer(t3_shb));
        t4_dl <= resize(v_hb - v_ha, ASRC_DELTA_W);
        t4_ha <= v_ha;
        t4_s  <= t3_s;

        -- T5: delta * mu (18 x 18 multiplier; mu unsigned 17 bit)
        t5_pm <= t4_dl * signed('0' & job_mu);
        t5_ha <= t4_ha;
        t5_s  <= t4_s;

        -- T6: c = ha + ((delta*mu + 2^16) >> 17)
        t6_c <= t5_ha + resize(shift_right(t5_pm + to_signed(2**(ASRC_MU_W - 1), t5_pm'length),
                                           ASRC_MU_W), CW);
        t6_s <= t5_s;

        -- T7: mantissa m and shift s (interpolator) or half-band coefficient (decimator)
        if job_dec = '1' then
          if ctr_p(6) = '1' then
            t7_m <= to_signed(2**16, MW);   -- centre tap 1/2: (x * 2^16) << 7 = x << 23
            t7_s <= to_unsigned(7, 3);
          else
            t7_m <= to_signed(ASRC_HB_COEF(to_integer(hbi_p(6))), MW);
            t7_s <= to_unsigned(ASRC_HB_SHL(to_integer(hbi_p(6))), 3);
          end if;
        else
          if t6_s = 0 then
            v_m := t6_c;
          else
            v_m := shift_right(t6_c + shift_left(to_signed(1, CW), to_integer(t6_s) - 1),
                               to_integer(t6_s));
          end if;
          t7_m <= resize(v_m, MW);
          t7_s <= t6_s;
        end if;

        -- T8: multiplier input registers (data from RAM, masked delay-line samples = 0)
        if job_dec = '1' then
          if mask_p(7) = '1' then
            t8_x <= (others => '0');
          else
            t8_x <= signed(dl_q);
          end if;
        else
          t8_x <= signed(buf_q);
        end if;
        t8_m <= t7_m;
        t8_s <= t7_s;

        -- T9: data product (24 x 18)
        t9_p <= t8_x * t8_m;
        t9_s <= t8_s;

        -- T10: product << s
        t10_sp <= shift_left(resize(t9_p, ACC_W), to_integer(t9_s));

        -- T11: accumulate into the token's channel
        if vld_p(LS - 1) = '1' then
          if first_p(LS - 1) = '1' then
            v_sum := t10_sp;
          elsif ch_p(LS - 1) = '0' then
            v_sum := acc_a + t10_sp;
          else
            v_sum := acc_b + t10_sp;
          end if;
          if ch_p(LS - 1) = '0' then
            acc_a <= v_sum;
          else
            acc_b <= v_sum;
          end if;
        end if;
      end if;

      if rst = '1' then
        vld_p <= (others => '0');
      end if;
    end if;
  end process;

end architecture;
