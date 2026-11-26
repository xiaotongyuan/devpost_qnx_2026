ifndef QNX_HOST
$(error source qnxsdp-env.sh first)
endif

ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST)))/../..)
QCC  := $(QNX_HOST)/usr/bin/qcc
IMG  := $(ROOT)/qnx/image
GEN  := $(ROOT)/qnx/driver/generated
CORE := $(ROOT)/qnx/driver/core
LIB := $(ROOT)/qnx/lib
GENPY := $(ROOT)/tools/gen_vchip.py
AR := $(QNX_HOST)/usr/bin/ntox86_64-ar
LIBVNPU_A := $(LIB)/libvnpu.a

CFLAGS := -Vgcc_ntox86_64 -Wall -O2
INCLUDES := -I$(ROOT)/qnx/driver -I$(CORE) -I$(GEN)
CORE_SRC := $(CORE)/vnpu_engine.c $(CORE)/vnpu_resmgr.c
CORE_HDR := $(CORE)/vnpu_backend.h $(CORE)/vnpu_engine.h $(ROOT)/qnx/driver/vnpu_api.h
H20_BACKEND := $(GEN)/h20_lite_backend.c
MLP_BACKEND := $(GEN)/tiny_mlp_backend.c

QEMU_GEN := $(ROOT)/qemu/device/generated
H20_TEST_INC := -I$(QEMU_GEN) \
        -I$(ROOT)/qnx/driver \
        -I$(GEN)
MLP_TEST_INC := -I$(QEMU_GEN) \
        -I$(ROOT)/qnx/driver \
        -I$(GEN)

.DEFAULT_GOAL := all
.PHONY: all generate clean

all: generate $(IMG)/vnpu-resmgr $(IMG)/vnpu-mlp-resmgr \
     $(IMG)/vnpu-test $(IMG)/vnpu-recovery-test $(IMG)/vnpu-mlp-test \
     $(IMG)/vnpu-client

generate:
	python3 $(GENPY) generate --spec $(ROOT)/chips/h20_lite/spec.json
	python3 $(GENPY) generate --spec $(ROOT)/chips/tiny_mlp/spec.json

$(IMG)/vnpu-resmgr: generate $(CORE_SRC) $(CORE_HDR) $(H20_BACKEND)
	$(QCC) $(CFLAGS) $(INCLUDES) -o $@ $(CORE_SRC) $(H20_BACKEND) -lpci

$(IMG)/vnpu-mlp-resmgr: generate $(CORE_SRC) $(CORE_HDR) $(MLP_BACKEND)
	$(QCC) $(CFLAGS) $(INCLUDES) -o $@ $(CORE_SRC) $(MLP_BACKEND) -lpci

$(IMG)/vnpu-test: generate $(ROOT)/tests/qnx/vnpu_test.c $(ROOT)/qnx/driver/vnpu_devctl.h
	$(QCC) $(CFLAGS) $(H20_TEST_INC) -o $@ $(ROOT)/tests/qnx/vnpu_test.c

$(IMG)/vnpu-recovery-test: generate $(ROOT)/tests/qnx/vnpu_recovery_test.c \
		$(ROOT)/qnx/driver/vnpu_devctl.h
	$(QCC) $(CFLAGS) $(H20_TEST_INC) -o $@ $(ROOT)/tests/qnx/vnpu_recovery_test.c

$(IMG)/vnpu-mlp-test: generate $(ROOT)/tests/qnx/vnpu_mlp_test.c $(GEN)/tiny_mlp_devctl.h
	$(QCC) $(CFLAGS) $(MLP_TEST_INC) -o $@ $(ROOT)/tests/qnx/vnpu_mlp_test.c

$(LIB)/libvnpu.o: $(LIB)/libvnpu.c $(LIB)/libvnpu.h $(LIB)/vnpu_transport.h \
		$(ROOT)/qnx/driver/vnpu_api.h $(ROOT)/qnx/driver/vnpu_dcmd.h
	$(QCC) $(CFLAGS) -I$(ROOT)/qnx/driver -I$(LIB) -c -o $@ $(LIB)/libvnpu.c

$(LIBVNPU_A): $(LIB)/libvnpu.o
	$(AR) rcs $@ $(LIB)/libvnpu.o

$(IMG)/vnpu-client: $(ROOT)/tests/qnx/vnpu_client.c $(LIB)/libvnpu.h \
		$(ROOT)/qnx/driver/vnpu_api.h $(LIBVNPU_A)
	$(QCC) $(CFLAGS) -I$(LIB) -I$(ROOT)/qnx/driver -o $@ \
		$(ROOT)/tests/qnx/vnpu_client.c $(LIBVNPU_A)

clean:
	rm -f $(IMG)/vnpu-resmgr $(IMG)/vnpu-mlp-resmgr \
	      $(IMG)/vnpu-test $(IMG)/vnpu-recovery-test \
	      $(IMG)/vnpu-mlp-test $(IMG)/vnpu-client \
	      $(LIB)/libvnpu.o $(LIBVNPU_A)
