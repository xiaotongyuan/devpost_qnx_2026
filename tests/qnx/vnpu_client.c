/* Generic public demo client. One binary, two device nodes, libvnpu calls only. */
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "libvnpu.h"

static int fail_submit(const char *name, int error, const vnpu_submit_op_t *op)
{
    fprintf(stderr, "%s failed: %s status=0x%x\n",
            name, strerror(error), op->status);
    return -1;
}

static int run_op(vnpu_dev_t *dev, uint32_t logical, uint32_t src_a, uint32_t src_b,
                  uint32_t dst, uint32_t len, const char *name)
{
    vnpu_submit_op_t op;
    int error;

    memset(&op, 0, sizeof(op));
    op.logical_op = logical;
    op.src_a = src_a;
    op.src_b = src_b;
    op.dst = dst;
    op.len = len;
    error = vnpu_submit(dev, &op);
    if (error != EOK || op.status != VNPU_STATUS_DONE ||
        (op.status & VNPU_STATUS_ERROR) != 0) {
        return fail_submit(name, error, &op);
    }
    return 0;
}

int main(int argc, char **argv)
{
    const int8_t dot_a[4] = { 1, 2, 3, 4 };
    const int8_t dot_b[4] = { 1, 1, 1, 1 };
    const uint8_t relu_in[4] = { 0xFF, 0x00, 0x02, 0xFD };
    const int8_t mat_a[16] = {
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
    uint8_t relu_out[4];
    int8_t mat_out[16];
    vnpu_caps_t caps;
    vnpu_dev_t *dev = NULL;
    uint32_t result = 0;
    uint64_t need;
    int error;

    if (argc != 2) {
        fprintf(stderr, "usage: %s /dev/vnpu-node\n", argv[0]);
        return 2;
    }
    setvbuf(stdout, NULL, _IOLBF, 0);
    error = vnpu_open(argv[1], &dev);
    if (error != EOK) {
        fprintf(stderr, "%s: %s\n", argv[1], strerror(error));
        return 1;
    }

    need = VNPU_API_OP_MASK(VNPU_API_OP_NOP) |
           VNPU_API_OP_MASK(VNPU_API_OP_INT8_DOT) |
           VNPU_API_OP_MASK(VNPU_API_OP_RELU) |
           VNPU_API_OP_MASK(VNPU_API_OP_MATMUL_4X4);
    memset(&caps, 0, sizeof(caps));
    error = vnpu_query_caps(dev, &caps);
    if (error != EOK || caps.api_version != VNPU_API_VERSION ||
        caps.supported_ops != need) {
        fprintf(stderr, "QUERY_CAPS failed/incompatible: %s caps=0x%llx\n",
                strerror(error), (unsigned long long)caps.supported_ops);
        vnpu_close(dev);
        return 1;
    }

    if (run_op(dev, VNPU_API_OP_NOP, 0, 0, 0, 0, "NOP") != 0) {
        vnpu_close(dev);
        return 1;
    }
    if (vnpu_sram_write(dev, 0, dot_a, sizeof(dot_a)) != EOK ||
        vnpu_sram_write(dev, 16, dot_b, sizeof(dot_b)) != EOK) {
        fprintf(stderr, "SRAM staging failed\n");
        vnpu_close(dev);
        return 1;
    }
    if (run_op(dev, VNPU_API_OP_INT8_DOT, 0, 16, 32, 4, "INT8_DOT") != 0 ||
        vnpu_sram_read(dev, 32, &result, sizeof(result)) != EOK ||
        result != 10u) {
        fprintf(stderr, "logical DOT result=%u\n", result);
        vnpu_close(dev);
        return 1;
    }
    if (vnpu_sram_write(dev, 64, relu_in, sizeof(relu_in)) != EOK ||
        run_op(dev, VNPU_API_OP_RELU, 64, 0, 80, 4, "RELU") != 0 ||
        vnpu_sram_read(dev, 80, relu_out, sizeof(relu_out)) != EOK ||
        relu_out[0] != 0 || relu_out[1] != 0 ||
        relu_out[2] != 2 || relu_out[3] != 0) {
        fprintf(stderr, "logical RELU mismatch\n");
        vnpu_close(dev);
        return 1;
    }
    if (vnpu_sram_write(dev, 128, mat_a, sizeof(mat_a)) != EOK ||
        vnpu_sram_write(dev, 160, mat_b, sizeof(mat_b)) != EOK ||
        run_op(dev, VNPU_API_OP_MATMUL_4X4, 128, 160, 192, 16, "MATMUL_4X4") != 0 ||
        vnpu_sram_read(dev, 192, mat_out, sizeof(mat_out)) != EOK ||
        memcmp(mat_out, mat_b, sizeof(mat_b)) != 0) {
        fprintf(stderr, "logical MATMUL mismatch\n");
        vnpu_close(dev);
        return 1;
    }

    printf("task node=%s NOP\n", argv[1]);
    printf("task node=%s INT8_DOT [1,2,3,4] dot [1,1,1,1] = %u\n", argv[1], result);
    printf("task node=%s RELU [ff,00,02,fd] -> [%02x,%02x,%02x,%02x]\n",
           argv[1], relu_out[0], relu_out[1], relu_out[2], relu_out[3]);
    printf("task node=%s MATMUL_4X4 identity * [1..16] = [1..16]\n", argv[1]);
    printf("VNPU CLIENT PASS node=%s ops=NOP,INT8_DOT,RELU,MATMUL_4X4 caps=0x%llx "
           "contract=%s status=0x1\n",
           argv[1], (unsigned long long)caps.supported_ops, caps.contract_id);
    vnpu_close(dev);
    return 0;
}
