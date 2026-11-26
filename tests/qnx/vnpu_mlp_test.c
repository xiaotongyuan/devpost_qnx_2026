/*
 * T-QNX-04..06: open /dev/vnpu_mlp0 and run SUBMIT_OP on tiny_mlp
 * (shuffled offsets, START at bit 4, INT8_DOT 0x10, RELU 0x20).
 */

#include <devctl.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#include "vnpu_tiny_mlp_hw_defs.h"
#include "tiny_mlp_devctl.h"

static int rd32(int fd, uint32_t off, uint32_t *val)
{
    vnpu_mmio32_t m = { .off = off, .val = 0 };
    int e = devctl(fd, DCMD_VNPU_READ32, &m, sizeof(m), NULL);
    if (e != EOK) {
        return e;
    }
    *val = m.val;
    return EOK;
}

static int wr32(int fd, uint32_t off, uint32_t val)
{
    vnpu_mmio32_t m = { .off = off, .val = val };
    return devctl(fd, DCMD_VNPU_WRITE32, &m, sizeof(m), NULL);
}

static int sram_wr(int fd, uint32_t off, const void *buf, uint32_t len)
{
    vnpu_sram_t s;
    if (len > sizeof(s.data)) {
        return EINVAL;
    }
    memset(&s, 0, sizeof(s));
    s.off = off;
    s.len = len;
    memcpy(s.data, buf, len);
    return devctl(fd, DCMD_VNPU_SRAM_WR, &s, sizeof(s), NULL);
}

static int sram_rd(int fd, uint32_t off, void *buf, uint32_t len)
{
    vnpu_sram_t s;
    int e;
    if (len > sizeof(s.data)) {
        return EINVAL;
    }
    memset(&s, 0, sizeof(s));
    s.off = off;
    s.len = len;
    e = devctl(fd, DCMD_VNPU_SRAM_RD, &s, sizeof(s), NULL);
    if (e != EOK) {
        return e;
    }
    memcpy(buf, s.data, len);
    return EOK;
}

static int submit(int fd, uint32_t logical_op, uint32_t a, uint32_t b,
                  uint32_t d, uint32_t n, vnpu_submit_op_t *out)
{
    memset(out, 0, sizeof(*out));
    out->logical_op = logical_op;
    out->src_a = a;
    out->src_b = b;
    out->dst = d;
    out->len = n;
    return devctl(fd, DCMD_VNPU_SUBMIT_OP, out, sizeof(*out), NULL);
}

int main(void)
{
    int fd;
    uint32_t magic = 0, scratch = 0, result = 0;
    uint32_t dot_cycles = 0;
    const int8_t a[4] = { 1, 2, 3, 4 };
    const int8_t b[4] = { 1, 1, 1, 1 };
    const uint8_t relu_in[4] = { 0xFF, 0x00, 0x02, 0xFD };
    uint8_t relu_out[4];
    vnpu_submit_op_t op;

    setvbuf(stdout, NULL, _IOLBF, 0);
    setvbuf(stderr, NULL, _IOLBF, 0);

    fd = open("/dev/vnpu_mlp0", O_RDWR);
    if (fd < 0) {
        perror("open /dev/vnpu_mlp0");
        return 1;
    }
    printf("T-QNX-05: /dev/vnpu_mlp0 ready\n");

    if (rd32(fd, VNPU_TINY_MLP_REG_MAGIC_OFFSET, &magic) != EOK ||
        magic != VNPU_TINY_MLP_REG_MAGIC_DEF) {
        fprintf(stderr, "MAGIC mismatch: 0x%08x\n", magic);
        return 1;
    }

    if (wr32(fd, VNPU_TINY_MLP_REG_SCRATCH0_OFFSET, 0x11223344) != EOK ||
        rd32(fd, VNPU_TINY_MLP_REG_SCRATCH0_OFFSET, &scratch) != EOK ||
        scratch != 0x11223344u) {
        fprintf(stderr, "gp_rw scratch failed: 0x%08x\n", scratch);
        return 1;
    }

    if (sram_wr(fd, 0, a, 4) != EOK || sram_wr(fd, 16, b, 4) != EOK) {
        fprintf(stderr, "sram write failed: %s\n", strerror(errno));
        return 1;
    }
    if (submit(fd, VNPU_API_OP_INT8_DOT, 0, 16, 32, 4, &op) != EOK ||
        op.status != VNPU_STATUS_DONE || (op.status & VNPU_STATUS_ERROR) != 0) {
        fprintf(stderr, "DOT STATUS=0x%08x\n", op.status);
        return 1;
    }
    if (sram_rd(fd, 32, &result, 4) != EOK || result != 10u) {
        fprintf(stderr, "DOT DST=%u expected 10\n", result);
        return 1;
    }
    dot_cycles = op.cycles;

    if (sram_wr(fd, 64, relu_in, 4) != EOK) {
        fprintf(stderr, "relu sram write failed\n");
        return 1;
    }
    if (submit(fd, VNPU_API_OP_RELU, 64, 0, 80, 4, &op) != EOK ||
        op.status != VNPU_STATUS_DONE || (op.status & VNPU_STATUS_ERROR) != 0) {
        fprintf(stderr, "RELU STATUS=0x%08x\n", op.status);
        return 1;
    }
    if (sram_rd(fd, 80, relu_out, 4) != EOK ||
        relu_out[0] != 0 || relu_out[1] != 0 ||
        relu_out[2] != 2 || relu_out[3] != 0) {
        fprintf(stderr, "RELU out %02x %02x %02x %02x\n",
                relu_out[0], relu_out[1], relu_out[2], relu_out[3]);
        return 1;
    }

    if (submit(fd, VNPU_API_OP_NOP, 0, 0, 0, 0, &op) != EOK ||
        op.status != VNPU_STATUS_DONE || (op.status & VNPU_STATUS_ERROR) != 0) {
        fprintf(stderr, "NOP STATUS=0x%08x\n", op.status);
        return 1;
    }
    {
        const int8_t ident[16] = {
            1, 0, 0, 0,
            0, 1, 0, 0,
            0, 0, 1, 0,
            0, 0, 0, 1
        };
        const int8_t mat_b[16] = {
            1, 2, 3, 4,
            5, 6, 7, 8,
            9, 10, 11, 12,
            13, 14, 15, 16
        };
        int8_t mat_out[16];
        if (sram_wr(fd, 128, ident, 16) != EOK ||
            sram_wr(fd, 160, mat_b, 16) != EOK ||
            submit(fd, VNPU_API_OP_MATMUL_4X4, 128, 160, 192, 16, &op) != EOK ||
            op.status != VNPU_STATUS_DONE ||
            (op.status & VNPU_STATUS_ERROR) != 0 ||
            sram_rd(fd, 192, mat_out, 16) != EOK ||
            memcmp(mat_out, mat_b, 16) != 0) {
            fprintf(stderr, "MATMUL STATUS=0x%08x\n", op.status);
            return 1;
        }
    }

    printf("SUBMIT_OP DOT cycles=%u RELU cycles=%u\n", dot_cycles, op.cycles);
    printf("TINY POLL PASS\n");
    printf("MLP TEST PASSED\n");
    close(fd);
    return 0;
}
