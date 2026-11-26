/* Handwritten behavioral model for VNPU_H20_LITE (BAR2 descriptor + async MSI).
 *
 * Uses only the plain-C hook ABI from vnpu_h20_lite_hw_defs.h.
 * BAR2 SRAM is accessed strictly through vnpu_h20_lite_bar2_span().
 */

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "vnpu_h20_lite_hw_defs.h"

typedef struct {
    bool pending_desc_err;
    uint8_t pending_desc[VNPU_H20_LITE_DESC_SIZE];
} VnpuH20LiteModelState;

static VnpuH20LiteModelState *h20_model_state(vnpu_h20_lite_dev_t *dev)
{
    VnpuH20LiteModelState *ms = vnpu_h20_lite_get_model_data(dev);
    if (!ms) {
        ms = calloc(1, sizeof(*ms));
        if (ms) {
            vnpu_h20_lite_set_model_data(dev, ms);
        }
    }
    return ms;
}

static uint16_t read_u16_le(const uint8_t *p)
{
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

static uint32_t read_u32_le(const uint8_t *p)
{
    return (uint32_t)p[0] |
           ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) |
           ((uint32_t)p[3] << 24);
}

static bool ranges_overlap(uint64_t a, uint64_t alen,
                           uint64_t b, uint64_t blen)
{
    if (alen == 0 || blen == 0) {
        return false;
    }
    return a < b + blen && b < a + alen;
}

static bool range_oob(uint64_t off, uint64_t len, uint64_t limit)
{
    if (len == 0) {
        return false;
    }
    return off >= limit || len > limit - off;
}

static void h20_on_realize(vnpu_h20_lite_dev_t *dev)
{
    (void)h20_model_state(dev);
}

static void h20_on_exit(vnpu_h20_lite_dev_t *dev)
{
    VnpuH20LiteModelState *ms = vnpu_h20_lite_get_model_data(dev);
    free(ms);
    vnpu_h20_lite_set_model_data(dev, NULL);
}

static void h20_on_reset(vnpu_h20_lite_dev_t *dev, bool hard_reset)
{
    VnpuH20LiteModelState *ms = vnpu_h20_lite_get_model_data(dev);
    (void)hard_reset;
    if (ms) {
        ms->pending_desc_err = false;
        memset(ms->pending_desc, 0, sizeof(ms->pending_desc));
    }
}

static void h20_on_reg_ctrl_write(vnpu_h20_lite_dev_t *dev, uint32_t val)
{
    VnpuH20LiteModelState *ms;
    vnpu_h20_lite_bar2_span_t bar2;
    uint64_t desc_off;
    uint64_t desc_len;

    if (!(val & VNPU_H20_LITE_CTRL_START_BITMASK)) {
        return;
    }

    ms = h20_model_state(dev);
    if (!ms) {
        vnpu_h20_lite_finish(dev, true, 1);
        return;
    }

    bar2 = vnpu_h20_lite_bar2_span(dev);
    desc_off = vnpu_h20_lite_bar0_read(dev, VNPU_H20_LITE_REG_DESC_OFF_OFFSET);
    desc_len = vnpu_h20_lite_bar0_read(dev, VNPU_H20_LITE_REG_DESC_LEN_OFFSET);

    if (!bar2.data ||
        bar2.size < VNPU_H20_LITE_DESC_SIZE ||
        desc_len != VNPU_H20_LITE_DESC_SIZE ||
        desc_off < VNPU_H20_LITE_BAR2_RESERVED_OFFSET ||
        desc_off > bar2.size - VNPU_H20_LITE_DESC_SIZE) {
        ms->pending_desc_err = true;
        memset(ms->pending_desc, 0, sizeof(ms->pending_desc));
    } else {
        ms->pending_desc_err = false;
        memcpy(ms->pending_desc, bar2.data + desc_off, VNPU_H20_LITE_DESC_SIZE);
    }

    vnpu_h20_lite_schedule_complete(dev);
}

static void h20_on_complete(vnpu_h20_lite_dev_t *dev)
{
    VnpuH20LiteModelState *ms = vnpu_h20_lite_get_model_data(dev);
    vnpu_h20_lite_bar2_span_t bar2 = vnpu_h20_lite_bar2_span(dev);
    uint64_t sram_limit;
    uint32_t magic;
    uint16_t version;
    uint16_t desc_size;
    uint32_t op;
    uint32_t n;
    uint32_t a;
    uint32_t b;
    uint32_t d;

    if (!ms || ms->pending_desc_err) {
        vnpu_h20_lite_finish(dev, true, 1);
        return;
    }

    magic = read_u32_le(ms->pending_desc + VNPU_H20_LITE_DESC_OFF_MAGIC);
    version = read_u16_le(ms->pending_desc + VNPU_H20_LITE_DESC_OFF_VERSION);
    desc_size = read_u16_le(ms->pending_desc + VNPU_H20_LITE_DESC_OFF_SIZE);
    if (magic != VNPU_H20_LITE_DESC_MAGIC ||
        version != VNPU_H20_LITE_DESC_VERSION ||
        desc_size != VNPU_H20_LITE_DESC_SIZE) {
        vnpu_h20_lite_finish(dev, true, 1);
        return;
    }

    op = read_u32_le(ms->pending_desc + VNPU_H20_LITE_DESC_OFF_OPCODE);
    n = read_u32_le(ms->pending_desc + VNPU_H20_LITE_DESC_OFF_LEN);
    a = read_u32_le(ms->pending_desc + VNPU_H20_LITE_DESC_OFF_SRC_A);
    b = read_u32_le(ms->pending_desc + VNPU_H20_LITE_DESC_OFF_SRC_B);
    d = read_u32_le(ms->pending_desc + VNPU_H20_LITE_DESC_OFF_DST);

    if (op == VNPU_H20_LITE_OP_NOP) {
        vnpu_h20_lite_finish(dev, false, 1);
        return;
    }

    if (!bar2.data) {
        vnpu_h20_lite_finish(dev, true, 1);
        return;
    }
    sram_limit = bar2.size < VNPU_H20_LITE_BAR2_RESERVED_OFFSET
                     ? (uint64_t)bar2.size
                     : (uint64_t)VNPU_H20_LITE_BAR2_RESERVED_OFFSET;

    if (op == VNPU_H20_LITE_OP_INT8_DOT_PRODUCT) {
        if (range_oob(a, n, sram_limit) ||
            range_oob(b, n, sram_limit) ||
            range_oob(d, 4, sram_limit) ||
            ranges_overlap(a, n, b, n) ||
            ranges_overlap(a, n, d, 4) ||
            ranges_overlap(b, n, d, 4)) {
            vnpu_h20_lite_finish(dev, true, 1);
            return;
        }
        {
            /* uint32 wrap is defined. int8 products are converted before the add
             * so a negative accumulator does not signed-overflow. */
            uint32_t acc = 0;
            for (uint32_t i = 0; i < n; i++) {
                int32_t product = (int32_t)(int8_t)bar2.data[a + i] *
                                  (int32_t)(int8_t)bar2.data[b + i];
                acc += (uint32_t)product;
            }
            bar2.data[d + 0] = (uint8_t)(acc & 0xff);
            bar2.data[d + 1] = (uint8_t)((acc >> 8) & 0xff);
            bar2.data[d + 2] = (uint8_t)((acc >> 16) & 0xff);
            bar2.data[d + 3] = (uint8_t)((acc >> 24) & 0xff);
        }
        vnpu_h20_lite_finish(dev, false, n == 0 ? 1 : n);
        return;
    }

    if (op == VNPU_H20_LITE_OP_RELU) {
        if (range_oob(a, n, sram_limit) ||
            range_oob(d, n, sram_limit) ||
            ranges_overlap(a, n, d, n)) {
            vnpu_h20_lite_finish(dev, true, 1);
            return;
        }
        for (uint32_t i = 0; i < n; i++) {
            int8_t v = (int8_t)bar2.data[a + i];
            bar2.data[d + i] = (uint8_t)(v < 0 ? 0 : v);
        }
        vnpu_h20_lite_finish(dev, false, n == 0 ? 1 : n);
        return;
    }

    if (op == VNPU_H20_LITE_OP_MATMUL_4X4) {
        if (range_oob(a, 16, sram_limit) ||
            range_oob(b, 16, sram_limit) ||
            range_oob(d, 16, sram_limit) ||
            ranges_overlap(a, 16, b, 16) ||
            ranges_overlap(a, 16, d, 16) ||
            ranges_overlap(b, 16, d, 16)) {
            vnpu_h20_lite_finish(dev, true, 1);
            return;
        }
        {
            int8_t A[16], Bmat[16];
            int i, j, k;
            for (i = 0; i < 16; i++) {
                A[i] = (int8_t)bar2.data[a + i];
                Bmat[i] = (int8_t)bar2.data[b + i];
            }
            for (i = 0; i < 4; i++) {
                for (j = 0; j < 4; j++) {
                    int32_t acc = 0;
                    for (k = 0; k < 4; k++) {
                        acc += (int32_t)A[i * 4 + k] * (int32_t)Bmat[k * 4 + j];
                    }
                    bar2.data[d + i * 4 + j] = (uint8_t)(int8_t)acc;
                }
            }
        }
        vnpu_h20_lite_finish(dev, false, 16);
        return;
    }

    vnpu_h20_lite_finish(dev, true, 1);
}

static const vnpu_h20_lite_model_ops_t vnpu_h20_lite_model_ops = {
    .on_realize = h20_on_realize,
    .on_exit = h20_on_exit,
    .on_reset = h20_on_reset,
    .on_complete = h20_on_complete,
    .on_reg_ctrl_write = h20_on_reg_ctrl_write,
};

static void __attribute__((constructor)) vnpu_h20_lite_model_init(void)
{
    vnpu_h20_lite_register_model(&vnpu_h20_lite_model_ops);
}
