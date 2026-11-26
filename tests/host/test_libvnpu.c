/* Host-side checks for libvnpu argument and bounds handling. */
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "libvnpu.h"
#include "vnpu_transport.h"

#ifndef EOK
#define EOK 0
#endif

static int opens;
static int fail_open;
static int devctl_calls;
static unsigned last_cmd;
static unsigned char last_data[512];
static unsigned last_size;
static int devctl_result;

static void reset_transport(void)
{
    opens = 0;
    fail_open = 0;
    devctl_calls = 0;
    last_cmd = 0;
    last_size = 0;
    devctl_result = EOK;
    memset(last_data, 0, sizeof(last_data));
}

int vnpu_test_open(const char *path)
{
    (void)path;
    opens++;
    if (fail_open) {
        errno = ENOENT;
        return -1;
    }
    return 7;
}

int vnpu_test_close(int fd)
{
    (void)fd;
    return 0;
}

int vnpu_test_devctl(int fd, unsigned command, void *data, unsigned size)
{
    (void)fd;
    devctl_calls++;
    last_cmd = command;
    last_size = size;
    if (data != NULL && size <= sizeof(last_data)) {
        memcpy(last_data, data, size);
    }
    if (devctl_result != EOK) {
        return devctl_result;
    }
    if (command == VNPU_XFER_QUERY_CAPS && data != NULL) {
        vnpu_caps_t *caps = data;
        caps->api_version = VNPU_API_VERSION;
        caps->supported_ops = VNPU_API_OP_MASK(VNPU_API_OP_INT8_DOT);
        memset(caps->contract_id, 'a', VNPU_CONTRACT_ID_HEX_LEN);
        caps->contract_id[VNPU_CONTRACT_ID_HEX_LEN] = '\0';
    } else if (command == VNPU_XFER_SRAM_READ && data != NULL) {
        vnpu_sram_t *sram = data;
        memset(sram->data, 0, sizeof(sram->data));
        sram->data[0] = 10;
    } else if (command == VNPU_XFER_SUBMIT && data != NULL) {
        vnpu_submit_op_t *op = data;
        op->status = VNPU_STATUS_DONE;
        op->cycles = 7;
    }
    return EOK;
}

#define CHECK(cond) do { \
    if (!(cond)) { \
        fprintf(stderr, "FAIL %s:%d %s\n", __FILE__, __LINE__, #cond); \
        return 1; \
    } \
} while (0)

int main(void)
{
    vnpu_dev_t *dev = NULL;
    vnpu_caps_t caps;
    vnpu_submit_op_t op;
    uint8_t buf[8];
    const uint8_t payload[4] = { 1, 2, 3, 4 };
    int calls;

    reset_transport();
    CHECK(vnpu_open(NULL, &dev) == EINVAL);
    CHECK(opens == 0);
    CHECK(vnpu_open("", &dev) == EINVAL);
    CHECK(vnpu_open("/dev/vnpu0", NULL) == EINVAL);
    CHECK(opens == 0);

    fail_open = 1;
    dev = (vnpu_dev_t *)1;
    CHECK(vnpu_open("/dev/vnpu0", &dev) == ENOENT);
    CHECK(dev == NULL);
    fail_open = 0;

    CHECK(vnpu_open("/dev/vnpu0", &dev) == EOK);
    CHECK(dev != NULL);
    CHECK(vnpu_query_caps(NULL, &caps) == EINVAL);
    CHECK(vnpu_query_caps(dev, NULL) == EINVAL);
    CHECK(devctl_calls == 0);
    CHECK(vnpu_query_caps(dev, &caps) == EOK);
    CHECK(last_cmd == VNPU_XFER_QUERY_CAPS);
    CHECK(caps.api_version == VNPU_API_VERSION);
    CHECK(caps.supported_ops == VNPU_API_OP_MASK(VNPU_API_OP_INT8_DOT));

    calls = devctl_calls;
    CHECK(vnpu_sram_write(dev, 0, NULL, 4) == EINVAL);
    CHECK(vnpu_sram_write(dev, 0, payload, VNPU_SRAM_CHUNK + 1u) == EINVAL);
    CHECK(vnpu_sram_write(dev, 0xfffffff0u, payload, 32) == EINVAL);
    CHECK(vnpu_sram_read(dev, 0xffffffffu, buf, 1) == EINVAL);
    CHECK(devctl_calls == calls);

    CHECK(vnpu_sram_write(dev, 16, payload, 4) == EOK);
    CHECK(last_cmd == VNPU_XFER_SRAM_WRITE);
    CHECK(last_size == sizeof(vnpu_sram_t));
    {
        vnpu_sram_t staged;
        memcpy(&staged, last_data, sizeof(staged));
        CHECK(staged.off == 16);
        CHECK(staged.len == 4);
        CHECK(memcmp(staged.data, payload, 4) == 0);
    }

    memset(buf, 0, sizeof(buf));
    CHECK(vnpu_sram_read(dev, 32, buf, 4) == EOK);
    CHECK(last_cmd == VNPU_XFER_SRAM_READ);
    CHECK(buf[0] == 10);

    CHECK(vnpu_submit(NULL, &op) == EINVAL);
    CHECK(vnpu_submit(dev, NULL) == EINVAL);
    memset(&op, 0, sizeof(op));
    op.logical_op = 99;
    calls = devctl_calls;
    CHECK(vnpu_submit(dev, &op) == EINVAL);
    CHECK(devctl_calls == calls);

    memset(&op, 0, sizeof(op));
    op.logical_op = VNPU_API_OP_INT8_DOT;
    op.len = 4;
    CHECK(vnpu_submit(dev, &op) == EOK);
    CHECK(last_cmd == VNPU_XFER_SUBMIT);
    CHECK(op.status == VNPU_STATUS_DONE);
    CHECK((op.status & VNPU_STATUS_ERROR) == 0);
    CHECK(op.cycles == 7);

    devctl_result = EIO;
    CHECK(vnpu_submit(dev, &op) == EIO);
    devctl_result = ENOTSUP;
    CHECK(vnpu_submit(dev, &op) == ENOTSUP);
    devctl_result = EOK;

    vnpu_close(NULL);
    vnpu_close(dev);
    printf("libvnpu host checks passed\n");
    return 0;
}
