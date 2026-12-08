-- The MAX1000's EQ control (exploration board only; the Cmod A7 has rtl/eq/eq_ctl.vhd):
-- loads eq_iir_m10's coefficient banks from commands, with a checksummed commit.
-- Spec: docs/max1000-eq-iir.md, "Commands"; model: model/eq_iir_m10.py `EqCtl`.
--
-- eq_iir_m10 has two coefficient banks; `bank` selects the active one (the engine samples
-- it with each sample). Commands write the other one, the shadow. A change is one upload
-- of a whole bank:
--
--   start             opens an upload: write pointer 0, CRC restarted; data(0) = restart
--                     the filters (eq_iir_m10 `clear`) when this upload goes live
--   word  (x NW)      writes `data` at the pointer in the shadow bank, pointer + 1, and
--                     feeds the word to the CRC. NW = 2^(G_STAGE_LOG2 + 4) words, the
--                     bank's address range (k = 5..7 of a stage are unused, gain = k 5 of
--                     stage 0). Rejected if no upload is open or the bank is full; the
--                     upload is then closed.
--   commit            data = CRC-32 of the NW words: zlib's crc32 over the words as
--                     little-endian bytes in address order (reflected polynomial
--                     0xEDB88320, init and final xor 0xFFFFFFFF). Accepted only if an
--                     upload is open, it holds exactly NW words and the CRC matches; then
--                     the shadow becomes the active bank (from the engine's next sample),
--                     with a clear if the upload asked for one. Always closes the upload.
--   set_byp           bypass <= data(0) (the output is the input times the gain word)
--
-- After rst: bank 0 active, bypass on (G_BYPASS_RST), no upload open, st_crc = 0 (no
-- commit since reset; the banks' contents are whatever they held). Each strobe gives ok
-- or bad one clock later.
--
-- Whole-bank uploads keep it simple: the shadow never needs to be a copy of the active
-- bank (no copy engine), and st_crc, the CRC of the last accepted upload, identifies the
-- whole active bank, so a host can tell whether the FPGA holds the settings it expects.
--
-- busy: a word is in work: its CRC update (one bit per clock, 32 clocks) and its write
-- (below). No strobe while busy, and `data` must hold (a word frame takes 70 us at
-- 1 Mbaud, so busy never holds a command back in practice).
--
-- Clear timing: eq_iir_m10 samples `bank` and `clear` with its in_valid. Each accepted
-- commit sets `clear` to its upload's flag, and `clear` is held until the engine has
-- started a sample with it (busy rising one clock after in_valid, clear already '1' at
-- the in_valid clock, and no commit on that clock: a sample that starts on the commit's
-- clock still has the old bank and the old clear). So the first sample after a commit
-- clears if that commit asked for it, whenever the sample comes. (In eq_rx_asrc the
-- engine runs every 48 kHz period, locked or not, so a sample always comes between two
-- commits; were the engine stopped, the last commit's flag would count.)
--
-- Writes wait while the engine is busy (cw_en = pending and not eng_busy, up to one
-- sample's 397 clocks). A sample that started before a commit still uses the old active
-- bank, which is the shadow after the commit; this way no write reaches it, however soon
-- the next upload follows. A sample that starts on the write's clock uses the active
-- bank, and a commit can't happen on that clock (one command at a time).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity eq_ctl_m10 is
  generic (
    G_STAGE_LOG2 : natural   := 4;     -- as eq_iir_m10
    G_BYPASS_RST : std_logic := '1'    -- bypass after rst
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
    -- to eq_iir_m10
    eng_busy   : in  std_logic;
    bank       : out std_logic;
    bypass     : out std_logic;
    clear      : out std_logic;
    cw_en      : out std_logic;
    cw_addr    : out unsigned(G_STAGE_LOG2 + 4 downto 0);
    cw_data    : out std_logic_vector(31 downto 0);
    -- status
    st_crc     : out std_logic_vector(31 downto 0);   -- CRC of the active bank's upload
    st_commits : out unsigned(7 downto 0);            -- accepted commits, mod 256
    st_open    : out std_logic                        -- an upload is open
  );
end entity;

architecture rtl of eq_ctl_m10 is
  constant AW   : natural := G_STAGE_LOG2 + 4;        -- word address bits in a bank
  constant NW   : natural := 2 ** AW;
  constant POLY : std_logic_vector(31 downto 0) := x"EDB88320";

  signal ptr     : unsigned(AW downto 0) := (others => '0');   -- 0 .. NW
  signal opn     : std_logic := '0';
  signal clr_up  : std_logic := '0';     -- the open upload asks for a clear
  signal crc     : std_logic_vector(31 downto 0) := (others => '1');
  signal run     : std_logic := '0';
  signal cnt     : unsigned(4 downto 0) := (others => '0');
  signal bank_r  : std_logic := '0';
  signal byp_r   : std_logic := G_BYPASS_RST;
  signal clr_req : std_logic := '0';
  signal clr_q   : std_logic := '0';     -- clr_req one clock ago
  signal ebusy_q : std_logic := '0';
  signal cmt_q   : std_logic := '0';     -- a commit was accepted on the previous clock
  signal act_crc : std_logic_vector(31 downto 0) := (others => '0');
  signal commits : unsigned(7 downto 0) := (others => '0');
  signal wr_pend : std_logic := '0';     -- an accepted word waits for its write
  signal wa      : unsigned(AW downto 0) := (others => '0');
  signal ok_r    : std_logic := '0';
  signal bad_r   : std_logic := '0';
begin

  process (clk)
    variable fb : std_logic;
  begin
    if rising_edge(clk) then
      ok_r  <= '0';
      bad_r <= '0';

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

      if eng_busy = '0' then                 -- cw_en = '1' now if a write waits
        wr_pend <= '0';
      end if;

      if start = '1' then
        opn    <= '1';
        clr_up <= data(0);
        ptr    <= (others => '0');
        crc    <= (others => '1');
        ok_r   <= '1';
      end if;

      if word = '1' then
        if opn = '1' and ptr /= NW then
          wr_pend <= '1';
          wa   <= (not bank_r) & ptr(AW - 1 downto 0);
          ptr  <= ptr + 1;
          run  <= '1';
          cnt  <= (others => '0');
          ok_r <= '1';
        else
          opn   <= '0';
          bad_r <= '1';
        end if;
      end if;

      -- clear: dropped once a sample has started with it (see the header)
      clr_q   <= clr_req;
      ebusy_q <= eng_busy;
      cmt_q   <= '0';
      if eng_busy = '1' and ebusy_q = '0' and clr_q = '1' and cmt_q = '0' then
        clr_req <= '0';
      end if;

      if commit = '1' then
        opn <= '0';
        if opn = '1' and ptr = NW and data = not crc then
          bank_r  <= not bank_r;
          clr_req <= clr_up;
          act_crc <= data;
          commits <= commits + 1;
          cmt_q   <= '1';
          ok_r    <= '1';
        else
          bad_r <= '1';
        end if;
      end if;

      if set_byp = '1' then
        byp_r <= data(0);
        ok_r  <= '1';
      end if;

      if rst = '1' then
        ok_r    <= '0';
        bad_r   <= '0';
        wr_pend <= '0';
        opn     <= '0';
        run     <= '0';
        bank_r  <= '0';
        byp_r   <= G_BYPASS_RST;
        clr_req <= '0';
        clr_q   <= '0';
        ebusy_q <= '0';
        cmt_q   <= '0';
        act_crc <= (others => '0');
        commits <= (others => '0');
      end if;
    end if;
  end process;

  busy       <= run or wr_pend;
  ok         <= ok_r;
  bad        <= bad_r;
  bank       <= bank_r;
  bypass     <= byp_r;
  clear      <= clr_req;
  cw_en      <= wr_pend and not eng_busy;
  cw_addr    <= wa;
  cw_data    <= data;                                 -- held while busy
  st_crc     <= act_crc;
  st_commits <= commits;
  st_open    <= opn;
end architecture;
