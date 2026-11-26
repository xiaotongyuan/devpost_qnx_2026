/* Handwritten behavioral model for VNPU_TINY_MLP (MMIO registers + sync poll).
 *
 * Uses only the plain-C hook ABI from vnpu_tiny_mlp_hw_defs.h.
 * BAR2 SRAM is accessed strictly through vnpu_tiny_mlp_bar2_span().
 */

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "vnpu_tiny_mlp_hw_defs.h"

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

static void tiny_mlp_on_reg_cmd_write(vnpu_tiny_mlp_dev_t *dev, uint32_t val)
{
    vnpu_tiny_mlp_bar2_span_t bar2;
    uint64_t bar2_size;
    uint32_t op;
    uint32_t n;
    uint32_t a;
    uint32_t b;
    uint32_t d;

    if (!(val & VNPU_TINY_MLP_CTRL_START_BITMASK)) {
        return;
    }

    vnpu_tiny_mlp_bar0_write(dev, VNPU_TINY_MLP_REG_STATE_OFFSET,
                             VNPU_TINY_MLP_STAT_BUSY_BITMASK);

    op = vnpu_tiny_mlp_bar0_read(dev, VNPU_TINY_MLP_REG_OPCODE_OFFSET);
    n = vnpu_tiny_mlp_bar0_read(dev, VNPU_TINY_MLP_REG_LEN_OFFSET);
    a = vnpu_tiny_mlp_bar0_read(dev, VNPU_TINY_MLP_REG_IN_A_OFFSET);
    b = vnpu_tiny_mlp_bar0_read(dev, VNPU_TINY_MLP_REG_IN_B_OFFSET);
    d = vnpu_tiny_mlp_bar0_read(dev, VNPU_TINY_MLP_REG_OUT_OFFSET);

    if (op == VNPU_TINY_MLP_OP_NOP) {
        vnpu_tiny_mlp_finish(dev, false, 1);
        return;
    }

    bar2 = vnpu_tiny_mlp_bar2_span(dev);
    bar2_size = (uint64_t)bar2.size;
    if (!bar2.data) {
        vnpu_tiny_mlp_finish(dev, true, 1);
        return;
    }

    if (op == VNPU_TINY_MLP_OP_INT8_DOT_PRODUCT) {
        if (range_oob(a, n, bar2_size) ||
            range_oob(b, n, bar2_size) ||
            range_oob(d, 4, bar2_size) ||
            ranges_overlap(a, n, b, n) ||
            ranges_overlap(a, n, d, 4) ||
            ranges_overlap(b, n, d, 4)) {
            vnpu_tiny_mlp_finish(dev, true, 1);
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
        vnpu_tiny_mlp_finish(dev, false, n == 0 ? 1 : n);
        return;
    }

    if (op == VNPU_TINY_MLP_OP_RELU) {
        if (range_oob(a, n, bar2_size) ||
            range_oob(d, n, bar2_size) ||
            ranges_overlap(a, n, d, n)) {
            vnpu_tiny_mlp_finish(dev, true, 1);
            return;
        }
        for (uint32_t i = 0; i < n; i++) {
            int8_t v = (int8_t)bar2.data[a + i];
            bar2.data[d + i] = (uint8_t)(v < 0 ? 0 : v);
        }
        vnpu_tiny_mlp_finish(dev, false, n == 0 ? 1 : n);
        return;
    }

    if (op == VNPU_TINY_MLP_OP_MATMUL_4X4) {
        if (range_oob(a, 16, bar2_size) ||
            range_oob(b, 16, bar2_size) ||
            range_oob(d, 16, bar2_size) ||
            ranges_overlap(a, 16, b, 16) ||
            ranges_overlap(a, 16, d, 16) ||
            ranges_overlap(b, 16, d, 16)) {
            vnpu_tiny_mlp_finish(dev, true, 1);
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
        vnpu_tiny_mlp_finish(dev, false, 16);
        return;
    }

    vnpu_tiny_mlp_finish(dev, true, 1);
}

static const vnpu_tiny_mlp_model_ops_t vnpu_tiny_mlp_model_ops = {
    .on_reg_cmd_write = tiny_mlp_on_reg_cmd_write,
};

static void __attribute__((constructor)) vnpu_tiny_mlp_model_init(void)
{
    vnpu_tiny_mlp_register_model(&vnpu_tiny_mlp_model_ops);
}
