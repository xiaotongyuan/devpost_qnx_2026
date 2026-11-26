/*
 * H20 cancel recovery. A cancelled in-flight job leaves the device in an
 * unknown state (it may still be running, and its completion bit must never be
 * credited to the next job). The resource manager must quiesce it with the
 * backend reset and init recipes before it accepts the next command.
 *
 * Each case clears IRQ_EN through raw MMIO, so the submit completes in the
 * device but raises no MSI, and the job stays in flight until it is cancelled:
 *   timeout       the 1 s resource-manager timer fires        -> ETIMEDOUT
 *   unblock       a signal interrupts the blocked client       -> EINTR
 *   client death  the blocked client is killed (unblock+close)
 * After each case the next ordinary submit must succeed, IRQ_EN must be back
 * on (the init recipe ran) and IRQ_STATUS must be clean.
 */

#include <devctl.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/time.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "vnpu_h20_lite_hw_defs.h"
#include "vnpu_devctl.h"

#define DST_OFF 32u
#define DST_SENTINEL 0xFFFFFFFFu

static int rd32(int fd, uint32_t off, uint32_t *val)
{
    vnpu_mmio32_t m = { .off = off, .val = 0 };
    int e = devctl(fd, DCMD_VNPU_READ32, &m, sizeof(m), NULL);
    if (e == EOK) {
        *val = m.val;
    }
    return e;
}

static int wr32(int fd, uint32_t off, uint32_t val)
{
    vnpu_mmio32_t m = { .off = off, .val = val };
    return devctl(fd, DCMD_VNPU_WRITE32, &m, sizeof(m), NULL);
}

static int sram_wr(int fd, uint32_t off, const void *buf, uint32_t len)
{
    vnpu_sram_t s;
    memset(&s, 0, sizeof(s));
    s.off = off;
    s.len = len;
    memcpy(s.data, buf, len);
    return devctl(fd, DCMD_VNPU_SRAM_WR, &s, sizeof(s), NULL);
}

static int sram_rd(int fd, uint32_t off, void *buf, uint32_t len)
{
    vnpu_sram_t s;
    int e;
    memset(&s, 0, sizeof(s));
    s.off = off;
    s.len = len;
    e = devctl(fd, DCMD_VNPU_SRAM_RD, &s, sizeof(s), NULL);
    if (e == EOK) {
        memcpy(buf, s.data, len);
    }
    return e;
}

static int submit_dot(int fd, vnpu_submit_op_t *op)
{
    memset(op, 0, sizeof(*op));
    /* Stale values the resource manager must not hand back as a result. */
    op->status = 0xdeadbeefu;
    op->cycles = 0xdeadbeefu;
    op->logical_op = VNPU_API_OP_INT8_DOT;
    op->src_a = 0;
    op->src_b = 16;
    op->dst = DST_OFF;
    op->len = 4;
    return devctl(fd, DCMD_VNPU_SUBMIT_OP, op, sizeof(*op), NULL);
}

static long ms_since(const struct timespec *t0)
{
    struct timespec t1;
    clock_gettime(CLOCK_MONOTONIC, &t1);
    return (t1.tv_sec - t0->tv_sec) * 1000L + (t1.tv_nsec - t0->tv_nsec) / 1000000L;
}

static void on_alarm(int sig)
{
    (void)sig;
}

/* Hold the device in a state where a submit completes silently. */
static int silence_msi(int fd)
{
    uint32_t ctrl = 0;
    int e = wr32(fd, VNPU_H20_LITE_REG_CTRL_OFFSET, 0);
    if (e != EOK || rd32(fd, VNPU_H20_LITE_REG_CTRL_OFFSET, &ctrl) != EOK ||
        (ctrl & VNPU_H20_LITE_CTRL_IRQ_EN_BITMASK) != 0) {
        fprintf(stderr, "cannot clear IRQ_EN: e=%d ctrl=0x%x\n", e, ctrl);
        return -1;
    }
    return 0;
}

/* The next ordinary submit works and the device is quiesced and re-armed. */
static int expect_recovered(int fd, const char *what, int allow_ebusy)
{
    vnpu_submit_op_t op;
    uint32_t sentinel = DST_SENTINEL, result = 0, ctrl = 0, irq = 0xffu;
    int e = EBUSY;
    int tries;

    memset(&op, 0, sizeof(op));
    /* A killed client is cleaned up asynchronously by the resource manager. */
    for (tries = 0; tries < (allow_ebusy ? 40 : 1) && e == EBUSY; tries++) {
        if (tries != 0) {
            usleep(50 * 1000);
        }
        e = sram_wr(fd, DST_OFF, &sentinel, 4);
        if (e == EOK) {
            e = submit_dot(fd, &op);
        }
    }
    if (e != EOK || op.status != VNPU_STATUS_DONE ||
        (op.status & VNPU_STATUS_ERROR) != 0) {
        fprintf(stderr, "%s: next submit e=%d status=0x%x\n", what, e, op.status);
        return -1;
    }
    if (sram_rd(fd, DST_OFF, &result, 4) != EOK || result != 10u) {
        fprintf(stderr, "%s: DST=%u expected 10\n", what, result);
        return -1;
    }
    if (rd32(fd, VNPU_H20_LITE_REG_CTRL_OFFSET, &ctrl) != EOK ||
        (ctrl & VNPU_H20_LITE_CTRL_IRQ_EN_BITMASK) == 0 ||
        rd32(fd, VNPU_H20_LITE_REG_IRQ_STATUS_OFFSET, &irq) != EOK || irq != 0u) {
        fprintf(stderr, "%s: ctrl=0x%x irq_status=0x%x after recovery\n",
                what, ctrl, irq);
        return -1;
    }
    return 0;
}

static int test_timeout(int fd)
{
    vnpu_submit_op_t op;
    struct timespec t0;
    long ms;
    int e;

    if (silence_msi(fd) != 0) {
        return -1;
    }
    clock_gettime(CLOCK_MONOTONIC, &t0);
    e = submit_dot(fd, &op);
    ms = ms_since(&t0);
    if (e != ETIMEDOUT || ms < 900) {
        fprintf(stderr, "timeout: e=%d after %ld ms (want ETIMEDOUT >= 900)\n",
                e, ms);
        return -1;
    }
    if (expect_recovered(fd, "timeout", 0) != 0) {
        return -1;
    }
    printf("H20 TIMEOUT RECOVERY PASS waited_ms=%ld\n", ms);
    return 0;
}

static int test_unblock(int fd)
{
    vnpu_submit_op_t op;
    struct sigaction sa;
    struct itimerval timer;
    struct timespec t0;
    long ms;
    int e;

    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = on_alarm; /* no SA_RESTART: the blocked devctl must break */
    sigemptyset(&sa.sa_mask);
    if (sigaction(SIGALRM, &sa, NULL) != 0 || silence_msi(fd) != 0) {
        return -1;
    }
    memset(&timer, 0, sizeof(timer));
    timer.it_value.tv_usec = 200 * 1000;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    if (setitimer(ITIMER_REAL, &timer, NULL) != 0) {
        perror("setitimer");
        return -1;
    }
    e = submit_dot(fd, &op);
    ms = ms_since(&t0);
    if (e != EINTR || ms >= 900) {
        fprintf(stderr, "unblock: e=%d after %ld ms (want EINTR < 900)\n", e, ms);
        return -1;
    }
    if (expect_recovered(fd, "unblock", 0) != 0) {
        return -1;
    }
    printf("H20 UNBLOCK RECOVERY PASS interrupted_ms=%ld\n", ms);
    return 0;
}

static int test_client_death(int fd)
{
    vnpu_submit_op_t op;
    pid_t pid;
    int wstatus = 0;

    if (silence_msi(fd) != 0) {
        return -1;
    }
    pid = fork();
    if (pid < 0) {
        perror("fork");
        return -1;
    }
    if (pid == 0) {
        int child = open("/dev/vnpu0", O_RDWR);
        if (child < 0) {
            _exit(2);
        }
        (void)submit_dot(child, &op);
        _exit(3); /* only reached if the submit returned before the kill */
    }
    usleep(300 * 1000); /* the child is now blocked in the submit */
    kill(pid, SIGKILL);
    if (waitpid(pid, &wstatus, 0) != pid || !WIFSIGNALED(wstatus) ||
        WTERMSIG(wstatus) != SIGKILL) {
        fprintf(stderr, "client death: child did not die by SIGKILL (0x%x)\n",
                wstatus);
        return -1;
    }
    if (expect_recovered(fd, "client death", 1) != 0) {
        return -1;
    }
    printf("H20 CLIENT-DEATH RECOVERY PASS\n");
    return 0;
}

int main(void)
{
    const int8_t a[4] = { 1, 2, 3, 4 };
    const int8_t b[4] = { 1, 1, 1, 1 };
    int fd;

    setvbuf(stdout, NULL, _IOLBF, 0);
    setvbuf(stderr, NULL, _IOLBF, 0);

    fd = open("/dev/vnpu0", O_RDWR);
    if (fd < 0) {
        perror("open /dev/vnpu0");
        return 1;
    }
    if (sram_wr(fd, 0, a, 4) != EOK || sram_wr(fd, 16, b, 4) != EOK) {
        fprintf(stderr, "sram setup failed\n");
        return 1;
    }
    if (test_timeout(fd) != 0 || test_unblock(fd) != 0 ||
        test_client_death(fd) != 0) {
        printf("H20 RECOVERY TEST FAILED\n");
        return 1;
    }
    printf("H20 RECOVERY ALL PASS\n");
    close(fd);
    return 0;
}
