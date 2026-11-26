/* Stable chip-independent QNX-vNPU application ABI. */
#ifndef VNPU_API_H
#define VNPU_API_H

#include <stdint.h>

#define VNPU_API_VERSION 1u
#define VNPU_CONTRACT_ID_HEX_LEN 64u

typedef enum {
    VNPU_API_OP_NOP = 0,
    VNPU_API_OP_INT8_DOT = 1,
    VNPU_API_OP_RELU = 2,
    VNPU_API_OP_MATMUL_4X4 = 3
} vnpu_api_op_t;

#define VNPU_API_OP_MASK(op) (UINT64_C(1) << (op))

/* Chip-independent submit status. These are not hardware STAT_* masks. */
#define VNPU_STATUS_DONE  0x1u
#define VNPU_STATUS_ERROR 0x2u

typedef struct {
    uint32_t api_version;
    uint32_t reserved;
    uint64_t supported_ops;
    /* Combined backend id: hardware contract plus recipe profile. */
    char contract_id[VNPU_CONTRACT_ID_HEX_LEN + 1u];
} vnpu_caps_t;

typedef struct {
    uint32_t logical_op;
    uint32_t src_a;
    uint32_t src_b;
    uint32_t dst;
    uint32_t len;
    uint32_t status;
    uint32_t cycles;
} vnpu_submit_op_t;

/* One devctl SRAM payload. libvnpu rejects larger staging requests. */
#define VNPU_SRAM_CHUNK 256u

/* Diagnostic message layouts. Command numbers live in vnpu_dcmd.h. */
typedef struct {
    uint32_t off;
    uint32_t val;
} vnpu_mmio32_t;

typedef struct {
    uint32_t off;
    uint32_t len;
    uint8_t data[VNPU_SRAM_CHUNK];
} vnpu_sram_t;

#endif
