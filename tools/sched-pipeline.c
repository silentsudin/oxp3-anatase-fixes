// SPDX-License-Identifier: MIT
// sched-pipeline - a game-shaped CPU workload for comparing schedulers on hybrid CPUs.
//
// GravityMark cannot judge P/E placement: its frame rate hardly depends on which core its frame
// thread runs on (2026-11-27: 97.9 fps on a P-core 99 % of the time, 96.9 fps at 17 %). Elden Ring
// can: its main thread and render worker hand each frame to each other, both run fixed work per
// frame, and the GPU waits on them. This reproduces that shape:
//
//   main   : simulate frame N (fixed work), hand it to render, wait until render took it
//   render : wait for a frame, build it (fixed work), "submit" (sleep = GPU time), signal done
//   spin   : N threads that never sleep (Easy Anti-Cheat's thread, a shader compiler)
//
// Fixed work means a faster core finishes sooner, so frames per second follow the cores the two
// threads get. Per-thread task-clock counters measure CPU time spent on the nominated P-cores.
//
//   cc -O2 -pthread -o sched-pipeline tools/sched-pipeline.c
//   ./sched-pipeline [-s seconds] [-w warmup_s] [-m main_kiter] [-r render_kiter] [-g gpu_us]
//                    [-n spinners] [-p 0-1] [-c frame_cpus] [-C spinner_cpus]
//
// -m/-r are thousands of work iterations per frame, fixed, so every run does the same work (about
// 6.5 and 5.5 ms on a P-core at 4.7 GHz with the defaults). Output: one line of key=value pairs
// (fps, 1% low, frame time percentiles, % of each thread's CPU time on the -p cores).
// -w (default 10 s) runs the pipeline before measuring: hhd's Smart CPU boost changes the core
// clocks within the first seconds of a load, and a measurement across that change compares clocks,
// not schedulers. -c / -C pin the frame threads / the spinners to a CPU range (references only:
// "-c 0-1 -C 2-9" is the placement a hybrid-aware scheduler should find on its own).
#define _GNU_SOURCE
#include <errno.h>
#include <linux/perf_event.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

static double now_s(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return ts.tv_sec + ts.tv_nsec / 1e9;
}

static _Thread_local volatile uint64_t sink;

// integer and memory mix, so IPC differences between core types show up
static void work(uint64_t iters)
{
	static _Thread_local volatile uint32_t buf[16384];
	uint64_t x = 88172645463325252ull;
	for (uint64_t i = 0; i < iters; i++) {
		x ^= x << 13;
		x ^= x >> 7;
		x ^= x << 17;
		buf[x & 16383] += (uint32_t)x;
	}
	sink += x + buf[7];
}

static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cv_ready = PTHREAD_COND_INITIALIZER, cv_taken = PTHREAD_COND_INITIALIZER;
static int frame_ready, stop;
static uint64_t main_iters, render_iters;
static long gpu_us;
static atomic_int stop_spin;

#define MAX_FRAMES 200000
static double frame_t[MAX_FRAMES];
/* Main reads all counters after the workers have opened them and before teardown. */
struct residency {
	int total_fd;
	int *p_fds;
	uint64_t start_p, start_total;
	double on_p;
};

static int pfirst = 0, plast = 1;
static pthread_barrier_t counters_ready;

static int open_task_clock(int cpu)
{
	struct perf_event_attr attr = {
		.type = PERF_TYPE_SOFTWARE,
		.size = sizeof(attr),
		.config = PERF_COUNT_SW_TASK_CLOCK,
		.exclude_kernel = 1,
		.exclude_hv = 1,
	};
	int fd = syscall(SYS_perf_event_open, &attr, 0, cpu, -1, PERF_FLAG_FD_CLOEXEC);
	if (fd < 0) {
		perror("open per-thread perf task-clock");
		exit(EXIT_FAILURE);
	}
	return fd;
}

static void open_counters(struct residency *r)
{
	r->p_fds = calloc(plast - pfirst + 1, sizeof(*r->p_fds));
	if (!r->p_fds) {
		perror("allocate P-core counters");
		exit(EXIT_FAILURE);
	}
	r->total_fd = open_task_clock(-1);
	for (int cpu = pfirst; cpu <= plast; cpu++)
		r->p_fds[cpu - pfirst] = open_task_clock(cpu);
	pthread_barrier_wait(&counters_ready);
}

static uint64_t read_counter(int fd)
{
	uint64_t ns;
	ssize_t n;
	do {
		n = read(fd, &ns, sizeof(ns));
	} while (n < 0 && errno == EINTR);
	if (n != sizeof(ns)) {
		fprintf(stderr, "could not read perf task-clock counter\n");
		exit(EXIT_FAILURE);
	}
	return ns;
}

static void snapshot(struct residency *r, int count, int finish)
{
	for (int i = 0; i < count; i++) {
		uint64_t p_ns = 0;
		uint64_t total_ns = read_counter(r[i].total_fd);
		for (int cpu = pfirst; cpu <= plast; cpu++)
			p_ns += read_counter(r[i].p_fds[cpu - pfirst]);

		if (!finish) {
			r[i].start_total = total_ns;
			r[i].start_p = p_ns;
			continue;
		}
		total_ns -= r[i].start_total;
		p_ns -= r[i].start_p;
		if (!total_ns) {
			fprintf(stderr, "thread %d recorded no CPU time\n", i);
			exit(EXIT_FAILURE);
		}
		/* Sequential reads can differ by a few microseconds at the boundaries. */
		r[i].on_p = p_ns >= total_ns ? 100.0 : 100.0 * p_ns / total_ns;
	}
}

static void *render_fn(void *arg)
{
	pthread_setname_np(pthread_self(), "pl-render");
	open_counters(arg);
	for (;;) {
		pthread_mutex_lock(&mu);
		while (!frame_ready && !stop)
			pthread_cond_wait(&cv_ready, &mu);
		if (stop) {
			pthread_mutex_unlock(&mu);
			return NULL;
		}
		frame_ready = 0;
		pthread_cond_signal(&cv_taken);
		pthread_mutex_unlock(&mu);
		work(render_iters);
		if (gpu_us > 0)
			usleep(gpu_us);
	}
}

static void *spin_fn(void *arg)
{
	pthread_setname_np(pthread_self(), "pl-spin");
	open_counters(arg);
	uint64_t x = 1;
	while (!atomic_load_explicit(&stop_spin, memory_order_relaxed))
		x = x * 6364136223846793005ull + 1;
	sink += x;
	return NULL;
}

static void parse_range(const char *range, int *first, int *last)
{
	char extra;
	int a, b;
	if (sscanf(range, "%d-%d%c", &a, &b, &extra) != 2) {
		if (sscanf(range, "%d%c", &a, &extra) != 1)
			goto invalid;
		b = a;
	}
	if (a < 0 || b < a || b >= CPU_SETSIZE)
		goto invalid;
	*first = a;
	*last = b;
	return;
invalid:
	fprintf(stderr, "invalid CPU range: %s\n", range);
	exit(EXIT_FAILURE);
}

static void pin(pthread_t t, const char *range)
{
	int a, b;
	cpu_set_t set;
	if (!range)
		return;
	parse_range(range, &a, &b);
	CPU_ZERO(&set);
	for (int c = a; c <= b; c++)
		CPU_SET(c, &set);
	int err = pthread_setaffinity_np(t, sizeof(set), &set);
	if (err) {
		fprintf(stderr, "could not pin to %s: %s\n", range, strerror(err));
		exit(EXIT_FAILURE);
	}
}

static int cmp_d(const void *a, const void *b)
{
	double x = *(const double *)a, y = *(const double *)b;
	return x < y ? -1 : x > y;
}

int main(int argc, char **argv)
{
	double seconds = 60, warmup = 10;
	long main_k = 4700, render_k = 4000;
	int spinners = 0, opt;
	const char *pin_frame = NULL, *pin_spin = NULL;
	gpu_us = 4000;
	while ((opt = getopt(argc, argv, "s:w:m:r:g:n:p:c:C:")) != -1) {
		switch (opt) {
		case 's': seconds = atof(optarg); break;
		case 'w': warmup = atof(optarg); break;
		case 'c': pin_frame = optarg; break;
		case 'C': pin_spin = optarg; break;
		case 'm': main_k = atol(optarg); break;
		case 'r': render_k = atol(optarg); break;
		case 'g': gpu_us = atol(optarg); break;
		case 'n': spinners = atoi(optarg); break;
		case 'p': parse_range(optarg, &pfirst, &plast); break;
		default:
			fprintf(stderr, "usage: %s [-s sec] [-w warmup_s] [-m main_kiter] [-r render_kiter] [-g gpu_us] [-n spinners] [-p 0-1] [-c cpus] [-C cpus]\n", argv[0]);
			return 2;
		}
	}
	if (!(seconds > 0) || !(warmup >= 0) || spinners < 0 || spinners > 64 ||
	    main_k <= 0 || render_k <= 0 || gpu_us < 0)
		return 2;
	main_iters = (uint64_t)main_k * 1000;
	render_iters = (uint64_t)render_k * 1000;

	pthread_t spin[64], rt;
	struct residency threads[66] = {0};
	if (pthread_barrier_init(&counters_ready, NULL, 2 + spinners))
		return EXIT_FAILURE;
	for (int i = 0; i < spinners; i++) {
		if (pthread_create(&spin[i], NULL, spin_fn, &threads[i + 2]))
			return EXIT_FAILURE;
		pin(spin[i], pin_spin);
	}
	if (pthread_create(&rt, NULL, render_fn, &threads[1]))
		return EXIT_FAILURE;
	pin(rt, pin_frame);
	pin(pthread_self(), pin_frame);
	pthread_setname_np(pthread_self(), "pl-main");
	open_counters(&threads[0]);

	usleep(500000);                 // let the spinners settle first, as in the game
	double warmup_end = now_s() + warmup;
	double t0 = 0, prev = 0;
	int nframes = 0;
	while (nframes < MAX_FRAMES) {
		double now = now_s();
		if (!t0 && now >= warmup_end) {
			snapshot(threads, spinners + 2, 0);
			t0 = prev = now_s();
		}
		if (t0 && now >= t0 + seconds)
			break;
		work(main_iters);
		pthread_mutex_lock(&mu);
		frame_ready = 1;
		pthread_cond_signal(&cv_ready);
		while (frame_ready)
			pthread_cond_wait(&cv_taken, &mu);
		pthread_mutex_unlock(&mu);
		if (t0) {
			double t = now_s();
			frame_t[nframes++] = (t - prev) * 1e3;
			prev = t;
		}
	}
	double total = prev - t0;
	snapshot(threads, spinners + 2, 1);
	pthread_mutex_lock(&mu);
	stop = 1;
	pthread_cond_broadcast(&cv_ready);
	pthread_mutex_unlock(&mu);
	pthread_join(rt, NULL);
	atomic_store(&stop_spin, 1);
	for (int i = 0; i < spinners; i++)
		pthread_join(spin[i], NULL);

	for (int i = 0; i < spinners + 2; i++) {
		close(threads[i].total_fd);
		for (int cpu = pfirst; cpu <= plast; cpu++)
			close(threads[i].p_fds[cpu - pfirst]);
		free(threads[i].p_fds);
	}
	pthread_barrier_destroy(&counters_ready);
	qsort(frame_t, nframes, sizeof(double), cmp_d);
	double p50 = frame_t[nframes / 2], p99 = frame_t[(int)(nframes * 0.99)];
	// 1% low: the average fps of the slowest 1 % of frames
	int k = nframes / 100 ? nframes / 100 : 1;
	double slow = 0;
	for (int i = nframes - k; i < nframes; i++)
		slow += frame_t[i];
	printf("fps=%.2f low1=%.2f p50_ms=%.2f p99_ms=%.2f main_on_p=%.2f render_on_p=%.2f "
	       "frames=%d spinners=%d main_kiter=%ld render_kiter=%ld gpu_us=%ld",
	       nframes / total, 1000.0 / (slow / k), p50, p99, threads[0].on_p,
	       threads[1].on_p, nframes, spinners, main_k, render_k, gpu_us);
	for (int i = 0; i < spinners; i++)
		printf(" spin%d_on_p=%.2f", i, threads[i + 2].on_p);
	putchar('\n');
	return 0;
}
