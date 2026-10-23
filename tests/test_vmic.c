// tests/test_vmic.c: push-to-ask virtual mic, everything that can be checked without installing the driver (no sudo).
// Run through tests/test_vmic.sh, which builds the driver and passes its binary as argv[1].
//
//   1. vmic_fill (the pure gate): zero on / off, partial and empty buffers, in place, NULL source
//   2. vmic_fill_ramp: zero takes effect within one 10 ms buffer, no clicks, chunking does not change the result
//   3. the driver's loopback ring: alignment, silence when nothing (or nothing recent) was written, gap zeroing
//   4. loopback simulation: feed writes at output time, mic reads at input time, simulated clock, sine through
//   5. forwarder simulation: mic IOProc -> FIFO -> resampler -> feed IOProc with drifting, jittery clocks
//   6. the built driver binary, loaded in-process: factory, interface, properties, and one write/read through it
//   7. the real HAL: vmic_status is 0 and start/stop are harmless while the plug-in is not installed
#include <dlfcn.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <CoreAudio/AudioServerPlugIn.h>
#include "../native/vmic_forward.h"
#include "../native/vmic/vmic_dsp.h"
#include "../native/vmic/vmic_ring.h"

static int fails;
#define CHECK(name, cond) do { bool _ok = (cond); printf("%s %s\n", _ok ? "PASS" : "FAIL", name); if (!_ok) fails++; } while (0)

static double rnd(void) { return (double)rand() / RAND_MAX; }

static void test_fill(void) {
  float src[7] = {1, -2, 3, -4, 5, -6, 7}, dst[7];
  vmic_fill(dst, src, 7, false);
  CHECK("fill: zero off copies", memcmp(dst, src, sizeof src) == 0);
  vmic_fill(dst, src, 7, true);
  bool z = true; for (int i = 0; i < 7; i++) z &= dst[i] == 0;
  CHECK("fill: zero on silences", z);
  float d2[7] = {9, 9, 9, 9, 9, 9, 9};
  vmic_fill(d2, src, 3, false);
  CHECK("fill: partial buffer touches only n", d2[0] == 1 && d2[2] == 3 && d2[3] == 9);
  vmic_fill(d2, src, 0, true);
  CHECK("fill: n=0 is a no-op", d2[0] == 1 && d2[3] == 9);
  float ip[3] = {1, 2, 3};
  vmic_fill(ip, ip, 3, false);
  CHECK("fill: in place, live", ip[0] == 1 && ip[2] == 3);
  vmic_fill(ip, ip, 3, true);
  CHECK("fill: in place, zero", ip[0] == 0 && ip[2] == 0);
  float n1[2] = {5, 5};
  vmic_fill(n1, NULL, 2, false);
  CHECK("fill: NULL source is silence", n1[0] == 0 && n1[1] == 0);
}

static void test_ramp(void) {
  enum { BUF = 480 };  // one 10 ms buffer at 48 kHz, stereo
  float in[BUF * 2], out[BUF * 2];
  for (int i = 0; i < BUF * 2; i++) in[i] = 1.f;  // DC: the worst case for a click
  vmic_ramp st = {1.f};
  vmic_fill_ramp(out, in, BUF, 2, false, &st, VMIC_RAMP_FRAMES);
  bool live = true; for (int i = 0; i < BUF * 2; i++) live &= out[i] == 1.f;
  CHECK("ramp: live passes through untouched", live);
  vmic_fill_ramp(out, in, BUF, 2, true, &st, VMIC_RAMP_FRAMES);
  bool tail = true; for (int i = VMIC_RAMP_FRAMES * 2; i < BUF * 2; i++) tail &= out[i] == 0.f;
  CHECK("ramp: zero complete within one 10 ms buffer (after 3 ms)", tail && st.gain == 0.f);
  float maxstep = 0; float prev = 1.f;
  for (int i = 0; i < BUF; i++) { maxstep = fmaxf(maxstep, fabsf(out[i * 2] - prev)); prev = out[i * 2]; }
  CHECK("ramp: no click going silent (max step <= 1/144)", maxstep <= 1.f / VMIC_RAMP_FRAMES + 1e-5f);
  CHECK("ramp: channels move together", out[100] == out[101]);
  vmic_fill_ramp(out, in, BUF, 2, false, &st, VMIC_RAMP_FRAMES);
  maxstep = 0; prev = 0.f;
  for (int i = 0; i < BUF; i++) { maxstep = fmaxf(maxstep, fabsf(out[i * 2] - prev)); prev = out[i * 2]; }
  CHECK("ramp: no click coming back, live again within one buffer", maxstep <= 1.f / VMIC_RAMP_FRAMES + 1e-5f && out[BUF * 2 - 1] == 1.f);

  // Same press/release pattern in odd-sized chunks (partial buffers, switching mid-stream) == one long buffer.
  enum { N = 4800 };
  static float a[N], b[N], x[N];
  for (int i = 0; i < N; i++) x[i] = sinf(i * 0.0576f);
  vmic_ramp s1 = {1.f}, s2 = {1.f};
  bool zero_at[N]; for (int i = 0; i < N; i++) zero_at[i] = (i >= 1000 && i < 2500) || i >= 4000;
  for (int i = 0; i < N; i++) vmic_fill_ramp(a + i, x + i, 1, 1, zero_at[i], &s1, VMIC_RAMP_FRAMES);
  int sizes[] = {7, 1, 480, 13, 0, 333};
  for (int i = 0, k = 0; i < N; k++) {
    int n = sizes[k % 6]; if (i + n > N) n = N - i;
    // the flag is sampled per chunk in real use; to compare, split chunks where the flag flips
    int m = 0; while (m < n && zero_at[i + m] == zero_at[i]) m++;
    if (n && m == 0) m = 1;
    vmic_fill_ramp(b + i, x + i, m, 1, zero_at[i], &s2, VMIC_RAMP_FRAMES);
    i += m;
  }
  bool same = true; for (int i = 0; i < N; i++) same &= fabsf(a[i] - b[i]) < 1e-6f;
  CHECK("ramp: partial buffers give the same output as one buffer", same);
  float ms = 0; for (int i = 1; i < N; i++) ms = fmaxf(ms, fabsf(a[i] - a[i - 1]));
  CHECK("ramp: sine through press/release stays click-free", ms < 0.07f);
}

static vmic_ring ring;

static void test_ring(void) {
  float w[512 * 2], r[512 * 2];
  vmic_ring_reset(&ring);
  vmic_ring_read(&ring, 1000, r, 512);
  bool z = true; for (int i = 0; i < 1024; i++) z &= r[i] == 0;
  CHECK("ring: nothing written reads as silence", z);
  for (int i = 0; i < 1024; i++) w[i] = (float)(i + 1);
  vmic_ring_write(&ring, 8190, w, 512);  // straddles the wrap
  vmic_ring_read(&ring, 8190, r, 512);
  CHECK("ring: write/read round trip across the wrap", memcmp(w, r, sizeof w) == 0);
  vmic_ring_read(&ring, 8190 + 256, r, 512);
  bool half = r[0] == w[512] && r[511] == w[1023] && r[512] == 0 && r[1023] == 0;
  CHECK("ring: frames past the newest write are silence", half);
  vmic_ring_read(&ring, 8190 + 512 + VMIC_RING_FRAMES, r, 4);
  CHECK("ring: a stopped writer leaves silence, not a replay", r[0] == 0 && r[7] == 0);
  vmic_ring_write(&ring, 8190 + 512 + 3000, w, 4);  // writer resumes after a gap
  vmic_ring_read(&ring, 8190 + 512, r, 4);
  CHECK("ring: a gap is zeroed, old audio does not resurface", r[0] == 0 && r[7] == 0);
  vmic_ring_read(&ring, 8190 + 300, r, 1);
  CHECK("ring: data before the gap is still readable", r[0] == w[600]);
  vmic_ring_write(&ring, 100, w, 4);  // far older than the window: must not clobber current frames
  vmic_ring_read(&ring, 8190 + 512 + 3000, r, 1);
  CHECK("ring: a stale write is ignored", r[0] == w[0] && r[1] == w[1]);
}

// Feed (forwarder) writes 480-frame buffers at output time now+lead; the call app reads 512-frame buffers at input time
// now-lag, on the same clock, as the HAL does for two devices with identical zero timestamps.
static void test_loopback(void) {
  vmic_ring_reset(&ring);
  const double f = 440.0, A = 0.5;
  uint64_t nextW = 48000 + 480 + 64, nextR = 48000 - 512 - 32;  // output runs ahead, input behind
  float buf[512 * 2];
  double maxstep = 0, prev = 0; uint64_t got = 0, firstNonZero = 0; bool started = false, phase_ok = true;
  for (uint64_t now = 48000; now < 48000 * 30; now += 16) {  // 30 s, 1/3 ms ticks
    while (nextW <= now + 480 + 64) {  // writer wakes one buffer + safety ahead of its output time
      float w[480 * 2];
      for (int i = 0; i < 480; i++) { double s = A * sin(2 * M_PI * f * (nextW + i) / 48000); w[2 * i] = w[2 * i + 1] = (float)s; }
      vmic_ring_write(&ring, nextW, w, 480);
      nextW += 480;
    }
    while (nextR + 512 + 32 <= now) {  // reader wakes when its input buffer is complete
      vmic_ring_read(&ring, nextR, buf, 512);
      for (int i = 0; i < 512; i++) {
        double y = buf[2 * i];
        if (!started && y != 0) { started = true; firstNonZero = nextR + i; }
        if (started) {
          if (nextR + i > firstNonZero) maxstep = fmax(maxstep, fabs(y - prev));
          double expect = A * sin(2 * M_PI * f * (nextR + i) / 48000);
          phase_ok &= fabs(y - expect) < 1e-5;  // sample-exact: same sample time in, same sample time out
          got++;
        }
        prev = y;
      }
      nextR += 512;
    }
  }
  CHECK("loopback: mic reads exactly what the feed wrote at the same sample time", phase_ok && got > 48000 * 28);
  CHECK("loopback: no glitches over 30 s (max step below a 440 Hz sine's)", maxstep < A * 2 * M_PI * f / 48000 * 1.01);
  printf("     loopback: first audio at sample %llu; added latency = feed lead + call-app buffer (~%.1f ms here)\n",
         (unsigned long long)firstNonZero, (480 + 64 + 512 + 32) / 48.0);
}

// Mic IOProc pushes bursts at its own (drifting) clock; feed IOProc pulls 480 frames at 48 kHz with jitter.
static vmic_fifo fifo;
static void sim_forward(double in_rate, double drift_ppm, double jitter_ms, const char *label) {
  vmic_src rs; vmic_fifo_reset(&fifo);
  unsigned srcBuf = (unsigned)(in_rate / 100);
  double pull = 480 * in_rate / 48000;
  vmic_src_init(&rs, in_rate, 48000, (size_t)((srcBuf > pull ? srcBuf : pull) * 2.5));
  const double f = 300, A = 0.5, secs = 600;
  double tIn = 0.0013, tOut = 0.0071, inPeriod = srcBuf / (in_rate * (1 + drift_ppm * 1e-6)), outPeriod = 0.01;
  uint64_t inPos = 0, uruns_late = 0; double maxstep = 0, prev = 0, fillMax = 0, fillSum = 0; uint64_t fillN = 0;
  float out[480], in[2048];
  while (tOut < secs) {
    double tInJ = tIn + (rnd() - 0.5) * jitter_ms * 1e-3, tOutJ = tOut + (rnd() - 0.5) * jitter_ms * 1e-3;
    if (tInJ <= tOutJ) {
      for (unsigned i = 0; i < srcBuf; i++) in[i] = (float)(A * sin(2 * M_PI * f * (double)(inPos + i) / in_rate));
      vmic_fifo_push(&fifo, in, srcBuf, 1);
      inPos += srcBuf; tIn += inPeriod;
    } else {
      uint64_t u0 = rs.underruns;
      vmic_src_process(&rs, &fifo, out, 480);
      if (tOut > 1.0) {
        uruns_late += rs.underruns - u0;
        for (int i = 0; i < 480; i++) { maxstep = fmax(maxstep, fabs(out[i] - prev)); prev = out[i]; }
        double fill = vmic_fifo_fill(&fifo) / in_rate * 1000; fillMax = fmax(fillMax, fill); fillSum += fill; fillN++;
      } else prev = out[479];
      tOut += outPeriod;
    }
  }
  char name[200];
  snprintf(name, sizeof name, "forward %s: no underruns or trims after the first second (10 simulated min)", label);
  CHECK(name, uruns_late == 0 && rs.trims == 0);
  snprintf(name, sizeof name, "forward %s: output is a continuous sine (no dropped or repeated blocks)", label);
  CHECK(name, maxstep < A * 2 * M_PI * f / 48000 * 1.05);
  printf("     forward %s: FIFO avg %.1f ms, max %.1f ms (+10 ms feed buffer, + driver loopback)\n", label, fillSum / fillN, fillMax);
}

static void test_driver(const char *path) {
  if (!path) { printf("SKIP driver binary: no path given\n"); return; }
  void *h = dlopen(path, RTLD_NOW | RTLD_LOCAL);
  CHECK("driver: binary loads", h != NULL);
  if (!h) { printf("     %s\n", dlerror()); return; }
  void *(*create)(CFAllocatorRef, CFUUIDRef) = (void *(*)(CFAllocatorRef, CFUUIDRef))dlsym(h, "CallRecorderMic_Create");
  CHECK("driver: factory exported", create != NULL);
  if (!create) return;
  AudioServerPlugInDriverRef d = create(NULL, kAudioServerPlugInTypeUUID);
  CHECK("driver: factory returns a driver for the plug-in type", d != NULL);
  AudioServerPlugInDriverRef d2 = NULL;
  HRESULT hr = (*d)->QueryInterface(d, CFUUIDGetUUIDBytes(kAudioServerPlugInDriverInterfaceUUID), (void **)&d2);
  CHECK("driver: QueryInterface(driver interface)", hr == S_OK && d2 == d);
  static AudioServerPlugInHostInterface no_host;  // the driver only stores the host pointer
  CHECK("driver: Initialize", (*d)->Initialize(d, &no_host) == 0);
  AudioObjectPropertyAddress a = {kAudioPlugInPropertyDeviceList, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain};
  AudioObjectID ids[4] = {0}; UInt32 sz = 0;
  (*d)->GetPropertyData(d, kAudioObjectPlugInObject, 0, &a, 0, NULL, sizeof ids, &sz, ids);
  CHECK("driver: two devices", sz == 2 * sizeof(AudioObjectID));
  AudioObjectID mic = 0, feed = 0;
  a.mSelector = kAudioPlugInPropertyTranslateUIDToDevice;
  CFStringRef u1 = CFSTR("CallRecorderMic_UID"), u2 = CFSTR("CallRecorderMicFeed_UID");
  sz = 0; (*d)->GetPropertyData(d, kAudioObjectPlugInObject, 0, &a, sizeof u1, &u1, sizeof mic, &sz, &mic);
  sz = 0; (*d)->GetPropertyData(d, kAudioObjectPlugInObject, 0, &a, sizeof u2, &u2, sizeof feed, &sz, &feed);
  CHECK("driver: UIDs translate to the two devices", mic && feed && mic != feed);
  CFStringRef name = NULL; a.mSelector = kAudioObjectPropertyName;
  (*d)->GetPropertyData(d, mic, 0, &a, 0, NULL, sizeof name, &sz, &name);
  CHECK("driver: mic is named \"Call Recorder Mic\"", name && CFStringCompare(name, CFSTR("Call Recorder Mic"), 0) == 0);
  UInt32 hidden = 9; a.mSelector = kAudioDevicePropertyIsHidden;
  (*d)->GetPropertyData(d, feed, 0, &a, 0, NULL, sizeof hidden, &sz, &hidden);
  UInt32 hidMic = 9; (*d)->GetPropertyData(d, mic, 0, &a, 0, NULL, sizeof hidMic, &sz, &hidMic);
  CHECK("driver: feed hidden, mic visible", hidden == 1 && hidMic == 0);
  AudioObjectID st[2]; a.mSelector = kAudioDevicePropertyStreams; a.mScope = kAudioObjectPropertyScopeOutput;
  sz = 0; (*d)->GetPropertyData(d, mic, 0, &a, 0, NULL, sizeof st, &sz, st);
  UInt32 micOut = sz; a.mScope = kAudioObjectPropertyScopeInput;
  sz = 0; (*d)->GetPropertyData(d, mic, 0, &a, 0, NULL, sizeof st, &sz, st);
  AudioObjectID micStream = st[0];
  CHECK("driver: mic has one input stream and no output", micOut == 0 && sz == sizeof(AudioObjectID));
  a.mScope = kAudioObjectPropertyScopeGlobal; sz = 0;
  (*d)->GetPropertyData(d, feed, 0, &a, 0, NULL, sizeof st, &sz, st);
  AudioObjectID feedStream = st[0];
  AudioStreamBasicDescription f = {0}; a.mSelector = kAudioStreamPropertyVirtualFormat;
  (*d)->GetPropertyData(d, micStream, 0, &a, 0, NULL, sizeof f, &sz, &f);
  CHECK("driver: 48 kHz float32 stereo", f.mSampleRate == 48000 && f.mChannelsPerFrame == 2 && f.mBitsPerChannel == 32 &&
                                         (f.mFormatFlags & kAudioFormatFlagIsFloat));
  a.mSelector = kAudioObjectPropertyName;
  CHECK("driver: HasProperty / unknown property rejected", (*d)->HasProperty(d, mic, 0, &a) &&
        ((a.mSelector = 'zzzz'), !(*d)->HasProperty(d, mic, 0, &a)));
  Float64 t1, t2; UInt64 h1, h2, seed;
  (*d)->GetZeroTimeStamp(d, mic, 0, &t1, &h1, &seed); (*d)->GetZeroTimeStamp(d, feed, 0, &t2, &h2, &seed);
  CHECK("driver: both devices share one clock", t1 == t2 && h1 == h2);
  Boolean will, inPlace;
  (*d)->WillDoIOOperation(d, feed, 0, kAudioServerPlugInIOOperationWriteMix, &will, &inPlace);
  bool w1 = will; (*d)->WillDoIOOperation(d, mic, 0, kAudioServerPlugInIOOperationReadInput, &will, &inPlace);
  CHECK("driver: feed takes WriteMix, mic does ReadInput", w1 && will);
  float wb[480 * 2], rb[480 * 2];
  for (int i = 0; i < 960; i++) wb[i] = (float)i / 960;
  AudioServerPlugInIOCycleInfo ci = {0};
  ci.mOutputTime.mSampleTime = 96000; ci.mInputTime.mSampleTime = 96000;
  (*d)->StartIO(d, feed, 1); (*d)->StartIO(d, mic, 2);
  (*d)->DoIOOperation(d, feed, feedStream, 1, kAudioServerPlugInIOOperationWriteMix, 480, &ci, wb, NULL);
  (*d)->DoIOOperation(d, mic, micStream, 2, kAudioServerPlugInIOOperationReadInput, 480, &ci, rb, NULL);
  CHECK("driver: what the feed writes at sample time T, the mic reads at T", memcmp(wb, rb, sizeof wb) == 0);
  UInt32 running = 0; a.mSelector = kAudioDevicePropertyDeviceIsRunning;
  (*d)->GetPropertyData(d, mic, 0, &a, 0, NULL, sizeof running, &sz, &running);
  (*d)->StopIO(d, feed, 1); (*d)->StopIO(d, mic, 2);
  UInt32 stopped = 9; (*d)->GetPropertyData(d, mic, 0, &a, 0, NULL, sizeof stopped, &sz, &stopped);
  CHECK("driver: IsRunning follows StartIO / StopIO", running == 1 && stopped == 0);
}

// Real HAL queries only (no audio is opened unless the plug-in is installed, and then only by vmic_start).
static void test_hal(void) {
  int st = vmic_status();
  if (st == 0) {
    CHECK("hal: plug-in not installed -> vmic_status 0", true);
    vmic_start(); vmic_set_zero(true); vmic_set_zero(false); vmic_stop();
    CHECK("hal: vmic_start / vmic_stop are harmless without the plug-in", vmic_status() == 0);
  } else printf("SKIP hal: plug-in is installed (status %d); start/stop not exercised here\n", st);
  AudioObjectID d = vmic_physical_input();
  printf("     hal: recorder / forwarder source would be device %u\n", (unsigned)d);
}

int main(int argc, char **argv) {
  srand(7);
  test_fill();
  test_ramp();
  test_ring();
  test_loopback();
  sim_forward(48000, 0, 0, "48 kHz mic, same clock");
  sim_forward(48000, 300, 2, "48 kHz mic, +300 ppm, 2 ms jitter");
  sim_forward(48000, -300, 2, "48 kHz mic, -300 ppm, 2 ms jitter");
  sim_forward(44100, 150, 2, "44.1 kHz mic, +150 ppm");
  sim_forward(16000, -200, 3, "16 kHz Bluetooth mic, -200 ppm");
  test_driver(argc > 1 ? argv[1] : NULL);
  test_hal();
  printf(fails ? "\n%d FAILED\n" : "\nall passed\n", fails);
  return fails != 0;
}
