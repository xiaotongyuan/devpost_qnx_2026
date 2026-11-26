/* Diagnostic and submit command numbers. Not part of the libvnpu public API. */
#ifndef VNPU_DCMD_H
#define VNPU_DCMD_H

#include <devctl.h>

#include "vnpu_api.h"

#define DCMD_VNPU_QUERY_CAPS __DIOF(_DCMD_MISC, 0x70, vnpu_caps_t)
#define DCMD_VNPU_READ32     __DIOTF(_DCMD_MISC, 0x71, vnpu_mmio32_t)
#define DCMD_VNPU_WRITE32    __DIOT(_DCMD_MISC, 0x72, vnpu_mmio32_t)
#define DCMD_VNPU_SRAM_WR    __DIOT(_DCMD_MISC, 0x73, vnpu_sram_t)
#define DCMD_VNPU_SRAM_RD    __DIOTF(_DCMD_MISC, 0x74, vnpu_sram_t)
#define DCMD_VNPU_SUBMIT_OP  __DIOTF(_DCMD_MISC, 0x75, vnpu_submit_op_t)

#endif
