// mic_aec: acoustic echo cancellation for the recorded mic track (docs/LIVE_ASSIST.md, "Echo cancellation").
//
// On laptop speakers the other party's voice comes out of the speakers and back into the raw mic, so it would land in
// our track (and the transcript) a second time. The system-audio tap (the "Them" track) is exactly what the speakers
// play, so it is the far-end reference: SpeexDSP's MDF echo canceller (vendored, native/speexdsp) subtracts its echo
// from the mic, and the preprocessor's residual-echo suppressor (mild noise suppression, no AGC) takes out what is left.
//
// Both streams are 16 kHz mono int16 placed on one clock by their capture timestamps: index i is i/16000 s after the
// recording started. The reference is written where its timestamps put it (gaps are silence); the mic is fed in order and
// each buffer's timestamp says how far its samples are from where they were fed (`skew`: device start-up, the WAV's
// 0.3 s padding tolerance; jumps of 100 ms or more only, as the engine's tap timestamps jitter). A mic frame at true index i is processed
// with the reference at i + lead, so a mic frame waits until that much reference has arrived, or until it is `wait_max`
// samples old (system audio stalled or off: the frame is processed against silence). The timestamps alone don't put the
// echo where it physically is (buffering and device latency), so `lead` starts at a guess and is then set from the
// measured echo delay (GCC-PHAT over 2 s, once a second while the far end plays) to keep the direct path 30 ms into the filter. Thread-safe: the reference arrives on the tap's
// queue, the mic on the engine's tap thread and the pump on the main thread.
#pragma once
#include <stddef.h>
#include <stdint.h>

typedef struct mic_aec mic_aec;

typedef struct {
  int64_t frames;          // mic frames processed
  int64_t ref_missing;     // ... of which had no reference yet (processed against silence after wait_max)
  int64_t ref_active;      // ... of which had an audible reference (far end playing)
  double in_energy;        // sum of squares (int16 units / 32768) of the mic over ref_active frames
  double out_energy;       // ... and of the output over the same frames: 10*log10(in/out) = echo attenuation (ERLE)
  int64_t mic_skew;        // current mic offset (true index - fed index), samples
  int64_t ref_skew;        // the last re-anchoring jump of the reference, samples (0 = contiguous)
  int64_t delay;           // measured echo lag, samples (true index of the echo minus that of its source)
  double delay_conf;       // the last estimate's GCC-PHAT peak-to-RMS ratio (>= 12 is trusted)
  int64_t realigned;       // times the alignment moved to a new measured delay
} mic_aec_stats;

// rate: 16000; frame: samples per step (160 = 10 ms); tail: echo path length in samples (4096 = 256 ms covers laptop
// speakers and most external ones); lead: the initial reference look-ahead in samples, until the delay is measured; wait_max: the longest a mic frame waits for
// its reference, in samples. suppress: 0 = no residual-echo suppression, N > 0 = on, with the preprocessor's noise
// suppression capped at N dB. Returns NULL if SpeexDSP can't be set up.
mic_aec *mic_aec_new(int rate, int frame, int tail, int lead, int wait_max, int suppress);
void mic_aec_free(mic_aec *a);
// Far-end samples x[0..n) whose first sample is at true index `at` (from its timestamp). Within 3 ms of the end of what
// came before it is taken as contiguous; a jump forward is filled with silence.
void mic_aec_ref(mic_aec *a, int64_t at, const int16_t *x, size_t n);
// Near-end (mic) samples, in order (the output is the same samples, echo-cancelled); `at` is x[0]'s true index from its
// timestamp, or -1 if unknown (padding). Appends whatever can be processed now to out (at most cap samples, the rest
// stays pending) and returns how many. x may be NULL with n = 0 to just pump pending frames.
size_t mic_aec_mic(mic_aec *a, const int16_t *x, size_t n, int64_t at, int16_t *out, size_t cap);
// At the end of the recording: process everything pending (missing reference = silence). Returns samples written.
size_t mic_aec_drain(mic_aec *a, int16_t *out, size_t cap);
size_t mic_aec_pending(mic_aec *a);
// Start aligned for an echo lag measured earlier (samples, e.g. the last call on this output device), so the first
// seconds of the far end are cancelled too; the delay is still measured and corrected.
void mic_aec_set_lag(mic_aec *a, int64_t lag);  // mic samples fed but not yet returned
mic_aec_stats mic_aec_get_stats(mic_aec *a);
