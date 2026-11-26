/* libvnpu: open, caps, SRAM staging, and logical submit.
 * devctl lives here. Callers include only libvnpu.h.
 */
#include <errno.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "libvnpu.h"
#include "vnpu_transport.h"

#ifndef EOK
#define EOK 0
#endif

struct vnpu_dev {
    int fd;
};

#ifdef VNPU_HOST_TEST

static int transport_open(const char *path)
{
    return vnpu_test_open(path);
}

static int transport_close(int fd)
{
    return vnpu_test_close(fd);
}

static int issue(int fd, unsigned command, void *data, unsigned size)
{
    return vnpu_test_devctl(fd, command, data, size);
}

#else

#include <fcntl.h>
#include <unistd.h>

#include "vnpu_dcmd.h"

static int transport_open(const char *path)
{
    return open(path, O_RDWR);
}

static int transport_close(int fd)
{
    return close(fd);
}

static int issue(int fd, unsigned command, void *data, unsigned size)
{
    int dcmd;

    switch (command) {
    case VNPU_XFER_QUERY_CAPS:
        dcmd = DCMD_VNPU_QUERY_CAPS;
        break;
    case VNPU_XFER_SRAM_WRITE:
        dcmd = DCMD_VNPU_SRAM_WR;
        break;
    case VNPU_XFER_SRAM_READ:
        dcmd = DCMD_VNPU_SRAM_RD;
        break;
    case VNPU_XFER_SUBMIT:
        dcmd = DCMD_VNPU_SUBMIT_OP;
        break;
    default:
        return EINVAL;
    }
    return devctl(fd, dcmd, data, size, NULL);
}

#endif

static int sram_bounds(uint32_t offset, const void *data, uint32_t len)
{
    if (len > VNPU_SRAM_CHUNK) {
        return EINVAL;
    }
    if (len > 0 && data == NULL) {
        return EINVAL;
    }
    if (len > 0 && offset > UINT32_MAX - len) {
        return EINVAL;
    }
    return EOK;
}

int vnpu_open(const char *path, vnpu_dev_t **out)
{
    int fd;
    int saved;
    vnpu_dev_t *dev;

    if (out == NULL) {
        return EINVAL;
    }
    *out = NULL;
    if (path == NULL || path[0] == '\0') {
        return EINVAL;
    }
    fd = transport_open(path);
    if (fd < 0) {
        saved = errno;
        return saved != 0 ? saved : EIO;
    }
    dev = calloc(1, sizeof(*dev));
    if (dev == NULL) {
        transport_close(fd);
        return ENOMEM;
    }
    dev->fd = fd;
    *out = dev;
    return EOK;
}

void vnpu_close(vnpu_dev_t *dev)
{
    if (dev == NULL) {
        return;
    }
    if (dev->fd >= 0) {
        transport_close(dev->fd);
        dev->fd = -1;
    }
    free(dev);
}

int vnpu_query_caps(vnpu_dev_t *dev, vnpu_caps_t *caps)
{
    if (dev == NULL || dev->fd < 0 || caps == NULL) {
        return EINVAL;
    }
    memset(caps, 0, sizeof(*caps));
    return issue(dev->fd, VNPU_XFER_QUERY_CAPS, caps, sizeof(*caps));
}

int vnpu_sram_write(vnpu_dev_t *dev, uint32_t offset, const void *data, uint32_t len)
{
    vnpu_sram_t request;
    int rc;

    if (dev == NULL || dev->fd < 0) {
        return EINVAL;
    }
    rc = sram_bounds(offset, data, len);
    if (rc != EOK) {
        return rc;
    }
    memset(&request, 0, sizeof(request));
    request.off = offset;
    request.len = len;
    if (len > 0) {
        memcpy(request.data, data, len);
    }
    return issue(dev->fd, VNPU_XFER_SRAM_WRITE, &request, sizeof(request));
}

int vnpu_sram_read(vnpu_dev_t *dev, uint32_t offset, void *data, uint32_t len)
{
    vnpu_sram_t request;
    int rc;

    if (dev == NULL || dev->fd < 0) {
        return EINVAL;
    }
    rc = sram_bounds(offset, data, len);
    if (rc != EOK) {
        return rc;
    }
    memset(&request, 0, sizeof(request));
    request.off = offset;
    request.len = len;
    rc = issue(dev->fd, VNPU_XFER_SRAM_READ, &request, sizeof(request));
    if (rc != EOK) {
        return rc;
    }
    if (len > 0) {
        memcpy(data, request.data, len);
    }
    return EOK;
}

int vnpu_submit(vnpu_dev_t *dev, vnpu_submit_op_t *op)
{
    if (dev == NULL || dev->fd < 0 || op == NULL) {
        return EINVAL;
    }
    if (op->logical_op > VNPU_API_OP_MATMUL_4X4) {
        return EINVAL;
    }
    return issue(dev->fd, VNPU_XFER_SUBMIT, op, sizeof(*op));
}
