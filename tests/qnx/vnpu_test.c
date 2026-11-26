/*
 * T-QNX-02 / T-QNX-03: open /dev/vnpu0 and run the T-OP-02 vector
 * through DCMD_VNPU_SUBMIT_OP. Prints TEST PASSED.
 */

#include <devctl.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#include "vnpu_h20_lite_hw_defs.h"
#include "vnpu_devctl.h"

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

int main(void)
{
    int fd;
    int error;
    uint32_t id = 0, result = 0;
    uint32_t desc_before = 0, desc_after = 0;
    uint32_t desc_len = 0, irq_status = 0;
    uint8_t one = 0x5a;
    uint8_t overlap[2] = { 1, 2 };
    uint64_t want;
    const int8_t a[4] = { 1, 2, 3, 4 };
    const int8_t b[4] = { 1, 1, 1, 1 };
    vnpu_caps_t caps;
    vnpu_submit_op_t op;

    setvbuf(stdout, NULL, _IOLBF, 0);
    setvbuf(stderr, NULL, _IOLBF, 0);

    fd = open("/dev/vnpu0", O_RDWR);
    if (fd < 0) {
        perror("open /dev/vnpu0");
        return 1;
    }
    printf("T-QNX-02: /dev/vnpu0 ready\n");

    if (rd32(fd, VNPU_H20_LITE_REG_DEV_ID_OFFSET, &id) != EOK ||
        id != VNPU_H20_LITE_REG_DEV_ID_DEF) {
        fprintf(stderr, "DEV_ID mismatch: 0x%08x\n", id);
        return 1;
    }

    want = VNPU_API_OP_MASK(VNPU_API_OP_NOP) |
           VNPU_API_OP_MASK(VNPU_API_OP_INT8_DOT) |
           VNPU_API_OP_MASK(VNPU_API_OP_RELU) |
           VNPU_API_OP_MASK(VNPU_API_OP_MATMUL_4X4);
    memset(&caps, 0, sizeof(caps));
    if (devctl(fd, DCMD_VNPU_QUERY_CAPS, &caps, sizeof(caps), NULL) != EOK ||
        caps.supported_ops != want) {
        fprintf(stderr, "h20 caps=0x%llx expected 0x%llx\n",
                (unsigned long long)caps.supported_ops,
                (unsigned long long)want);
        return 1;
    }
    if (rd32(fd, VNPU_H20_LITE_REG_DESC_OFF_OFFSET, &desc_before) != EOK) {
        fprintf(stderr, "pre-unsupported DESC_OFF read failed\n");
        return 1;
    }
    memset(&op, 0, sizeof(op));
    op.logical_op = 99u;
    op.src_a = 0x11111111u;
    op.dst = 0x22222222u;
    op.len = 0x33333333u;
    error = devctl(fd, DCMD_VNPU_SUBMIT_OP, &op, sizeof(op), NULL);
    if (error != ENOTSUP ||
        rd32(fd, VNPU_H20_LITE_REG_DESC_OFF_OFFSET, &desc_after) != EOK ||
        desc_after != desc_before) {
        fprintf(stderr, "unsupported op touched MMIO: error=%d desc=%08x/%08x\n",
                error, desc_before, desc_after);
        return 1;
    }
    printf("UNSUPPORTED ENOTSUP NO-MMIO PASS\n");

    if (sram_wr(fd, VNPU_H20_LITE_BAR2_RESERVED_OFFSET, &one, 1) == EOK ||
        sram_rd(fd, VNPU_H20_LITE_BAR2_RESERVED_OFFSET, &one, 1) == EOK ||
        sram_wr(fd, VNPU_H20_LITE_BAR2_RESERVED_OFFSET - 1u, overlap, 2) == EOK ||
        sram_wr(fd, VNPU_H20_LITE_BAR2_RESERVED_OFFSET - 1u, &one, 1) != EOK) {
        fprintf(stderr, "reserved SRAM window was visible to the client\n");
        return 1;
    }
    printf("H20 RESERVED REJECT PASS\n");

    if (sram_wr(fd, 0, a, 4) != EOK || sram_wr(fd, 16, b, 4) != EOK) {
        fprintf(stderr, "sram write failed: %s\n", strerror(errno));
        return 1;
    }

    memset(&op, 0, sizeof(op));
    op.logical_op = VNPU_API_OP_INT8_DOT;
    op.src_a = 0;
    op.src_b = 16;
    op.dst = 32;
    op.len = 4;
    if (devctl(fd, DCMD_VNPU_SUBMIT_OP, &op, sizeof(op), NULL) != EOK) {
        fprintf(stderr, "SUBMIT_OP failed: %s\n", strerror(errno));
        return 1;
    }
    if (op.status != VNPU_STATUS_DONE || (op.status & VNPU_STATUS_ERROR) != 0) {
        fprintf(stderr, "STATUS=0x%08x cycles=%u\n", op.status, op.cycles);
        return 1;
    }

    if (sram_rd(fd, 32, &result, 4) != EOK || result != 10u) {
        fprintf(stderr, "DST=%u expected 10\n", result);
        return 1;
    }
    if (rd32(fd, VNPU_H20_LITE_REG_DESC_OFF_OFFSET, &desc_after) != EOK ||
        rd32(fd, VNPU_H20_LITE_REG_DESC_LEN_OFFSET, &desc_len) != EOK ||
        rd32(fd, VNPU_H20_LITE_REG_IRQ_STATUS_OFFSET, &irq_status) != EOK ||
        desc_after != VNPU_H20_LITE_DESC_BAR2_OFFSET ||
        desc_len != VNPU_H20_LITE_DESC_SIZE ||
        irq_status != 0u) {
        fprintf(stderr, "descriptor/MSI state desc_off=0x%x desc_len=%u irq=0x%x\n",
                desc_after, desc_len, irq_status);
        return 1;
    }
    printf("H20 DESCRIPTOR MSI PASS desc_off=0x%x desc_len=%u irq_status=0x%x\n",
           desc_after, desc_len, irq_status);

    printf("SUBMIT_OP cycles=%u\n", op.cycles);
    printf("TEST PASSED\n");
    close(fd);
    return 0;
}
