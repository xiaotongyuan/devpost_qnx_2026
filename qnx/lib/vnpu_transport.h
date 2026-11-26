/* Internal transfer ids shared with the host test. Not a public API. */
#ifndef VNPU_TRANSPORT_H
#define VNPU_TRANSPORT_H

enum {
    VNPU_XFER_QUERY_CAPS = 1,
    VNPU_XFER_SRAM_WRITE = 2,
    VNPU_XFER_SRAM_READ = 3,
    VNPU_XFER_SUBMIT = 4
};

#ifdef VNPU_HOST_TEST
int vnpu_test_open(const char *path);
int vnpu_test_close(int fd);
int vnpu_test_devctl(int fd, unsigned command, void *data, unsigned size);
#endif

#endif
