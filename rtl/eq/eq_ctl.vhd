-- Command layer of the EQ chain (rtl/eq/eq_fir.vhd, rtl/eq/eq_iir.vhd): uploads into the
-- IIR's shadow bank and into a FIR bank, checked by a CRC-32; commits, which start a
-- crossfaded switch of the whole path; switches between two loaded slots; tap changes.
-- Spec: docs/eq-fir-design.md sections 6 and 7, docs/eq-iir-design.md "Commands"; model:
-- `ChainCtl` in model/eq_fir.py (the model wins).
--
-- A slot is an IIR bank with its source and delays. The active one plays; the other, the spare
-- one, is loaded from the hand-over of its commit on, until an 'A', or an 'H' for the FIR bank
-- that it uses, empties it. Both always run, so a loaded slot can be switched to at any time.
--
-- IIR bank and path:
--   start    'A', data: bit 0 = restart the new bank cleared (else handoff: from the active
--            bank's history), bit 1 = load only: the commit restarts the new bank but does
--            not switch to it, bits 7..4 = fade code (crossfade over 2^code samples), bits
--            31..16 = warm-up (x 16 samples): kept for the commit. Opens an upload: word
--            pointer 0, CRC restarted, the spare slot emptied. Rejected (and any open upload
--            closed) while a change is pending or running.
--   word     'D' (x NW), the next 32-bit word of the bank, NW = 2^(G_STAGE_LOG2 + 5): each
--            coefficient RAM word (address ch & stage & k in the bank) as two words, low
--            word first; the high word's bits 15..0 are the coefficient's bits 47..32,
--            its bits 31..16 are ignored (the sign extension). The second of a pair
--            writes the RAM word into the shadow bank (the bank not active) on the next
--            clock. Rejected (and the upload closed) if no upload is open or all NW words
--            are in. Word k = 6 of stage 0 is the path: bits 15..0 the channel's delay D,
--            for channel A also bits 17..16 the source: 0 keep the current source and both
--            delays, 1 F0, 2 F1, 3 the delayed input.
--   commit   'X', data = CRC-32 of the NW words. Accepted only if an upload is open, it holds
--            exactly NW words, the CRC matches, no change is pending or running, the source
--            is not an invalid FIR bank, the delays (if a source is given) are below N, and
--            for a handoff the current bank is committed and source and delays stay as they
--            are. Always closes the upload.
--   switch   'V', data: bit 0 = the slot to play, bits 7..4 = fade code. Rejected while a
--            change is pending or running, for the active slot and for one that is not loaded.
--            The tap stays. After a load only, its warm-up runs in `settle`; what is left of it
--            (in units of 16 samples, rounded up) delays the crossfade.
--   set_tap  'Y', data: bits 1..0 = tap (0 chain, 1 dry, 2 FIR only), bits 7..4 = fade code.
--            Rejected while a change is pending or running, for tap 3, and for any tap but
--            dry while the current bank is not committed.
-- FIR bank (one upload at a time):
--   f_open   'H', data = bank 0 (F0) or 1 (F1), the other bits 0. Accepted if the bank is not
--            in use: not the source of the current path nor of a change that waits or runs.
--            The bank becomes invalid and an open IIR upload is closed, as it may name this
--            bank; the spare slot is emptied if it uses this bank. In any case an open FIR upload ends.
--   f_word   'J', the next 32 bits of the tap stream: 18 bits per tap, LSB first, channel A's N
--            taps, then channel B's; NF = 2N * 18 / 32 words. Rejected (and the upload
--            closed) if none is open or all words are in.
--   f_seal   'Z', data = CRC-32 of the 'H' word and the NF words. The bank becomes valid if
--            the upload is open and complete, the CRC matches and sum |m| < 2^21 in each
--            channel. Always closes the upload.
--
-- CRC-32: zlib's, over the words as little-endian bytes in order (reflected polynomial
-- 0xEDB88320, init and final xor 0xFFFFFFFF), one bit per clock. One register for each kind
-- of upload. The same serial bits fill the taps of a 'J'.
--
-- Hand-over: an accepted commit or tap change waits for t_in, the clock on which the FIR takes
-- a sample. There the new bank's source, delays and `committed` flag and the request to
-- eq_iir (sw_req) are set together, so a sample never meets half a change. A bank is
-- committed from the hand-over of its first commit after a reset on.
--
-- Each strobe gives ok or bad one clock later. busy: a word is in work (33 clocks); no strobe
-- while busy, and `data` must hold. After rst: no upload open, both FIR banks invalid, no bank
-- committed, both sources the delayed input with G_FIR_D, st_crc0 = st_crc1 = 0.
--
-- st_change: from the acceptance of a change to its end. The engine takes a request at its
-- next sample and keeps sw_busy until the change is over, so at most one is ever on its
-- way. Writes never reach a bank in use: an IIR upload opens only while no change is
-- pending or running, a commit (the only way to start a bank switch) closes it, and a tap
-- change during an upload keeps the bank; for the FIR banks see f_open.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.eq_fir_pkg.all;

entity eq_ctl is
  generic (
    G_STAGE_LOG2   : positive := 5;       -- as eq_iir
    G_FIR_SEG_LOG2 : positive := 10;      -- as eq_fir
    G_FIR_SEGS     : positive := 8;
    G_FIR_D        : natural  := 0        -- the delays after a reset
  );
  port (
    clk, rst   : in  std_logic;
    -- commands: one-clock strobes, at most one at a time, none while busy
    start      : in  std_logic;
    word       : in  std_logic;
    commit     : in  std_logic;
    set_tap    : in  std_logic;
    switch     : in  std_logic;
    f_open     : in  std_logic;
    f_word     : in  std_logic;
    f_seal     : in  std_logic;
    data       : in  std_logic_vector(31 downto 0);   -- held while busy
    busy       : out std_logic;
    ok, bad    : out std_logic;                       -- verdict, one clock after the strobe
    -- the chain
    t_in       : in  std_logic;                       -- eq_fir takes a sample
    src        : out src_arr_t;                       -- per IIR bank
    d          : out fir_d_arr_t;
    committed  : out std_logic_vector(1 downto 0);
    -- to eq_iir
    eng_busy   : in  std_logic;                       -- eq_iir sw_busy
    eng_bank   : in  std_logic;                       -- eq_iir cur_bank
    sw_req     : out std_logic;
    sw_bank    : out std_logic;
    sw_tap     : out tap_t;
    sw_clear   : out std_logic;
    sw_keep    : out std_logic;
    sw_stay    : out std_logic;
    sw_warm    : out unsigned(15 downto 0);
    sw_fade    : out unsigned(3 downto 0);
    cw_en      : out std_logic;
    cw_addr    : out unsigned(G_STAGE_LOG2 + 4 downto 0);
    cw_data    : out std_logic_vector(47 downto 0);
    -- to eq_fir
    fw_en      : out std_logic;
    fw_bank    : out std_logic;
    fw_addr    : out unsigned(G_FIR_SEG_LOG2 + 4 downto 0);
    fw_data    : out fir_tap_t;
    -- status
    st_change  : out std_logic;                       -- a change is pending or running
    st_crc0    : out std_logic_vector(31 downto 0);   -- CRC of each slot's upload, 0: empty
    st_crc1    : out std_logic_vector(31 downto 0);
    st_commits : out unsigned(31 downto 0);           -- accepted commits
    st_open    : out std_logic;                       -- an IIR upload is open
    st_fopen   : out std_logic;                       -- a FIR upload is open, into st_fbank
    st_fbank   : out std_logic;
    st_fvalid  : out std_logic_vector(1 downto 0);
    st_fcrc0   : out std_logic_vector(31 downto 0);   -- what sealed F0, F1; 0 while invalid
    st_fcrc1   : out std_logic_vector(31 downto 0);
    st_seals   : out unsigned(31 downto 0)            -- accepted seals
  );
end entity;

architecture rtl of eq_ctl is
  constant AW   : natural := G_STAGE_LOG2 + 5;        -- word index bits in a bank
  constant NW   : natural := 2 ** AW;
  constant N    : natural := G_FIR_SEGS * 2 ** G_FIR_SEG_LOG2;    -- taps per channel
  constant NF   : natural := 2 * N * FIR_TAP_W / 32;
  constant POLY : std_logic_vector(31 downto 0) := x"EDB88320";
  constant D_RST : unsigned(FIR_D_W - 1 downto 0) := to_unsigned(G_FIR_D, FIR_D_W);
  subtype word_t is std_logic_vector(31 downto 0);
  type word_arr_t is array (0 to 1) of word_t;

  -- the word in work: one bit per clock into a CRC, a 'J' also into the taps
  signal run     : std_logic := '0';
  signal cnt     : unsigned(4 downto 0) := (others => '0');
  signal to_f    : std_logic := '0';                  -- into the FIR upload's CRC
  signal to_tap  : std_logic := '0';                  -- a 'J'

  -- IIR upload
  signal ptr     : unsigned(AW downto 0) := (others => '0');   -- 0 .. NW
  signal opn     : std_logic := '0';
  signal crc     : word_t := (others => '1');
  signal lo      : word_t := (others => '0');
  signal u_clear : std_logic := '0';                  -- the start's parameters
  signal u_load  : std_logic := '0';
  signal u_fade  : unsigned(3 downto 0) := (others => '0');
  signal u_warm  : unsigned(15 downto 0) := (others => '0');
  signal u_src   : src_t := SRC_KEEP;                 -- the image's path words
  signal u_da    : unsigned(FIR_D_W - 1 downto 0) := (others => '0');
  signal u_db    : unsigned(FIR_D_W - 1 downto 0) := (others => '0');
  signal we_r    : std_logic := '0';
  signal wa_r    : unsigned(AW - 1 downto 0) := (others => '0');
  signal wd_r    : std_logic_vector(47 downto 0) := (others => '0');

  -- FIR upload
  signal fopn    : std_logic := '0';
  signal fbank   : std_logic := '0';
  signal fcnt    : natural range 0 to NF := 0;        -- 'J' words
  signal fcrc    : word_t := (others => '1');
  signal sh      : std_logic_vector(FIR_TAP_W - 1 downto 0) := (others => '0');
  signal nbit    : natural range 0 to FIR_TAP_W - 1 := 0;
  signal tap     : unsigned(G_FIR_SEG_LOG2 + 4 downto 0) := (others => '0');
  signal tap_v   : std_logic := '0';                  -- sh is tap number `tap`
  type sum_arr_t is array (0 to 1) of unsigned(30 downto 0);
  signal fsum    : sum_arr_t := (others => (others => '0'));    -- sum |m| per channel
  signal fvalid  : std_logic_vector(1 downto 0) := "00";
  signal fseal   : word_arr_t := (others => (others => '0'));

  -- the path of each IIR bank
  signal src_r   : src_arr_t := (others => SRC_DLY);
  signal d_r     : fir_d_arr_t := (others => D_RST);
  signal cmt     : std_logic_vector(1 downto 0) := "00";

  -- change: accepted (rq_wait), handed to the engine at t_in (req_r, req_q), running
  signal rq_wait : std_logic := '0';
  signal req_r   : std_logic := '0';
  signal req_q   : std_logic := '0';                  -- sent, not yet seen in eng_busy
  signal rq_bank : std_logic := '0';                  -- the latest: '1' a commit or a switch, '0' a tap
  signal rq_keep : std_logic := '0';                  -- a switch to a loaded slot
  signal rq_stay : std_logic := '0';                  -- a commit that only loads
  signal rq_tap  : tap_t := TAP_DRY;
  signal rq_clr  : std_logic := '0';
  signal rq_warm : unsigned(15 downto 0) := (others => '0');
  signal rq_fade : unsigned(3 downto 0) := (others => '0');
  signal rq_src  : src_t := SRC_DLY;
  signal rq_da   : unsigned(FIR_D_W - 1 downto 0) := (others => '0');
  signal rq_db   : unsigned(FIR_D_W - 1 downto 0) := (others => '0');
  signal chg     : std_logic;

  signal settle  : unsigned(19 downto 0) := (others => '0');    -- samples left, of the spare slot
  signal b_crc   : word_arr_t := (others => (others => '0'));   -- per slot; 0: empty
  signal commits : unsigned(31 downto 0) := (others => '0');
  signal seals   : unsigned(31 downto 0) := (others => '0');
  signal ok_r    : std_logic := '0';
  signal bad_r   : std_logic := '0';

  function bi(b : std_logic) return natural is
  begin
    if b = '1' then return 1; else return 0; end if;
  end function;

  function crc_step(c : word_t; b : std_logic) return word_t is
  begin
    if (c(0) xor b) = '1' then
      return ('0' & c(31 downto 1)) xor POLY;
    end if;
    return '0' & c(31 downto 1);
  end function;
begin
  assert (2 * N * FIR_TAP_W) mod 32 = 0 and G_FIR_D < N and N <= 2 ** (FIR_D_W - 1)
    report "eq_ctl: a FIR bank must fill whole words, and G_FIR_D be below N"
    severity failure;

  chg <= rq_wait or req_q or eng_busy;

  process (clk)
    variable cur   : natural range 0 to 1;            -- the active IIR bank
    variable v_src : src_t;
    variable v_da, v_db : unsigned(FIR_D_W - 1 downto 0);
    variable same  : boolean;                         -- source and delays as they are
    variable good  : boolean;
    variable k     : src_t;
    variable left  : unsigned(19 downto 0);
  begin
    if rising_edge(clk) then
      ok_r  <= '0';
      bad_r <= '0';
      req_r <= '0';
      we_r  <= '0';
      tap_v <= '0';
      cur   := bi(eng_bank);
      if eng_busy = '1' then
        req_q <= '0';
      end if;

      -- hand-over
      if t_in = '1' and settle /= 0 then
        settle <= settle - 1;
      end if;
      if t_in = '1' and rq_wait = '1' then
        rq_wait <= '0';
        req_r   <= '1';
        req_q   <= '1';
        if rq_bank = '1' then
          settle <= (others => '0');
          if rq_keep = '1' then                       -- what is left after this sample, / 16
            left    := settle + 14;
            rq_warm <= left(19 downto 4);
          elsif rq_stay = '1' then
            settle <= rq_warm & "0000";
          end if;
          src_r(1 - cur)       <= rq_src;
          d_r(2 * (1 - cur))     <= rq_da;
          d_r(2 * (1 - cur) + 1) <= rq_db;
          cmt(1 - cur)         <= '1';
        end if;
      end if;

      -- the word in work, LSB first (= the little-endian bytes, LSB first)
      if run = '1' then
        if to_f = '1' then
          fcrc <= crc_step(fcrc, data(to_integer(cnt)));
        else
          crc <= crc_step(crc, data(to_integer(cnt)));
        end if;
        if to_tap = '1' then
          sh <= data(to_integer(cnt)) & sh(FIR_TAP_W - 1 downto 1);
          if nbit = FIR_TAP_W - 1 then
            nbit  <= 0;
            tap_v <= '1';
          else
            nbit <= nbit + 1;
          end if;
        end if;
        cnt <= cnt + 1;
        if cnt = 31 then
          run <= '0';
        end if;
      end if;

      -- a tap is complete: eq_fir writes it on this clock edge
      if tap_v = '1' then
        tap <= tap + 1;
        if tap < N then
          fsum(0) <= fsum(0) + unsigned(abs(resize(signed(sh), FIR_TAP_W + 1)));
        else
          fsum(1) <= fsum(1) + unsigned(abs(resize(signed(sh), FIR_TAP_W + 1)));
        end if;
      end if;

      if start = '1' then
        if chg = '1' then
          opn   <= '0';
          bad_r <= '1';
        else
          opn     <= '1';
          ptr     <= (others => '0');
          crc     <= (others => '1');
          u_clear <= data(0);
          u_load  <= data(1);
          u_fade  <= unsigned(data(7 downto 4));
          u_warm  <= unsigned(data(31 downto 16));
          ok_r    <= '1';
          cmt(1 - cur)   <= '0';
          b_crc(1 - cur) <= (others => '0');
          settle         <= (others => '0');
        end if;
      end if;

      if word = '1' then
        if opn = '1' and ptr /= NW then
          if ptr(0) = '0' then
            lo <= data;
            if ptr(AW - 2 downto 1) = 6 then          -- stage 0, k = 6
              if ptr(AW - 1) = '0' then
                u_src <= data(17 downto 16);
                u_da  <= unsigned(data(15 downto 0));
              else
                u_db  <= unsigned(data(15 downto 0));
              end if;
            end if;
          else
            we_r <= '1';
            wa_r <= (not eng_bank) & ptr(AW - 1 downto 1);
            wd_r <= data(15 downto 0) & lo;
          end if;
          ptr    <= ptr + 1;
          run    <= '1';
          to_f   <= '0';
          to_tap <= '0';
          cnt    <= (others => '0');
          ok_r   <= '1';
        else
          opn   <= '0';
          bad_r <= '1';
        end if;
      end if;

      if commit = '1' then
        opn   <= '0';
        v_src := u_src;
        v_da  := u_da;
        v_db  := u_db;
        same  := u_src = src_r(cur) and u_da = d_r(2 * cur) and u_db = d_r(2 * cur + 1);
        if u_src = SRC_KEEP then
          v_src := src_r(cur);
          v_da  := d_r(2 * cur);
          v_db  := d_r(2 * cur + 1);
          same  := true;
        end if;
        good := opn = '1' and ptr = NW and data = not crc and chg = '0'
                and (u_src = SRC_KEEP or (u_da < N and u_db < N))
                and not (v_src = SRC_F0 and fvalid(0) = '0')
                and not (v_src = SRC_F1 and fvalid(1) = '0')
                and (u_clear = '1' or (cmt(cur) = '1' and same));
        if good then
          rq_wait <= '1';
          rq_bank <= '1';
          rq_keep <= '0';
          rq_stay <= u_load;
          rq_clr  <= u_clear;
          rq_fade <= u_fade;
          rq_warm <= u_warm;
          rq_src  <= v_src;
          rq_da   <= v_da;
          rq_db   <= v_db;
          b_crc(1 - cur) <= data;
          commits <= commits + 1;
          ok_r    <= '1';
        else
          bad_r <= '1';
        end if;
      end if;

      if switch = '1' then
        if chg = '1' or data(0) = eng_bank or cmt(1 - cur) = '0' then
          bad_r <= '1';
        else
          rq_wait <= '1';
          rq_bank <= '1';
          rq_keep <= '1';
          rq_stay <= '0';
          rq_clr  <= '0';
          rq_fade <= unsigned(data(7 downto 4));
          rq_src  <= src_r(1 - cur);
          rq_da   <= d_r(2 * (1 - cur));
          rq_db   <= d_r(2 * (1 - cur) + 1);
          ok_r    <= '1';
        end if;
      end if;

      if set_tap = '1' then
        if chg = '1' or data(1 downto 0) = "11"
           or (data(1 downto 0) /= TAP_DRY and cmt(cur) = '0') then
          bad_r <= '1';
        else
          rq_wait <= '1';
          rq_bank <= '0';
          rq_keep <= '0';
          rq_stay <= '0';
          rq_tap  <= data(1 downto 0);
          rq_clr  <= '0';
          rq_fade <= unsigned(data(7 downto 4));
          rq_warm <= (others => '0');
          ok_r    <= '1';
        end if;
      end if;

      if f_open = '1' then
        fopn <= '0';
        if data(0) = '0' then k := SRC_F0; else k := SRC_F1; end if;
        if unsigned(data(31 downto 1)) /= 0 or src_r(cur) = k
           or (chg = '1' and rq_bank = '1' and rq_wait = '1' and rq_src = k)
           or (chg = '1' and rq_bank = '1' and rq_wait = '0' and src_r(1 - cur) = k) then
          bad_r <= '1';
        else
          -- (a commit that waits for t_in gives the spare slot another path)
          if src_r(1 - cur) = k and not (rq_wait = '1' and rq_bank = '1') then
            cmt(1 - cur)   <= '0';
            b_crc(1 - cur) <= (others => '0');
            settle         <= (others => '0');
          end if;
          opn     <= '0';
          fopn    <= '1';
          fbank   <= data(0);
          fvalid(bi(data(0))) <= '0';
          fseal(bi(data(0)))  <= (others => '0');
          fcnt    <= 0;
          fcrc    <= (others => '1');
          nbit    <= 0;
          tap     <= (others => '0');
          fsum    <= (others => (others => '0'));
          run     <= '1';                             -- the CRC runs over this word too
          to_f    <= '1';
          to_tap  <= '0';
          cnt     <= (others => '0');
          ok_r    <= '1';
        end if;
      end if;

      if f_word = '1' then
        if fopn = '1' and fcnt /= NF then
          fcnt   <= fcnt + 1;
          run    <= '1';
          to_f   <= '1';
          to_tap <= '1';
          cnt    <= (others => '0');
          ok_r   <= '1';
        else
          fopn  <= '0';
          bad_r <= '1';
        end if;
      end if;

      if f_seal = '1' then
        fopn <= '0';
        if fopn = '1' and fcnt = NF and data = not fcrc
           and fsum(0)(30 downto 21) = 0 and fsum(1)(30 downto 21) = 0 then
          fvalid(bi(fbank)) <= '1';
          fseal(bi(fbank))  <= data;
          seals <= seals + 1;
          ok_r  <= '1';
        else
          bad_r <= '1';
        end if;
      end if;

      if rst = '1' then
        ok_r    <= '0';
        bad_r   <= '0';
        rq_wait <= '0';
        req_r   <= '0';
        req_q   <= '0';
        we_r    <= '0';
        tap_v   <= '0';
        opn     <= '0';
        fopn    <= '0';
        run     <= '0';
        fvalid  <= "00";
        fseal   <= (others => (others => '0'));
        src_r   <= (others => SRC_DLY);
        d_r     <= (others => D_RST);
        cmt     <= "00";
        b_crc   <= (others => (others => '0'));
        settle  <= (others => '0');
        commits <= (others => '0');
        seals   <= (others => '0');
      end if;
    end if;
  end process;

  busy       <= run or tap_v;
  ok         <= ok_r;
  bad        <= bad_r;
  src        <= src_r;
  d          <= d_r;
  committed  <= cmt;
  sw_req     <= req_r;
  sw_bank    <= rq_bank;
  sw_tap     <= rq_tap;
  sw_clear   <= rq_clr;
  sw_keep    <= rq_keep;
  sw_stay    <= rq_stay;
  sw_warm    <= rq_warm;
  sw_fade    <= rq_fade;
  cw_en      <= we_r;
  cw_addr    <= wa_r;
  cw_data    <= wd_r;
  fw_en      <= tap_v;
  fw_bank    <= fbank;
  fw_addr    <= tap;
  fw_data    <= signed(sh);
  st_change  <= chg;
  st_crc0    <= b_crc(0);
  st_crc1    <= b_crc(1);
  st_commits <= commits;
  st_open    <= opn;
  st_fopen   <= fopn;
  st_fbank   <= fbank;
  st_fvalid  <= fvalid;
  st_fcrc0   <= fseal(0);
  st_fcrc1   <= fseal(1);
  st_seals   <= seals;
end architecture;
