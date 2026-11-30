// vmic_forward.m: see vmic_forward.h and docs/LIVE_ASSIST.md ("Push-to-ask").
//
//   real mic --IOProc (~10 ms)--> SPSC FIFO --resample to 48 kHz + drift control--> gate (3 ms ramp) --IOProc (10 ms)-->
//   "Call Recorder Mic Feed" (hidden output) --plug-in loopback--> "Call Recorder Mic" (what Meet / Zoom read)
//
// Two raw HAL IOProcs, no AUHAL: the source is whatever vmic_physical_input() picks (never our own device), the sink is
// the plug-in's hidden feed device, found by UID. The real-time pieces are the pure code in vmic/vmic_dsp.h. A control
// queue restarts the pair when the default input, the device list (plug-in installed, mic unplugged) or the source's
// sample rate changes.
#import <Foundation/Foundation.h>
#import "vmic_forward.h"
#import "vmic/vmic_dsp.h"

static NSString *const MIC_UID = @"CallRecorderMic_UID", *const FEED_UID = @"CallRecorderMicFeed_UID";
#define FEED_RATE 48000.0
#define MAX_FRAMES 8192

static dispatch_queue_t ctlq;
static bool wanted;                                 // between vmic_start and vmic_stop (control queue only)
static AudioObjectID srcDev, feedDev;               // running pair, 0 when stopped
static AudioDeviceIOProcID srcProc, feedProc;
static vmic_fifo fifo;
static vmic_src rs;
static vmic_ramp ramp = {1.f};
static _Atomic bool zeroOn;
static _Atomic float inLevel;                       // peak of the last real-mic buffer, 0...1 (for the push-to-ask meter)
static float mono[MAX_FRAMES];                      // feed IOProc scratch

static AudioObjectPropertyAddress paddr(AudioObjectPropertySelector s, AudioObjectPropertyScope sc) {
  return (AudioObjectPropertyAddress){s, sc, kAudioObjectPropertyElementMain};
}

float vmic_input_level(void) { return atomic_load(&inLevel); }

void vmic_fill(float *dst, const float *src, size_t n, bool zero) {
  if (zero || !src) { memset(dst, 0, n * sizeof *dst); return; }
  if (dst != src) memcpy(dst, src, n * sizeof *dst);
}

void vmic_set_zero(bool on) { atomic_store(&zeroOn, on); }

static AudioObjectID dev_for_uid(NSString *uid) {
  CFStringRef u = (__bridge CFStringRef)uid;
  AudioObjectID dev = kAudioObjectUnknown;
  UInt32 sz = sizeof dev;
  AudioObjectPropertyAddress a = paddr(kAudioHardwarePropertyTranslateUIDToDevice, kAudioObjectPropertyScopeGlobal);
  if (AudioObjectGetPropertyData(kAudioObjectSystemObject, &a, sizeof u, &u, &sz, &dev)) return kAudioObjectUnknown;
  return dev;
}

static NSString *dev_uid(AudioObjectID d) {
  CFStringRef s = NULL;
  UInt32 sz = sizeof s;
  AudioObjectPropertyAddress a = paddr(kAudioDevicePropertyDeviceUID, kAudioObjectPropertyScopeGlobal);
  if (AudioObjectGetPropertyData(d, &a, 0, NULL, &sz, &s) || !s) return nil;
  return (__bridge_transfer NSString *)s;
}

static UInt32 dev_u32(AudioObjectID d, AudioObjectPropertySelector sel, AudioObjectPropertyScope sc) {
  UInt32 v = 0, sz = sizeof v;
  AudioObjectPropertyAddress a = paddr(sel, sc);
  AudioObjectGetPropertyData(d, &a, 0, NULL, &sz, &v);
  return v;
}

static bool has_input(AudioObjectID d) {
  UInt32 sz = 0;
  AudioObjectPropertyAddress a = paddr(kAudioDevicePropertyStreams, kAudioObjectPropertyScopeInput);
  return AudioObjectGetPropertyDataSize(d, &a, 0, NULL, &sz) == 0 && sz > 0;
}

static bool is_ours(AudioObjectID d) {
  NSString *u = dev_uid(d);
  return [u isEqualToString:MIC_UID] || [u isEqualToString:FEED_UID];
}

AudioObjectID vmic_physical_input(void) {
  AudioObjectID def = kAudioObjectUnknown;
  UInt32 sz = sizeof def;
  AudioObjectPropertyAddress a = paddr(kAudioHardwarePropertyDefaultInputDevice, kAudioObjectPropertyScopeGlobal);
  AudioObjectGetPropertyData(kAudioObjectSystemObject, &a, 0, NULL, &sz, &def);
  if (def != kAudioObjectUnknown && !is_ours(def)) return def;
  a = paddr(kAudioHardwarePropertyDevices, kAudioObjectPropertyScopeGlobal);
  if (AudioObjectGetPropertyDataSize(kAudioObjectSystemObject, &a, 0, NULL, &sz) || !sz) return kAudioObjectUnknown;
  UInt32 n = sz / sizeof(AudioObjectID);
  AudioObjectID ids[n];
  if (AudioObjectGetPropertyData(kAudioObjectSystemObject, &a, 0, NULL, &sz, ids)) return kAudioObjectUnknown;
  n = sz / sizeof(AudioObjectID);
  AudioObjectID physical = kAudioObjectUnknown, any = kAudioObjectUnknown;
  for (UInt32 i = 0; i < n; i++) {
    if (!has_input(ids[i]) || is_ours(ids[i])) continue;
    UInt32 t = dev_u32(ids[i], kAudioDevicePropertyTransportType, kAudioObjectPropertyScopeGlobal);
    if (t == kAudioDeviceTransportTypeBuiltIn) return ids[i];
    if (!physical && t != kAudioDeviceTransportTypeVirtual && t != kAudioDeviceTransportTypeAggregate) physical = ids[i];
    if (!any) any = ids[i];
  }
  return physical ? physical : any;
}

int vmic_status(void) {
  AudioObjectID mic = dev_for_uid(MIC_UID);
  if (mic == kAudioObjectUnknown) return 0;
  // Our forwarder only opens the hidden feed device and the recorder never opens the mic (start_mic avoids it), so
  // anyone running the mic device is another process: the call app.
  return dev_u32(mic, kAudioDevicePropertyDeviceIsRunningSomewhere, kAudioObjectPropertyScopeGlobal) ? 2 : 1;
}

// ---- real-time IOProcs ---------------------------------------------------------------------------------------------
static OSStatus src_io(AudioObjectID d, const AudioTimeStamp *now, const AudioBufferList *in, const AudioTimeStamp *inT,
                       AudioBufferList *out, const AudioTimeStamp *outT, void *ctx) {
  if (!in || !in->mNumberBuffers) return 0;
  const AudioBuffer *b = &in->mBuffers[0];  // channel 0 (interleaved or not, it is the first sample of buffer 0)
  UInt32 ch = b->mNumberChannels ? b->mNumberChannels : 1;
  if (!b->mData) return 0;
  {
    const float *x = b->mData; size_t n = b->mDataByteSize / (sizeof(float) * ch); float pk = 0;
    for (size_t i = 0; i < n; i++) { float v = fabsf(x[i * ch]); if (v > pk) pk = v; }
    atomic_store(&inLevel, pk);
  }
  vmic_fifo_push(&fifo, b->mData, b->mDataByteSize / (sizeof(float) * ch), ch);
  return 0;
}

static OSStatus feed_io(AudioObjectID d, const AudioTimeStamp *now, const AudioBufferList *in, const AudioTimeStamp *inT,
                        AudioBufferList *out, const AudioTimeStamp *outT, void *ctx) {
  if (!out || !out->mNumberBuffers) return 0;
  AudioBuffer *b0 = &out->mBuffers[0];
  UInt32 ch0 = b0->mNumberChannels ? b0->mNumberChannels : 1;
  size_t frames = b0->mDataByteSize / (sizeof(float) * ch0);
  if (frames > MAX_FRAMES) frames = MAX_FRAMES;
  vmic_src_process(&rs, &fifo, mono, frames);
  vmic_fill_ramp(mono, mono, frames, 1, atomic_load(&zeroOn), &ramp, VMIC_RAMP_FRAMES);
  for (UInt32 k = 0; k < out->mNumberBuffers; k++) {
    AudioBuffer *b = &out->mBuffers[k];
    UInt32 ch = b->mNumberChannels ? b->mNumberChannels : 1;
    float *o = b->mData;
    if (!o) continue;
    size_t n = b->mDataByteSize / (sizeof(float) * ch);
    if (n > frames) n = frames;
    for (size_t i = 0; i < n; i++) for (UInt32 c = 0; c < ch; c++) o[i * ch + c] = mono[i];
  }
  return 0;
}

// ---- control (ctlq only) -------------------------------------------------------------------------------------------
static OSStatus on_change(AudioObjectID o, UInt32 n, const AudioObjectPropertyAddress *a, void *ctx);

static void stop_pair(void) {
  if (srcDev) {
    AudioObjectPropertyAddress a = paddr(kAudioDevicePropertyNominalSampleRate, kAudioObjectPropertyScopeGlobal);
    AudioObjectRemovePropertyListener(srcDev, &a, on_change, NULL);
  }
  if (feedProc) { AudioDeviceStop(feedDev, feedProc); AudioDeviceDestroyIOProcID(feedDev, feedProc); }
  if (srcProc) { AudioDeviceStop(srcDev, srcProc); AudioDeviceDestroyIOProcID(srcDev, srcProc); }
  feedProc = srcProc = NULL;
  srcDev = feedDev = 0;
}

static UInt32 set_buffer(AudioObjectID d, UInt32 frames) {
  AudioObjectPropertyAddress a = paddr(kAudioDevicePropertyBufferFrameSize, kAudioObjectPropertyScopeGlobal);
  AudioObjectSetPropertyData(d, &a, 0, NULL, sizeof frames, &frames);
  UInt32 got = dev_u32(d, kAudioDevicePropertyBufferFrameSize, kAudioObjectPropertyScopeGlobal);
  return got ? got : frames;
}

static void start_pair(void) {
  AudioObjectID feed = dev_for_uid(FEED_UID), src = vmic_physical_input();
  if (feed == kAudioObjectUnknown || src == kAudioObjectUnknown) return;  // plug-in not installed / no microphone
  Float64 rate = 0;
  UInt32 sz = sizeof rate;
  AudioObjectPropertyAddress a = paddr(kAudioDevicePropertyNominalSampleRate, kAudioObjectPropertyScopeGlobal);
  if (AudioObjectGetPropertyData(src, &a, 0, NULL, &sz, &rate) || rate <= 0) return;
  UInt32 srcBuf = set_buffer(src, (UInt32)(rate / 100));  // ~10 ms
  UInt32 feedBuf = set_buffer(feed, (UInt32)(FEED_RATE / 100));
  double pull = feedBuf * rate / FEED_RATE;                 // input frames the feed consumes per callback
  size_t target = (size_t)((srcBuf > pull ? srcBuf : pull) * 2.5);  // ~25 ms before a pull: both bursts + jitter
  vmic_fifo_reset(&fifo);
  vmic_src_init(&rs, rate, FEED_RATE, target);
  if (AudioDeviceCreateIOProcID(src, src_io, NULL, &srcProc)) { srcProc = NULL; return; }
  srcDev = src;
  if (AudioDeviceCreateIOProcID(feed, feed_io, NULL, &feedProc)) { feedProc = NULL; stop_pair(); return; }
  feedDev = feed;
  AudioObjectAddPropertyListener(src, &a, on_change, NULL);
  if (AudioDeviceStart(src, srcProc) || AudioDeviceStart(feed, feedProc)) stop_pair();
}

// Watch the Call Recorder Mic device's "running somewhere" flag, so the real mic is opened only while a call app is
// reading Call Recorder Mic. Forwarding all the time kept the real mic open 24/7 (the orange mic indicator never
// went away, and the mic was held open in the background for no reason).
static AudioObjectID watchedMic;
static void watch_mic(AudioObjectID mic) {
  if (mic == watchedMic) return;
  AudioObjectPropertyAddress a = paddr(kAudioDevicePropertyDeviceIsRunningSomewhere, kAudioObjectPropertyScopeGlobal);
  if (watchedMic) AudioObjectRemovePropertyListener(watchedMic, &a, on_change, NULL);
  watchedMic = mic;
  if (mic) AudioObjectAddPropertyListener(mic, &a, on_change, NULL);
}

static void reconcile(void) {
  if (!wanted) { watch_mic(0); stop_pair(); return; }
  AudioObjectID mic = dev_for_uid(MIC_UID);
  if (mic == kAudioObjectUnknown) mic = 0;
  watch_mic(mic);
  // Our own feed IOProc runs only the hidden feed device (the plug-in counts IO per device), so this is the call app.
  if (!mic || !dev_u32(mic, kAudioDevicePropertyDeviceIsRunningSomewhere, kAudioObjectPropertyScopeGlobal)) {
    stop_pair();
    return;
  }
  AudioObjectID feed = dev_for_uid(FEED_UID), src = vmic_physical_input();
  if (feedProc && feed == feedDev && src == srcDev) return;  // nothing changed
  stop_pair();
  start_pair();
}

static OSStatus on_change(AudioObjectID o, UInt32 n, const AudioObjectPropertyAddress *a, void *ctx) {
  bool rate = false;
  for (UInt32 i = 0; i < n; i++) rate |= a[i].mSelector == kAudioDevicePropertyNominalSampleRate;
  dispatch_async(ctlq, ^{
    if (rate && wanted) stop_pair();  // a new source rate needs a new resampler ratio
    reconcile();
  });
  return 0;
}

static const AudioObjectPropertySelector SYS_PROPS[] = {kAudioHardwarePropertyDefaultInputDevice, kAudioHardwarePropertyDevices};

void vmic_start(void) {
  static dispatch_once_t once;
  dispatch_once(&once, ^{ ctlq = dispatch_queue_create("callrec.vmic", DISPATCH_QUEUE_SERIAL); });
  dispatch_async(ctlq, ^{
    if (wanted) return;
    wanted = true;
    for (size_t i = 0; i < sizeof SYS_PROPS / sizeof *SYS_PROPS; i++) {
      AudioObjectPropertyAddress a = paddr(SYS_PROPS[i], kAudioObjectPropertyScopeGlobal);
      AudioObjectAddPropertyListener(kAudioObjectSystemObject, &a, on_change, NULL);
    }
    reconcile();
  });
}

void vmic_stop(void) {
  if (!ctlq) return;
  dispatch_sync(ctlq, ^{
    if (!wanted) return;
    wanted = false;
    for (size_t i = 0; i < sizeof SYS_PROPS / sizeof *SYS_PROPS; i++) {
      AudioObjectPropertyAddress a = paddr(SYS_PROPS[i], kAudioObjectPropertyScopeGlobal);
      AudioObjectRemovePropertyListener(kAudioObjectSystemObject, &a, on_change, NULL);
    }
    watch_mic(0);
    stop_pair();
  });
}
