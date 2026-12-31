/* fpga_fir_scan and the checksums against model/golden/eq_fir.json; run by esp32/test/test_fir_scan.py.
 * Reads little-endian words from stdin, prints: words crc crc_f0 crc_f1 sum_a sum_b problem */
#include <stdio.h>

#include "fpga_proto.h"

int main(void)
{
    fpga_fir_scan_t s;
    uint8_t b[4];
    fpga_fir_scan_init(&s);
    while (fread(b, 1, 4, stdin) == 4) {
        const uint32_t w = (uint32_t)b[0] | (uint32_t)b[1] << 8 | (uint32_t)b[2] << 16 | (uint32_t)b[3] << 24;
        fpga_fir_scan_add(&s, &w, 1);
    }
    const char *p = fpga_fir_scan_problem(&s);
    uint32_t v = 0;
    const int hex = fpga_crc_from_hex("0123abCD", &v) && v == 0x0123ABCD && !fpga_crc_from_hex("0123abc", &v) &&
                    !fpga_crc_from_hex("0123abcde", &v) && !fpga_crc_from_hex("-123abcd", &v) && !fpga_crc_from_hex("", &v);
    printf("%u %08x %08x %08x %u %u %d %s\n", (unsigned)s.words, (unsigned)s.crc, (unsigned)s.bank_crc[0],
           (unsigned)s.bank_crc[1], (unsigned)s.sum[0], (unsigned)s.sum[1], hex, p ? p : "ok");
    return 0;
}
