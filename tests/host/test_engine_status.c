/* Host checks: status normalization, descriptor encoding, IRQ continuation. */
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "vnpu_engine.h"

static uint32_t regs[64];
static uint8_t sram[512];
static int bar0_writes;
static int failures;

const vnpu_backend_t vnpu_backend = {
    .log_name = "host",
    .descriptor = {
        .magic = 0x56444553u,
        .version = 1u,
        .size = 32u,
        .bar2_offset = 0x100u,
        .offset_reg = 0x28u,
        .length_reg = 0x30u,
    },
    .bar2_reserved_offset = 0x100u,
    .bar2_reserved_size = 0x1000u,
};

uint32_t vnpu_bar0_read32(uint32_t offset)
{
    return regs[offset / 4u];
}

void vnpu_bar0_write32(uint32_t offset, uint32_t value)
{
    regs[offset / 4u] = value;
    bar0_writes++;
}

int vnpu_bar2_write8(uint32_t offset, uint8_t value)
{
    if (offset >= sizeof(sram)) {
        return EFAULT;
    }
    if (bar0_writes != 0) {
        fprintf(stderr, "FAIL descriptor byte after BAR0 MMIO\n");
        failures = 1;
    }
    sram[offset] = value;
    return EOK;
}

#define CHECK(cond) do { \
    if (!(cond)) { \
        fprintf(stderr, "FAIL %s:%d %s\n", __FILE__, __LINE__, #cond); \
        failures = 1; \
    } \
} while (0)

static uint32_t le32_at(uint32_t offset)
{
    return (uint32_t)sram[offset] |
           ((uint32_t)sram[offset + 1u] << 8) |
           ((uint32_t)sram[offset + 2u] << 16) |
           ((uint32_t)sram[offset + 3u] << 24);
}

static void read_status(uint32_t raw, uint32_t done_mask, uint32_t err_mask,
                        uint32_t expect)
{
    vnpu_submit_op_t op;
    vnpu_step_t steps[2];

    memset(&op, 0, sizeof(op));
    memset(regs, 0, sizeof(regs));
    memset(steps, 0, sizeof(steps));
    regs[0x0Cu / 4u] = raw;
    steps[0].op = VNPU_STEP_READ_RESULT;
    steps[0].aux = VNPU_RESULT_STATUS;
    steps[0].reg_offset = 0x0Cu;
    steps[0].bit_mask = done_mask;
    steps[0].imm_or_opcode = err_mask;
    steps[1].op = VNPU_STEP_END;
    CHECK(vnpu_engine_execute(steps, 2, &op) == 0);
    CHECK(op.status == expect);
}

static void descriptor_then_irq(void)
{
    vnpu_submit_op_t op;
    vnpu_engine_job_t job;
    vnpu_step_t steps[5];

    memset(&op, 0, sizeof(op));
    memset(regs, 0, sizeof(regs));
    memset(sram, 0, sizeof(sram));
    memset(steps, 0, sizeof(steps));
    bar0_writes = 0;
    op.src_a = 0x04030201u;
    op.src_b = 0x11111111u;
    op.dst = 0x20u;
    op.len = 4u;
    steps[0].op = VNPU_STEP_WRITE_DESCRIPTOR;
    steps[0].reg_offset = 0x28u;
    steps[0].imm_or_opcode = 0x1u;
    steps[0].bit_mask = 0xA5A5A5A5u;
    steps[1].op = VNPU_STEP_WAIT_IRQ;
    steps[1].reg_offset = 0x2cu;
    steps[1].bit_mask = 0x3u;
    steps[1].max_iterations = 1000u;
    steps[2].op = VNPU_STEP_READ_RESULT;
    steps[2].aux = VNPU_RESULT_STATUS;
    steps[2].reg_offset = 0x0cu;
    steps[2].bit_mask = 0x2u;
    steps[2].imm_or_opcode = 0x4u;
    steps[3].op = VNPU_STEP_READ_RESULT;
    steps[3].aux = VNPU_RESULT_CYCLES;
    steps[3].reg_offset = 0x24u;
    steps[4].op = VNPU_STEP_END;

    vnpu_engine_job_init(&job, steps, 5, &op);
    CHECK(vnpu_engine_job_run(&job) == VNPU_ENGINE_SUSPENDED);
    CHECK(job.index == 2u);
    CHECK(job.irq_offset == 0x2cu);
    CHECK(job.irq_mask == 0x3u);
    CHECK(job.timeout_ms == 1000u);
    CHECK(op.status == 0);
    CHECK(bar0_writes == 2);
    CHECK(regs[0x28u / 4u] == 0x100u);
    CHECK(regs[0x30u / 4u] == VNPU_DESC_SIZE);
    CHECK(le32_at(0x100u) == 0x56444553u);
    CHECK(sram[0x104] == 1 && sram[0x105] == 0);
    CHECK(sram[0x106] == 32 && sram[0x107] == 0);
    CHECK(le32_at(0x108u) == 0x1u);
    CHECK(sram[0x10c] == 0x01 && sram[0x10d] == 0x02 &&
          sram[0x10e] == 0x03 && sram[0x10f] == 0x04);
    CHECK(le32_at(0x110u) == 0x11111111u);
    CHECK(le32_at(0x114u) == 0x20u);
    CHECK(le32_at(0x118u) == 4u);
    CHECK(le32_at(0x11cu) == 0xA5A5A5A5u);

    regs[0x2cu / 4u] = 0x1u;
    regs[0x0cu / 4u] = 0x2u;
    regs[0x24u / 4u] = 4u;
    CHECK(vnpu_engine_job_run(&job) == 0);
    CHECK(op.status == VNPU_STATUS_DONE);
    CHECK(op.cycles == 4u);
    CHECK(regs[0x2cu / 4u] == 0x1u);
    bar0_writes = 0;
    CHECK(vnpu_engine_execute(steps, 5, &op) == EAGAIN);

    steps[0].reg_offset = 0x4u;
    bar0_writes = 0;
    memset(sram, 0, sizeof(sram));
    CHECK(vnpu_engine_execute(steps, 1, &op) == EINVAL);
    CHECK(sram[0x100] == 0);
    CHECK(bar0_writes == 0);
}

int main(void)
{
    /* h20: DONE is bit 1 (0x2), ERR is bit 2 (0x4). Neither is the stable bit. */
    read_status(0x2u, 0x2u, 0x4u, VNPU_STATUS_DONE);
    read_status(0x4u, 0x2u, 0x4u, VNPU_STATUS_ERROR);
    read_status(0x6u, 0x2u, 0x4u, VNPU_STATUS_DONE | VNPU_STATUS_ERROR);
    read_status(0x1u, 0x2u, 0x4u, 0);
    /* tiny: DONE is bit 8 (0x100), ERR is bit 4 (0x10). */
    read_status(0x100u, 0x100u, 0x10u, VNPU_STATUS_DONE);
    read_status(0x10u, 0x100u, 0x10u, VNPU_STATUS_ERROR);
    read_status(0x110u, 0x100u, 0x10u, VNPU_STATUS_DONE | VNPU_STATUS_ERROR);

    {
        vnpu_submit_op_t op;
        vnpu_step_t steps[2];

        memset(&op, 0, sizeof(op));
        memset(regs, 0, sizeof(regs));
        memset(steps, 0, sizeof(steps));
        regs[0x24u / 4u] = 0xABCDu;
        steps[0].op = VNPU_STEP_READ_RESULT;
        steps[0].aux = VNPU_RESULT_CYCLES;
        steps[0].reg_offset = 0x24u;
        steps[1].op = VNPU_STEP_END;
        CHECK(vnpu_engine_execute(steps, 2, &op) == 0);
        CHECK(op.cycles == 0xABCDu);
        CHECK(op.status == 0);
    }

    descriptor_then_irq();

    if (failures) {
        return 1;
    }
    printf("engine status checks passed\n");
    return 0;
}
