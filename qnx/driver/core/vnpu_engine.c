/* Execute a resolved recipe. No chip names, offsets, or string lookup. */
#include <errno.h>
#include <stddef.h>
#include <stdint.h>
#include <stdatomic.h>

#include "vnpu_engine.h"

const vnpu_op_recipe_t *vnpu_backend_find_op(const vnpu_backend_t *backend,
                                            uint32_t logical_op)
{
    uint32_t index;

    if (backend == NULL || backend->ops == NULL) {
        return NULL;
    }
    for (index = 0; index < backend->op_count; index++) {
        if (backend->ops[index].logical_op == logical_op) {
            return &backend->ops[index];
        }
    }
    return NULL;
}

uint64_t vnpu_backend_op_mask(const vnpu_backend_t *backend)
{
    uint64_t mask = 0;
    uint32_t index;

    if (backend == NULL || backend->ops == NULL) {
        return 0;
    }
    for (index = 0; index < backend->op_count; index++) {
        mask |= VNPU_API_OP_MASK(backend->ops[index].logical_op);
    }
    return mask;
}

static int load_arg(const vnpu_submit_op_t *submit, uint16_t aux, uint32_t *value)
{
    if (submit == NULL) {
        return EINVAL;
    }
    switch (aux) {
    case VNPU_ARG_SRC_A:
        *value = submit->src_a;
        return EOK;
    case VNPU_ARG_SRC_B:
        *value = submit->src_b;
        return EOK;
    case VNPU_ARG_DST:
        *value = submit->dst;
        return EOK;
    case VNPU_ARG_LEN:
        *value = submit->len;
        return EOK;
    default:
        return EINVAL;
    }
}

static int store_result(vnpu_submit_op_t *submit, uint16_t aux, uint32_t value)
{
    if (submit == NULL) {
        return EINVAL;
    }
    switch (aux) {
    case VNPU_RESULT_STATUS:
        submit->status = value;
        return EOK;
    case VNPU_RESULT_CYCLES:
        submit->cycles = value;
        return EOK;
    default:
        return EINVAL;
    }
}

static int poll_bits(const vnpu_step_t *step, int require_all)
{
    uint32_t iteration;
    uint32_t value;

    if (step->max_iterations == 0) {
        return EINVAL;
    }
    for (iteration = 0; iteration < step->max_iterations; iteration++) {
        value = vnpu_bar0_read32(step->reg_offset);
        if (require_all) {
            if ((value & step->bit_mask) == step->bit_mask) {
                return EOK;
            }
        } else if ((value & step->bit_mask) != 0) {
            return EOK;
        }
    }
    return ETIMEDOUT;
}

static int write_le16(uint32_t offset, uint16_t value)
{
    if (vnpu_bar2_write8(offset, (uint8_t)(value & 0xffu)) != EOK ||
        vnpu_bar2_write8(offset + 1u, (uint8_t)((value >> 8) & 0xffu)) != EOK) {
        return EFAULT;
    }
    return EOK;
}

static int write_le32(uint32_t offset, uint32_t value)
{
    if (vnpu_bar2_write8(offset, (uint8_t)(value & 0xffu)) != EOK ||
        vnpu_bar2_write8(offset + 1u, (uint8_t)((value >> 8) & 0xffu)) != EOK ||
        vnpu_bar2_write8(offset + 2u, (uint8_t)((value >> 16) & 0xffu)) != EOK ||
        vnpu_bar2_write8(offset + 3u, (uint8_t)((value >> 24) & 0xffu)) != EOK) {
        return EFAULT;
    }
    return EOK;
}

/* Explicit little-endian descriptor, then a release fence, then DESC_OFF/LEN. */
static int write_descriptor(const vnpu_step_t *step, vnpu_submit_op_t *submit)
{
    const vnpu_descriptor_layout_t *desc = &vnpu_backend.descriptor;
    uint32_t base;
    int rc;

    if (submit == NULL || desc->size != VNPU_DESC_SIZE) {
        return EINVAL;
    }
    if (step->reg_offset != desc->offset_reg || desc->length_reg == desc->offset_reg) {
        return EINVAL;
    }
    base = desc->bar2_offset;
    if (base > UINT32_MAX - VNPU_DESC_SIZE) {
        return EINVAL;
    }
    rc = write_le32(base + VNPU_DESC_OFF_MAGIC, desc->magic);
    if (rc != EOK) {
        return rc;
    }
    rc = write_le16(base + VNPU_DESC_OFF_VERSION, desc->version);
    if (rc != EOK) {
        return rc;
    }
    rc = write_le16(base + VNPU_DESC_OFF_SIZE, (uint16_t)desc->size);
    if (rc != EOK) {
        return rc;
    }
    rc = write_le32(base + VNPU_DESC_OFF_OPCODE, step->imm_or_opcode);
    if (rc != EOK) {
        return rc;
    }
    rc = write_le32(base + VNPU_DESC_OFF_SRC_A, submit->src_a);
    if (rc != EOK) {
        return rc;
    }
    rc = write_le32(base + VNPU_DESC_OFF_SRC_B, submit->src_b);
    if (rc != EOK) {
        return rc;
    }
    rc = write_le32(base + VNPU_DESC_OFF_DST, submit->dst);
    if (rc != EOK) {
        return rc;
    }
    rc = write_le32(base + VNPU_DESC_OFF_LEN, submit->len);
    if (rc != EOK) {
        return rc;
    }
    rc = write_le32(base + VNPU_DESC_OFF_FLAGS, step->bit_mask);
    if (rc != EOK) {
        return rc;
    }
    atomic_thread_fence(memory_order_release);
    vnpu_bar0_write32(step->reg_offset, base);
    vnpu_bar0_write32(desc->length_reg, VNPU_DESC_SIZE);
    return EOK;
}

static int execute_step(const vnpu_step_t *step, vnpu_submit_op_t *submit)
{
    uint32_t value;

    switch (step->op) {
    case VNPU_STEP_WRITE_ARG:
        if (load_arg(submit, step->aux, &value) != EOK) {
            return EINVAL;
        }
        vnpu_bar0_write32(step->reg_offset, value);
        return EOK;
    case VNPU_STEP_WRITE_IMM:
        vnpu_bar0_write32(step->reg_offset, step->imm_or_opcode);
        return EOK;
    case VNPU_STEP_WRITE_HW_OP:
        vnpu_bar0_write32(step->reg_offset, step->imm_or_opcode);
        return EOK;
    case VNPU_STEP_SET_BITS:
        value = vnpu_bar0_read32(step->reg_offset);
        value |= step->bit_mask;
        vnpu_bar0_write32(step->reg_offset, value);
        return EOK;
    case VNPU_STEP_CLEAR_BITS:
        value = vnpu_bar0_read32(step->reg_offset);
        value &= ~step->bit_mask;
        vnpu_bar0_write32(step->reg_offset, value);
        return EOK;
    case VNPU_STEP_POLL_ANY:
        return poll_bits(step, 0);
    case VNPU_STEP_POLL_ALL:
        return poll_bits(step, 1);
    case VNPU_STEP_READ_RESULT:
        if (submit == NULL) {
            return EINVAL;
        }
        if (step->aux != VNPU_RESULT_STATUS && step->aux != VNPU_RESULT_CYCLES) {
            return EINVAL;
        }
        value = vnpu_bar0_read32(step->reg_offset);
        if (step->aux == VNPU_RESULT_STATUS) {
            /* bit_mask is STAT_DONE, imm_or_opcode is STAT_ERR.
             * cycles reads leave both zero and stay raw. */
            uint32_t normalized = 0;
            if (step->bit_mask != 0 && (value & step->bit_mask) != 0) {
                normalized |= VNPU_STATUS_DONE;
            }
            if (step->imm_or_opcode != 0 && (value & step->imm_or_opcode) != 0) {
                normalized |= VNPU_STATUS_ERROR;
            }
            value = normalized;
        }
        return store_result(submit, step->aux, value);
    case VNPU_STEP_READ_EXPECT:
        /* (value & mask) == expected. A zero mask is not a real probe. */
        if (step->bit_mask == 0) {
            return EINVAL;
        }
        value = vnpu_bar0_read32(step->reg_offset);
        if ((value & step->bit_mask) != step->imm_or_opcode) {
            return ENODEV;
        }
        return EOK;
    case VNPU_STEP_WRITE_DESCRIPTOR:
        return write_descriptor(step, submit);
    case VNPU_STEP_END:
        return EOK;
    default:
        return EINVAL;
    }
}

void vnpu_engine_job_init(vnpu_engine_job_t *job, const vnpu_step_t *steps,
                          uint32_t count, vnpu_submit_op_t *submit)
{
    job->steps = steps;
    job->count = count;
    job->index = 0;
    job->submit = submit;
    job->irq_offset = 0;
    job->irq_mask = 0;
    job->timeout_ms = 0;
}

int vnpu_engine_job_run(vnpu_engine_job_t *job)
{
    if (job == NULL || (job->count > 0 && job->steps == NULL)) {
        return EINVAL;
    }
    while (job->index < job->count) {
        const vnpu_step_t *step = &job->steps[job->index];
        int rc;

        if (step->op == VNPU_STEP_WAIT_IRQ) {
            if (step->max_iterations == 0 || step->bit_mask == 0) {
                return EINVAL;
            }
            job->irq_offset = step->reg_offset;
            job->irq_mask = step->bit_mask;
            job->timeout_ms = step->max_iterations;
            job->index++;
            return VNPU_ENGINE_SUSPENDED;
        }
        rc = execute_step(step, job->submit);
        if (rc != EOK) {
            return rc;
        }
        job->index++;
        if (step->op == VNPU_STEP_END) {
            return EOK;
        }
    }
    return EOK;
}

int vnpu_engine_execute(const vnpu_step_t *steps, uint32_t count,
                        vnpu_submit_op_t *submit)
{
    vnpu_engine_job_t job;
    int rc;

    vnpu_engine_job_init(&job, steps, count, submit);
    rc = vnpu_engine_job_run(&job);
    if (rc == VNPU_ENGINE_SUSPENDED) {
        return EAGAIN;
    }
    return rc;
}
