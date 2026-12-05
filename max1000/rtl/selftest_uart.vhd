-- UART (8N1) parts of the MAX1000 core: one 16x-baud tick, one transmitter, and one
-- command receiver per port (UART receiver + command frame assembler).
--
-- All ports share one baud rate and one tick: st_uart_tick makes a one-clock strobe at
-- 16 * G_BAUD from a 16-bit fractional accumulator (average rate exact to 2^-16 of the
-- clock, so at most about 100 ppm off at 1 Mbaud; single ticks move by one clock). The
-- transmitter sends one bit every 16 ticks; a receiver samples each bit 8 ticks after
-- its start edge (7..8 sixteenths of a bit, plus the 2-clock synchroniser) and every 16
-- ticks after that. That keeps each receiver at about 25 registers instead of a 32-bit
-- accumulator of its own. 16 * G_BAUD must stay below G_CLK_HZ / 2 (assertion).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use work.selftest_pkg.all;

entity st_uart_tick is
  generic (
    G_CLK_HZ : natural;
    G_BAUD   : natural
  );
  port (
    clk, rst : in  std_logic;
    tick     : out std_logic                      -- strobe, 16 per bit
  );
end entity;

architecture rtl of st_uart_tick is
  constant INC_F : unsigned(31 downto 0) := nco_inc(16 * G_BAUD, 0, G_CLK_HZ);
  -- round the Q32 increment to Q16
  constant INC   : unsigned(15 downto 0) := resize(shift_right(INC_F + 2 ** 15, 16), 16);
  signal acc : unsigned(15 downto 0) := (others => '0');
  signal t   : std_logic := '0';
begin
  assert 32 * G_BAUD <= G_CLK_HZ
    report "st_uart_tick: 16 x G_BAUD must be at most half the clock" severity failure;

  tick <= t;

  process (clk)
    variable s : unsigned(16 downto 0);
  begin
    if rising_edge(clk) then
      s   := ('0' & acc) + ('0' & INC);
      acc <= s(15 downto 0);
      t   <= s(16);
      if rst = '1' then
        acc <= (others => '0');
        t   <= '0';
      end if;
    end if;
  end process;
end architecture;

library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity st_uart_tx is
  port (
    clk, rst : in  std_logic;
    tick     : in  std_logic;                      -- st_uart_tick
    in_valid : in  std_logic;                      -- byte offered (taken when in_ready = '1')
    in_data  : in  std_logic_vector(7 downto 0);
    in_ready : out std_logic;                      -- holding register empty
    txd      : out std_logic                       -- registered, idle high
  );
end entity;

architecture rtl of st_uart_tx is
  signal sub    : unsigned(3 downto 0) := (others => '0');          -- ticks within a bit
  signal hold   : std_logic_vector(7 downto 0) := (others => '0');
  signal hold_v : std_logic := '0';
  signal sh     : std_logic_vector(8 downto 0) := (others => '1');  -- stop & data
  signal cnt    : unsigned(3 downto 0) := (others => '0');          -- bits still to send after the current one
  signal line   : std_logic := '1';
begin
  in_ready <= not hold_v;
  txd      <= line;

  process (clk)
  begin
    if rising_edge(clk) then
      if in_valid = '1' and hold_v = '0' then
        hold   <= in_data;
        hold_v <= '1';
      end if;

      if tick = '1' then
        sub <= sub + 1;
        if sub = 15 then                   -- bit boundary
          if cnt /= 0 then
            line <= sh(0);
            sh   <= '1' & sh(8 downto 1);
            cnt  <= cnt - 1;
          elsif hold_v = '1' then
            line   <= '0';                 -- start bit
            sh     <= '1' & hold;
            cnt    <= to_unsigned(9, 4);   -- 8 data bits + stop bit follow
            hold_v <= '0';
          else
            line <= '1';
          end if;
        end if;
      end if;

      if rst = '1' then
        sub    <= (others => '0');
        hold_v <= '0';
        cnt    <= (others => '0');
        line   <= '1';
      end if;
    end if;
  end process;
end architecture;

-- Command port: UART receiver and the frame assembler for the 7-byte commands
--   5A cmd d0 d1 d2 d3 chk,  chk = not (cmd + d0 + d1 + d2 + d3) mod 256
-- A frame with a good checksum raises f_valid and holds cmd / data until the core takes
-- it (f_take, combinational in the core, f_valid clears on the next clock). The next
-- frame's first data byte is at least two byte times away, so a pending frame is never
-- overwritten. A bad checksum gives one f_bad strobe; a byte with a framing error (stop
-- bit low) is dropped, so its frame fails the checksum or never completes.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use work.selftest_pkg.all;

entity st_cmd_port is
  port (
    clk, rst : in  std_logic;
    tick     : in  std_logic;                      -- st_uart_tick
    rxd      : in  std_logic;                      -- asynchronous pin
    f_valid  : out std_logic;                      -- a checked frame waits
    f_cmd    : out std_logic_vector(7 downto 0);
    f_data   : out std_logic_vector(31 downto 0);  -- d3 & d2 & d1 & d0
    f_take   : in  std_logic;                      -- the core takes the frame (this clock)
    f_bad    : out std_logic                       -- strobe: checksum error
  );
end entity;

architecture rtl of st_cmd_port is
  signal sy   : std_logic_vector(2 downto 0) := (others => '1');
  signal busy : std_logic := '0';
  signal ph   : unsigned(3 downto 0) := (others => '0');
  signal bitn : unsigned(3 downto 0) := (others => '0');
  signal sh   : std_logic_vector(7 downto 0) := (others => '0');
  signal fr   : std_logic_vector(39 downto 0) := (others => '0');  -- d3 d2 d1 d0 cmd
  signal st   : natural range 0 to 6 := 0;
  signal sum  : unsigned(7 downto 0) := (others => '0');
  signal vld  : std_logic := '0';
  signal bad  : std_logic := '0';
begin
  f_valid <= vld;
  f_cmd   <= fr(7 downto 0);
  f_data  <= fr(39 downto 8);
  f_bad   <= bad;

  process (clk)
    variable bv : boolean;                         -- a byte was received this clock
  begin
    if rising_edge(clk) then
      sy  <= sy(1 downto 0) & rxd;
      bad <= '0';
      bv  := false;

      -- UART receiver
      if busy = '0' then
        if sy(2) = '1' and sy(1) = '0' then        -- start edge
          busy <= '1';
          ph   <= (others => '0');
          bitn <= (others => '0');
        end if;
      elsif tick = '1' then
        ph <= ph + 1;
        if ph = 7 then                             -- middle of a bit
          bitn <= bitn + 1;
          if bitn = 0 then
            if sy(1) = '1' then
              busy <= '0';                         -- glitch, not a start bit
            end if;
          elsif bitn <= 8 then
            sh <= sy(1) & sh(7 downto 1);
          else
            busy <= '0';
            bv   := sy(1) = '1';                   -- stop bit; low = framing error, dropped
          end if;
        end if;
      end if;

      -- frame assembler (sh holds the byte once the stop bit is sampled)
      if f_take = '1' then
        vld <= '0';
      end if;
      if bv then
        case st is
          when 0 =>
            if sh = CMD_SYNC then
              st  <= 1;
              sum <= (others => '0');
            end if;
          when 6 =>
            st <= 0;
            if sh = std_logic_vector(not sum) then
              vld <= '1';
            else
              bad <= '1';
            end if;
          when others =>
            fr  <= sh & fr(39 downto 8);
            sum <= sum + unsigned(sh);
            st  <= st + 1;
        end case;
      end if;

      if rst = '1' then
        busy <= '0';
        st   <= 0;
        vld  <= '0';
        bad  <= '0';
      end if;
    end if;
  end process;
end architecture;
