-- UART (8N1) transmitter and receiver for the MAX1000 self-test.
--
-- Bit timing from a 32-bit fractional accumulator: inc = G_BAUD / G_CLK_HZ * 2^32, one
-- bit per carry. The average rate is exact to 2^-32; single bit edges move by at most
-- one clock (6 % of a bit at 6 Mbaud and 98.3 MHz), and the error never accumulates
-- over a character.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use work.selftest_pkg.all;

entity st_uart_tx is
  generic (
    G_CLK_HZ : natural;
    G_BAUD   : natural
  );
  port (
    clk, rst : in  std_logic;
    in_valid : in  std_logic;                      -- byte offered (taken when in_ready = '1')
    in_data  : in  std_logic_vector(7 downto 0);
    in_ready : out std_logic;                      -- holding register empty
    txd      : out std_logic                       -- registered, idle high
  );
end entity;

architecture rtl of st_uart_tx is
  constant INC : unsigned(31 downto 0) := nco_inc(G_BAUD, 0, G_CLK_HZ);
  signal acc    : unsigned(31 downto 0) := (others => '0');
  signal tick   : std_logic := '0';
  signal hold   : std_logic_vector(7 downto 0) := (others => '0');
  signal hold_v : std_logic := '0';
  signal sh     : std_logic_vector(8 downto 0) := (others => '1');  -- stop & data
  signal cnt    : unsigned(3 downto 0) := (others => '0');          -- bits still to send after the current one
  signal line   : std_logic := '1';
begin
  in_ready <= not hold_v;
  txd      <= line;

  process (clk)
    variable s : unsigned(32 downto 0);
  begin
    if rising_edge(clk) then
      s    := ('0' & acc) + ('0' & INC);
      acc  <= s(31 downto 0);
      tick <= s(32);

      if in_valid = '1' and hold_v = '0' then
        hold   <= in_data;
        hold_v <= '1';
      end if;

      if tick = '1' then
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

      if rst = '1' then
        acc    <= (others => '0');
        tick   <= '0';
        hold_v <= '0';
        cnt    <= (others => '0');
        line   <= '1';
      end if;
    end if;
  end process;
end architecture;

library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use work.selftest_pkg.all;

entity st_uart_rx is
  generic (
    G_CLK_HZ : natural;
    G_BAUD   : natural
  );
  port (
    clk, rst : in  std_logic;
    rxd      : in  std_logic;                      -- asynchronous pin
    valid    : out std_logic;                      -- strobe: data received (stop bit OK)
    data     : out std_logic_vector(7 downto 0)
  );
end entity;

architecture rtl of st_uart_rx is
  constant INC : unsigned(31 downto 0) := nco_inc(G_BAUD, 0, G_CLK_HZ);
  signal sy   : std_logic_vector(2 downto 0) := (others => '1');
  signal busy : std_logic := '0';
  signal acc  : unsigned(31 downto 0) := (others => '0');
  signal bitn : unsigned(3 downto 0) := (others => '0');
  signal sh   : std_logic_vector(7 downto 0) := (others => '0');
  signal vld  : std_logic := '0';
begin
  valid <= vld;
  data  <= sh;

  process (clk)
    variable s : unsigned(32 downto 0);
  begin
    if rising_edge(clk) then
      sy  <= sy(1 downto 0) & rxd;
      vld <= '0';
      if busy = '0' then
        if sy(2) = '1' and sy(1) = '0' then      -- start edge: first carry half a bit later
          busy <= '1';
          acc  <= x"80000000";
          bitn <= (others => '0');
        end if;
      else
        s   := ('0' & acc) + ('0' & INC);
        acc <= s(31 downto 0);
        if s(32) = '1' then
          bitn <= bitn + 1;
          if bitn = 0 then
            if sy(1) = '1' then
              busy <= '0';                         -- glitch, not a start bit
            end if;
          elsif bitn <= 8 then
            sh <= sy(1) & sh(7 downto 1);
          else
            busy <= '0';
            vld  <= sy(1);                         -- framing error: byte dropped
          end if;
        end if;
      end if;
      if rst = '1' then
        busy <= '0';
        vld  <= '0';
      end if;
    end if;
  end process;
end architecture;
