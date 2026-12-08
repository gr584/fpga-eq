-- EQ control for the Cmod A7's IIR EQ (rtl/eq/eq_iir.vhd; the MAX1000 has
-- max1000/rtl/eq/eq_ctl_m10.vhd): uploads into the shadow bank, a checksummed commit
-- that starts a crossfaded bank switch, crossfaded bypass changes.
-- Spec: docs/eq-iir-design.md, "Commands"; model: model/eq_iir.py `EqCtl` (the model
-- wins).
--
--   start    data: bit 0 = restart the new bank cleared (else from the active bank's
--            history), bits 7..4 = fade code (crossfade over 2^code samples), bits
--            31..16 = warm-up (x 16 samples): kept for the commit. Opens an upload:
--            word pointer 0, CRC restarted. Rejected (and any open upload closed) while
--            a change is pending or running.
--   word     (x NW) the next 32-bit word of the bank, NW = 2^(G_STAGE_LOG2 + 5): each
--            coefficient RAM word (address ch & stage & k in the bank) as two words, low
--            word first; the high word's bits 15..0 are the coefficient's bits 47..32,
--            its bits 31..16 are ignored (the sign extension). Each word goes into the
--            CRC; the second of a pair writes the RAM word into the shadow bank (the
--            bank not active) on the next clock. Rejected (and the upload closed) if no
--            upload is open or all NW words are in.
--   commit   data = CRC-32 of the NW words (zlib's crc32 over the words as little-endian
--            bytes in order: reflected polynomial 0xEDB88320, init and final xor
--            0xFFFFFFFF). Accepted only if an upload is open, it holds exactly NW words,
--            the CRC matches and no change is pending or running; then the engine gets
--            a bank switch request with the start's parameters. Always closes the upload.
--   set_byp  data: bit 0 = bypass, bits 7..4 = fade code. Rejected while a change is
--            pending or running; otherwise the engine gets a bypass change request (it
--            fades even if the tap does not change).
--
-- After rst: no upload open, st_crc = 0 (no commit since reset). Each strobe gives ok or
-- bad one clock later. busy: a word's CRC update runs (one bit per clock, 32 clocks); no
-- strobe while busy, and `data` must hold.
--
-- st_change: a request was sent and the engine has not yet shown it in sw_busy, or the
-- engine is busy with a change (eq_iir sw_busy). The engine takes a request at its
-- next sample and keeps sw_busy until the change is over, so at most one is ever on
-- its way. Writes never reach a bank in use: an upload opens only while no change is
-- pending or running, a commit (the only way to start a bank switch) closes it, and a
-- bypass change during an upload keeps the bank.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity eq_ctl is
  generic (
    G_STAGE_LOG2 : positive := 5        -- as eq_iir
  );
  port (
    clk, rst   : in  std_logic;
    -- commands: one-clock strobes, at most one at a time, none while busy
    start      : in  std_logic;
    word       : in  std_logic;
    commit     : in  std_logic;
    set_byp    : in  std_logic;
    data       : in  std_logic_vector(31 downto 0);   -- held while busy
    busy       : out std_logic;                       -- CRC update running
    ok, bad    : out std_logic;                       -- verdict, one clock after the strobe
    -- to eq_iir
    eng_busy   : in  std_logic;                       -- eq_iir sw_busy
    eng_bank   : in  std_logic;                       -- eq_iir cur_bank
    sw_req     : out std_logic;
    sw_bank    : out std_logic;
    sw_byp     : out std_logic;
    sw_clear   : out std_logic;
    sw_warm    : out unsigned(15 downto 0);
    sw_fade    : out unsigned(3 downto 0);
    cw_en      : out std_logic;
    cw_addr    : out unsigned(G_STAGE_LOG2 + 4 downto 0);
    cw_data    : out std_logic_vector(47 downto 0);
    -- status
    st_change  : out std_logic;                       -- a change is pending or running
    st_crc     : out std_logic_vector(31 downto 0);   -- CRC of the active bank's upload
    st_commits : out unsigned(7 downto 0);            -- accepted commits, mod 256
    st_open    : out std_logic                        -- an upload is open
  );
end entity;

architecture rtl of eq_ctl is
  constant AW   : natural := G_STAGE_LOG2 + 5;        -- word index bits in a bank
  constant NW   : natural := 2 ** AW;
  constant POLY : std_logic_vector(31 downto 0) := x"EDB88320";

  signal ptr     : unsigned(AW downto 0) := (others => '0');   -- 0 .. NW
  signal opn     : std_logic := '0';
  signal crc     : std_logic_vector(31 downto 0) := (others => '1');
  signal run     : std_logic := '0';
  signal cnt     : unsigned(4 downto 0) := (others => '0');
  signal lo      : std_logic_vector(31 downto 0) := (others => '0');
  -- the start's parameters
  signal u_clear : std_logic := '0';
  signal u_fade  : unsigned(3 downto 0) := (others => '0');
  signal u_warm  : unsigned(15 downto 0) := (others => '0');
  -- request to the engine
  signal req_r   : std_logic := '0';
  signal req_q   : std_logic := '0';     -- sent, not yet seen in eng_busy
  signal rq_bank : std_logic := '0';
  signal rq_byp  : std_logic := '0';
  signal rq_clr  : std_logic := '0';
  signal rq_warm : unsigned(15 downto 0) := (others => '0');
  signal rq_fade : unsigned(3 downto 0) := (others => '0');
  signal chg     : std_logic;
  -- coefficient write
  signal we_r    : std_logic := '0';
  signal wa_r    : unsigned(AW - 1 downto 0) := (others => '0');
  signal wd_r    : std_logic_vector(47 downto 0) := (others => '0');
  signal act_crc : std_logic_vector(31 downto 0) := (others => '0');
  signal commits : unsigned(7 downto 0) := (others => '0');
  signal ok_r    : std_logic := '0';
  signal bad_r   : std_logic := '0';
begin
  chg <= eng_busy or req_q;

  process (clk)
    variable fb : std_logic;
  begin
    if rising_edge(clk) then
      ok_r  <= '0';
      bad_r <= '0';
      req_r <= '0';
      we_r  <= '0';
      if eng_busy = '1' then
        req_q <= '0';
      end if;

      -- CRC: bit cnt of the word, LSB first (= the little-endian bytes, LSB first)
      if run = '1' then
        fb := crc(0) xor data(to_integer(cnt));
        if fb = '1' then
          crc <= ('0' & crc(31 downto 1)) xor POLY;
        else
          crc <= '0' & crc(31 downto 1);
        end if;
        cnt <= cnt + 1;
        if cnt = 31 then
          run <= '0';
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
          u_fade  <= unsigned(data(7 downto 4));
          u_warm  <= unsigned(data(31 downto 16));
          ok_r    <= '1';
        end if;
      end if;

      if word = '1' then
        if opn = '1' and ptr /= NW then
          if ptr(0) = '0' then
            lo <= data;
          else
            we_r <= '1';
            wa_r <= (not eng_bank) & ptr(AW - 1 downto 1);
            wd_r <= data(15 downto 0) & lo;
          end if;
          ptr  <= ptr + 1;
          run  <= '1';
          cnt  <= (others => '0');
          ok_r <= '1';
        else
          opn   <= '0';
          bad_r <= '1';
        end if;
      end if;

      if commit = '1' then
        opn <= '0';
        if opn = '1' and ptr = NW and data = not crc and chg = '0' then
          req_r   <= '1';
          req_q   <= '1';
          rq_bank <= '1';
          rq_clr  <= u_clear;
          rq_fade <= u_fade;
          rq_warm <= u_warm;
          act_crc <= data;
          commits <= commits + 1;
          ok_r    <= '1';
        else
          bad_r <= '1';
        end if;
      end if;

      if set_byp = '1' then
        if chg = '1' then
          bad_r <= '1';
        else
          req_r   <= '1';
          req_q   <= '1';
          rq_bank <= '0';
          rq_byp  <= data(0);
          rq_clr  <= '0';
          rq_fade <= unsigned(data(7 downto 4));
          rq_warm <= (others => '0');
          ok_r    <= '1';
        end if;
      end if;

      if rst = '1' then
        ok_r    <= '0';
        bad_r   <= '0';
        req_r   <= '0';
        req_q   <= '0';
        we_r    <= '0';
        opn     <= '0';
        run     <= '0';
        act_crc <= (others => '0');
        commits <= (others => '0');
      end if;
    end if;
  end process;

  busy       <= run;
  ok         <= ok_r;
  bad        <= bad_r;
  sw_req     <= req_r;
  sw_bank    <= rq_bank;
  sw_byp     <= rq_byp;
  sw_clear   <= rq_clr;
  sw_warm    <= rq_warm;
  sw_fade    <= rq_fade;
  cw_en      <= we_r;
  cw_addr    <= wa_r;
  cw_data    <= wd_r;
  st_change  <= chg;
  st_crc     <= act_crc;
  st_commits <= commits;
  st_open    <= opn;
end architecture;
