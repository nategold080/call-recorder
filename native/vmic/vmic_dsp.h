// vmic_dsp.h: the pure, real-time-safe parts of the push-to-ask forwarder (native/vmic_forward.m), header-only so
// tests/test_vmic.c can check them with a simulated clock. No allocation, no locks, no Core Audio.
//
//   vmic_fill_ramp   copy (or silence) a buffer with a short gain ramp, so press/release never clicks
//   vmic_fifo        single-producer single-consumer mono FIFO between the mic's IOProc and the feed's IOProc
//   vmic_src         linear-interpolation resampler from the mic rate to 48 kHz that also absorbs clock drift between
//                    the two devices, by nudging its ratio (at most 0.5%) to hold the FIFO near a target fill
#pragma once
#include <math.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

// ---- push-to-ask gate ---------------------------------------------------------------------------------------------
#define VMIC_RAMP_FRAMES 144  // 3 ms at 48 kHz: shorter than one 10 ms buffer, so zero takes effect within one buffer

typedef struct { float gain; } vmic_ramp;  // current gain, 0..1; start at 1 (live)

// Copies `frames` frames of `ch` interleaved channels from src to dst, moving the gain linearly toward 0 (zero) or 1
// (live) by 1/ramp_frames per frame. ramp_frames <= 1 switches instantly. src may be NULL (silence). dst may equal src.
static inline void vmic_fill_ramp(float *dst, const float *src, size_t frames, unsigned ch, bool zero,
                                  vmic_ramp *st, unsigned ramp_frames) {
  float g = st->gain, target = zero ? 0.f : 1.f;
  float step = ramp_frames > 1 ? 1.f / (float)ramp_frames : 1.f;
  for (size_t i = 0; i < frames; i++) {
    if (g != target) {
      g += g < target ? step : -step;
      if ((target == 1.f && g > 1.f) || (target == 0.f && g < 0.f) || fabsf(g - target) < 1e-6f) g = target;
    }
    for (unsigned c = 0; c < ch; c++) dst[i * ch + c] = (src && g != 0.f) ? src[i * ch + c] * g : 0.f;
  }
  st->gain = g;
}

// ---- SPSC FIFO ----------------------------------------------------------------------------------------------------
#define VMIC_FIFO_CAP 16384  // power of two; ~340 ms at 48 kHz, far more than the ~15 ms we keep in it

typedef struct {
  _Atomic uint64_t w, r;  // monotonic write / read counts
  float buf[VMIC_FIFO_CAP];
} vmic_fifo;

static inline void vmic_fifo_reset(vmic_fifo *f) { atomic_store(&f->w, 0); atomic_store(&f->r, 0); }
static inline size_t vmic_fifo_fill(vmic_fifo *f) { return (size_t)(atomic_load(&f->w) - atomic_load(&f->r)); }

// Producer side. Drops what does not fit (the consumer trims a backlog itself). Returns frames written.
static inline size_t vmic_fifo_push(vmic_fifo *f, const float *src, size_t n, size_t stride) {
  uint64_t w = atomic_load_explicit(&f->w, memory_order_relaxed), r = atomic_load_explicit(&f->r, memory_order_acquire);
  size_t room = VMIC_FIFO_CAP - (size_t)(w - r);
  if (n > room) n = room;
  for (size_t i = 0; i < n; i++) f->buf[(w + i) & (VMIC_FIFO_CAP - 1)] = src[i * stride];
  atomic_store_explicit(&f->w, w + n, memory_order_release);
  return n;
}

static inline bool vmic_fifo_pop(vmic_fifo *f, float *x) {
  uint64_t r = atomic_load_explicit(&f->r, memory_order_relaxed), w = atomic_load_explicit(&f->w, memory_order_acquire);
  if (r == w) return false;
  *x = f->buf[r & (VMIC_FIFO_CAP - 1)];
  atomic_store_explicit(&f->r, r + 1, memory_order_release);
  return true;
}

static inline void vmic_fifo_skip(vmic_fifo *f, size_t n) {  // consumer side
  uint64_t r = atomic_load_explicit(&f->r, memory_order_relaxed), w = atomic_load_explicit(&f->w, memory_order_acquire);
  if (n > w - r) n = (size_t)(w - r);
  atomic_store_explicit(&f->r, r + n, memory_order_release);
}

// ---- resampler with drift control ----------------------------------------------------------------------------------
typedef struct {
  double ratio;      // nominal input frames per output frame (in_rate / 48000)
  double frac;       // position between prev and cur, 0..1
  float prev, cur;
  double fill_avg;   // smoothed FIFO fill (input frames)
  double integ;      // integral term: the steady clock drift, so the fill settles on target instead of beside it
  size_t target;     // FIFO fill to hold, input frames
  bool primed;       // false until the FIFO first reaches target (and again after an underrun)
  uint64_t underruns, trims;
} vmic_src;

static inline void vmic_src_init(vmic_src *s, double in_rate, double out_rate, size_t target) {
  memset(s, 0, sizeof *s);
  s->ratio = in_rate / out_rate;
  s->frac = 1.0;
  s->target = target;
  s->fill_avg = (double)target;
}

// Produces n mono output frames from the FIFO. Waits silently until the FIFO holds `target` frames; outputs silence
// for the rest of a buffer on underrun (and re-primes); trims a backlog above 4x target back to target.
static inline void vmic_src_process(vmic_src *s, vmic_fifo *f, float *out, size_t n) {
  size_t fill = vmic_fifo_fill(f);
  if (!s->primed) {
    if (fill < s->target) { memset(out, 0, n * sizeof *out); return; }
    s->primed = true; s->fill_avg = (double)fill; s->frac = 1.0; s->prev = s->cur = 0.f;
  }
  if (fill > 4 * s->target) { vmic_fifo_skip(f, fill - s->target); fill = s->target; s->fill_avg = (double)fill; s->trims++; }
  s->fill_avg += 0.02 * ((double)fill - s->fill_avg);  // ~50-callback smoothing: hides the producer's burstiness
  double err = (s->fill_avg - (double)s->target) / (double)(s->target ? s->target : 1);
  s->integ += 0.00002 * err;
  if (s->integ > 0.004) s->integ = 0.004;
  if (s->integ < -0.004) s->integ = -0.004;
  double adj = 0.002 * err + s->integ;
  if (adj > 0.005) adj = 0.005;
  if (adj < -0.005) adj = -0.005;
  double step = s->ratio * (1.0 + adj);
  for (size_t i = 0; i < n; i++) {
    while (s->frac >= 1.0) {
      float x;
      if (!vmic_fifo_pop(f, &x)) {  // underrun: silence the rest, wait for the FIFO to refill
        memset(out + i, 0, (n - i) * sizeof *out);
        s->primed = false; s->underruns++;
        return;
      }
      s->prev = s->cur; s->cur = x; s->frac -= 1.0;
    }
    out[i] = s->prev + (s->cur - s->prev) * (float)s->frac;
    s->frac += step;
  }
}
