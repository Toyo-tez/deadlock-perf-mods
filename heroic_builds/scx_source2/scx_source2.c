// SPDX-License-Identifier: GPL-2.0
/*
 * Userspace loader, CPU topology auto-detector & live telemetry monitor for scx_source2.
 * Automatically discovers amd_pstate_prefcore_ranking / max_freq, L3 CCD, and SMT siblings.
 *
 * Usage: sudo ./scx_source2 [--no-smt-guard] [--quiet] [--print-topology]
 */

#include <bpf/libbpf.h>
#include <errno.h>
#include <limits.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

typedef uint64_t u64;
typedef uint32_t u32;
typedef int32_t  s32;
#include "scx_source2.skel.h"

#define MAX_SYS_CPUS  256
#define MAX_PREF_CPUS 32

struct phys_core {
	int primary_cpu;
	int sibling_cpu; /* -1 if non-SMT */
	int rank;        /* prefcore ranking or normalized max_freq */
	int l3_id;       /* L3 cache / CCD ID, or 0 if unavailable */
};

static volatile sig_atomic_t exit_req = 0;

static void sig_handler(int sig)
{
	(void)sig;
	exit_req = 1;
}

static bool read_int_file(const char *path, int *out)
{
	FILE *f = fopen(path, "r");
	if (!f)
		return false;
	int val = 0;
	bool ok = (fscanf(f, "%d", &val) == 1);
	fclose(f);
	if (ok)
		*out = val;
	return ok;
}

static bool read_str_file(const char *path, char *buf, size_t sz)
{
	FILE *f = fopen(path, "r");
	if (!f)
		return false;
	bool ok = (fgets(buf, (int)sz, f) != NULL);
	fclose(f);
	if (ok) {
		size_t n = strlen(buf);
		while (n > 0 && (buf[n - 1] == '\n' || buf[n - 1] == '\r'))
			buf[--n] = '\0';
	}
	return ok;
}

static bool cpu_is_online(int cpu)
{
	if (cpu == 0)
		return true;
	char path[128];
	int online = 1;
	snprintf(path, sizeof(path), "/sys/devices/system/cpu/cpu%d/online", cpu);
	if (!read_int_file(path, &online)) {
		/* Some systems omit online file for non-hotpluggable CPUs; check dir existence */
		snprintf(path, sizeof(path), "/sys/devices/system/cpu/cpu%d/topology/core_id", cpu);
		return access(path, R_OK) == 0;
	}
	return online != 0;
}

/* Parse "1,7" or "1-2" from thread_siblings_list -> up to 2 logical CPUs */
static int parse_siblings(const char *s, int *a, int *b)
{
	*a = -1;
	*b = -1;
	int vals[4];
	int n = 0;
	const char *p = s;
	while (*p && n < 4) {
		char *end = NULL;
		long v = strtol(p, &end, 10);
		if (end == p)
			break;
		if (*end == '-') {
			char *end2 = NULL;
			long v2 = strtol(end + 1, &end2, 10);
			for (long x = v; x <= v2 && n < 4; x++)
				vals[n++] = (int)x;
			p = (*end2 == ',') ? end2 + 1 : end2;
		} else {
			vals[n++] = (int)v;
			p = (*end == ',') ? end + 1 : end;
		}
	}
	if (n >= 1) *a = vals[0];
	if (n >= 2) *b = vals[1];
	return n;
}

static int cmp_cores_desc(const void *pa, const void *pb)
{
	const struct phys_core *a = (const struct phys_core *)pa;
	const struct phys_core *b = (const struct phys_core *)pb;
	/* Higher prefcore/freq rank first */
	if (a->rank != b->rank)
		return (b->rank > a->rank) ? 1 : -1;
	/* Deterministic tie-break: lower logical primary CPU first */
	return a->primary_cpu - b->primary_cpu;
}

static int detect_cores(struct phys_core *cores, int max_cores)
{
	long nconf = sysconf(_SC_NPROCESSORS_CONF);
	if (nconf <= 0)
		nconf = 1;
	if (nconf > MAX_SYS_CPUS)
		nconf = MAX_SYS_CPUS;

	bool seen[MAX_SYS_CPUS] = { false };
	int ncores = 0;

	for (int cpu = 0; cpu < (int)nconf && ncores < max_cores; cpu++) {
		if (seen[cpu] || !cpu_is_online(cpu))
			continue;

		char path[160], buf[64];
		int a = cpu, b = -1;
		snprintf(path, sizeof(path), "/sys/devices/system/cpu/cpu%d/topology/thread_siblings_list", cpu);
		if (read_str_file(path, buf, sizeof(buf))) {
			int sa = -1, sb = -1;
			if (parse_siblings(buf, &sa, &sb) >= 1) {
				a = sa;
				b = (sb >= 0 && sb != sa && cpu_is_online(sb)) ? sb : -1;
			}
		}

		if (a >= 0 && a < MAX_SYS_CPUS) seen[a] = true;
		if (b >= 0 && b < MAX_SYS_CPUS) seen[b] = true;

		int rank = 100;
		snprintf(path, sizeof(path), "/sys/devices/system/cpu/cpu%d/cpufreq/amd_pstate_prefcore_ranking", a);
		if (!read_int_file(path, &rank)) {
			snprintf(path, sizeof(path), "/sys/devices/system/cpu/cpu%d/cpufreq/cpuinfo_max_freq", a);
			int khz = 0;
			if (read_int_file(path, &khz))
				rank = khz / 1000; /* MHz */
		}

		int l3_id = 0;
		snprintf(path, sizeof(path), "/sys/devices/system/cpu/cpu%d/cache/index3/id", a);
		read_int_file(path, &l3_id);

		cores[ncores].primary_cpu = a;
		cores[ncores].sibling_cpu = b;
		cores[ncores].rank = rank;
		cores[ncores].l3_id = l3_id;
		ncores++;
	}

	qsort(cores, (size_t)ncores, sizeof(cores[0]), cmp_cores_desc);
	return ncores;
}

static void push_unique(s32 *arr, u32 *len, s32 cpu)
{
	if (cpu < 0 || *len >= MAX_PREF_CPUS)
		return;
	for (u32 i = 0; i < *len; i++) {
		if (arr[i] == cpu)
			return;
	}
	arr[(*len)++] = cpu;
}

static void configure_topology(struct scx_source2_bpf *skel, const struct phys_core *cores, int ncores, bool print_only)
{
	/* Best physical core -> MainThrd */
	int main_idx = 0;
	int primary_l3 = cores[main_idx].l3_id;

	/* Lowest-ranked physical core (preferring secondary CCD if dual-CCD) -> BG/Audio quarantine */
	int bg_idx = (ncores > 1) ? (ncores - 1) : 0;
	for (int i = ncores - 1; i >= 1; i--) {
		if (cores[i].l3_id != primary_l3) {
			bg_idx = i;
			break;
		}
	}

	/* Second-best core on primary CCD -> VKRenderThread primary home */
	int vk_idx = (ncores > 1) ? 1 : 0;
	for (int i = 1; i < ncores; i++) {
		if (i != bg_idx && cores[i].l3_id == primary_l3) {
			vk_idx = i;
			break;
		}
	}

	s32 vk_pref[MAX_PREF_CPUS]   = { 0 };
	u32 vk_len = 0;
	s32 pool_pref[MAX_PREF_CPUS] = { 0 };
	u32 pool_len = 0;
	s32 ng_pref[MAX_PREF_CPUS]   = { 0 };
	u32 ng_len = 0;

	/* VKRenderThread preference: primary-CCD non-MainThrd/non-BG physical cores first, then siblings */
	push_unique(vk_pref, &vk_len, cores[vk_idx].primary_cpu);
	for (int i = 1; i < ncores; i++) {
		if (i != bg_idx && cores[i].l3_id == primary_l3)
			push_unique(vk_pref, &vk_len, cores[i].primary_cpu);
	}
	for (int i = 1; i < ncores; i++) {
		if (i != bg_idx && cores[i].l3_id == primary_l3)
			push_unique(vk_pref, &vk_len, cores[i].sibling_cpu);
	}
	/* Overflow to other CCD if needed */
	for (int i = 1; i < ncores; i++) {
		if (i != bg_idx && cores[i].l3_id != primary_l3) {
			push_unique(vk_pref, &vk_len, cores[i].primary_cpu);
			push_unique(vk_pref, &vk_len, cores[i].sibling_cpu);
		}
	}

	/* GlobPool preference: non-VKRender primary-CCD compute cores first, then VKRender core, then siblings,
	 * then MainThrd's SMT sibling (skipped dynamically when guard is active). */
	for (int i = 1; i < ncores; i++) {
		if (i != bg_idx && i != vk_idx && cores[i].l3_id == primary_l3)
			push_unique(pool_pref, &pool_len, cores[i].primary_cpu);
	}
	if (vk_idx != main_idx && vk_idx != bg_idx)
		push_unique(pool_pref, &pool_len, cores[vk_idx].primary_cpu);
	for (int i = 1; i < ncores; i++) {
		if (i != bg_idx && i != vk_idx && cores[i].l3_id == primary_l3)
			push_unique(pool_pref, &pool_len, cores[i].sibling_cpu);
	}
	if (vk_idx != main_idx && vk_idx != bg_idx)
		push_unique(pool_pref, &pool_len, cores[vk_idx].sibling_cpu);
	for (int i = 1; i < ncores; i++) {
		if (i != bg_idx && cores[i].l3_id != primary_l3) {
			push_unique(pool_pref, &pool_len, cores[i].primary_cpu);
			push_unique(pool_pref, &pool_len, cores[i].sibling_cpu);
		}
	}
	push_unique(pool_pref, &pool_len, cores[main_idx].sibling_cpu);

	/* Non-guarded CPUs (all logical CPUs except MainThrd core + its SMT sibling) */
	for (int i = 1; i < ncores; i++)
		push_unique(ng_pref, &ng_len, cores[i].primary_cpu);
	for (int i = 1; i < ncores; i++)
		push_unique(ng_pref, &ng_len, cores[i].sibling_cpu);

	printf("scx_source2 detected %d physical cores (primary L3/CCD=%d):\n", ncores, primary_l3);
	printf("  MainThrd   : cpu %d (SMT sibling %d, rank=%d)\n",
	       cores[main_idx].primary_cpu, cores[main_idx].sibling_cpu, cores[main_idx].rank);
	printf("  VKRender   : primary cpu %d (pref list len=%u:", cores[vk_idx].primary_cpu, vk_len);
	for (u32 i = 0; i < vk_len; i++) printf(" %d", vk_pref[i]);
	printf(")\n");
	printf("  GlobPool   : pref list len=%u:", pool_len);
	for (u32 i = 0; i < pool_len; i++) printf(" %d", pool_pref[i]);
	printf("\n");
	printf("  BG/Audio   : cpu %d (SMT sibling %d, rank=%d)\n",
	       cores[bg_idx].primary_cpu, cores[bg_idx].sibling_cpu, cores[bg_idx].rank);
	fflush(stdout);

	if (print_only || !skel)
		return;

	skel->rodata->mainthrd_cpu     = cores[main_idx].primary_cpu;
	skel->rodata->mainthrd_sibling = cores[main_idx].sibling_cpu;
	skel->rodata->vkrender_cpu_a   = cores[vk_idx].primary_cpu;
	skel->rodata->bg_cpu_a         = cores[bg_idx].primary_cpu;
	skel->rodata->bg_cpu_b         = cores[bg_idx].sibling_cpu;

	skel->rodata->vk_pref_len = vk_len;
	for (u32 i = 0; i < vk_len; i++)
		skel->rodata->vk_pref_cpus[i] = vk_pref[i];

	skel->rodata->pool_pref_len = pool_len;
	for (u32 i = 0; i < pool_len; i++)
		skel->rodata->pool_pref_cpus[i] = pool_pref[i];

	skel->rodata->nonguard_len = ng_len;
	for (u32 i = 0; i < ng_len; i++)
		skel->rodata->nonguard_cpus[i] = ng_pref[i];
}

int main(int argc, char **argv)
{
	bool smt_guard = true;
	bool quiet = false;
	bool print_only = false;

	for (int i = 1; i < argc; i++) {
		if (strcmp(argv[i], "--no-smt-guard") == 0) {
			smt_guard = false;
		} else if (strcmp(argv[i], "--quiet") == 0) {
			quiet = true;
		} else if (strcmp(argv[i], "--print-topology") == 0) {
			print_only = true;
		} else if (strcmp(argv[i], "-h") == 0 || strcmp(argv[i], "--help") == 0) {
			fprintf(stderr, "Usage: %s [--no-smt-guard] [--quiet] [--print-topology]\n", argv[0]);
			return 0;
		} else {
			fprintf(stderr, "Unknown option: %s\n", argv[i]);
			return 2;
		}
	}

	struct phys_core cores[MAX_SYS_CPUS];
	int ncores = detect_cores(cores, MAX_SYS_CPUS);
	if (ncores <= 0) {
		fprintf(stderr, "ERROR: Failed to detect any online CPUs\n");
		return 1;
	}

	if (print_only) {
		configure_topology(NULL, cores, ncores, true);
		return 0;
	}

	signal(SIGINT, sig_handler);
	signal(SIGTERM, sig_handler);

	struct scx_source2_bpf *skel = scx_source2_bpf__open();
	if (!skel) {
		fprintf(stderr, "ERROR: Failed to open scx_source2 BPF skeleton\n");
		return 1;
	}

	skel->rodata->enable_smt_guard = smt_guard;
	configure_topology(skel, cores, ncores, false);

	int err = scx_source2_bpf__load(skel);
	if (err) {
		fprintf(stderr, "ERROR: Failed to load scx_source2 BPF program (err=%d: %s)\n",
			err, strerror(-err));
		scx_source2_bpf__destroy(skel);
		return 1;
	}

	struct bpf_link *link = bpf_map__attach_struct_ops(skel->maps.source2_ops);
	if (!link) {
		fprintf(stderr, "ERROR: Failed to attach scx_source2 struct_ops (is another scx scheduler active? Stop scx.service first!): %s\n",
			strerror(errno));
		scx_source2_bpf__destroy(skel);
		return 1;
	}

	printf("scx_source2 attached! (smt_guard=%s)\n", smt_guard ? "ON" : "OFF");
	fflush(stdout);

	int exit_status = 0;
	while (!exit_req) {
		sleep(2);
		if (skel->bss->uei_exited) {
			fprintf(stderr, "ERROR: scx_source2 was ejected by kernel (kind=%u)! Exiting non-zero.\n",
				(unsigned)skel->bss->uei_kind);
			exit_status = 1;
			break;
		}
		if (!quiet) {
			printf("[scx_source2] mainthrd=%llu vkrender=%llu globpool=%llu smt_defers=%llu smt_kicks=%llu bg_quar=%llu\n",
			       (unsigned long long)skel->bss->stat_mainthrd_dispatches,
			       (unsigned long long)skel->bss->stat_vkrender_dispatches,
			       (unsigned long long)skel->bss->stat_globpool_dispatches,
			       (unsigned long long)skel->bss->stat_smt_guard_defers,
			       (unsigned long long)skel->bss->stat_smt_sibling_kicks,
			       (unsigned long long)skel->bss->stat_bg_quarantined);
			fflush(stdout);
		}
	}

	printf("Detaching scx_source2...\n");
	bpf_link__destroy(link);
	scx_source2_bpf__destroy(skel);
	return exit_status;
}
