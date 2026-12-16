CLANG ?= clang
BPFTOOL ?= bpftool
ARCH_FLAGS ?= -march=native

all: scx_source2

vmlinux.h:
	$(BPFTOOL) btf dump file /sys/kernel/btf/vmlinux format c > $@

scx_source2.bpf.o: scx_source2.bpf.c vmlinux.h
	$(CLANG) -O2 -g -target bpf -D__TARGET_ARCH_x86 -I. -c $< -o $@

scx_source2.skel.h: scx_source2.bpf.o
	$(BPFTOOL) gen skeleton $< > $@

scx_source2: scx_source2.c scx_source2.skel.h
	$(CLANG) -O2 -Wall -Wextra $(ARCH_FLAGS) $< -lbpf -lelf -lz -o $@

clean:
	rm -f scx_source2.bpf.o scx_source2.skel.h scx_source2 vmlinux.h
