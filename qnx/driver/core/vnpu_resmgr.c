/*
 * Common QNX resource manager for every generated vNPU backend.
 * PCI attach, BAR mapping, devctl, caps, diagnostics, submit, and
 * timeout/error handling live here once. Chip facts come from vnpu_backend.
 *
 * After BAR mapping the lifecycle order is probe, reset, init.
 * Reset, init, and the shutdown recipe run only after probe succeeds.
 * A failed probe performs no further MMIO. SIGTERM and SIGINT set a flag
 * and wake dispatch. Shutdown MMIO runs once on this thread.
 *
 * Cancelling an in-flight MSI job (timeout, unblock, close) leaves the
 * device in an unknown state: it may still be running and may raise a late
 * completion. The job is then marked needs_recovery and the backend reset
 * and init recipes run on this thread, before any further MMIO or submit,
 * so an old completion cannot be attributed to a new job.
 */
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include <hw/inout.h>
#include <pci/cap_msi.h>
#include <pci/pci.h>
#include <sys/dispatch.h>
#include <sys/iofunc.h>
#include <sys/iomsg.h>
#include <sys/mman.h>
#include <sys/neutrino.h>
#include <sys/resmgr.h>
#include <sys/stat.h>

#include "vnpu_dcmd.h"
#include "vnpu_engine.h"

#define PCI_CMD_MEM 0x0002u
/* PCI Command Bus Master Enable. pci.h has pci_cmd_t and no bit names. */
#define PCI_COMMAND_MASTER 0x0004u
#define VNPU_BAR2_MIN_BYTES 64u

static volatile uint8_t *bar0;
static volatile uint8_t *bar2;
static uint64_t bar0_size;
static uint64_t bar2_size;
static pci_devhdl_t pci_hdl = NULL;
static volatile sig_atomic_t stop_requested;
static int shutdown_done;
static int probe_passed;
/* Set when an in-flight job was cancelled. Cleared only by a good recovery. */
static int needs_recovery;
static const char *recovery_reason = "cancel";
static dispatch_context_t *stop_ctp;
static int stop_coid = -1;
static int stop_code = -1;
static int irq_code = -1;
static int timer_code = -1;
static int irq_vector = -1;
static int irq_id = -1;
static timer_t timer_id = (timer_t)-1;
static pci_cap_t msi_cap = NULL;

/* One devctl may be waiting for MSI. QUERY_CAPS does not take this. */
static struct {
    int active;
    rcvid_t rcvid;
    iofunc_ocb_t *ocb;
    vnpu_submit_op_t submit;
    vnpu_engine_job_t job;
} inflight;

uint32_t vnpu_bar0_read32(uint32_t offset)
{
    return *(volatile uint32_t *)(bar0 + offset);
}

void vnpu_bar0_write32(uint32_t offset, uint32_t value)
{
    *(volatile uint32_t *)(bar0 + offset) = value;
}

int vnpu_bar2_write8(uint32_t offset, uint8_t value)
{
    if (bar2 == NULL || bar2 == (volatile uint8_t *)MAP_FAILED ||
        (uint64_t)offset >= bar2_size) {
        return EFAULT;
    }
    *(volatile uint8_t *)(bar2 + offset) = value;
    return EOK;
}

static int run_lifecycle(const vnpu_step_t *steps, uint32_t count, const char *name)
{
    int rc = vnpu_engine_execute(steps, count, NULL);
    if (rc != EOK) {
        fprintf(stderr, "%s: %s recipe failed (%d)\n",
                vnpu_backend.log_name, name, rc);
    }
    return rc;
}

static int shutdown_marker_path(char *path, size_t path_len)
{
    int written = snprintf(path, path_len, "/tmp/%s.shutdown",
                           vnpu_backend.log_name);
    if (written < 0 || written >= (int)path_len) {
        return -1;
    }
    return 0;
}

static void clear_shutdown_marker(void)
{
    char path[96];

    if (shutdown_marker_path(path, sizeof(path)) != 0) {
        return;
    }
    (void)unlink(path);
}

static void publish_shutdown_marker(void)
{
    char path[96];
    int fd;

    if (shutdown_marker_path(path, sizeof(path)) != 0) {
        return;
    }
    fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0666);
    if (fd >= 0) {
        close(fd);
    }
}

/* Unmap any BAR that was mapped and drop the PCI attach. No register writes.
 * Interrupt detach runs on this thread, which is the dispatch thread.
 */
static void release_mappings(void)
{
    if (irq_id >= 0) {
        /* The first argument of InterruptMask/Unmask is reserved: zero. */
        (void)InterruptMask(0, irq_id);
        (void)InterruptDetach(irq_id);
        irq_id = -1;
    }
    if (timer_id != (timer_t)-1) {
        (void)TimerDestroy(timer_id);
        timer_id = (timer_t)-1;
    }
    if (msi_cap != NULL && pci_hdl != NULL) {
        (void)pci_device_cfg_cap_disable(pci_hdl, pci_reqType_e_MANDATORY, msi_cap);
    }
    if (bar0 != NULL && bar0 != (volatile uint8_t *)MAP_FAILED) {
        (void)munmap_device_memory((void *)bar0, (size_t)bar0_size);
    }
    bar0 = NULL;
    if (bar2 != NULL && bar2 != (volatile uint8_t *)MAP_FAILED) {
        (void)munmap_device_memory((void *)bar2, (size_t)bar2_size);
    }
    bar2 = NULL;
    if (pci_hdl != NULL) {
        (void)pci_device_detach(pci_hdl);
        pci_hdl = NULL;
    }
}

/* Main-thread only. The stop thread must not call this.
 * The recipe is armed only after probe has succeeded, and it runs once.
 */
static int shutdown_once(void)
{
    int rc;

    if (shutdown_done) {
        return EOK;
    }
    shutdown_done = 1;
    if (!probe_passed) {
        return EOK;
    }
    if (bar0 == NULL || bar0 == (volatile uint8_t *)MAP_FAILED) {
        return EOK;
    }
    rc = run_lifecycle(vnpu_backend.shutdown_steps, vnpu_backend.shutdown_count,
                       "shutdown");
    if (rc == EOK) {
        printf("%s: SHUTDOWN PASS\n", vnpu_backend.log_name);
        fflush(stdout);
        publish_shutdown_marker();
    }
    return rc;
}

static int stop_pulse(message_context_t *ctp, int code, unsigned flags, void *handle)
{
    (void)ctp;
    (void)code;
    (void)flags;
    (void)handle;
    stop_requested = 1;
    return 0;
}

/* Flag plus a dispatch pulse. No BAR access in this thread. */
static void *stop_thread(void *arg)
{
    sigset_t set;
    int signo;

    (void)arg;
    sigemptyset(&set);
    sigaddset(&set, SIGTERM);
    sigaddset(&set, SIGINT);
    /* Any return, including a sigwait error, means: stop the service. */
    (void)sigwait(&set, &signo);
    stop_requested = 1;
    if (MsgSendPulse(stop_coid, -1, stop_code, 0) == -1 && stop_ctp != NULL) {
        dispatch_unblock(stop_ctp);
    }
    return NULL;
}

static int arm_stop(dispatch_t *dpp, dispatch_context_t *ctp)
{
    pthread_t thread;
    int code;
    int coid;
    int created;

    code = pulse_attach(dpp, MSG_FLAG_ALLOC_PULSE, _PULSE_CODE_MINAVAIL,
                        stop_pulse, NULL);
    if (code == -1) {
        perror("pulse_attach");
        return -1;
    }
    coid = message_connect(dpp, MSG_FLAG_SIDE_CHANNEL);
    if (coid == -1) {
        perror("message_connect");
        return -1;
    }
    stop_code = code;
    stop_coid = coid;
    stop_ctp = ctp;
    created = pthread_create(&thread, NULL, stop_thread, NULL);
    if (created != 0) {
        fprintf(stderr, "pthread_create: %s\n", strerror(created));
        return -1;
    }
    created = pthread_detach(thread);
    if (created != 0) {
        fprintf(stderr, "pthread_detach: %s\n", strerror(created));
        return -1;
    }
    return 0;
}

static void block_stop_signals(void)
{
    sigset_t set;

    sigemptyset(&set);
    sigaddset(&set, SIGTERM);
    sigaddset(&set, SIGINT);
    if (pthread_sigmask(SIG_BLOCK, &set, NULL) != 0) {
        perror("pthread_sigmask");
    }
}

static int sram_overlaps_reserved(uint32_t off, uint32_t len)
{
    uint64_t end;
    uint64_t reserved_end;
    uint32_t base = vnpu_backend.bar2_reserved_offset;
    uint32_t size = vnpu_backend.bar2_reserved_size;

    if (size == 0 || len == 0) {
        return 0;
    }
    end = (uint64_t)off + len;
    reserved_end = (uint64_t)base + size;
    return (uint64_t)off < reserved_end && (uint64_t)base < end;
}

static void disarm_timer(void)
{
    struct _itimer itime;

    if (timer_id == (timer_t)-1) {
        return;
    }
    memset(&itime, 0, sizeof(itime));
    (void)TimerSettime(timer_id, 0, &itime, NULL);
}

static int arm_timer(uint32_t timeout_ms)
{
    struct _itimer itime;

    if (timer_id == (timer_t)-1 || timeout_ms == 0) {
        return -1;
    }
    memset(&itime, 0, sizeof(itime));
    itime.nsec = (uint64_t)timeout_ms * (1000ull * 1000ull);
    itime.interval_nsec = 0;
    if (TimerSettime(timer_id, 0, &itime, NULL) == -1) {
        return -1;
    }
    return 0;
}

static void ack_irq_bits(uint32_t offset, uint32_t mask)
{
    uint32_t status;
    uint32_t bits;

    if (bar0 == NULL || bar0 == (volatile uint8_t *)MAP_FAILED || mask == 0) {
        return;
    }
    status = vnpu_bar0_read32(offset);
    bits = status & mask;
    if (bits != 0) {
        vnpu_bar0_write32(offset, bits);
    }
}

/* The device may still be running a job nobody waits for. Remember that. */
static void mark_recovery(const char *reason)
{
    needs_recovery = 1;
    recovery_reason = reason;
}

/* Quiesce the device with the backend reset and init recipes, then drop any
 * stale completion bit. Dispatch thread only. On failure needs_recovery stays
 * set, so every later submit and raw access fails with EIO until a retry works.
 * A backend without a reset recipe cannot be quiesced and never recovers.
 */
static int recover_device(void)
{
    int rc = EOK;
    const char *reason = recovery_reason;

    if (bar0 == NULL || bar0 == (volatile uint8_t *)MAP_FAILED) {
        return EIO;
    }
    if (vnpu_backend.reset_count == 0) {
        fprintf(stderr, "%s: RECOVERY FAIL reason=%s no reset recipe\n",
                vnpu_backend.log_name, reason);
        return ENOTSUP;
    }
    rc = run_lifecycle(vnpu_backend.reset_steps, vnpu_backend.reset_count,
                       "recovery reset");
    if (rc == EOK) {
        rc = run_lifecycle(vnpu_backend.init_steps, vnpu_backend.init_count,
                           "recovery init");
    }
    if (rc == EOK) {
        ack_irq_bits(vnpu_backend.irq.status_offset,
                     vnpu_backend.irq.done_mask | vnpu_backend.irq.err_mask);
    }
    if (rc != EOK) {
        fprintf(stderr, "%s: RECOVERY FAIL reason=%s rc=%d\n",
                vnpu_backend.log_name, reason, rc);
        return rc;
    }
    needs_recovery = 0;
    printf("%s: RECOVERY PASS reason=%s\n", vnpu_backend.log_name, reason);
    fflush(stdout);
    return EOK;
}

static void recover_if_needed(void)
{
    if (needs_recovery && !inflight.active) {
        (void)recover_device();
    }
}

/* Gate for every command that touches the device. */
static int device_ready(void)
{
    if (inflight.active) {
        return EBUSY;
    }
    if (needs_recovery && recover_device() != EOK) {
        return EIO;
    }
    return EOK;
}

static void reply_submit(rcvid_t rcvid, const vnpu_submit_op_t *submit)
{
    struct {
        struct _io_devctl_reply head;
        vnpu_submit_op_t submit;
    } reply;

    memset(&reply, 0, sizeof(reply));
    reply.head.ret_val = EOK;
    reply.head.nbytes = sizeof(*submit);
    reply.submit = *submit;
    (void)MsgReply(rcvid, EOK, &reply, sizeof(reply.head) + sizeof(reply.submit));
}

static void reply_errno(rcvid_t rcvid, int err)
{
    if (rcvid != 0 && err != EOK) {
        (void)MsgError(rcvid, err);
    }
}

/* Clear the in-flight devctl. do_reply is 0 when the resmgr library replies.
 * The device is left in an unknown state, so the caller must follow with
 * recover_if_needed() on this thread (or let the next command do it).
 */
static void cancel_inflight(int err, int do_reply, const char *reason)
{
    rcvid_t rcvid;
    uint32_t offset;
    uint32_t mask;

    if (!inflight.active) {
        return;
    }
    rcvid = inflight.rcvid;
    offset = inflight.job.irq_offset;
    mask = inflight.job.irq_mask;
    inflight.active = 0;
    inflight.rcvid = 0;
    inflight.ocb = NULL;
    disarm_timer();
    ack_irq_bits(offset, mask);
    mark_recovery(reason);
    if (do_reply) {
        reply_errno(rcvid, err);
    }
}

static int submit_errno(const vnpu_submit_op_t *submit)
{
    if ((submit->status & VNPU_STATUS_ERROR) != 0 ||
        (submit->status & VNPU_STATUS_DONE) == 0) {
        return EIO;
    }
    return EOK;
}

/* IRQ pulse path: status is already acked. Continue at read_result. */
static void complete_inflight(void)
{
    rcvid_t rcvid;
    vnpu_submit_op_t result;
    int rc;
    int err;

    rcvid = inflight.rcvid;
    rc = vnpu_engine_job_run(&inflight.job);
    result = inflight.submit;
    if (rc == VNPU_ENGINE_SUSPENDED) {
        if (arm_timer(inflight.job.timeout_ms) != 0) {
            inflight.active = 0;
            inflight.rcvid = 0;
            inflight.ocb = NULL;
            mark_recovery("timer");
            reply_errno(rcvid, EIO);
            recover_if_needed();
        }
        return;
    }
    inflight.active = 0;
    inflight.rcvid = 0;
    inflight.ocb = NULL;
    disarm_timer();
    if (rc != EOK) {
        mark_recovery("recipe");
        reply_errno(rcvid, rc);
        recover_if_needed();
        return;
    }
    err = submit_errno(&result);
    if (err != EOK) {
        reply_errno(rcvid, err);
        return;
    }
    reply_submit(rcvid, &result);
}

static int irq_pulse(message_context_t *ctp, int code, unsigned flags, void *handle)
{
    (void)ctp;
    (void)code;
    (void)flags;
    (void)handle;
    if (inflight.active) {
        uint32_t status = vnpu_bar0_read32(inflight.job.irq_offset);
        uint32_t bits = status & inflight.job.irq_mask;
        if (bits != 0) {
            vnpu_bar0_write32(inflight.job.irq_offset, bits);
            complete_inflight();
        }
    } else {
        ack_irq_bits(vnpu_backend.irq.status_offset,
                     vnpu_backend.irq.done_mask | vnpu_backend.irq.err_mask);
    }
    if (irq_id >= 0) {
        (void)InterruptUnmask(0, irq_id);
    }
    return 0;
}

static int timer_pulse(message_context_t *ctp, int code, unsigned flags, void *handle)
{
    (void)ctp;
    (void)code;
    (void)flags;
    (void)handle;
    if (!inflight.active) {
        return 0;
    }
    /* The IRQ pulse is the only success path. A late status bit is still acked. */
    cancel_inflight(ETIMEDOUT, 1, "timeout");
    recover_if_needed();
    return 0;
}

static int submit_msi(resmgr_context_t *ctp, RESMGR_OCB_T *ocb,
                      vnpu_submit_op_t *submit, const vnpu_op_recipe_t *op_recipe)
{
    int rc;

    inflight.submit = *submit;
    inflight.rcvid = ctp->rcvid;
    inflight.ocb = ocb;
    inflight.active = 1;
    vnpu_engine_job_init(&inflight.job, op_recipe->steps, op_recipe->step_count,
                         &inflight.submit);
    rc = vnpu_engine_job_run(&inflight.job);
    if (rc == VNPU_ENGINE_SUSPENDED) {
        if (arm_timer(inflight.job.timeout_ms) != 0) {
            inflight.active = 0;
            inflight.rcvid = 0;
            inflight.ocb = NULL;
            /* The doorbell is already rung: the device is running. */
            mark_recovery("timer");
            return EIO;
        }
        return VNPU_ENGINE_SUSPENDED;
    }
    inflight.active = 0;
    inflight.rcvid = 0;
    inflight.ocb = NULL;
    if (rc == EOK) {
        *submit = inflight.submit;
    } else {
        /* A failed step may have followed the doorbell. */
        mark_recovery("recipe");
    }
    return rc;
}

static int io_close_ocb(resmgr_context_t *ctp, void *reserved, RESMGR_OCB_T *ocb)
{
    if (inflight.active && inflight.ocb == ocb) {
        cancel_inflight(EINTR, 1, "close");
        recover_if_needed();
    }
    return iofunc_close_ocb_default(ctp, reserved, ocb);
}

static int io_unblock(resmgr_context_t *ctp, io_pulse_t *msg, RESMGR_OCB_T *ocb)
{
    if (inflight.active && ctp->rcvid == inflight.rcvid) {
        cancel_inflight(EINTR, 0, "unblock");
        recover_if_needed();
        return EINTR;
    }
    return iofunc_unblock_default(ctp, msg, ocb);
}

static int io_devctl(resmgr_context_t *ctp, io_devctl_t *msg, RESMGR_OCB_T *ocb)
{
    int status;
    int nbytes = 0;
    int rc_ready;
    void *data;

    status = iofunc_devctl_default(ctp, msg, ocb);
    if (status != _RESMGR_DEFAULT) {
        return status;
    }

    data = _DEVCTL_DATA(msg->i);

    switch (msg->i.dcmd) {
    case DCMD_VNPU_QUERY_CAPS: {
        vnpu_caps_t *caps;
        if (msg->i.nbytes < sizeof(vnpu_caps_t)) {
            return EINVAL;
        }
        caps = data;
        memset(caps, 0, sizeof(*caps));
        caps->api_version = VNPU_API_VERSION;
        caps->supported_ops = vnpu_backend_op_mask(&vnpu_backend);
        memcpy(caps->contract_id, vnpu_backend.backend_id, VNPU_CONTRACT_ID_HEX_LEN);
        caps->contract_id[VNPU_CONTRACT_ID_HEX_LEN] = '\0';
        nbytes = sizeof(*caps);
        break;
    }
    case DCMD_VNPU_READ32: {
        vnpu_mmio32_t *mmio;
        if (msg->i.nbytes < sizeof(vnpu_mmio32_t)) {
            return EINVAL;
        }
        rc_ready = device_ready();
        if (rc_ready != EOK) {
            return rc_ready;
        }
        mmio = data;
        if ((mmio->off & 3u) != 0 || (uint64_t)mmio->off + 4u > bar0_size) {
            return EINVAL;
        }
        mmio->val = vnpu_bar0_read32(mmio->off);
        nbytes = sizeof(*mmio);
        break;
    }
    case DCMD_VNPU_WRITE32: {
        vnpu_mmio32_t *mmio;
        if (msg->i.nbytes < sizeof(vnpu_mmio32_t)) {
            return EINVAL;
        }
        rc_ready = device_ready();
        if (rc_ready != EOK) {
            return rc_ready;
        }
        mmio = data;
        if ((mmio->off & 3u) != 0 || (uint64_t)mmio->off + 4u > bar0_size) {
            return EINVAL;
        }
        vnpu_bar0_write32(mmio->off, mmio->val);
        nbytes = 0;
        break;
    }
    case DCMD_VNPU_SRAM_WR: {
        vnpu_sram_t *sram;
        if (msg->i.nbytes < sizeof(vnpu_sram_t)) {
            return EINVAL;
        }
        rc_ready = device_ready();
        if (rc_ready != EOK) {
            return rc_ready;
        }
        sram = data;
        if (sram->len > sizeof(sram->data) ||
            (uint64_t)sram->off + sram->len > bar2_size ||
            sram_overlaps_reserved(sram->off, sram->len)) {
            return EINVAL;
        }
        memcpy((void *)(bar2 + sram->off), sram->data, sram->len);
        nbytes = 0;
        break;
    }
    case DCMD_VNPU_SRAM_RD: {
        vnpu_sram_t *sram;
        if (msg->i.nbytes < sizeof(vnpu_sram_t)) {
            return EINVAL;
        }
        rc_ready = device_ready();
        if (rc_ready != EOK) {
            return rc_ready;
        }
        sram = data;
        if (sram->len > sizeof(sram->data) ||
            (uint64_t)sram->off + sram->len > bar2_size ||
            sram_overlaps_reserved(sram->off, sram->len)) {
            return EINVAL;
        }
        memcpy(sram->data, (void *)(bar2 + sram->off), sram->len);
        nbytes = sizeof(*sram);
        break;
    }
    case DCMD_VNPU_SUBMIT_OP: {
        vnpu_submit_op_t *submit;
        const vnpu_op_recipe_t *op_recipe;
        int rc;

        if (msg->i.nbytes < sizeof(vnpu_submit_op_t)) {
            return EINVAL;
        }
        submit = data;
        op_recipe = vnpu_backend_find_op(&vnpu_backend, submit->logical_op);
        if (op_recipe == NULL) {
            return ENOTSUP;
        }
        /* EBUSY while a job is in flight; recover a cancelled job first. */
        rc_ready = device_ready();
        if (rc_ready != EOK) {
            return rc_ready;
        }
        /* The recipe fills these. Never let a stale client value pass as a result. */
        submit->status = 0;
        submit->cycles = 0;
        if (vnpu_backend.completion == VNPU_COMPLETION_MSI) {
            rc = submit_msi(ctp, ocb, submit, op_recipe);
            if (rc == VNPU_ENGINE_SUSPENDED) {
                return _RESMGR_NOREPLY;
            }
        } else {
            rc = vnpu_engine_execute(op_recipe->steps, op_recipe->step_count, submit);
        }
        if (rc != EOK) {
            return rc;
        }
        /* Success is DONE and not ERROR, even if the hardware set both. */
        if ((submit->status & VNPU_STATUS_ERROR) != 0 ||
            (submit->status & VNPU_STATUS_DONE) == 0) {
            return EIO;
        }
        nbytes = sizeof(*submit);
        break;
    }
    default:
        return ENOSYS;
    }

    memset(&msg->o, 0, sizeof(msg->o));
    msg->o.ret_val = EOK;
    msg->o.nbytes = nbytes;
    return _RESMGR_PTR(ctp, &msg->o, sizeof(msg->o) + nbytes);
}

static int map_bars(void)
{
    pci_err_t err;
    pci_bdf_t bdf;
    pci_ba_t ba[2];
    pci_cmd_t cmd = 0;
    int nba;
    const char *log_name = vnpu_backend.log_name;

    if (ThreadCtl(_NTO_TCTL_IO, 0) == -1 &&
        ThreadCtl(_NTO_TCTL_IO_PRIV, 0) == -1) {
        perror("ThreadCtl IO");
        return -1;
    }

    bdf = pci_device_find(0, vnpu_backend.vendor_id,
                          vnpu_backend.device_id, PCI_CCODE_ANY);
    if (bdf == PCI_BDF_NONE) {
        fprintf(stderr, "%s: no device %04x:%04x\n", log_name,
                (unsigned)vnpu_backend.vendor_id,
                (unsigned)vnpu_backend.device_id);
        return -1;
    }

    pci_hdl = pci_device_attach(bdf, pci_attachFlags_OWNER, &err);
    if (pci_hdl == NULL) {
        fprintf(stderr, "%s: attach failed (%d)\n", log_name, err);
        return -1;
    }

    memset(ba, 0, sizeof(ba));
    nba = 2;
    ba[0].bar_num = 0;
    ba[1].bar_num = 2;
    err = pci_device_read_ba(pci_hdl, &nba, ba, pci_reqType_e_MANDATORY);
    if (err != PCI_ERR_OK) {
        fprintf(stderr, "%s: read_ba failed (%d)\n", log_name, err);
        release_mappings();
        return -1;
    }
    if (ba[0].type != pci_asType_e_MEM || ba[1].type != pci_asType_e_MEM) {
        fprintf(stderr, "%s: BAR0/BAR2 are not memory\n", log_name);
        release_mappings();
        return -1;
    }

    bar0_size = ba[0].size;
    bar2_size = ba[1].size;
    if (bar0_size < vnpu_backend.bar0_min || bar2_size < VNPU_BAR2_MIN_BYTES) {
        fprintf(stderr, "%s: BAR too small (%llu, %llu)\n", log_name,
                (unsigned long long)bar0_size,
                (unsigned long long)bar2_size);
        release_mappings();
        return -1;
    }

    pci_device_read_cmd(bdf, &cmd);
    cmd |= PCI_CMD_MEM;
    if (vnpu_backend.completion == VNPU_COMPLETION_MSI) {
        cmd |= PCI_COMMAND_MASTER;
    }
    {
        pci_cmd_t written = 0;
        pci_device_write_cmd(pci_hdl, cmd, &written);
        if (vnpu_backend.completion == VNPU_COMPLETION_MSI &&
            (written & PCI_COMMAND_MASTER) == 0) {
            fprintf(stderr, "%s: bus master enable failed (cmd=0x%x)\n",
                    log_name, (unsigned)written);
            release_mappings();
            return -1;
        }
    }

    bar0 = mmap_device_memory(NULL, (size_t)bar0_size,
                              PROT_READ | PROT_WRITE | PROT_NOCACHE,
                              MAP_SHARED | MAP_PHYS, ba[0].addr);
    bar2 = mmap_device_memory(NULL, (size_t)bar2_size,
                              PROT_READ | PROT_WRITE | PROT_NOCACHE,
                              MAP_SHARED | MAP_PHYS, ba[1].addr);
    if (bar0 == MAP_FAILED || bar2 == MAP_FAILED) {
        perror("mmap_device_memory");
        release_mappings();
        return -1;
    }

    printf("%s: BAR0@0x%llx/%llu BAR2@0x%llx/%llu mapped\n", log_name,
           (unsigned long long)ba[0].addr, (unsigned long long)bar0_size,
           (unsigned long long)ba[1].addr, (unsigned long long)bar2_size);
    fflush(stdout);
    return 0;
}

static int bring_up(void)
{
    if (run_lifecycle(vnpu_backend.probe_steps, vnpu_backend.probe_count,
                      "probe") != EOK) {
        return -1;
    }
    probe_passed = 1;
    printf("%s: PROBE PASS\n", vnpu_backend.log_name);
    fflush(stdout);
    if (run_lifecycle(vnpu_backend.reset_steps, vnpu_backend.reset_count,
                      "reset") != EOK) {
        return -1;
    }
    if (run_lifecycle(vnpu_backend.init_steps, vnpu_backend.init_count,
                      "init") != EOK) {
        return -1;
    }
    return 0;
}

/* MSI completion: enable the capability, take the vector, and deliver it
 * as a pulse on this dispatch channel. No InterruptWait on this thread.
 */
static int arm_msi(dispatch_t *dpp)
{
    int_t index;
    pci_err_t err;
    uint_t supported;
    uint_t want;
    int_t nirq;
    pci_irq_t irq;
    struct sigevent event;
    pci_bdf_t bdf;
    const char *log_name = vnpu_backend.log_name;

    irq_code = pulse_attach(dpp, MSG_FLAG_ALLOC_PULSE, _PULSE_CODE_MINAVAIL,
                            irq_pulse, NULL);
    if (irq_code == -1) {
        perror("pulse_attach irq");
        return -1;
    }
    timer_code = pulse_attach(dpp, MSG_FLAG_ALLOC_PULSE, _PULSE_CODE_MINAVAIL,
                              timer_pulse, NULL);
    if (timer_code == -1) {
        perror("pulse_attach timer");
        return -1;
    }
    SIGEV_PULSE_INT_INIT(&event, stop_coid, SIGEV_PULSE_PRIO_INHERIT,
                         timer_code, 0);
    timer_id = TimerCreate(CLOCK_MONOTONIC, &event);
    if (timer_id == (timer_t)-1) {
        perror("TimerCreate");
        return -1;
    }

    bdf = pci_bdf(pci_hdl);
    index = pci_device_find_capid(bdf, CAPID_MSI);
    if (index < 0) {
        fprintf(stderr, "%s: MSI capability not found\n", log_name);
        return -1;
    }
    err = pci_device_read_cap(bdf, &msi_cap, (uint_t)index);
    if (err != PCI_ERR_OK || msi_cap == NULL) {
        fprintf(stderr, "%s: read MSI cap failed (%s)\n",
                log_name, pci_strerror(err));
        return -1;
    }
    supported = cap_msi_get_nirq(msi_cap);
    want = vnpu_backend.irq.vector_count;
    if (want == 0 || supported < want) {
        fprintf(stderr, "%s: MSI vectors want %u have %u\n",
                log_name, (unsigned)want, (unsigned)supported);
        return -1;
    }
    err = cap_msi_set_nirq(pci_hdl, msi_cap, want);
    if (err != PCI_ERR_OK) {
        fprintf(stderr, "%s: cap_msi_set_nirq failed (%s)\n",
                log_name, pci_strerror(err));
        return -1;
    }
    err = pci_device_cfg_cap_enable(pci_hdl, pci_reqType_e_MANDATORY, msi_cap);
    if (err != PCI_ERR_OK) {
        fprintf(stderr, "%s: MSI enable failed (%s)\n",
                log_name, pci_strerror(err));
        return -1;
    }
    if (!pci_device_cfg_cap_isenabled(pci_hdl, msi_cap)) {
        fprintf(stderr, "%s: MSI enable bit is off\n", log_name);
        return -1;
    }

    nirq = (int_t)want;
    err = pci_device_read_irq(pci_hdl, &nirq, &irq);
    if (err != PCI_ERR_OK || nirq < 1 || irq < 0) {
        fprintf(stderr, "%s: pci_device_read_irq failed (%s) nirq=%d irq=%d\n",
                log_name, pci_strerror(err), (int)nirq, (int)irq);
        return -1;
    }
    SIGEV_PULSE_INT_INIT(&event, stop_coid, SIGEV_PULSE_PRIO_INHERIT,
                         irq_code, 0);
    irq_id = InterruptAttachEvent((int)irq, &event, _NTO_INTR_FLAGS_TRK_MSK);
    if (irq_id == -1) {
        fprintf(stderr, "%s: InterruptAttachEvent(%d) failed: %s\n",
                log_name, (int)irq, strerror(errno));
        return -1;
    }
    irq_vector = (int)irq;
    printf("%s: MSI vector=%d attached\n", log_name, irq_vector);
    fflush(stdout);
    return 0;
}

int main(void)
{
    dispatch_t *dpp;
    dispatch_context_t *ctp;
    resmgr_attr_t rattr;
    resmgr_connect_funcs_t connect;
    resmgr_io_funcs_t io;
    static iofunc_attr_t attr;
    int id;
    int rc;

    setvbuf(stdout, NULL, _IOLBF, 0);
    setvbuf(stderr, NULL, _IOLBF, 0);
    block_stop_signals();
    clear_shutdown_marker();

    if (map_bars() != 0) {
        return 1;
    }
    if (bring_up() != 0) {
        /* Probe failure leaves probe_passed clear, so this does not write. */
        shutdown_once();
        release_mappings();
        return 1;
    }

    dpp = dispatch_create();
    if (dpp == NULL) {
        perror("dispatch_create");
        shutdown_once();
        release_mappings();
        return 1;
    }

    memset(&rattr, 0, sizeof(rattr));
    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &connect,
                     _RESMGR_IO_NFUNCS, &io);
    io.devctl = io_devctl;
    io.close_ocb = io_close_ocb;
    io.unblock = io_unblock;
    iofunc_attr_init(&attr, S_IFCHR | 0660, NULL, NULL);

    id = resmgr_attach(dpp, &rattr, vnpu_backend.device_node, _FTYPE_ANY, 0,
                       &connect, &io, &attr);
    if (id == -1) {
        fprintf(stderr, "resmgr_attach %s: %s\n",
                vnpu_backend.device_node, strerror(errno));
        shutdown_once();
        release_mappings();
        return 1;
    }

    ctp = dispatch_context_alloc(dpp);
    if (ctp == NULL) {
        perror("dispatch_context_alloc");
        shutdown_once();
        release_mappings();
        return 1;
    }
    if (arm_stop(dpp, ctp) != 0) {
        shutdown_once();
        release_mappings();
        return 1;
    }
    if (vnpu_backend.completion == VNPU_COMPLETION_MSI) {
        if (arm_msi(dpp) != 0) {
            shutdown_once();
            release_mappings();
            return 1;
        }
    } else {
        printf("%s: completion poll\n", vnpu_backend.log_name);
        fflush(stdout);
    }

    printf("%s: %s ready contract=%s\n",
           vnpu_backend.log_name, vnpu_backend.device_node,
           vnpu_backend.backend_id);
    fflush(stdout);

    /* A received context is always dispatched, even after a stop request:
     * dropping it would leave its client REPLY-blocked until this process
     * exits. The flag is only checked between messages. Keep ctp when
     * dispatch_block fails so the next call still has a valid context.
     */
    for (;;) {
        dispatch_context_t *received;

        if (stop_requested) {
            break;
        }
        received = dispatch_block(ctp);
        if (received == NULL) {
            if (stop_requested) {
                break;
            }
            if (errno == EINTR) {
                continue;
            }
            perror("dispatch_block");
            break;
        }
        ctp = received;
        dispatch_handler(ctp);
    }

    /* Replies EINTR to a still-waiting client. The shutdown recipe resets the
     * device, so no separate recovery runs here.
     */
    cancel_inflight(EINTR, 1, "stop");
    rc = shutdown_once();
    release_mappings();
    return rc == EOK ? 0 : 1;
}
