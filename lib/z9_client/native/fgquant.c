/* freeglaz - open toolkit for the HP DesignJet Z9
 * Copyright (C) 2026 The freeglaz contributors
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with this program.  If not, see <https://www.gnu.org/licenses/>.
 */

/* fgquant.c - 16 -> 8-bit error diffusion for the PCL3GUI path (lib/z9_client/quantize.py).
 *
 * Original code. It is the Ostromoukhov kernel of the laboratory prototype validated on paper
 * (freeglaz note 193, bench/ed.c, kernel 4, scalar mode, serpentine, no threshold modulation),
 * reduced to that single case and giving the same bytes.
 *
 * Method: V. Ostromoukhov, "A Simple and Efficient Error-Diffusion Algorithm", SIGGRAPH 2001.
 * Three neighbours (next pixel, below-behind, below) with coefficients that depend on the
 * input level; the table below is Appendix I of the paper (128 entries, columns
 * d10, d-11, d01), mirrored as D(i) = D(255 - i). Multilevel use: the index is
 * floor(256 * frac(v / 257)) of the INPUT value of the pixel and channel (as in fmtconv).
 *
 * Units: 8-bit levels in double precision. u = v/257 + accumulated error; q = floor(u + 0.5)
 * clamped to 0..255; the error u - q goes to the neighbours, and is lost at the left and
 * right edges. Channels are diffused independently with the same coefficients: an input
 * with R = G = B everywhere gives R = G = B everywhere.
 *
 * Neutral lock (neutral_lock = 1, freeglaz addition, not in the prototype): independent
 * channels carry DIFFERENT errors out of colour areas, and these keep the channels out of
 * step inside a neighbouring grey area (20 to 60 % of its pixels came out non-neutral in a
 * test image). With the lock, a pixel whose input is exactly neutral (R = G = B) is
 * quantised with one error for the three channels: the common error when the three are
 * equal, their mean otherwise (the chroma part of the incoming error is dropped there, as
 * at the image edges). Its output is neutral and it sends the same error to the three
 * channels, so a grey area stays neutral. When the three errors are equal, which is always
 * the case in a fully neutral image, the lock changes nothing: the output is the
 * prototype's, byte for byte, for fully neutral and for fully chromatic images.
 *
 * Exact extremes (exact_extremes = 1, freeglaz addition, not in the prototype): an input sample of
 * exactly 0 or 65535 is output as 0 or 255. Without it, a pure white or black sample next to another
 * value could receive more than half a level of error and come out as 254 or 1. Only the OUTPUT
 * byte is forced: the error passed to the neighbours stays the prototype's (u - q with the
 * prototype's q). So the diffusion state, and every other output, are exactly those without this
 * option; the one-level correction the prototype would have made on that sample is given up, not
 * redistributed. Kept as is, it is the choice of note 193 (variant (d)): forcing and passing on the
 * whole received error carried it through saturated flats to their exits, dropping it all changed
 * the diffusion far around the extremes.
 *
 * State: two rows of (w + 2) * 3 doubles, kept by the caller from one band to the next
 * (row y lives at index y % 2). The serpentine direction depends on the ABSOLUTE row y, so
 * the output does not depend on how the image is cut into bands.
 *
 * Determinism: plain IEEE double operations in a fixed order. Build with
 * -ffp-contract=off (lib/z9_client/native/build.py): a fused multiply-add would round
 * differently and change bytes between platforms.
 */
#include <math.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#ifdef _MSC_VER
#define FGQ_EXPORT __declspec(dllexport)
#else
#define FGQ_EXPORT __attribute__((visibility("default")))
#endif

#pragma STDC FP_CONTRACT OFF

#define FGQ_ABI 2

static const unsigned short OSTRO[128][3] = {
    {13, 0, 5}, {13, 0, 5}, {21, 0, 10}, {7, 0, 4}, {8, 0, 5}, {47, 3, 28},
    {23, 3, 13}, {15, 3, 8}, {22, 6, 11}, {43, 15, 20}, {7, 3, 3}, {501, 224, 211},
    {249, 116, 103}, {165, 80, 67}, {123, 62, 49}, {489, 256, 191}, {81, 44, 31}, {483, 272, 181},
    {60, 35, 22}, {53, 32, 19}, {237, 148, 83}, {471, 304, 161}, {3, 2, 1}, {481, 314, 185},
    {354, 226, 155}, {1389, 866, 685}, {227, 138, 125}, {267, 158, 163}, {327, 188, 220}, {61, 34, 45},
    {627, 338, 505}, {1227, 638, 1075}, {20, 10, 19}, {1937, 1000, 1767}, {977, 520, 855}, {657, 360, 551},
    {71, 40, 57}, {2005, 1160, 1539}, {337, 200, 247}, {2039, 1240, 1425}, {257, 160, 171}, {691, 440, 437},
    {1045, 680, 627}, {301, 200, 171}, {177, 120, 95}, {2141, 1480, 1083}, {1079, 760, 513}, {725, 520, 323},
    {137, 100, 57}, {2209, 1640, 855}, {53, 40, 19}, {2243, 1720, 741}, {565, 440, 171}, {759, 600, 209},
    {1147, 920, 285}, {2311, 1880, 513}, {97, 80, 19}, {335, 280, 57}, {1181, 1000, 171}, {793, 680, 95},
    {599, 520, 57}, {2413, 2120, 171}, {405, 360, 19}, {2447, 2200, 57}, {11, 10, 0}, {158, 151, 3},
    {178, 179, 7}, {1030, 1091, 63}, {248, 277, 21}, {318, 375, 35}, {458, 571, 63}, {878, 1159, 147},
    {5, 7, 1}, {172, 181, 37}, {97, 76, 22}, {72, 41, 17}, {119, 47, 29}, {4, 1, 1},
    {4, 1, 1}, {4, 1, 1}, {4, 1, 1}, {4, 1, 1}, {4, 1, 1}, {4, 1, 1},
    {4, 1, 1}, {4, 1, 1}, {65, 18, 17}, {95, 29, 26}, {185, 62, 53}, {30, 11, 9},
    {35, 14, 11}, {85, 37, 28}, {55, 26, 19}, {80, 41, 29}, {155, 86, 59}, {5, 3, 2},
    {5, 3, 2}, {5, 3, 2}, {5, 3, 2}, {5, 3, 2}, {5, 3, 2}, {5, 3, 2},
    {5, 3, 2}, {5, 3, 2}, {5, 3, 2}, {5, 3, 2}, {5, 3, 2}, {5, 3, 2},
    {305, 176, 119}, {155, 86, 59}, {105, 56, 39}, {80, 41, 29}, {65, 32, 23}, {55, 26, 19},
    {335, 152, 113}, {85, 37, 28}, {115, 48, 37}, {35, 14, 11}, {355, 136, 109}, {30, 11, 9},
    {365, 128, 107}, {185, 62, 53}, {25, 8, 7}, {95, 29, 26}, {385, 112, 103}, {65, 18, 17},
    {395, 104, 101}, {4, 1, 1}
};

FGQ_EXPORT int fgq_abi_version(void) { return FGQ_ABI; }

/* Size, in doubles, of the state buffer for a band of width w. */
FGQ_EXPORT size_t fgq_ostromoukhov_state_len(int w) { return (size_t)2 * ((size_t)w + 2) * 3; }

static double clamp255(double v) { return v < 0.0 ? 0.0 : (v > 255.0 ? 255.0 : v); }

/* in: h rows of w RGB uint16 pixels (native byte order, contiguous); out: h * w * 3 uint8.
 * y0: absolute row of the first row of the band. err: fgq_ostromoukhov_state_len(w) doubles,
 * zero at the start of a job, then kept unchanged between consecutive bands.
 * Returns 0, or -1 on invalid arguments (nothing written). */
FGQ_EXPORT int fgq_ostromoukhov_band(const uint16_t *in, uint8_t *out, int h, int w,
                                     long long y0, double *err, int neutral_lock,
                                     int exact_extremes)
{
    if (!in || !out || !err || h < 0 || w < 1 || y0 < 0)
        return -1;
    double tab[256][3];
    for (int i = 0; i < 128; i++) {
        double s = (double)OSTRO[i][0] + (double)OSTRO[i][1] + (double)OSTRO[i][2];
        for (int j = 0; j < 3; j++) {
            tab[i][j] = (double)OSTRO[i][j] / s;
            tab[255 - i][j] = tab[i][j];
        }
    }
    const size_t stride = ((size_t)w + 2) * 3;
    for (int yy = 0; yy < h; yy++) {
        long long y = y0 + yy;
        double *cur = err + (size_t)(y & 1) * stride;
        double *nxt = err + (size_t)((y + 1) & 1) * stride;
        int rtl = (int)(y & 1);
        int dx = rtl ? -1 : 1;
        for (int i = 0; i < w; i++) {
            int x = rtl ? (w - 1 - i) : i;
            const uint16_t *p = in + ((size_t)yy * w + x) * 3;
            uint8_t *o = out + ((size_t)yy * w + x) * 3;
            double *e = cur + ((size_t)x + 1) * 3;
            if (neutral_lock && p[0] == p[1] && p[1] == p[2]
                    && !(e[0] == e[1] && e[1] == e[2])) {
                double em = (e[0] + e[1] + e[2]) / 3.0;
                e[0] = e[1] = e[2] = em;
            }
            for (int c = 0; c < 3; c++) {
                double u = p[c] / 257.0 + e[c];
                double q = clamp255(floor(u + 0.5));
                double ev = u - q;
                if (exact_extremes && p[c] == 0)
                    o[c] = 0;
                else if (exact_extremes && p[c] == 65535)
                    o[c] = 255;
                else
                    o[c] = (uint8_t)q;
                e[c] = 0.0;
                double fv = p[c] / 257.0;
                int idx = (int)floor((fv - floor(fv)) * 256.0);
                if (idx < 0) idx = 0;
                if (idx > 255) idx = 255;
                int xn = x + dx, xb = x - dx;
                if (xn >= 0 && xn < w)
                    cur[((size_t)xn + 1) * 3 + c] += ev * tab[idx][0];
                if (xb >= 0 && xb < w)
                    nxt[((size_t)xb + 1) * 3 + c] += ev * tab[idx][1];
                nxt[((size_t)x + 1) * 3 + c] += ev * tab[idx][2];
            }
        }
        memset(cur, 0, sizeof(double) * stride);
    }
    return 0;
}
