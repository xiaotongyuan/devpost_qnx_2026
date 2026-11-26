/* Shared QNX backend ABI. Chip numbers live in the generated descriptor. */
#ifndef VNPU_BACKEND_H
#define VNPU_BACKEND_H

#include <stddef.h>
#include <stdint.h>

#include "vnpu_api.h"

/* Values are ABI. Append only; never renumber. */
typedef enum {
    VNPU_STEP_WRITE_ARG = 1,
    VNPU_STEP_WRITE_IMM = 2,
    VNPU_STEP_WRITE_HW_OP = 3,
    VNPU_STEP_SET_BITS = 4,
    VNPU_STEP_CLEAR_BITS = 5,
    VNPU_STEP_POLL_ANY = 6,
    VNPU_STEP_POLL_ALL = 7,
    VNPU_STEP_READ_RESULT = 8,
    VNPU_STEP_END = 9,
    VNPU_STEP_READ_EXPECT = 10,
    /* Fill the descriptor at descriptor.bar2_offset (imm_or_opcode: hw opcode,
     * bit_mask: flags, operands from the submit args), then write
     * descriptor.bar2_offset to descriptor.offset_reg and VNPU_DESC_SIZE to
     * descriptor.length_reg. reg_offset always equals descriptor.offset_reg. */
    VNPU_STEP_WRITE_DESCRIPTOR = 11,
    /* reg_offset: irq_status (RW1C), bit_mask: bits to wait for and ack,
     * max_iterations: timeout in milliseconds. */
    VNPU_STEP_WAIT_IRQ = 12
} vnpu_step_op_t;

typedef enum {
    VNPU_ARG_SRC_A = 0,
    VNPU_ARG_SRC_B = 1,
    VNPU_ARG_DST = 2,
    VNPU_ARG_LEN = 3
} vnpu_arg_id_t;

typedef enum {
    VNPU_RESULT_STATUS = 0,
    VNPU_RESULT_CYCLES = 1
} vnpu_result_id_t;

/* Zero values are the schema 2.0 behavior, so older descriptors need no change. */
typedef enum {
    VNPU_SUBMISSION_MMIO_REGISTERS = 0,
    VNPU_SUBMISSION_BAR2_DESCRIPTOR = 1
} vnpu_submission_t;

typedef enum {
    VNPU_COMPLETION_POLL = 0,
    VNPU_COMPLETION_MSI = 1
} vnpu_completion_t;

/* Fixed 32-byte little-endian BAR2 descriptor. */
#define VNPU_DESC_SIZE          32u
#define VNPU_DESC_OFF_MAGIC     0u
#define VNPU_DESC_OFF_VERSION   4u
#define VNPU_DESC_OFF_SIZE      6u
#define VNPU_DESC_OFF_OPCODE    8u
#define VNPU_DESC_OFF_SRC_A     12u
#define VNPU_DESC_OFF_SRC_B     16u
#define VNPU_DESC_OFF_DST       20u
#define VNPU_DESC_OFF_LEN       24u
#define VNPU_DESC_OFF_FLAGS     28u
#define VNPU_BAR2_RESERVED_SIZE 4096u

typedef struct {
    uint32_t magic;
    uint16_t version;
    uint16_t size;
    uint32_t opcode;
    uint32_t src_a;
    uint32_t src_b;
    uint32_t dst;
    uint32_t len;
    uint32_t flags;
} vnpu_hw_descriptor_t;

_Static_assert(sizeof(vnpu_hw_descriptor_t) == VNPU_DESC_SIZE,
               "descriptor wire size");
_Static_assert(offsetof(vnpu_hw_descriptor_t, flags) == VNPU_DESC_OFF_FLAGS,
               "descriptor wire layout");

/* offset_reg/length_reg are BAR0 offsets of the desc_offset/desc_length roles. */
typedef struct {
    uint32_t magic;
    uint16_t version;
    uint16_t size;
    uint32_t bar2_offset;
    uint32_t offset_reg;
    uint32_t length_reg;
} vnpu_descriptor_layout_t;

typedef struct {
    uint32_t vector_count;
    uint32_t status_offset;
    uint32_t done_mask;
    uint32_t err_mask;
} vnpu_irq_info_t;

/* Resolved recipe step. Symbols have already become offsets, masks, and opcodes. */
typedef struct {
    uint16_t op;
    uint16_t aux;
    uint32_t reg_offset;
    uint32_t imm_or_opcode;
    uint32_t bit_mask;
    uint32_t max_iterations;
} vnpu_step_t;

typedef struct {
    uint32_t logical_op;
    uint32_t hw_opcode;
    uint32_t step_count;
    const vnpu_step_t *steps;
} vnpu_op_recipe_t;

typedef struct {
    const char *log_name;
    const char *device_node;
    uint16_t vendor_id;
    uint16_t device_id;
    uint32_t bar0_min;
    const char *backend_id;
    const vnpu_step_t *probe_steps;
    uint32_t probe_count;
    const vnpu_step_t *init_steps;
    uint32_t init_count;
    const vnpu_step_t *reset_steps;
    uint32_t reset_count;
    const vnpu_step_t *shutdown_steps;
    uint32_t shutdown_count;
    const vnpu_op_recipe_t *ops;
    uint32_t op_count;
    vnpu_submission_t submission;
    vnpu_descriptor_layout_t descriptor;
    /* Client SRAM access must not overlap [offset, offset + size). */
    uint32_t bar2_reserved_offset;
    uint32_t bar2_reserved_size;
    vnpu_completion_t completion;
    vnpu_irq_info_t irq;
} vnpu_backend_t;

extern const vnpu_backend_t vnpu_backend;

#endif
