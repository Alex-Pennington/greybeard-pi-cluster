/* The benchmark kernels. kernels.c is compiled twice, once per build variant, with -DVARIANT=portable
 * or -DVARIANT=tuned; each compilation fills one table below. flops.c calls a kernel only through its
 * table, so the compiler cannot fold a kernel into the timing loop or drop its result. */
#ifndef FLOPS_KERNELS_H
#define FLOPS_KERNELS_H
#include <stddef.h>
#include <stdint.h>

struct kernels {
    /* Solve A x = b by LU with partial pivoting (Linpack dgefa + dgesl). a is n x n, column-major, and is
     * overwritten by its factors; b is overwritten by x. Returns 0, or k + 1 when pivot k is zero. */
    int (*lu_d)(double *a, int n, int *ipvt, double *b);
    /* y[k] = sum over j < taps of h[j] * x[k + j], complex single precision, interleaved (re, im). */
    void (*fir_cf)(const float *x, const float *h, float *y, int taps, int nout);
    /* Solve A x = b for Hermitian positive definite A by Cholesky (A = L L^H). a is n x n complex double,
     * row-major, interleaved; its lower triangle is overwritten by L. b is overwritten by x. invd is n
     * doubles of scratch. Returns 0, or j + 1 when the pivot of column j is not positive. */
    int (*chol_cd)(double *a, double *b, double *invd, int n);
    /* In-place radix-2 FFT of n complex points, interleaved. w holds n / 2 twiddles exp(-+2 pi i j / n)
     * (the sign picks the direction; nothing is scaled), rev the bit-reversed index of each point. */
    void (*fft_cf)(float *x, const float *w, const uint32_t *rev, int n);
    void (*fft_cd)(double *x, const double *w, const uint32_t *rev, int n);
    /* Sum over i of sin(6 u) + cos(6 u) + exp(4 u) + atan2(v, u): four libm calls per element. */
    double (*trans_d)(const double *u, const double *v, int n);
    double (*trans_f)(const float *u, const float *v, int n);
    /* STREAM triad: a[i] = b[i] + s * c[i]. */
    void (*triad)(double *a, const double *b, const double *c, double s, size_t n);
};

extern const struct kernels kernels_portable, kernels_tuned;
#endif
