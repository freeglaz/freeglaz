# PCL3GUI quantisation data

## `bluenoise_vac256_s1.5_seed1.npy`

Threshold ranks of the blue-noise mask used by the "Blue noise" and "Triangular blue noise"
methods of the PCL3GUI path (`lib/z9_client/quantize.py`).

- **Content**: 256 × 256 ranks, `uint16` little-endian, values 0..65535, each exactly once.
  Threshold of a rank r: t = (r + 0.5) / 65536.
- **SHA-256 of the ranks** (`ranks.astype('<u2').tobytes()`), checked at every load:
  `95491dd4099f0a2ab1699a10c749373b73fcbfb9a57ee2e8da96c3c1a4f0d1eb`.
  The same ranks as `int32` (laboratory file `vac_n256_s1.5_seed1.npy`, file SHA-256
  `824ce68a…79b96`) hash to `605e782d…9367a`.
- **Generator**: `scripts/make_bluenoise_mask.py` (original code of the freeglaz laboratory,
  note 193). It implements void-and-cluster (R. Ulichney, SPIE 1913, 1993) with a Gaussian
  energy of sigma 1.5, truncated at 6 sigma, an initial random fill of 10 % and seed 1
  (`numpy.random.default_rng`).
- **Conditions**: generated on 2026-11-30 on Fedora x86-64 with numpy 2.x, in 5.7 s.
  `make_bluenoise_mask.py --check` reproduced it exactly on 2026-12-01 (numpy 2.4.6).
- **Validation**:
  - spectral checks in the laboratory (radial spectrum, low-frequency share, anisotropy);
  - comparison of 128 and 256 px (note 193, §D.2 bis of the main note). The 256 px mask has a
    tiling line 2 to 5 times weaker, at 0.48 c/° at 30 cm. It was then printed on two A4
    sheets on 2026-11-30.
- **Licence**: generated data, freeglaz (GPL-3.0-or-later). No third-party mask is used.

## Ostromoukhov coefficients (in `lib/z9_client/native/fgquant.c`)

- **Source**: Appendix I of V. Ostromoukhov, "A Simple and Efficient Error-Diffusion
  Algorithm", SIGGRAPH 2001. It gives 128 triples (d10, d-11, d01), mirrored as
  D(i) = D(255 − i).
- **Transcription**: transcribed from the paper into the laboratory (`ostromoukhov_table.json`,
  SHA-256 `8da8f5a5…6e58`), then generated into the C source from that file.
- **Nature**: numerical data published in a scientific paper. No third-party code is used.
