/* The kernels, in plain C with no intrinsics, so the build flags alone decide what the processor runs.
 * Compiled twice (kernels.h). Complex arithmetic is written out in real operations: the operation counts
 * in flops.c and verify.py are counts of the +, -, *, / and sqrt in this file, nothing else. */
#include <math.h>
#include "kernels.h"

#define GLUE2(a, b) a##b
#define GLUE(a, b) GLUE2(a, b)
#define TABLE GLUE(kernels_, VARIANT)

static int lu_d(double *a, int n, int *ipvt, double *b)
{
    for (int k = 0; k < n - 1; k++) {
        double *col = a + (size_t)k * n;
        int l = k;
        for (int i = k + 1; i < n; i++)
            if (fabs(col[i]) > fabs(col[l]))
                l = i;
        ipvt[k] = l;
        if (col[l] == 0.0)
            return k + 1;
        double t = col[l];
        col[l] = col[k];
        col[k] = t;
        t = -1.0 / col[k];                                  /* 1 */
        for (int i = k + 1; i < n; i++)
            col[i] *= t;                                    /* n - 1 - k */
        for (int j = k + 1; j < n; j++) {
            double *cj = a + (size_t)j * n;
            t = cj[l];
            cj[l] = cj[k];
            cj[k] = t;
            for (int i = k + 1; i < n; i++)
                cj[i] += t * col[i];                        /* 2 (n - 1 - k), n - 1 - k times */
        }
    }
    ipvt[n - 1] = n - 1;
    if (a[(size_t)(n - 1) * n + n - 1] == 0.0)
        return n;
    for (int k = 0; k < n - 1; k++) {                       /* L y = b */
        const double *col = a + (size_t)k * n;
        int l = ipvt[k];
        double t = b[l];
        b[l] = b[k];
        b[k] = t;
        for (int i = k + 1; i < n; i++)
            b[i] += t * col[i];                             /* 2 (n - 1 - k) */
    }
    for (int k = n - 1; k >= 0; k--) {                      /* U x = y */
        const double *col = a + (size_t)k * n;
        b[k] /= col[k];                                     /* 1 */
        double t = -b[k];
        for (int i = 0; i < k; i++)
            b[i] += t * col[i];                             /* 2 k */
    }
    return 0;
}

static void fir_cf(const float *x, const float *h, float *y, int taps, int nout)
{
    for (int k = 0; k < nout; k++) {
        const float *p = x + 2 * k;
        float ar = 0.0f, ai = 0.0f;
        for (int j = 0; j < taps; j++) {
            float hr = h[2 * j], hi = h[2 * j + 1], xr = p[2 * j], xi = p[2 * j + 1];
            ar += hr * xr - hi * xi;                        /* 4 */
            ai += hr * xi + hi * xr;                        /* 4 */
        }
        y[2 * k] = ar;
        y[2 * k + 1] = ai;
    }
}

static int chol_cd(double *a, double *b, double *invd, int n)
{
#define RE(i, j) a[2 * ((size_t)(i) * n + (j))]
#define IM(i, j) a[2 * ((size_t)(i) * n + (j)) + 1]
    for (int j = 0; j < n; j++) {
        double d = RE(j, j);
        for (int k = 0; k < j; k++)
            d -= RE(j, k) * RE(j, k) + IM(j, k) * IM(j, k); /* 4 */
        if (!(d > 0.0))
            return j + 1;
        double ljj = sqrt(d), inv = 1.0 / ljj;              /* 2 */
        RE(j, j) = ljj;
        IM(j, j) = 0.0;
        invd[j] = inv;
        for (int i = j + 1; i < n; i++) {
            double sr = RE(i, j), si = IM(i, j);
            for (int k = 0; k < j; k++) {                   /* s -= L[i][k] * conj(L[j][k]) */
                double ar = RE(i, k), ai = IM(i, k), br = RE(j, k), bi = IM(j, k);
                sr -= ar * br + ai * bi;                    /* 4 */
                si -= ai * br - ar * bi;                    /* 4 */
            }
            RE(i, j) = sr * inv;                            /* 1 */
            IM(i, j) = si * inv;                            /* 1 */
        }
    }
    for (int i = 0; i < n; i++) {                           /* L y = b */
        double sr = b[2 * i], si = b[2 * i + 1];
        for (int k = 0; k < i; k++) {
            double ar = RE(i, k), ai = IM(i, k), br = b[2 * k], bi = b[2 * k + 1];
            sr -= ar * br - ai * bi;                        /* 4 */
            si -= ar * bi + ai * br;                        /* 4 */
        }
        b[2 * i] = sr * invd[i];                            /* 1 */
        b[2 * i + 1] = si * invd[i];                        /* 1 */
    }
    for (int i = n - 1; i >= 0; i--) {                      /* L^H x = y */
        double sr = b[2 * i], si = b[2 * i + 1];
        for (int k = i + 1; k < n; k++) {                   /* s -= conj(L[k][i]) * x[k] */
            double ar = RE(k, i), ai = IM(k, i), br = b[2 * k], bi = b[2 * k + 1];
            sr -= ar * br + ai * bi;                        /* 4 */
            si -= ar * bi - ai * br;                        /* 4 */
        }
        b[2 * i] = sr * invd[i];                            /* 1 */
        b[2 * i + 1] = si * invd[i];                        /* 1 */
    }
    return 0;
#undef RE
#undef IM
}

#define FFT(NAME, T)                                                                                   \
static void NAME(T *x, const T *w, const uint32_t *rev, int n)                                          \
{                                                                                                      \
    for (int i = 0; i < n; i++) {                                                                      \
        int j = (int)rev[i];                                                                           \
        if (j > i) {                                                                                   \
            T tr = x[2 * i], ti = x[2 * i + 1];                                                        \
            x[2 * i] = x[2 * j];                                                                       \
            x[2 * i + 1] = x[2 * j + 1];                                                               \
            x[2 * j] = tr;                                                                             \
            x[2 * j + 1] = ti;                                                                         \
        }                                                                                              \
    }                                                                                                  \
    for (int len = 2; len <= n; len <<= 1) {                                                           \
        int half = len >> 1, step = n / len;                                                           \
        for (int i = 0; i < n; i += len) {                                                             \
            T *lo = x + 2 * i, *hi = lo + 2 * half;                                                    \
            for (int j = 0; j < half; j++) {              /* one butterfly: 10 */                      \
                T wr = w[2 * j * step], wi = w[2 * j * step + 1];                                      \
                T tr = wr * hi[2 * j] - wi * hi[2 * j + 1];                                            \
                T ti = wr * hi[2 * j + 1] + wi * hi[2 * j];                                            \
                hi[2 * j] = lo[2 * j] - tr;                                                            \
                hi[2 * j + 1] = lo[2 * j + 1] - ti;                                                    \
                lo[2 * j] += tr;                                                                       \
                lo[2 * j + 1] += ti;                                                                   \
            }                                                                                          \
        }                                                                                              \
    }                                                                                                  \
}
FFT(fft_cf, float)
FFT(fft_cd, double)

static double trans_d(const double *u, const double *v, int n)
{
    double acc = 0.0;
    for (int i = 0; i < n; i++) {
        double a = 6.0 * u[i];
        acc += sin(a) + cos(a) + exp(4.0 * u[i]) + atan2(v[i], u[i]);
    }
    return acc;
}

static double trans_f(const float *u, const float *v, int n)
{
    double acc = 0.0;
    for (int i = 0; i < n; i++) {
        float a = 6.0f * u[i];
        acc += (double)(sinf(a) + cosf(a) + expf(4.0f * u[i]) + atan2f(v[i], u[i]));
    }
    return acc;
}

static void triad(double *a, const double *b, const double *c, double s, size_t n)
{
    for (size_t i = 0; i < n; i++)
        a[i] = b[i] + s * c[i];
}

const struct kernels TABLE = {lu_d, fir_cf, chol_cd, fft_cf, fft_cd, trans_d, trans_f, triad};
