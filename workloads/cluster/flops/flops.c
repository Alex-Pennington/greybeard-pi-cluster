/* flops: floating-point throughput of one CPU, for comparing the Pi boards with the x86 hosts.
 *
 *   flops --variant portable|tuned --task-id ID --seed N --attempt-dir DIR [--reps R] [--iters-percent P]
 *
 * Runs every kernel of kernels.c R times (default 7) on fixed data and writes DIR/flops.json: per kernel
 * the time of each repeat, the counted operations, a checksum of the result and a residual; and the host
 * facts it may read. A rate is counted operations over elapsed seconds. The data never depends on the
 * seed, the host or the clock, so every task has the same known answer; the seed only names the repeat.
 * P scales the iterations of a repeat for a quick trial (the cluster's tasks run at 100).
 *
 * Exit 0: flops.json was written, whatever it measured. Exit 2: nothing was written.
 *
 * This file is always compiled with -O2 -fno-fast-math -ffp-contract=off, so the data, the twiddle
 * tables and the checks are the same in every build. Only kernels.c differs between the two variants.
 * Standard C library only; no threads, no network, no file but flops.json is written.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <float.h>
#include <gnu/libc-version.h>
#include <math.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/utsname.h>
#include <time.h>
#include "kernels.h"

#ifndef FLAGS_PORTABLE
#define FLAGS_PORTABLE "unknown"
#endif
#ifndef FLAGS_TUNED
#define FLAGS_TUNED "unknown"
#endif
#ifndef SOURCE_SHA256
#define SOURCE_SHA256 "unknown"
#endif
#if defined(__aarch64__)
#include <sys/auxv.h>
#define BUILD_ARCH "aarch64"
#elif defined(__x86_64__)
#define BUILD_ARCH "x86_64"
#else
#error "flops builds for aarch64 and x86_64 only"
#endif

#define MAXREPS 31
#define NKERNELS 11
#define TRIAD_N ((size_t)1 << 22)       /* 32 MiB per array, 96 MiB for the three */

struct result {
    const char *name, *unit;            /* unit of ops: flops, calls or bytes */
    int n, has_residual, ok;
    long iters;
    double ops;                         /* per iteration */
    double t[MAXREPS];                  /* seconds per repeat, kernel calls only */
    uint64_t hash;
    double value, residual;
};

static const struct kernels *K;
static int reps = 7, percent = 100;

static void die(const char *why)
{
    fprintf(stderr, "flops: %s\n", why);
    exit(2);
}

static void *get(size_t bytes)
{
    void *p = aligned_alloc(64, (bytes + 63) & ~(size_t)63);
    if (!p)
        die("out of memory");
    return p;
}

static double now(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (double)t.tv_sec + 1e-9 * (double)t.tv_nsec;
}

/* xorshift64*: the same stream on every host. uniform() is exact: a 53-bit integer times 2^-53. */
static uint64_t rng_state;

static double uniform(void)
{
    rng_state ^= rng_state >> 12;
    rng_state ^= rng_state << 25;
    rng_state ^= rng_state >> 27;
    return (double)((rng_state * UINT64_C(0x2545F4914F6CDD1D)) >> 11) * 0x1p-53 - 0.5;
}

/* FNV-1a over 64-bit little-endian words; every checked result is a whole number of them. */
static uint64_t hash64(const void *data, size_t bytes)
{
    const unsigned char *p = data;
    uint64_t h = UINT64_C(0xcbf29ce484222325), w;
    for (size_t i = 0; i + 8 <= bytes; i += 8) {
        memcpy(&w, p + i, 8);
        h = (h ^ w) * UINT64_C(0x100000001b3);
    }
    return h;
}

static long scaled(long iters)
{
    long n = iters * percent / 100;
    return n < 1 ? 1 : n;
}

/* One untimed warm-up iteration, then `reps` repeats of `iters` iterations. Only run() is timed. */
static void bench(struct result *r, void (*prep)(void *), void (*run)(void *), void *ctx)
{
    if (prep)
        prep(ctx);
    run(ctx);
    for (int rep = 0; rep < reps; rep++) {
        double sum = 0.0;
        for (long i = 0; i < r->iters; i++) {
            if (prep)
                prep(ctx);
            double t0 = now();
            run(ctx);
            sum += now() - t0;
        }
        r->t[rep] = sum;
    }
}

/* ---- LU ---- */
struct lu { int n, info, *ipvt; double *a0, *a, *b0, *b; };

static void lu_prep(void *p)
{
    struct lu *c = p;
    memcpy(c->a, c->a0, sizeof(double) * (size_t)c->n * c->n);
    memcpy(c->b, c->b0, sizeof(double) * c->n);
}

static void lu_run(void *p)
{
    struct lu *c = p;
    c->info = K->lu_d(c->a, c->n, c->ipvt, c->b);
}

static void lu(struct result *r, const char *name, int n, long iters)
{
    size_t nn = (size_t)n * n;
    struct lu c = {n, 0, get(sizeof(int) * n), get(8 * nn), get(8 * nn), get(8 * n), get(8 * n)};
    double amax = 0.0, xmax = 0.0, rmax = 0.0, sum = 0.0, dn = n;
    rng_state = UINT64_C(0x9E3779B97F4A7C15) + (uint64_t)n;
    for (size_t i = 0; i < nn; i++) {
        c.a0[i] = uniform();
        if (fabs(c.a0[i]) > amax)
            amax = fabs(c.a0[i]);
    }
    for (int i = 0; i < n; i++) {           /* b = A times a vector of ones, so x is close to ones */
        double s = 0.0;
        for (int j = 0; j < n; j++)
            s += c.a0[i + (size_t)j * n];
        c.b0[i] = s;
    }
    /* Factor: n - 1 reciprocals, n (n - 1) / 2 scalings, 2 sum of k^2 for k < n in the updates.
     * Solve: n (n - 1) forward, n divisions and n (n - 1) backward. */
    r->name = name; r->unit = "flops"; r->n = n; r->iters = scaled(iters);
    r->ops = (dn - 1) + dn * (dn - 1) / 2 + (dn - 1) * dn * (2 * dn - 1) / 3 + 2 * dn * (dn - 1) + dn;
    bench(r, lu_prep, lu_run, &c);
    for (int i = 0; i < n; i++) {
        double s = -c.b0[i];
        for (int j = 0; j < n; j++)
            s += c.a0[i + (size_t)j * n] * c.b[j];
        if (fabs(s) > rmax)
            rmax = fabs(s);
        if (fabs(c.b[i]) > xmax)
            xmax = fabs(c.b[i]);
        sum += c.b[i];
    }
    r->hash = hash64(c.b, 8 * (size_t)n);
    r->value = sum;
    r->residual = rmax / (dn * amax * xmax * DBL_EPSILON);     /* Linpack's normalised residual */
    r->has_residual = 1;
    r->ok = c.info == 0 && r->residual < 30.0;
    free(c.ipvt); free(c.a0); free(c.a); free(c.b0); free(c.b);
}

/* ---- complex single FIR ---- */
struct fir { int taps, nout; float *x, *h, *y; };

static void fir_run(void *p)
{
    struct fir *c = p;
    K->fir_cf(c->x, c->h, c->y, c->taps, c->nout);
}

static void fir(struct result *r, const char *name, int taps, int nout, long iters)
{
    struct fir c = {taps, nout, get(8 * (size_t)(nout + taps)), get(8 * (size_t)taps), get(8 * (size_t)nout)};
    double sum = 0.0, worst = 0.0, scale = 0.0;
    rng_state = UINT64_C(0xD1B54A32D192ED03);
    for (int i = 0; i < 2 * (nout + taps); i++)
        c.x[i] = (float)uniform();
    for (int i = 0; i < 2 * taps; i++)
        c.h[i] = (float)uniform();
    r->name = name; r->unit = "flops"; r->n = taps; r->iters = scaled(iters);
    r->ops = 8.0 * taps * nout;             /* per tap: 4 multiplies, 2 to combine them, 2 to accumulate */
    bench(r, NULL, fir_run, &c);
    for (int i = 0; i < 2 * nout; i++)
        sum += fabs((double)c.y[i]);
    for (int s = 0; s < 16; s++) {          /* 16 outputs again, in double precision */
        int k = s * (nout / 16);
        double ar = 0.0, ai = 0.0;
        for (int j = 0; j < taps; j++) {
            double hr = c.h[2 * j], hi = c.h[2 * j + 1], xr = c.x[2 * (k + j)], xi = c.x[2 * (k + j) + 1];
            ar += hr * xr - hi * xi;
            ai += hr * xi + hi * xr;
        }
        double e = fabs(ar - (double)c.y[2 * k]) + fabs(ai - (double)c.y[2 * k + 1]);
        if (e > worst)
            worst = e;
        if (fabs(ar) + fabs(ai) > scale)
            scale = fabs(ar) + fabs(ai);
    }
    r->hash = hash64(c.y, 8 * (size_t)nout);
    r->value = sum;
    r->residual = worst / scale;
    r->has_residual = 1;
    r->ok = r->residual < 1e-4;
    free(c.x); free(c.h); free(c.y);
}

/* ---- complex double Cholesky ---- */
struct chol { int n, info; double *a0, *a, *b0, *b, *invd; };

static void chol_prep(void *p)
{
    struct chol *c = p;
    memcpy(c->a, c->a0, 16 * (size_t)c->n * c->n);
    memcpy(c->b, c->b0, 16 * (size_t)c->n);
}

static void chol_run(void *p)
{
    struct chol *c = p;
    c->info = K->chol_cd(c->a, c->b, c->invd, c->n);
}

static void chol(struct result *r, const char *name, int n, long iters)
{
    size_t nn = (size_t)n * n;
    struct chol c = {n, 0, get(16 * nn), get(16 * nn), get(16 * (size_t)n), get(16 * (size_t)n), get(8 * (size_t)n)};
    double *m = get(16 * nn), amax = 0.0, xmax = 0.0, rmax = 0.0, sum = 0.0, dn = n;
    rng_state = UINT64_C(0xA24BAED4963EE407);
    for (size_t i = 0; i < 2 * nn; i++)
        m[i] = uniform();
    for (int i = 0; i < 2 * n; i++)
        c.b0[i] = uniform();
    for (int i = 0; i < n; i++)             /* A = M^H M + n I: Hermitian and positive definite */
        for (int j = 0; j < n; j++) {
            double sr = i == j ? dn : 0.0, si = 0.0;
            for (int k = 0; k < n; k++) {
                double ar = m[2 * ((size_t)k * n + i)], ai = -m[2 * ((size_t)k * n + i) + 1];
                double br = m[2 * ((size_t)k * n + j)], bi = m[2 * ((size_t)k * n + j) + 1];
                sr += ar * br - ai * bi;
                si += ar * bi + ai * br;
            }
            c.a0[2 * ((size_t)i * n + j)] = sr;
            c.a0[2 * ((size_t)i * n + j) + 1] = i == j ? 0.0 : si;
            if (fabs(sr) + fabs(si) > amax)
                amax = fabs(sr) + fabs(si);
        }
    /* Factor, column j < n: 4 j for the pivot sum, sqrt and reciprocal, then (n - 1 - j) (8 j + 2).
     * Two triangular solves: 8 n (n - 1) / 2 + 2 n each. */
    r->name = name; r->unit = "flops"; r->n = n; r->iters = scaled(iters);
    r->ops = 0.0;
    for (int j = 0; j < n; j++)
        r->ops += 4.0 * j + 2.0 + (double)(n - 1 - j) * (8.0 * j + 2.0);
    r->ops += 2.0 * (4.0 * dn * (dn - 1) + 2.0 * dn);
    bench(r, chol_prep, chol_run, &c);
    for (int i = 0; i < n; i++) {
        double sr = -c.b0[2 * i], si = -c.b0[2 * i + 1];
        for (int j = 0; j < n; j++) {
            double ar = c.a0[2 * ((size_t)i * n + j)], ai = c.a0[2 * ((size_t)i * n + j) + 1];
            sr += ar * c.b[2 * j] - ai * c.b[2 * j + 1];
            si += ar * c.b[2 * j + 1] + ai * c.b[2 * j];
        }
        double x = fabs(c.b[2 * i]) + fabs(c.b[2 * i + 1]);
        if (fabs(sr) + fabs(si) > rmax)
            rmax = fabs(sr) + fabs(si);
        if (x > xmax)
            xmax = x;
        sum += x;
    }
    r->hash = hash64(c.b, 16 * (size_t)n);
    r->value = sum;
    r->residual = rmax / (dn * amax * xmax * DBL_EPSILON);
    r->has_residual = 1;
    r->ok = c.info == 0 && r->residual < 30.0;
    free(c.a0); free(c.a); free(c.b0); free(c.b); free(c.invd); free(m);
}

/* ---- FFT ---- */
/* Twiddles exp(-2 pi i j / n), j < n / 2, without libm: the root of each level by the half-angle
 * formulas (add, multiply, divide and sqrt are correctly rounded everywhere), then each odd multiple
 * from the even one before it. So the table has the same bits on every host. */
static void twiddles(double *w, int n)
{
    double c = 0.0, s = 1.0;                /* exp(i pi / 2), the root of level 2 (4 points) */
    w[0] = 1.0;
    w[1] = 0.0;
    for (int size = 4; size <= n; size <<= 1) {
        if (size > 4) {
            c = sqrt((1.0 + c) / 2.0);
            s = s / (2.0 * c);
        }
        int step = n / size;
        for (int j = step; j < n / 2; j += 2 * step) {
            double pr = w[2 * (j - step)], pi = w[2 * (j - step) + 1];
            w[2 * j] = pr * c + pi * s;     /* times exp(-i angle) */
            w[2 * j + 1] = pi * c - pr * s;
        }
    }
}

struct fft { int n, single; void *x0, *x, *wf, *wi; uint32_t *rev; };

static void fft_prep(void *p)
{
    struct fft *c = p;
    memcpy(c->x, c->x0, (c->single ? 8 : 16) * (size_t)c->n);
}

static void fft_run(void *p)                /* forward, then inverse (unscaled) */
{
    struct fft *c = p;
    if (c->single) {
        K->fft_cf(c->x, c->wf, c->rev, c->n);
        K->fft_cf(c->x, c->wi, c->rev, c->n);
    } else {
        K->fft_cd(c->x, c->wf, c->rev, c->n);
        K->fft_cd(c->x, c->wi, c->rev, c->n);
    }
}

static void fft(struct result *r, const char *name, int n, int single, long iters)
{
    size_t item = single ? 4 : 8, m = (size_t)n;
    struct fft c = {n, single, get(2 * item * m), get(2 * item * m), get(item * m), get(item * m), get(4 * m)};
    double *w = get(8 * m), in = 0.0, out = 0.0, worst = 0.0;
    int bits = 0;
    while ((1 << bits) < n)
        bits++;
    for (int i = 0; i < n; i++) {
        uint32_t v = 0;
        for (int b = 0; b < bits; b++)
            v |= (uint32_t)((i >> b) & 1) << (bits - 1 - b);
        c.rev[i] = v;
    }
    twiddles(w, n);
    rng_state = UINT64_C(0x8CB92BA72F3D8DD7) + (uint64_t)n;
    for (int i = 0; i < 2 * n; i++) {
        double v = uniform();
        if (single)
            ((float *)c.x0)[i] = (float)v;
        else
            ((double *)c.x0)[i] = v;
    }
    for (int i = 0; i < n; i++) {
        double wr = w[i], wi = i & 1 ? -w[i] : w[i];        /* the inverse table is the conjugate */
        if (single) {
            ((float *)c.wf)[i] = (float)wr;
            ((float *)c.wi)[i] = (float)wi;
        } else {
            ((double *)c.wf)[i] = wr;
            ((double *)c.wi)[i] = wi;
        }
    }
    r->name = name; r->unit = "flops"; r->n = n; r->iters = scaled(iters);
    r->ops = 2.0 * 10.0 * (n / 2) * bits;   /* two transforms of n / 2 log2(n) butterflies, 10 each */
    bench(r, fft_prep, fft_run, &c);
    for (int i = 0; i < 2 * n; i++) {       /* the round trip must return the input times n */
        double a = single ? ((float *)c.x0)[i] : ((double *)c.x0)[i];
        double b = single ? ((float *)c.x)[i] : ((double *)c.x)[i];
        if (fabs(b / n - a) > worst)
            worst = fabs(b / n - a);
        in += a * a;
    }
    fft_prep(&c);                           /* one forward transform more, untimed, for the checksum */
    if (single)
        K->fft_cf(c.x, c.wf, c.rev, n);
    else
        K->fft_cd(c.x, c.wf, c.rev, n);
    for (int i = 0; i < 2 * n; i++) {
        double b = single ? ((float *)c.x)[i] : ((double *)c.x)[i];
        out += b * b;
    }
    for (int s = 0; s < 4; s++) {           /* four bins again, summed directly with libm's sin and cos */
        int k = (s * (n / 4 + 2) + 1) % n;
        double dr = 0.0, di = 0.0;
        for (int j = 0; j < n; j++) {
            double angle = -6.283185307179586 * (double)(((long long)k * j) % n) / n;
            double xr = single ? ((float *)c.x0)[2 * j] : ((double *)c.x0)[2 * j];
            double xi = single ? ((float *)c.x0)[2 * j + 1] : ((double *)c.x0)[2 * j + 1];
            dr += xr * cos(angle) - xi * sin(angle);
            di += xr * sin(angle) + xi * cos(angle);
        }
        double br = single ? ((float *)c.x)[2 * k] : ((double *)c.x)[2 * k];
        double bi = single ? ((float *)c.x)[2 * k + 1] : ((double *)c.x)[2 * k + 1];
        double e = (fabs(br - dr) + fabs(bi - di)) / sqrt(in);
        if (e > worst)
            worst = e;
    }
    r->hash = hash64(c.x, 2 * item * m);
    r->value = out / (n * in);              /* Parseval: 1 */
    r->residual = worst;                    /* the larger of the round trip's error and the four bins' */
    r->has_residual = 1;
    r->ok = worst < (single ? 1e-4 : 1e-12) && fabs(r->value - 1.0) < (single ? 1e-4 : 1e-12);
    free(c.x0); free(c.x); free(c.wf); free(c.wi); free(c.rev); free(w);
}

/* ---- transcendental ---- */
struct trans { int n, single; void *u, *v; double acc; };

static void trans_run(void *p)
{
    struct trans *c = p;
    c->acc = c->single ? K->trans_f(c->u, c->v, c->n) : K->trans_d(c->u, c->v, c->n);
}

static void trans(struct result *r, const char *name, int n, int single, long iters)
{
    size_t item = single ? 4 : 8;
    struct trans c = {n, single, get(item * (size_t)n), get(item * (size_t)n), 0.0};
    rng_state = UINT64_C(0xF1357AEA2E62A9C5);
    for (int i = 0; i < n; i++) {
        double u = uniform(), v = uniform();
        if (single) {
            ((float *)c.u)[i] = (float)u;
            ((float *)c.v)[i] = (float)v;
        } else {
            ((double *)c.u)[i] = u;
            ((double *)c.v)[i] = v;
        }
    }
    r->name = name; r->unit = "calls"; r->n = n; r->iters = scaled(iters);
    r->ops = 4.0 * n;                       /* sin, cos, exp and atan2 of each element */
    bench(r, NULL, trans_run, &c);
    r->hash = hash64(&c.acc, 8);
    r->value = c.acc;
    r->ok = isfinite(c.acc) != 0;
    free(c.u); free(c.v);
}

/* ---- STREAM triad ---- */
struct triad { size_t n; double *a, *b, *c; };

static void triad_run(void *p)
{
    struct triad *c = p;
    K->triad(c->a, c->b, c->c, 3.0, c->n);
}

static void triad(struct result *r, const char *name, size_t n, long iters)
{
    struct triad c = {n, get(8 * n), get(8 * n), get(8 * n)};
    double sum = 0.0, want = 0.0;
    for (size_t i = 0; i < n; i++) {        /* small multiples of 1/4: b + 3 c is exact, fused or not */
        c.a[i] = 0.0;
        c.b[i] = (double)(i & 1023) * 0.5;
        c.c[i] = (double)(i & 511) * 0.25;
        want += (double)(i & 1023) * 0.5 + 3.0 * ((double)(i & 511) * 0.25);
    }
    r->name = name; r->unit = "bytes"; r->n = (int)n; r->iters = scaled(iters);
    r->ops = 24.0 * (double)n;              /* STREAM's count: three arrays of 8-byte words */
    bench(r, NULL, triad_run, &c);
    for (size_t i = 0; i < n; i++)
        sum += c.a[i];
    r->hash = hash64(c.a, 8 * n);
    r->value = sum;
    r->residual = fabs(sum - want);
    r->has_residual = 1;
    r->ok = sum == want;
    free(c.a); free(c.b); free(c.c);
}

/* ---- host facts: each is optional, and a confined slot hides most of /sys and /proc ---- */
static size_t slurp(const char *path, char *buf, size_t size)
{
    FILE *f = fopen(path, "r");
    size_t n = 0;
    if (f) {
        n = fread(buf, 1, size - 1, f);
        fclose(f);
    }
    buf[n] = 0;
    return n;
}

static double number(const char *path)       /* the first number in a small file, or NAN */
{
    char buf[64], *end;
    if (!slurp(path, buf, sizeof buf))
        return NAN;
    double v = strtod(buf, &end);
    return end == buf ? NAN : v;
}

struct host {
    char machine[66], cpu_model[160], board_model[160], revision[40], features[96];
    int cpus_listed, cpu;
};

static char cpuinfo[1 << 18];

/* The value of the first line of /proc/cpuinfo named `key` at or after `from`, trimmed, into out. */
static const char *field(const char *from, const char *key, char *out, size_t size)
{
    size_t klen = strlen(key);
    for (const char *line = from; line && *line; line = strchr(line, '\n') ? strchr(line, '\n') + 1 : NULL) {
        if (strncmp(line, key, klen))
            continue;
        const char *p = line + klen;
        while (*p == ' ' || *p == '\t')
            p++;
        if (*p != ':')
            continue;
        p++;
        while (*p == ' ')
            p++;
        size_t n = strcspn(p, "\n");
        if (n >= size)
            n = size - 1;
        memmove(out, p, n);                 /* out may be the buffer that is searched */
        out[n] = 0;
        return line;
    }
    out[0] = 0;
    return NULL;
}

static double cpu_mhz(int cpu)              /* the cpufreq reading of this CPU, else x86's "cpu MHz" */
{
    char path[96], want[32], got[32], mhz[32];
    snprintf(path, sizeof path, "/sys/devices/system/cpu/cpu%d/cpufreq/scaling_cur_freq", cpu);
    double khz = number(path);
    if (isfinite(khz))
        return khz / 1000.0;
    slurp("/proc/cpuinfo", cpuinfo, sizeof cpuinfo);
    snprintf(want, sizeof want, "%d", cpu);
    for (const char *at = field(cpuinfo, "processor", got, sizeof got); at;
         at = field(strchr(at, '\n'), "processor", got, sizeof got))
        if (!strcmp(got, want) && field(at, "cpu MHz", mhz, sizeof mhz))
            return strtod(mhz, NULL);
    return NAN;
}

static double temperature(void)             /* the hottest readable thermal zone, millidegrees */
{
    double top = NAN;
    for (int zone = 0; zone < 16; zone++) {
        char path[64];
        snprintf(path, sizeof path, "/sys/class/thermal/thermal_zone%d/temp", zone);
        double v = number(path);
        if (isfinite(v) && !(v <= top))
            top = v;
    }
    return top;
}

static void host_facts(struct host *h)
{
    struct utsname u;
    char text[160], part[40];
    memset(h, 0, sizeof *h);
    if (!uname(&u))
        snprintf(h->machine, sizeof h->machine, "%s", u.machine);
    h->cpu = sched_getcpu();
    slurp("/proc/cpuinfo", cpuinfo, sizeof cpuinfo);
    for (const char *at = field(cpuinfo, "processor", text, sizeof text); at;
         at = field(strchr(at, '\n'), "processor", text, sizeof text))
        h->cpus_listed++;
    field(cpuinfo, "model name", h->cpu_model, sizeof h->cpu_model);
    if (!h->cpu_model[0] && field(cpuinfo, "CPU part", part, sizeof part)) {
        const char *known = !strcmp(part, "0xd08") ? "Cortex-A72" : !strcmp(part, "0xd0b") ? "Cortex-A76"
                          : !strcmp(part, "0xd03") ? "Cortex-A53" : "ARM";
        field(cpuinfo, "CPU implementer", text, sizeof text);
        snprintf(h->cpu_model, sizeof h->cpu_model, "%s (implementer %.20s part %.20s)", known, text, part);
    }
    field(cpuinfo, "Model", h->board_model, sizeof h->board_model);     /* a Pi's board; never its Serial line */
    field(cpuinfo, "Revision", h->revision, sizeof h->revision);
    if (!h->board_model[0])
        slurp("/proc/device-tree/model", h->board_model, sizeof h->board_model);
    if (field(cpuinfo, "flags", cpuinfo, sizeof cpuinfo)) {             /* what glibc's libm may pick from */
        static const char *const names[] = {"sse4_2", "avx", "avx2", "fma", "avx512f"};
        for (size_t i = 0; i < sizeof names / sizeof *names; i++) {
            size_t len = strlen(names[i]);
            for (const char *p = strstr(cpuinfo, names[i]); p; p = strstr(p + 1, names[i]))
                if ((p == cpuinfo || p[-1] == ' ') && (p[len] == ' ' || !p[len])) {
                    strcat(strcat(h->features, h->features[0] ? " " : ""), names[i]);
                    break;
                }
        }
    }
}

static int tuned_runs_here(void)            /* does this CPU have what the tuned kernels were built for */
{
#if defined(__x86_64__)
    __builtin_cpu_init();                   /* x86-64-v2 beyond the baseline */
    return __builtin_cpu_supports("sse3") && __builtin_cpu_supports("ssse3") && __builtin_cpu_supports("sse4.1")
        && __builtin_cpu_supports("sse4.2") && __builtin_cpu_supports("popcnt");
#else
    return (getauxval(AT_HWCAP) & (1UL << 7)) != 0;     /* HWCAP_CRC32, all that cortex-a72 adds to ARMv8.0 */
#endif
}

/* ---- output ---- */
static void put_string(FILE *f, const char *s)
{
    fputc('"', f);
    for (; *s; s++) {
        unsigned char ch = (unsigned char)*s;
        if (ch == '"' || ch == '\\')
            fprintf(f, "\\%c", ch);
        else if (ch < 0x20 || ch > 0x7e)
            fputc('?', f);
        else
            fputc(ch, f);
    }
    fputc('"', f);
}

static void put_text(FILE *f, const char *s)     /* a string, or null when it is empty */
{
    if (*s)
        put_string(f, s);
    else
        fputs("null", f);
}

static void put_number(FILE *f, double v)
{
    if (isfinite(v))
        fprintf(f, "%.17g", v);
    else
        fputs("null", f);
}

static int ascending(const void *a, const void *b)
{
    double x = *(const double *)a, y = *(const double *)b;
    return (x > y) - (x < y);
}

static void put_kernel(FILE *f, const struct result *r)
{
    double sorted[MAXREPS], mean = 0.0, var = 0.0, total = r->ops * (double)r->iters;
    memcpy(sorted, r->t, sizeof(double) * reps);
    qsort(sorted, reps, sizeof(double), ascending);
    for (int i = 0; i < reps; i++)
        mean += sorted[i] / reps;
    for (int i = 0; i < reps; i++)
        var += (sorted[i] - mean) * (sorted[i] - mean) / (reps > 1 ? reps - 1 : 1);
    double median = reps & 1 ? sorted[reps / 2] : (sorted[reps / 2 - 1] + sorted[reps / 2]) / 2;
    fprintf(f, "  {\"name\": \"%s\", \"unit\": \"%s\", \"n\": %d, \"iters\": %ld, \"ops\": %.0f,\n   \"reps_s\": [",
            r->name, r->unit, r->n, r->iters, r->ops);
    for (int i = 0; i < reps; i++)
        fprintf(f, "%s%.9f", i ? ", " : "", r->t[i]);
    fprintf(f, "],\n   \"min_s\": %.9f, \"median_s\": %.9f, \"max_s\": %.9f, \"cv\": ", sorted[0], median, sorted[reps - 1]);
    put_number(f, mean > 0.0 ? sqrt(var) / mean : NAN);
    fputs(", \"rate_best\": ", f);
    put_number(f, total / sorted[0]);
    fputs(", \"rate_median\": ", f);
    put_number(f, total / median);
    fprintf(f, ",\n   \"hash\": \"%016llx\", \"value\": ", (unsigned long long)r->hash);
    put_number(f, r->value);
    fputs(", \"residual\": ", f);
    put_number(f, r->has_residual ? r->residual : NAN);
    fprintf(f, ", \"ok\": %s}", r->ok ? "true" : "false");
}

int main(int argc, char **argv)
{
    const char *variant = NULL, *task = NULL, *dir = NULL;
    long long seed = -1;
    for (int i = 1; i + 1 < argc; i += 2) {
        const char *key = argv[i], *val = argv[i + 1];
        if (!strcmp(key, "--variant")) variant = val;
        else if (!strcmp(key, "--task-id")) task = val;
        else if (!strcmp(key, "--attempt-dir")) dir = val;
        else if (!strcmp(key, "--seed")) seed = atoll(val);
        else if (!strcmp(key, "--reps")) reps = atoi(val);
        else if (!strcmp(key, "--iters-percent")) percent = atoi(val);
        else die("unknown option");
    }
    if (!(argc & 1) || !variant || !task || !dir || seed < 0 || reps < 3 || reps > MAXREPS || percent < 1 || percent > 1000)
        die("usage: flops --variant portable|tuned --task-id ID --seed N --attempt-dir DIR [--reps 3..31] [--iters-percent 1..1000]");
    int tuned = !strcmp(variant, "tuned");
    if (!tuned && strcmp(variant, "portable"))
        die("the variant is portable or tuned");
    K = tuned ? &kernels_tuned : &kernels_portable;

    static struct result results[NKERNELS];
    struct host h;
    int count = 0, supported = !tuned || tuned_runs_here();
    double started = now();
    host_facts(&h);
    double mhz0 = cpu_mhz(h.cpu), temp0 = temperature(), load0 = number("/proc/loadavg");
    if (supported) {
        lu(&results[count++], "lu_d_1000", 1000, 1);
        lu(&results[count++], "lu_d_100", 100, 300);
        fir(&results[count++], "fir_cf_64", 64, 4096, 100);
        chol(&results[count++], "chol_cd_33", 33, 4000);
        fft(&results[count++], "fft_cf_1024", 1024, 1, 2000);
        fft(&results[count++], "fft_cd_1024", 1024, 0, 2000);
        fft(&results[count++], "fft_cf_65536", 65536, 1, 20);
        fft(&results[count++], "fft_cd_65536", 65536, 0, 20);
        trans(&results[count++], "trans_d", 2048, 0, 500);
        trans(&results[count++], "trans_f", 2048, 1, 500);
        triad(&results[count++], "triad_d", TRIAD_N, 10);
    }
    double mhz1 = cpu_mhz(sched_getcpu()), temp1 = temperature(), load1 = number("/proc/loadavg");

    char path[4096], final[4096];
    if (snprintf(path, sizeof path, "%s/flops.json.part", dir) >= (int)sizeof path
        || snprintf(final, sizeof final, "%s/flops.json", dir) >= (int)sizeof final)
        die("the attempt directory's path is too long");
    FILE *f = fopen(path, "w");
    if (!f)
        die(strerror(errno));
    fputs("{\"schema\": \"flops/1\", \"task_id\": ", f);
    put_string(f, task);
    fprintf(f, ", \"variant\": \"%s\", \"seed\": %lld, \"reps\": %d, \"iters_percent\": %d,\n \"outcome\": \"%s\",\n",
            variant, seed, reps, percent, supported ? "measured" : "unsupported-cpu");
    fprintf(f, " \"build\": {\"arch\": \"%s\", \"compiler\": \"gcc %s\", \"libc\": \"glibc %s\", \"flags\": \"%s\","
            " \"harness_flags\": \"%s\", \"source_sha256\": \"%s\"},\n", BUILD_ARCH, __VERSION__,
            gnu_get_libc_version(), tuned ? FLAGS_TUNED : FLAGS_PORTABLE, FLAGS_PORTABLE, SOURCE_SHA256);
    fputs(" \"host\": {\"machine\": ", f);
    put_text(f, h.machine);
    fputs(", \"cpu_model\": ", f);
    put_text(f, h.cpu_model);
    fputs(", \"board_model\": ", f);
    put_text(f, h.board_model);
    fputs(", \"revision\": ", f);
    put_text(f, h.revision);
    fputs(", \"features\": ", f);
    put_text(f, h.features);
    fprintf(f, ",\n  \"cpus_listed\": %d, \"cpu\": %d, \"mhz_before\": ", h.cpus_listed, h.cpu);
    put_number(f, mhz0);
    fputs(", \"mhz_after\": ", f);
    put_number(f, mhz1);
    fputs(", \"temp_mc_before\": ", f);
    put_number(f, temp0);
    fputs(", \"temp_mc_after\": ", f);
    put_number(f, temp1);
    fputs(", \"load1_before\": ", f);
    put_number(f, load0);
    fputs(", \"load1_after\": ", f);
    put_number(f, load1);
    fputs("},\n \"kernels\": [\n", f);
    for (int i = 0; i < count; i++) {
        put_kernel(f, &results[i]);
        fputs(i + 1 < count ? ",\n" : "\n", f);
    }
    fprintf(f, " ],\n \"wall_s\": %.3f}\n", now() - started);
    if (fclose(f) || rename(path, final))
        die(strerror(errno));

    printf("flops %s on %s (%s), %d repeats\n", variant, h.cpu_model[0] ? h.cpu_model : "an unnamed CPU", BUILD_ARCH, reps);
    if (!supported)
        printf("this CPU lacks the instruction set the tuned kernels were built for: nothing was run\n");
    for (int i = 0; i < count; i++) {
        const struct result *r = &results[i];
        double best = r->t[0];
        for (int k = 1; k < reps; k++)
            if (r->t[k] < best)
                best = r->t[k];
        double rate = r->ops * (double)r->iters / best;
        printf("%-13s %9.3f %s  %s\n", r->name, rate / (strcmp(r->unit, "flops") ? 1e6 : 1e9),
               !strcmp(r->unit, "flops") ? "GFLOPS" : !strcmp(r->unit, "calls") ? "Mcalls/s" : "MB/s", r->ok ? "ok" : "CHECK FAILED");
    }
    return 0;
}
