// SPDX-License-Identifier: GPL-2.0
/*
 * scx_source2 — Source 2 / Deadlock Game-Aware sched_ext BPF Scheduler
 * (Topology-Auto-Detecting v3: works on any x86-64 SMT/non-SMT CPU, single or dual CCD)
 *
 * Design:
 *   - Userspace loader reads /sys/devices/system/cpu/ (amd_pstate_prefcore_ranking,
 *     cpuinfo_max_freq, L3 cache ID, and thread_siblings_list) and populates the
 *     read-only .rodata topology tables before BPF load:
 *       * MainThrd primary core + optional SMT sibling guard
 *         (sibling guarded ONLY while MainThrd runs; kicked ONLY on !runnable block)
 *       * VKRenderThread preference order (remaining high-prefcore cores on primary CCD)
 *       * GlobPool preference order (worker cores before guarded sibling)
 *       * AudioMixer + desktop/browser noise quarantine core (lowest-ranked core)
 *   - Starvation-free: per-CPU bounded anti-starvation counters, wakeup-only MainThrd
 *     preemption, cpumask-checked BG quarantine, explicit .exit ejection reporting,
 *     and user-created DSQ_SYS (zero SCX_DSQ_GLOBAL misuse).
 */

#include "vmlinux.h"
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>

#define SCX_OPS(name, args...)           SEC("struct_ops/" #name) BPF_PROG(name, ##args)
#define SCX_OPS_SLEEPABLE(name, args...) SEC("struct_ops.s/" #name) BPF_PROG(name, ##args)

char _license[] SEC("license") = "GPL";

/* Linux sched_ext kfunc declarations */
extern s32 scx_bpf_create_dsq(u64 dsq_id, s32 node) __ksym;
extern void scx_bpf_dsq_insert(struct task_struct *p, u64 dsq_id, u64 slice, u64 enq_flags) __ksym;
extern bool scx_bpf_dsq_move_to_local(u64 dsq_id) __ksym;
extern s32 scx_bpf_select_cpu_dfl(struct task_struct *p, s32 prev_cpu, u64 wake_flags, bool *is_idle) __ksym;
extern s32 scx_bpf_pick_idle_cpu(const struct cpumask *cpus_allowed, u64 flags) __ksym;
extern bool scx_bpf_test_and_clear_cpu_idle(s32 cpu) __ksym;
extern void scx_bpf_kick_cpu(s32 cpu, u64 flags) __ksym;
extern s32 scx_bpf_task_cpu(const struct task_struct *p) __ksym;
extern u64 scx_bpf_now(void) __ksym;
extern s32 scx_bpf_dsq_nr_queued(u64 dsq_id) __ksym;

/* Custom DSQ IDs (all user-created via scx_bpf_create_dsq) */
#define DSQ_MAINTHRD   100ULL
#define DSQ_VKRENDER   101ULL
#define DSQ_GLOBPOOL   102ULL
#define DSQ_BG         103ULL
#define DSQ_SYS        104ULL

/* Time slices (ns) */
#define SLICE_MAINTHRD (4000ULL * 1000ULL)  /* 4.0 ms */
#define SLICE_VKRENDER (3000ULL * 1000ULL)  /* 3.0 ms */
#define SLICE_GLOBPOOL (2500ULL * 1000ULL)  /* 2.5 ms */
#define SLICE_BG       (1500ULL * 1000ULL)  /* 1.5 ms */
#define SLICE_IDLE_SYS (3000ULL * 1000ULL)  /* 3.0 ms */

#define GAME_ACTIVE_WINDOW_NS (2000ULL * 1000ULL * 1000ULL) /* 2s */
#define MAX_PREF_CPUS 32

/* Runtime-configured topology (.rodata, populated by userspace before BPF load) */
const volatile bool enable_smt_guard = true;
const volatile s32  mainthrd_cpu     = 0;
const volatile s32  mainthrd_sibling = -1;
const volatile s32  vkrender_cpu_a   = 0;
const volatile s32  bg_cpu_a         = 0;
const volatile s32  bg_cpu_b         = -1;

const volatile u32  vk_pref_len      = 0;
const volatile s32  vk_pref_cpus[MAX_PREF_CPUS]   = { 0 };

const volatile u32  pool_pref_len    = 0;
const volatile s32  pool_pref_cpus[MAX_PREF_CPUS] = { 0 };

const volatile u32  nonguard_len     = 0;
const volatile s32  nonguard_cpus[MAX_PREF_CPUS]  = { 0 };

enum task_cls {
	CLS_NORMAL   = 0,
	CLS_MAINTHRD = 1,
	CLS_VKRENDER = 2,
	CLS_GLOBPOOL = 3,
	CLS_AUDIO    = 4,
	CLS_BG_NOISE = 5,
};

/* Global live telemetry, dynamic SMT guard, and exit-status reporting */
volatile u64 mainthrd_running = 0;
volatile u32 mainthrd_pid = 0;
volatile u64 game_last_active_ns = 0;
volatile u64 stat_mainthrd_dispatches = 0;
volatile u64 stat_vkrender_dispatches = 0;
volatile u64 stat_globpool_dispatches = 0;
volatile u64 stat_smt_guard_defers = 0;
volatile u64 stat_smt_sibling_kicks = 0;
volatile u64 stat_bg_quarantined = 0;
volatile u32 uei_exited = 0;
volatile u32 uei_kind = 0;

/* Per-CPU dispatch counter for bounded anti-starvation */
struct {
	__uint(type, BPF_MAP_TYPE_PERCPU_ARRAY);
	__uint(max_entries, 1);
	__type(key, u32);
	__type(value, u64);
} disp_cnt_map SEC(".maps");

static __always_inline bool comm_eq(const char *comm, const char *lit, int len)
{
	#pragma unroll
	for (int i = 0; i < 16; i++) {
		if (i >= len)
			return true;
		if (comm[i] != lit[i])
			return false;
	}
	return true;
}

static __always_inline enum task_cls classify_task(const struct task_struct *p)
{
	char comm[16];
	__builtin_memcpy(comm, p->comm, 16);

	if (comm_eq(comm, "MainThrd", 8) && comm[8] == '\0')
		return CLS_MAINTHRD;
	if (comm_eq(comm, "VKRenderThread", 14))
		return CLS_VKRENDER;
	if (comm_eq(comm, "GlobPool/", 9))
		return CLS_GLOBPOOL;
	if (comm_eq(comm, "AudioMixer", 10) || comm_eq(comm, "SDLAudio", 8) || comm_eq(comm, "audio_client", 12))
		return CLS_AUDIO;
	if (comm_eq(comm, "Isolated Web", 12) || comm_eq(comm, "firefox", 7) ||
	    comm_eq(comm, "chrome", 6) || comm_eq(comm, "chromium", 8) ||
	    comm_eq(comm, "steamwebhelper", 14) || comm_eq(comm, "Discord", 7) ||
	    comm_eq(comm, "spotify", 7) || comm_eq(comm, "WebKitWebPro", 12) ||
	    comm_eq(comm, "ckb-next", 8) || comm_eq(comm, "WebExtensions", 13))
		return CLS_BG_NOISE;

	return CLS_NORMAL;
}

static __always_inline bool is_game_active(u64 now)
{
	u64 last = game_last_active_ns;
	return last != 0 && (now - last) < GAME_ACTIVE_WINDOW_NS;
}

static __always_inline bool cpu_allowed(const struct task_struct *p, s32 cpu)
{
	if (cpu < 0)
		return false;
	return bpf_cpumask_test_cpu(cpu, p->cpus_ptr);
}

static __always_inline bool is_guarded_cpu(s32 cpu)
{
	return cpu == mainthrd_cpu || (mainthrd_sibling >= 0 && cpu == mainthrd_sibling);
}

static __always_inline bool is_bg_cpu(s32 cpu)
{
	return cpu == bg_cpu_a || (bg_cpu_b >= 0 && cpu == bg_cpu_b);
}

static __always_inline void kick_idle_for_task(struct task_struct *p, bool avoid_sibling)
{
	s32 idle = scx_bpf_pick_idle_cpu(p->cpus_ptr, 0);
	if (idle >= 0) {
		if (avoid_sibling && is_guarded_cpu(idle))
			return;
		scx_bpf_kick_cpu(idle, SCX_KICK_IDLE);
	}
}

s32 SCX_OPS(source2_select_cpu, struct task_struct *p, s32 prev_cpu, u64 wake_flags)
{
	enum task_cls cls = classify_task(p);
	u64 now = scx_bpf_now();
	bool is_idle = false;
	bool guard = enable_smt_guard && mainthrd_sibling >= 0 && mainthrd_running;

	if (cls == CLS_MAINTHRD) {
		game_last_active_ns = now;
		if (cpu_allowed(p, mainthrd_cpu)) {
			if (scx_bpf_test_and_clear_cpu_idle(mainthrd_cpu)) {
				scx_bpf_dsq_insert(p, SCX_DSQ_LOCAL, SLICE_MAINTHRD, 0);
				__sync_fetch_and_add(&stat_mainthrd_dispatches, 1);
			}
			return mainthrd_cpu;
		}
	}

	if (cls == CLS_VKRENDER) {
		game_last_active_ns = now;
		for (u32 i = 0; i < MAX_PREF_CPUS; i++) {
			if (i >= vk_pref_len)
				break;
			s32 c = vk_pref_cpus[i];
			if (cpu_allowed(p, c) && scx_bpf_test_and_clear_cpu_idle(c)) {
				scx_bpf_dsq_insert(p, SCX_DSQ_LOCAL, SLICE_VKRENDER, 0);
				__sync_fetch_and_add(&stat_vkrender_dispatches, 1);
				return c;
			}
		}
		if (cpu_allowed(p, vkrender_cpu_a))
			return vkrender_cpu_a;
	}

	if (cls == CLS_GLOBPOOL) {
		for (u32 i = 0; i < MAX_PREF_CPUS; i++) {
			if (i >= pool_pref_len)
				break;
			s32 c = pool_pref_cpus[i];
			if (mainthrd_sibling >= 0 && c == mainthrd_sibling && guard)
				continue;
			if (cpu_allowed(p, c) && scx_bpf_test_and_clear_cpu_idle(c)) {
				scx_bpf_dsq_insert(p, SCX_DSQ_LOCAL, SLICE_GLOBPOOL, 0);
				__sync_fetch_and_add(&stat_globpool_dispatches, 1);
				return c;
			}
		}
	}

	if ((cls == CLS_AUDIO || cls == CLS_BG_NOISE) && is_game_active(now)) {
		if (cpu_allowed(p, bg_cpu_a) && scx_bpf_test_and_clear_cpu_idle(bg_cpu_a)) {
			scx_bpf_dsq_insert(p, SCX_DSQ_LOCAL, SLICE_BG, 0);
			__sync_fetch_and_add(&stat_bg_quarantined, 1);
			return bg_cpu_a;
		}
		if (bg_cpu_b >= 0 && cpu_allowed(p, bg_cpu_b) && scx_bpf_test_and_clear_cpu_idle(bg_cpu_b)) {
			scx_bpf_dsq_insert(p, SCX_DSQ_LOCAL, SLICE_BG, 0);
			__sync_fetch_and_add(&stat_bg_quarantined, 1);
			return bg_cpu_b;
		}
		if (cpu_allowed(p, bg_cpu_a))
			return bg_cpu_a;
		if (bg_cpu_b >= 0 && cpu_allowed(p, bg_cpu_b))
			return bg_cpu_b;
	}

	/* Default path: avoid stranding tasks on MainThrd's SMT sibling while guarded */
	if (guard && p->nr_cpus_allowed > 1) {
		for (u32 i = 0; i < MAX_PREF_CPUS; i++) {
			if (i >= nonguard_len)
				break;
			s32 c = nonguard_cpus[i];
			if (cpu_allowed(p, c) && scx_bpf_test_and_clear_cpu_idle(c)) {
				scx_bpf_dsq_insert(p, SCX_DSQ_LOCAL, SLICE_IDLE_SYS, 0);
				return c;
			}
		}
		if (!is_guarded_cpu(prev_cpu) && cpu_allowed(p, prev_cpu))
			return prev_cpu;
		if (cpu_allowed(p, bg_cpu_a))
			return bg_cpu_a;
	}

	s32 cpu = scx_bpf_select_cpu_dfl(p, prev_cpu, wake_flags, &is_idle);
	if (is_idle) {
		if (!(guard && is_guarded_cpu(cpu) && p->nr_cpus_allowed > 1))
			scx_bpf_dsq_insert(p, SCX_DSQ_LOCAL, SLICE_IDLE_SYS, 0);
	}
	return cpu;
}

void SCX_OPS(source2_enqueue, struct task_struct *p, u64 enq_flags)
{
	enum task_cls cls = classify_task(p);
	u64 now = scx_bpf_now();
	bool guard = enable_smt_guard && mainthrd_sibling >= 0 && mainthrd_running;

	/* Per-CPU pinned kthreads/kworkers go straight to their local DSQ */
	if (p->nr_cpus_allowed == 1) {
		scx_bpf_dsq_insert(p, SCX_DSQ_LOCAL, SLICE_IDLE_SYS, enq_flags);
		return;
	}

	if (cls == CLS_MAINTHRD) {
		game_last_active_ns = now;
		if (cpu_allowed(p, mainthrd_cpu)) {
			/* Preempt on wakeup ONLY; on slice-exhaustion re-enqueue, join tail so
			 * per-CPU kworkers on mainthrd_cpu never starve. */
			u64 mflags = enq_flags;
			if (enq_flags & SCX_ENQ_WAKEUP)
				mflags |= SCX_ENQ_HEAD | SCX_ENQ_PREEMPT;
			scx_bpf_dsq_insert(p, SCX_DSQ_LOCAL_ON | (u64)mainthrd_cpu, SLICE_MAINTHRD, mflags);
			__sync_fetch_and_add(&stat_mainthrd_dispatches, 1);
			return;
		}
		scx_bpf_dsq_insert(p, DSQ_MAINTHRD, SLICE_MAINTHRD, enq_flags | SCX_ENQ_HEAD);
		kick_idle_for_task(p, false);
		return;
	}

	if (cls == CLS_VKRENDER) {
		game_last_active_ns = now;
		scx_bpf_dsq_insert(p, DSQ_VKRENDER, SLICE_VKRENDER, enq_flags);
		__sync_fetch_and_add(&stat_vkrender_dispatches, 1);
		if (!(enq_flags & SCX_ENQ_CPU_SELECTED))
			kick_idle_for_task(p, guard);
		return;
	}

	if (cls == CLS_GLOBPOOL) {
		scx_bpf_dsq_insert(p, DSQ_GLOBPOOL, SLICE_GLOBPOOL, enq_flags);
		__sync_fetch_and_add(&stat_globpool_dispatches, 1);
		if (!(enq_flags & SCX_ENQ_CPU_SELECTED))
			kick_idle_for_task(p, guard);
		return;
	}

	/* Only quarantine to DSQ_BG if task is actually allowed on the quarantine core */
	if ((cls == CLS_AUDIO || cls == CLS_BG_NOISE) && is_game_active(now) &&
	    (cpu_allowed(p, bg_cpu_a) || (bg_cpu_b >= 0 && cpu_allowed(p, bg_cpu_b)))) {
		scx_bpf_dsq_insert(p, DSQ_BG, SLICE_BG, enq_flags);
		__sync_fetch_and_add(&stat_bg_quarantined, 1);
		if (!(enq_flags & SCX_ENQ_CPU_SELECTED))
			kick_idle_for_task(p, guard);
		return;
	}

	scx_bpf_dsq_insert(p, DSQ_SYS, SLICE_IDLE_SYS, enq_flags);
	if (!(enq_flags & SCX_ENQ_CPU_SELECTED))
		kick_idle_for_task(p, guard);
}

void SCX_OPS(source2_dispatch, s32 cpu, struct task_struct *prev)
{
	u64 now = scx_bpf_now();
	bool active = is_game_active(now);
	u32 zero = 0;
	u64 *cnt_p = bpf_map_lookup_elem(&disp_cnt_map, &zero);
	u64 cnt = 0;
	if (cnt_p)
		cnt = ++(*cnt_p);

	/* 1. Always serve DSQ_MAINTHRD first */
	if (scx_bpf_dsq_move_to_local(DSQ_MAINTHRD))
		return;

	/* 2. Dynamic 1-Core SMT Sibling Guard: while MainThrd runs on its golden core,
	 *    leave its SMT sibling quiet so MainThrd gets 100% of core execution resources. */
	if (active && enable_smt_guard && mainthrd_sibling >= 0 &&
	    cpu == mainthrd_sibling && mainthrd_running) {
		__sync_fetch_and_add(&stat_smt_guard_defers, 1);
		return;
	}

	/* 3. Quarantine core serves BG + AudioMixer + System tasks first */
	if (active && is_bg_cpu(cpu)) {
		if ((cnt & 1ULL) == 0 && scx_bpf_dsq_move_to_local(DSQ_SYS))
			return;
		if (scx_bpf_dsq_move_to_local(DSQ_BG))
			return;
		if (scx_bpf_dsq_move_to_local(DSQ_SYS))
			return;
		if (scx_bpf_dsq_move_to_local(DSQ_VKRENDER))
			return;
		scx_bpf_dsq_move_to_local(DSQ_GLOBPOOL);
		return;
	}

	/* 4. Compute cores: bounded anti-starvation guarantees DSQ_SYS (every 4th)
	 *    and DSQ_BG overflow (every 8th) can never starve even at 100% combat load. */
	if ((cnt & 3ULL) == 0 && scx_bpf_dsq_move_to_local(DSQ_SYS))
		return;
	if (scx_bpf_dsq_move_to_local(DSQ_VKRENDER))
		return;
	if (scx_bpf_dsq_move_to_local(DSQ_GLOBPOOL))
		return;
	if (scx_bpf_dsq_move_to_local(DSQ_SYS))
		return;
	if (!active || (cnt & 7ULL) == 0)
		scx_bpf_dsq_move_to_local(DSQ_BG);
}

void SCX_OPS(source2_running, struct task_struct *p)
{
	if (classify_task(p) == CLS_MAINTHRD && scx_bpf_task_cpu(p) == mainthrd_cpu) {
		mainthrd_pid = p->pid;
		mainthrd_running = 1;
		game_last_active_ns = scx_bpf_now();
	}
}

void SCX_OPS(source2_stopping, struct task_struct *p, bool runnable)
{
	if (p->pid == mainthrd_pid || (mainthrd_running && scx_bpf_task_cpu(p) == mainthrd_cpu)) {
		mainthrd_running = 0;
		mainthrd_pid = 0;
		/* Only wake SMT sibling when MainThrd actually blocked (!runnable),
		 * NOT on 4ms slice-tick rollover while MainThrd stays runnable. */
		if (!runnable && enable_smt_guard && mainthrd_sibling >= 0 &&
		    (scx_bpf_dsq_nr_queued(DSQ_GLOBPOOL) > 0 ||
		     scx_bpf_dsq_nr_queued(DSQ_VKRENDER) > 0 ||
		     scx_bpf_dsq_nr_queued(DSQ_SYS) > 0)) {
			scx_bpf_kick_cpu(mainthrd_sibling, 0);
			__sync_fetch_and_add(&stat_smt_sibling_kicks, 1);
		}
	}
}

void SCX_OPS(source2_exit, struct scx_exit_info *ei)
{
	uei_kind = ei->kind;
	uei_exited = 1;
}

s32 SCX_OPS_SLEEPABLE(source2_init)
{
	s32 err;

	err = scx_bpf_create_dsq(DSQ_MAINTHRD, -1);
	if (err) return err;
	err = scx_bpf_create_dsq(DSQ_VKRENDER, -1);
	if (err) return err;
	err = scx_bpf_create_dsq(DSQ_GLOBPOOL, -1);
	if (err) return err;
	err = scx_bpf_create_dsq(DSQ_BG, -1);
	if (err) return err;
	err = scx_bpf_create_dsq(DSQ_SYS, -1);
	if (err) return err;

	return 0;
}

SEC(".struct_ops.link")
struct sched_ext_ops source2_ops = {
	.select_cpu = (void *)source2_select_cpu,
	.enqueue    = (void *)source2_enqueue,
	.dispatch   = (void *)source2_dispatch,
	.running    = (void *)source2_running,
	.stopping   = (void *)source2_stopping,
	.init       = (void *)source2_init,
	.exit       = (void *)source2_exit,
	.flags      = SCX_OPS_KEEP_BUILTIN_IDLE,
	.timeout_ms = 5000,
	.name       = "scx_source2",
};
