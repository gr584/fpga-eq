-- Watches a PLL's lock with a clock that does not come from the PLL (clk_mon; on the
-- Cmod A7 the configuration logic's own oscillator, cmoda7_clock): counts the lock losses,
-- times how long the PLL was unlocked, resets the PLL when it stays unlocked (watchdog), and
-- resets it on request for a set time (a test of all this). It also keeps the last 32 losses,
-- each with its time and length, and hands them out one after the other.
--
-- Everything that decides something runs on clk_mon, so it works while the PLL's own clock
-- (clk) is stopped or wrong. The results are carried into clk for the status record. Nothing
-- here has a reset: all counts start from configuration and survive a lock loss.
--
--   n_loss    lock losses after the first lock: every dip of lock_a counts, with no filter
--             (two dips within about 5 clk_mon cycles may count as one)
--   max_out   how long the longest loss lasted, in clk_mon cycles, saturating. Measured on
--             the synchronised lock: 1 to 3 cycles too long, at least 2. The time before the
--             first lock does not count. A register in clk_mon that changes only at a relock;
--             clk copies it while rst is active, which must therefore last longer than the
--             relock takes to pass through (cmoda7_clock: 256 clk cycles after the lock
--             against about 6 of clk_mon).
--   n_wd      watchdog resets: one of G_WD_PULSE cycles each time the PLL has stayed
--             unlocked for 2^G_WD_LOG2 cycles
--   n_test    resets on request (clk domain)
--   ticks     clk_mon cycles since configuration, mod 2^32 (a register in clk_mon)
--   ev        one of the last 32 losses, or all zeros in a slot not used yet (below)
--
-- The events: loss number n (n_loss after it, from 1) goes into slot n mod 32, in one
-- write at the relock, when its length is known. ev shows the slot of the latest loss after
-- rst, and steps to the one before with every snap, round and round. So the losses come out newest first, starting again after each new one, and
-- whoever misses some gets them within 32 snaps. ev stands still while the core runs: it only
-- changes after a snap, while rst is active, or up to three clk cycles before that, so a record
-- that copied it just then is cut off by rst. Fields, from bit 0:
--   31..0    the loss's number; 0: the slot is empty
--   63..32   up_s when the lock went
--   95..64   ticks when the lock went: the exact time between losses close together
--   127..96  how long it lasted, as max_out
--   143..128 watchdog resets during it, saturating
--   159..144 bit 0: it was made by a request; the rest 0
--
-- Request: tst_go for one clk cycle with tst_len = the reset's length in clk_mon cycles
-- (1 or more). The next request must wait until this one has crossed (about 5 cycles of
-- clk_mon). The watchdog goes on during a long reset, so one of more than 2^G_WD_LOG2 cycles
-- tests the watchdog too; the PLL is released when both have ended.
--
-- The slots must become LUT RAM: a block RAM's contents can be damaged by a read port whose clock
-- misbehaves, as clk may when the lock goes. So they are read without a clock, and at an address
-- that is computed (loss_i - back): Vivado made block RAM of it when a register held the address
-- (2026-12-26). On the Cmod A7 the build fails if it does so again (the slots' name in
-- cmoda7.xdc).
--
-- Portable VHDL-2008 subset (tools/vivado_check.sh).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity lock_monitor is
  generic (
    G_WD_LOG2  : positive := 20;             -- the watchdog's patience: 2^n clk_mon cycles
    G_WD_PULSE : positive := 32;             -- its reset of the PLL, clk_mon cycles
    G_LEN_W    : positive := 24              -- bits of tst_len
  );
  port (
    clk_mon  : in  std_logic;
    lock_a   : in  std_logic;                -- the PLL's lock (asynchronous)
    pll_rst  : out std_logic;                -- to the PLL (a register in clk_mon)
    ticks    : out unsigned(31 downto 0);
    -- clk domain
    clk      : in  std_logic;
    rst      : in  std_logic;                -- active while unlocked and some time after
    tst_go   : in  std_logic;
    tst_len  : in  unsigned(G_LEN_W - 1 downto 0);
    up_s     : in  unsigned(31 downto 0);    -- seconds since configuration (uptime.vhd)
    snap     : in  std_logic;                -- ev is copied on this clock edge
    n_loss   : out unsigned(31 downto 0);
    n_wd     : out unsigned(31 downto 0);
    n_test   : out unsigned(15 downto 0);
    max_out  : out unsigned(31 downto 0);
    ev       : out std_logic_vector(159 downto 0)
  );
end entity;

architecture rtl of lock_monitor is
  constant ALL1 : unsigned(31 downto 0) := (others => '1');
  type mem_t is array (0 to 31) of std_logic_vector(159 downto 0);

  -- clk domain
  signal req     : std_logic := '0';         -- toggles for each request
  signal req_len : unsigned(G_LEN_W - 1 downto 0) := (others => '0');
  signal tst_cnt : unsigned(15 downto 0) := (others => '0');
  signal max_c   : unsigned(31 downto 0) := (others => '0');
  signal loss_i  : unsigned(31 downto 0);
  signal back    : unsigned(4 downto 0) := (others => '0');   -- ev: so many before the latest
  signal slot    : unsigned(4 downto 0);

  -- clk_mon domain
  signal lk       : std_logic;
  signal lk_q     : std_logic := '0';
  signal ever     : std_logic := '0';        -- locked at least once
  signal loss_cnt : unsigned(31 downto 0) := (others => '0');
  signal dur      : unsigned(31 downto 0) := (others => '0');
  signal max_m    : unsigned(31 downto 0) := (others => '0');
  signal wd_wait  : unsigned(G_WD_LOG2 - 1 downto 0) := (others => '0');
  signal wd_pulse : natural range 0 to G_WD_PULSE := 0;
  signal wd_cnt   : unsigned(31 downto 0) := (others => '0');
  signal req_s    : std_logic_vector(2 downto 0) := (others => '0');
  signal hold     : unsigned(G_LEN_W - 1 downto 0) := (others => '0');
  signal rst_r    : std_logic := '0';
  signal tick     : unsigned(31 downto 0) := (others => '0');
  signal up_m     : unsigned(31 downto 0);   -- up_s, carried over
  signal req_act  : std_logic_vector(7 downto 0) := (others => '0');  -- a request's reset was on
                                             -- in the last cycles: the lock follows it that late
  -- the running loss, until it is written
  signal ev_up, ev_tick : unsigned(31 downto 0) := (others => '0');
  signal ev_wd    : unsigned(15 downto 0) := (others => '0');
  signal ev_tst   : std_logic := '0';
  signal mem      : mem_t := (others => (others => '0'));
begin

  u_lk : entity work.lock_sync
    port map (clk => clk_mon, lock_a => lock_a, lk => lk);

  p_mon : process (clk_mon)
  begin
    if rising_edge(clk_mon) then
      tick <= tick + 1;

      -- losses and how long they last
      lk_q <= lk;
      if lk = '0' then
        if lk_q = '1' then
          loss_cnt <= loss_cnt + 1;          -- lk_q = '1': it was locked before
          dur      <= to_unsigned(1, 32);
          ev_up    <= up_m;
          ev_tick  <= tick;
          ev_wd    <= (others => '0');
          ev_tst   <= '0';
          if req_act /= x"00" or hold /= 0 then
            ev_tst <= '1';
          end if;
        elsif dur /= ALL1 then
          dur <= dur + 1;
        end if;
      elsif lk_q = '0' then
        ever <= '1';
        if ever = '1' then
          mem(to_integer(loss_cnt(4 downto 0))) <=
            "000000000000000" & ev_tst & std_logic_vector(ev_wd) & std_logic_vector(dur)
            & std_logic_vector(ev_tick) & std_logic_vector(ev_up) & std_logic_vector(loss_cnt);
          if dur > max_m then
            max_m <= dur;
          end if;
        end if;
      end if;

      -- watchdog
      if wd_pulse /= 0 then
        wd_pulse <= wd_pulse - 1;
      end if;
      if lk = '1' or wd_pulse /= 0 then
        wd_wait <= (others => '0');
      else
        wd_wait <= wd_wait + 1;
        if wd_wait = 2 ** G_WD_LOG2 - 1 then
          wd_pulse <= G_WD_PULSE;
          wd_cnt   <= wd_cnt + 1;
          if ev_wd /= x"FFFF" then           -- before the first lock it counts too; harmless
            ev_wd <= ev_wd + 1;
          end if;
        end if;
      end if;

      -- reset on request: req_len holds still long before req's change arrives here
      req_s <= req_s(1 downto 0) & req;
      if req_s(2) /= req_s(1) then
        hold <= req_len;
      elsif hold /= 0 then
        hold <= hold - 1;
      end if;
      req_act <= req_act(6 downto 0) & '0';
      if hold /= 0 then
        req_act(0) <= '1';
      end if;

      if wd_pulse /= 0 or hold /= 0 then
        rst_r <= '1';
      else
        rst_r <= '0';
      end if;
    end if;
  end process;

  pll_rst <= rst_r;
  ticks   <= tick;

  p_clk : process (clk)
  begin
    if rising_edge(clk) then
      if tst_go = '1' then
        req     <= not req;
        req_len <= tst_len;
        tst_cnt <= tst_cnt + 1;
      end if;
      if rst = '1' then
        max_c <= max_m;
        back  <= (others => '0');
      elsif snap = '1' then
        back  <= back + 1;
      end if;
    end if;
  end process;

  u_loss : entity work.gray_cross
    port map (clk_src => clk_mon, cnt => loss_cnt, clk_dst => clk, q => loss_i);
  u_wd : entity work.gray_cross
    port map (clk_src => clk_mon, cnt => wd_cnt, clk_dst => clk, q => n_wd);
  u_up : entity work.gray_cross
    port map (clk_src => clk, cnt => up_s, clk_dst => clk_mon, q => up_m);

  n_loss  <= loss_i;
  n_test  <= tst_cnt;
  max_out <= max_c;
  slot    <= loss_i(4 downto 0) - back;
  ev      <= mem(to_integer(slot));

end architecture;
