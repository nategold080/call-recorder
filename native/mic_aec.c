// mic_aec.c: see mic_aec.h.
#include "mic_aec.h"
#include <math.h>
#include <pthread.h>
#include <stdlib.h>
#include <string.h>
#include "speex/speex_echo.h"
#include "speex/speex_preprocess.h"
#include "config.h"  /* the vendored SpeexDSP build settings (floating point, smallft) */
#include "fftwrap.h"

#define RING (1 << 17)        // reference history: 8 s at 16 kHz
#define MASK (RING - 1)
#define MAX_FRAME 1024
#define ACTIVE_RMS 1e-3       // a reference frame louder than this (about -60 dBFS) counts as "far end playing"
#define EST_W 32768           // delay estimate: 2 s of mic ...
#define EST_LAG 6400          // ... against the reference within +-400 ms
#define EST_N 65536           // FFT size >= EST_W + 2 * EST_LAG
#define EST_EVERY 100         // frames between estimates (1 s)
#define EST_PROM 12.0         // GCC-PHAT peak / RMS needed to trust an estimate
#define JITTER 48             // reference timestamps within 3 ms of where the stream already is: stay contiguous
#define MIC_JUMP 1600         // the mic's timestamps jitter by tens of ms (engine tap buffers): only a jump of 100 ms
                              // or more (a device restart) moves its offset; the delay estimate absorbs the rest

struct mic_aec {
  pthread_mutex_t mu;
  SpeexEchoState *st;
  SpeexPreprocessState *pp;
  int rate, F, lead, wait_max;
  int16_t *ref;               // ring indexed by track index & MASK
  int64_t ref_end;            // one past the newest reference sample
  int16_t *mic;               // pending mic samples, mic[0] is track index mic_at
  size_t mic_len, mic_cap;
  int64_t mic_at;
  int64_t skew;               // mic clock offset: true index of a mic sample = its fed index + skew
  int skew_set;
  int margin;                 // where the direct echo path should sit in the filter, samples
  int64_t lag;                // estimated echo lag (true index of the echo - true index of its source), samples
  int64_t cand;               // the last estimate, waiting for a second one to agree
  int have_lag, est_wait;
  int16_t *mich;              // raw mic history, true-indexed like ref
  int64_t mich_end;
  void *fft;
  float *ea, *eb, *ec;        // estimator scratch (EST_N each)
  mic_aec_stats stats;
};

mic_aec *mic_aec_new(int rate, int frame, int tail, int lead, int wait_max, int suppress) {
  if (frame <= 0 || frame > MAX_FRAME || tail < frame || lead < 0 || wait_max < frame) return NULL;
  mic_aec *a = calloc(1, sizeof *a);
  if (!a) return NULL;
  pthread_mutex_init(&a->mu, NULL);
  a->rate = rate; a->F = frame; a->lead = lead; a->wait_max = wait_max;
  a->margin = rate * 30 / 1000;  // 30 ms before the direct path: the filter then holds it plus ~220 ms of room
  a->mich = calloc(RING, sizeof *a->mich);
  a->fft = spx_fft_init(EST_N);
  a->ea = malloc(EST_N * sizeof(float)); a->eb = malloc(EST_N * sizeof(float)); a->ec = malloc(EST_N * sizeof(float));
  if (!a->mich || !a->fft || !a->ea || !a->eb || !a->ec) { mic_aec_free(a); return NULL; }
  a->ref = calloc(RING, sizeof *a->ref);
  a->mic_cap = (size_t)wait_max + 4 * 8192;
  a->mic = calloc(a->mic_cap, sizeof *a->mic);
  a->st = speex_echo_state_init(frame, tail);
  if (!a->ref || !a->mic || !a->st) { mic_aec_free(a); return NULL; }
  speex_echo_ctl(a->st, SPEEX_ECHO_SET_SAMPLING_RATE, &rate);
  if (suppress) {
    a->pp = speex_preprocess_state_init(frame, rate);
    if (!a->pp) { mic_aec_free(a); return NULL; }
    // The residual-echo suppressor only applies its gains with the denoiser on, so it is on, but its own noise
    // suppression is capped at `suppress` dB (mild): our voice and the room are otherwise left alone. No AGC.
    int off = 0, on = 1, ns = -suppress;
    speex_preprocess_ctl(a->pp, SPEEX_PREPROCESS_SET_DENOISE, &on);
    speex_preprocess_ctl(a->pp, SPEEX_PREPROCESS_SET_NOISE_SUPPRESS, &ns);
    speex_preprocess_ctl(a->pp, SPEEX_PREPROCESS_SET_AGC, &off);
    speex_preprocess_ctl(a->pp, SPEEX_PREPROCESS_SET_DEREVERB, &off);
    speex_preprocess_ctl(a->pp, SPEEX_PREPROCESS_SET_ECHO_STATE, a->st);
  }
  return a;
}

void mic_aec_free(mic_aec *a) {
  if (!a) return;
  if (a->pp) speex_preprocess_state_destroy(a->pp);
  if (a->st) speex_echo_state_destroy(a->st);
  free(a->ref);
  free(a->mic);
  free(a->mich);
  if (a->fft) spx_fft_destroy(a->fft);
  free(a->ea); free(a->eb); free(a->ec);
  pthread_mutex_destroy(&a->mu);
  free(a);
}

void mic_aec_ref(mic_aec *a, int64_t at, const int16_t *x, size_t n) {
  if (!a || !x || at < 0) return;
  pthread_mutex_lock(&a->mu);
  if (a->ref_end && llabs(at - a->ref_end) <= JITTER) at = a->ref_end;  // contiguous, give or take timestamp jitter
  a->stats.ref_skew = at - a->ref_end;
  if (at > a->ref_end) {  // a gap (tap restarting): silence, at most one ring's worth
    int64_t from = at - a->ref_end > RING ? at - RING : a->ref_end;
    for (int64_t j = from; j < at; j++) a->ref[j & MASK] = 0;
  }
  for (size_t k = 0; k < n; k++) a->ref[(at + (int64_t)k) & MASK] = x[k];
  if (at + (int64_t)n > a->ref_end) a->ref_end = at + (int64_t)n;
  pthread_mutex_unlock(&a->mu);
}

// The echo's delay relative to the reference, by GCC-PHAT over the last 2 s once the far end has been playing: the
// capture timestamps of the mic and the tap don't line up exactly (buffering, device latency, Bluetooth), so alignment
// is measured, not assumed. Two estimates within 2 ms of each other move the alignment (and restart the filter).
static void estimate(mic_aec *a) {
  int64_t t0 = a->mich_end - EST_W - EST_LAG;  // mic window [t0, t0+W); reference [t0-LAG, t0+W+LAG)
  if (t0 - EST_LAG < 0 || t0 + EST_W + EST_LAG > a->ref_end || a->ref_end - (t0 - EST_LAG) > RING || a->mich_end - t0 > RING) return;
  int active = 0, blocks = 0;
  for (int64_t b = t0; b + 160 <= t0 + EST_W; b += 160, blocks++) {
    double e = 0;
    for (int k = 0; k < 160; k++) { double v = a->ref[(b + k) & MASK]; e += v * v; }
    active += sqrt(e / 160) / 32768 > 3 * ACTIVE_RMS;
  }
  if (active < blocks / 4) return;  // not enough far-end speech in the window
  for (int k = 0; k < EST_N; k++) {
    a->ea[k] = k < EST_W ? a->mich[(t0 + k) & MASK] / 32768.f : 0;
    a->eb[k] = k < EST_W + 2 * EST_LAG ? a->ref[(t0 - EST_LAG + k) & MASK] / 32768.f : 0;
  }
  spx_fft(a->fft, a->ea, a->ec);   // M
  spx_fft(a->fft, a->eb, a->ea);   // R
  // conj(M) * R, phase only (smallft packing: [0] DC, then re/im pairs, [N-1] Nyquist)
  float *m = a->ec, *r = a->ea, *c = a->eb;
  c[0] = m[0] * r[0] >= 0 ? 1 : -1;
  c[EST_N - 1] = m[EST_N - 1] * r[EST_N - 1] >= 0 ? 1 : -1;
  for (int k = 1; k < EST_N - 1; k += 2) {
    float re = m[k] * r[k] + m[k + 1] * r[k + 1], im = m[k] * r[k + 1] - m[k + 1] * r[k];
    float mag = sqrtf(re * re + im * im) + 1e-20f;
    c[k] = re / mag; c[k + 1] = im / mag;
  }
  spx_ifft(a->fft, c, a->ec);      // g(k) = sum_t mic(t0+t) ref(t0+t+k-LAG): the echo shows at k = LAG - lag
  double sum = 0, best = 0;
  int bk = 0;
  for (int k = 0; k <= 2 * EST_LAG; k++) {
    double v = fabs(a->ec[k]);
    sum += v * v;
    if (v > best) { best = v; bk = k; }
  }
  double prom = best / sqrt(sum / (2 * EST_LAG + 1) + 1e-30);
  a->stats.delay_conf = prom;
  if (prom < EST_PROM) return;
  int64_t lag = EST_LAG - bk;
  int agree = llabs(lag - a->cand) <= a->rate / 500;
  a->cand = lag;
  if (!agree && !(prom >= 2 * EST_PROM && !a->have_lag)) return;  // wait for a second, agreeing estimate (the first
                                                                   // one may go alone if it is very clear)
  if (a->have_lag && llabs(lag - a->lag) <= a->rate / 500) return;      // unchanged
  a->lag = lag;
  a->have_lag = 1;
  a->stats.delay = lag;
  int lead = (int)(a->margin - lag);
  if (abs(lead - a->lead) <= a->rate / 500) return;  // already aligned there (a remembered delay): keep the filter
  a->lead = lead;
  a->stats.realigned++;
  speex_echo_state_reset(a->st);
}

void mic_aec_set_lag(mic_aec *a, int64_t lag) {
  if (!a || llabs(lag) > EST_LAG) return;
  pthread_mutex_lock(&a->mu);
  a->lead = (int)(a->margin - lag);  // a starting point only: the first measurement still confirms or moves it
  pthread_mutex_unlock(&a->mu);
}

static size_t run(mic_aec *a, int16_t *out, size_t cap, int force) {
  const int F = a->F;
  size_t off = 0, done = 0;
  int64_t newest = a->mic_at + (int64_t)a->mic_len;
  int16_t far[MAX_FRAME];
  while (a->mic_len - off >= (size_t)F && done + F <= cap) {
    int64_t i = a->mic_at + (int64_t)off, r0 = i + a->skew + a->lead;
    int ready = a->ref_end >= r0 + F;
    if (!ready && !force && newest - i < a->wait_max) break;
    double fe = 0, ie = 0, oe = 0;
    for (int k = 0; k < F; k++) {
      int64_t j = r0 + k;
      far[k] = j < a->ref_end && j >= a->ref_end - RING ? a->ref[j & MASK] : 0;
      fe += (double)far[k] * far[k];
    }
    int16_t *o = out + done;
    int64_t ti = i + a->skew;  // raw mic history for the delay estimate
    if (ti >= 0) {
      if (ti > a->mich_end && ti - a->mich_end < RING) for (int64_t j = a->mich_end; j < ti; j++) a->mich[j & MASK] = 0;
      for (int k = 0; k < F; k++) a->mich[(ti + k) & MASK] = a->mic[off + k];
      a->mich_end = ti + F;
    }
    speex_echo_cancellation(a->st, a->mic + off, far, o);
    if (a->pp) speex_preprocess_run(a->pp, o);
    a->stats.frames++;
    if (!ready) a->stats.ref_missing++;
    if (sqrt(fe / F) / 32768 > ACTIVE_RMS) {
      for (int k = 0; k < F; k++) { ie += (double)a->mic[off + k] * a->mic[off + k]; oe += (double)o[k] * o[k]; }
      a->stats.ref_active++;
      a->stats.in_energy += ie / (32768.0 * 32768.0);
      a->stats.out_energy += oe / (32768.0 * 32768.0);
    }
    off += F;
    done += F;
    if (++a->est_wait >= EST_EVERY) { a->est_wait = 0; estimate(a); }
  }
  if (force && a->mic_len - off < (size_t)F && done + (a->mic_len - off) <= cap) {  // the last partial frame, as is
    memcpy(out + done, a->mic + off, (a->mic_len - off) * sizeof *out);
    done += a->mic_len - off;
    off = a->mic_len;
  }
  memmove(a->mic, a->mic + off, (a->mic_len - off) * sizeof *a->mic);
  a->mic_len -= off;
  a->mic_at += (int64_t)off;
  return done;
}

size_t mic_aec_mic(mic_aec *a, const int16_t *x, size_t n, int64_t at, int16_t *out, size_t cap) {
  if (!a) return 0;
  pthread_mutex_lock(&a->mu);
  if (x && n && at >= 0) {  // where this buffer really is on the shared clock (the mic and the tap drift apart)
    int64_t sk = at - (a->mic_at + (int64_t)a->mic_len);
    if (!a->skew_set || llabs(sk - a->skew) > MIC_JUMP) { a->skew = sk; a->skew_set = 1; }
    a->stats.mic_skew = a->skew;
  }
  size_t done = 0;
  while (1) {
    size_t take = a->mic_cap - a->mic_len < n ? a->mic_cap - a->mic_len : n;
    if (take) { memcpy(a->mic + a->mic_len, x, take * sizeof *x); a->mic_len += take; x += take; n -= take; }
    if (!n) break;
    size_t got = run(a, out + done, cap - done, 1);  // pending buffer full (should not happen): don't wait
    done += got;
    if (!got) break;  // out is full: the rest is dropped rather than overflowing
  }
  done += run(a, out + done, cap - done, 0);
  pthread_mutex_unlock(&a->mu);
  return done;
}

size_t mic_aec_drain(mic_aec *a, int16_t *out, size_t cap) {
  if (!a) return 0;
  pthread_mutex_lock(&a->mu);
  size_t done = run(a, out, cap, 1);
  pthread_mutex_unlock(&a->mu);
  return done;
}

size_t mic_aec_pending(mic_aec *a) {
  if (!a) return 0;
  pthread_mutex_lock(&a->mu);
  size_t n = a->mic_len;
  pthread_mutex_unlock(&a->mu);
  return n;
}

mic_aec_stats mic_aec_get_stats(mic_aec *a) {
  mic_aec_stats s = {0};
  if (!a) return s;
  pthread_mutex_lock(&a->mu);
  s = a->stats;
  pthread_mutex_unlock(&a->mu);
  return s;
}
