/* Product runtime for the stable logical vNPU ABI.
 * Chip identity, register numbers, and devctl command codes stay out of this header.
 * Calls return EOK or a positive errno, the same convention as QNX devctl().
 * Invalid arguments and bounds failures return EINVAL and do not issue a command.
 */
#ifndef LIBVNPU_H
#define LIBVNPU_H

#include "vnpu_api.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct vnpu_dev vnpu_dev_t;

int vnpu_open(const char *path, vnpu_dev_t **out);
void vnpu_close(vnpu_dev_t *dev);
int vnpu_query_caps(vnpu_dev_t *dev, vnpu_caps_t *caps);
int vnpu_sram_write(vnpu_dev_t *dev, uint32_t offset, const void *data, uint32_t len);
int vnpu_sram_read(vnpu_dev_t *dev, uint32_t offset, void *data, uint32_t len);
int vnpu_submit(vnpu_dev_t *dev, vnpu_submit_op_t *op);

#ifdef __cplusplus
}
#endif

#endif
