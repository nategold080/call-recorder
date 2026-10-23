// vmic_ring.h: the loopback ring inside the Call Recorder Mic driver (native/vmic/CallRecorderMic.c), header-only so
// tests/test_vmic.c can drive it with a simulated clock.
//
// The ring is indexed by absolute device sample time. Both of the driver's devices (the visible mic and the hidden feed)
// report the same zero timestamps, so a frame the app writes to the feed at output sample time T is read by the call
// app when the mic's input sample time reaches T. A frame is valid only if it lies in [hi - N, hi), where hi is the end
// of the newest write; anything else reads as silence. So when the forwarder stops, the call hears silence, not a
// replay of the last 170 ms. A write that starts past hi zeroes the gap first, so stale audio never resurfaces.
#pragma once
#include <stdatomic.h>
#include <stdint.h>
#include <string.h>

#define VMIC_RATE 48000
#define VMIC_CH 2
#define VMIC_RING_FRAMES 8192  // ~170 ms at 48 kHz; the loopback needs about two IO buffers of it

typedef struct {
  _Atomic uint64_t hi;  // end (exclusive) of the newest frame written; 0 = nothing yet
  float buf[VMIC_RING_FRAMES * VMIC_CH];
} vmic_ring;

static inline void vmic_ring_reset(vmic_ring *r) {
  atomic_store(&r->hi, 0);
  memset(r->buf, 0, sizeof r->buf);
}

static inline void vmic_ring_zero(vmic_ring *r, uint64_t t, uint64_t n) {  // n <= VMIC_RING_FRAMES
  while (n) {
    uint64_t i = t % VMIC_RING_FRAMES, k = VMIC_RING_FRAMES - i;
    if (k > n) k = n;
    memset(r->buf + i * VMIC_CH, 0, k * VMIC_CH * sizeof(float));
    t += k; n -= k;
  }
}

// Writes n interleaved stereo frames that belong at sample time t.
static inline void vmic_ring_write(vmic_ring *r, uint64_t t, const float *src, uint64_t n) {
  uint64_t hi = atomic_load(&r->hi);
  if (n > VMIC_RING_FRAMES) { src += (n - VMIC_RING_FRAMES) * VMIC_CH; t += n - VMIC_RING_FRAMES; n = VMIC_RING_FRAMES; }
  if (t > hi) {  // gap since the last write: silence it (only the part still inside the window matters)
    uint64_t g0 = hi, g1 = t;
    if (g1 - g0 > VMIC_RING_FRAMES) g0 = g1 - VMIC_RING_FRAMES;
    vmic_ring_zero(r, g0, g1 - g0);
  }
  uint64_t newhi = t + n > hi ? t + n : hi, skip = 0;  // frames older than the window would clobber newer ones
  if (newhi > VMIC_RING_FRAMES && t < newhi - VMIC_RING_FRAMES) skip = newhi - VMIC_RING_FRAMES - t;
  if (skip >= n) return;
  for (uint64_t done = skip; done < n;) {
    uint64_t i = (t + done) % VMIC_RING_FRAMES, k = VMIC_RING_FRAMES - i;
    if (k > n - done) k = n - done;
    memcpy(r->buf + i * VMIC_CH, src + done * VMIC_CH, k * VMIC_CH * sizeof(float));
    done += k;
  }
  if (newhi > hi) atomic_store(&r->hi, newhi);
}

// Reads n interleaved stereo frames at sample time t; frames nobody wrote (or that were overwritten) are silence.
static inline void vmic_ring_read(vmic_ring *r, uint64_t t, float *dst, uint64_t n) {
  uint64_t hi = atomic_load(&r->hi);
  uint64_t lo = hi > VMIC_RING_FRAMES ? hi - VMIC_RING_FRAMES : 0;
  for (uint64_t j = 0; j < n; j++) {
    uint64_t s = t + j;
    if (hi && s >= lo && s < hi) memcpy(dst + j * VMIC_CH, r->buf + (s % VMIC_RING_FRAMES) * VMIC_CH, VMIC_CH * sizeof(float));
    else memset(dst + j * VMIC_CH, 0, VMIC_CH * sizeof(float));
  }
}
