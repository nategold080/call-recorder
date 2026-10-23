// vmic_forward: forwards the real microphone into the "Call Recorder Mic" virtual device (native/vmic/) for push-to-ask,
// writing silence while push-to-ask is held. Contract: docs/LIVE_ASSIST.md, "Push-to-ask".
#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <CoreAudio/CoreAudio.h>

#ifdef __cplusplus
extern "C" {
#endif

void vmic_start(void);       // start forwarding (no-op if the plug-in is not installed); follows default-input changes
void vmic_stop(void);
void vmic_set_zero(bool on); // true: the call hears silence; takes effect within one ~10 ms buffer (3 ms ramp)
float vmic_input_level(void); // peak 0...1 of the latest real-mic buffer (meter only)
int vmic_status(void);       // 0 plug-in not installed, 1 installed but nobody reads it, 2 a call app is reading it

// Pure gate: dst[i] = zero ? 0 : src[i] for n samples (any channel layout). dst may equal src; src may be NULL (silence).
void vmic_fill(float *dst, const float *src, size_t n, bool zero);

// The physical input to record from: the default input, unless that is the Call Recorder Mic (or another virtual
// device), in which case the built-in input, else the first other physical input. kAudioObjectUnknown if none.
AudioObjectID vmic_physical_input(void);

#ifdef __cplusplus
}
#endif
