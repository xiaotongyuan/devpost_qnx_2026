/* Constrained recipe interpreter and the MMIO transport it calls. */
#ifndef VNPU_ENGINE_H
#define VNPU_ENGINE_H

#include <stdint.h>

#include "vnpu_backend.h"

uint32_t vnpu_bar0_read32(uint32_t offset);
void vnpu_bar0_write32(uint32_t offset, uint32_t value);
/* One explicit little-endian byte. The resource manager owns the mapping. */
int vnpu_bar2_write8(uint32_t offset, uint8_t value);

const vnpu_op_recipe_t *vnpu_backend_find_op(const vnpu_backend_t *backend,
                                            uint32_t logical_op);
uint64_t vnpu_backend_op_mask(const vnpu_backend_t *backend);

/*
 * Chip-independent continuation. WAIT_IRQ does not sleep and does not ack.
 * vnpu_engine_job_run() returns VNPU_ENGINE_SUSPENDED and leaves index on the
 * following step. The caller acks the status register, then calls run again
 * to execute read_result and the rest. Not an errno.
 */
#define VNPU_ENGINE_SUSPENDED 4096

typedef struct vnpu_engine_job {
    const vnpu_step_t *steps;
    uint32_t count;
    uint32_t index;
    vnpu_submit_op_t *submit;
    uint32_t irq_offset;
    uint32_t irq_mask;
    uint32_t timeout_ms;
} vnpu_engine_job_t;

void vnpu_engine_job_init(vnpu_engine_job_t *job, const vnpu_step_t *steps,
                          uint32_t count, vnpu_submit_op_t *submit);
int vnpu_engine_job_run(vnpu_engine_job_t *job);

/* Synchronous recipes only. A WAIT_IRQ step returns EAGAIN. */
int vnpu_engine_execute(const vnpu_step_t *steps, uint32_t count,
                        vnpu_submit_op_t *submit);

#endif
