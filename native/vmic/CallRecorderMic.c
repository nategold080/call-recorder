// CallRecorderMic.c: "Call Recorder Mic", a minimal AudioServerPlugIn (HAL driver) for push-to-ask (docs/LIVE_ASSIST.md).
//
// Two devices share one loopback ring (vmic_ring.h) and one clock:
//   "Call Recorder Mic"       UID CallRecorderMic_UID       input only, 48 kHz float32 stereo: what Meet / Zoom pick
//   "Call Recorder Mic Feed"  UID CallRecorderMicFeed_UID   output only, hidden from device lists; only the menu-bar
//                                                           app's forwarder (native/vmic_forward.m) writes to it,
//                                                           finding it by UID
// Splitting the loopback into a hidden output device keeps "Call Recorder Mic" out of every speaker menu.
// Both devices report identical zero timestamps from one host-time anchor, so their sample times line up, and a frame
// written to the feed at output sample time T is read by the mic at input sample time T.
//
// Written from scratch against <CoreAudio/AudioServerPlugIn.h>. The object layout follows the shape of Apple's
// "NullAudio" sample driver, and the shared-ring loopback with host-time zero stamps follows the design of BlackHole
// (GPL-3.0); no code was copied from either. No controls (volume/mute), no box, one fixed format.
#include <CoreAudio/AudioServerPlugIn.h>
#include <mach/mach_time.h>
#include <pthread.h>
#include <stdatomic.h>
#include "vmic_ring.h"

#define FACTORY_UUID "A5E0C3D2-7B41-4E8F-9C6A-2F1D8B3E4C57"  // also in Info.plist (build.sh)
#define MANUFACTURER "Nate's Call Recorder"
#define MIC_NAME "Call Recorder Mic"
#define MIC_UID "CallRecorderMic_UID"
#define FEED_NAME "Call Recorder Mic Feed"
#define FEED_UID "CallRecorderMicFeed_UID"
#define MODEL_UID "CallRecorderMic_ModelUID"
#define PERIOD 16384  // zero-timestamp period, frames

enum { OBJ_PLUGIN = kAudioObjectPlugInObject, OBJ_MIC = 2, OBJ_MIC_STREAM = 3, OBJ_FEED = 4, OBJ_FEED_STREAM = 5 };

static AudioServerPlugInHostRef host;
static _Atomic UInt32 refs = 1;
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static UInt32 io_count[2];        // per device (0 mic, 1 feed): StartIO minus StopIO
static UInt64 anchor;             // host time of sample 0, shared by both devices
static Float64 ticks_per_frame;
static vmic_ring ring;

static int dev_index(AudioObjectID d) { return d == OBJ_MIC ? 0 : d == OBJ_FEED ? 1 : -1; }
static bool is_input(AudioObjectID o) { return o == OBJ_MIC || o == OBJ_MIC_STREAM; }

static AudioStreamBasicDescription fmt(void) {
  return (AudioStreamBasicDescription){
    .mSampleRate = VMIC_RATE, .mFormatID = kAudioFormatLinearPCM,
    .mFormatFlags = kAudioFormatFlagIsFloat | kAudioFormatFlagsNativeEndian | kAudioFormatFlagIsPacked,
    .mBytesPerPacket = 4 * VMIC_CH, .mFramesPerPacket = 1, .mBytesPerFrame = 4 * VMIC_CH,
    .mChannelsPerFrame = VMIC_CH, .mBitsPerChannel = 32};
}

// ---- property plumbing ---------------------------------------------------------------------------------------------
// One function answers both "how big" (out == NULL) and "give me the data", so the two can never disagree.
#define PUT(T, v) do { if (out) { if (inSize < sizeof(T)) return kAudioHardwareBadPropertySizeError; *(T *)out = (v); } \
                       *outSize = sizeof(T); return 0; } while (0)
#define PUT_STR(s) PUT(CFStringRef, CFSTR(s))  // the host releases what we return; CFSTR constants are immortal

static OSStatus put_ids(const AudioObjectID *ids, UInt32 n, UInt32 inSize, UInt32 *outSize, void *out) {
  if (out) {
    UInt32 k = inSize / sizeof(AudioObjectID);
    if (k > n) k = n;
    memcpy(out, ids, k * sizeof(AudioObjectID));
    *outSize = k * sizeof(AudioObjectID);
  } else *outSize = n * sizeof(AudioObjectID);
  return 0;
}

static OSStatus prop(AudioObjectID obj, const AudioObjectPropertyAddress *a, UInt32 qSize, const void *q,
                     UInt32 inSize, UInt32 *outSize, void *out) {
  AudioObjectPropertySelector sel = a->mSelector;
  AudioObjectPropertyScope scope = a->mScope;
  if (obj == OBJ_PLUGIN) {
    switch (sel) {
      case kAudioObjectPropertyBaseClass: PUT(AudioClassID, kAudioObjectClassID);
      case kAudioObjectPropertyClass: PUT(AudioClassID, kAudioPlugInClassID);
      case kAudioObjectPropertyOwner: PUT(AudioObjectID, kAudioObjectUnknown);
      case kAudioObjectPropertyManufacturer: PUT_STR(MANUFACTURER);
      case kAudioObjectPropertyOwnedObjects:
      case kAudioPlugInPropertyDeviceList: { AudioObjectID ids[] = {OBJ_MIC, OBJ_FEED}; return put_ids(ids, 2, inSize, outSize, out); }
      case kAudioPlugInPropertyBoxList: return put_ids(NULL, 0, inSize, outSize, out);
      case kAudioPlugInPropertyTranslateUIDToBox: PUT(AudioObjectID, kAudioObjectUnknown);
      case kAudioPlugInPropertyTranslateUIDToDevice: {
        AudioObjectID d = kAudioObjectUnknown;
        if (out && q && qSize == sizeof(CFStringRef)) {
          CFStringRef uid = *(const CFStringRef *)q;
          if (uid && CFStringCompare(uid, CFSTR(MIC_UID), 0) == kCFCompareEqualTo) d = OBJ_MIC;
          if (uid && CFStringCompare(uid, CFSTR(FEED_UID), 0) == kCFCompareEqualTo) d = OBJ_FEED;
        }
        PUT(AudioObjectID, d);
      }
      case kAudioPlugInPropertyResourceBundle: PUT_STR("");
    }
    return kAudioHardwareUnknownPropertyError;
  }
  if (obj == OBJ_MIC || obj == OBJ_FEED) {
    bool mic = obj == OBJ_MIC;
    AudioObjectID stream = mic ? OBJ_MIC_STREAM : OBJ_FEED_STREAM;
    AudioObjectPropertyScope dir = mic ? kAudioObjectPropertyScopeInput : kAudioObjectPropertyScopeOutput;
    bool in_scope = scope == kAudioObjectPropertyScopeGlobal || scope == dir;
    switch (sel) {
      case kAudioObjectPropertyBaseClass: PUT(AudioClassID, kAudioObjectClassID);
      case kAudioObjectPropertyClass: PUT(AudioClassID, kAudioDeviceClassID);
      case kAudioObjectPropertyOwner: PUT(AudioObjectID, OBJ_PLUGIN);
      case kAudioObjectPropertyName: if (mic) PUT_STR(MIC_NAME); else PUT_STR(FEED_NAME);
      case kAudioObjectPropertyManufacturer: PUT_STR(MANUFACTURER);
      case kAudioDevicePropertyDeviceUID: if (mic) PUT_STR(MIC_UID); else PUT_STR(FEED_UID);
      case kAudioDevicePropertyModelUID: PUT_STR(MODEL_UID);
      case kAudioObjectPropertyOwnedObjects:
      case kAudioDevicePropertyStreams: return put_ids(&stream, in_scope ? 1 : 0, inSize, outSize, out);
      case kAudioObjectPropertyControlList: return put_ids(NULL, 0, inSize, outSize, out);
      case kAudioDevicePropertyTransportType: PUT(UInt32, kAudioDeviceTransportTypeVirtual);
      case kAudioDevicePropertyRelatedDevices: return put_ids(&obj, 1, inSize, outSize, out);
      case kAudioDevicePropertyClockDomain: PUT(UInt32, 0);
      case kAudioDevicePropertyDeviceIsAlive: PUT(UInt32, 1);
      case kAudioDevicePropertyDeviceIsRunning: {
        pthread_mutex_lock(&lock); UInt32 r = io_count[dev_index(obj)] > 0; pthread_mutex_unlock(&lock);
        PUT(UInt32, r);
      }
      case kAudioDevicePropertyDeviceCanBeDefaultDevice: PUT(UInt32, mic && scope == kAudioObjectPropertyScopeInput);
      case kAudioDevicePropertyDeviceCanBeDefaultSystemDevice: PUT(UInt32, 0);
      case kAudioDevicePropertyLatency: PUT(UInt32, 0);
      case kAudioDevicePropertySafetyOffset: PUT(UInt32, 0);
      case kAudioDevicePropertyNominalSampleRate: PUT(Float64, VMIC_RATE);
      case kAudioDevicePropertyAvailableNominalSampleRates: PUT(AudioValueRange, ((AudioValueRange){VMIC_RATE, VMIC_RATE}));
      case kAudioDevicePropertyIsHidden: PUT(UInt32, !mic);
      case kAudioDevicePropertyZeroTimeStampPeriod: PUT(UInt32, PERIOD);
      case kAudioDevicePropertyClockIsStable: PUT(UInt32, 1);
      case kAudioDevicePropertyPreferredChannelsForStereo: {
        if (out) {
          if (inSize < 2 * sizeof(UInt32)) return kAudioHardwareBadPropertySizeError;
          ((UInt32 *)out)[0] = 1; ((UInt32 *)out)[1] = 2;
        }
        *outSize = 2 * sizeof(UInt32); return 0;
      }
    }
    return kAudioHardwareUnknownPropertyError;
  }
  if (obj == OBJ_MIC_STREAM || obj == OBJ_FEED_STREAM) {
    bool in = is_input(obj);
    switch (sel) {
      case kAudioObjectPropertyBaseClass: PUT(AudioClassID, kAudioObjectClassID);
      case kAudioObjectPropertyClass: PUT(AudioClassID, kAudioStreamClassID);
      case kAudioObjectPropertyOwner: PUT(AudioObjectID, in ? OBJ_MIC : OBJ_FEED);
      case kAudioObjectPropertyOwnedObjects: return put_ids(NULL, 0, inSize, outSize, out);
      case kAudioObjectPropertyName: if (in) PUT_STR(MIC_NAME); else PUT_STR(FEED_NAME);
      case kAudioStreamPropertyIsActive: PUT(UInt32, 1);
      case kAudioStreamPropertyDirection: PUT(UInt32, in ? 1 : 0);
      case kAudioStreamPropertyTerminalType: PUT(UInt32, in ? kAudioStreamTerminalTypeMicrophone : kAudioStreamTerminalTypeLine);
      case kAudioStreamPropertyStartingChannel: PUT(UInt32, 1);
      case kAudioStreamPropertyLatency: PUT(UInt32, 0);
      case kAudioStreamPropertyVirtualFormat:
      case kAudioStreamPropertyPhysicalFormat: PUT(AudioStreamBasicDescription, fmt());
      case kAudioStreamPropertyAvailableVirtualFormats:
      case kAudioStreamPropertyAvailablePhysicalFormats:
        PUT(AudioStreamRangedDescription, ((AudioStreamRangedDescription){fmt(), {VMIC_RATE, VMIC_RATE}}));
    }
    return kAudioHardwareUnknownPropertyError;
  }
  return kAudioHardwareBadObjectError;
}

// ---- IUnknown ------------------------------------------------------------------------------------------------------
static AudioServerPlugInDriverInterface vtable;
static AudioServerPlugInDriverInterface *vtable_ptr = &vtable;
static AudioServerPlugInDriverRef driver = &vtable_ptr;

static HRESULT QueryInterface(void *self, REFIID iid, LPVOID *outInterface) {
  CFUUIDRef want = CFUUIDCreateFromUUIDBytes(NULL, iid);
  bool ok = CFEqual(want, IUnknownUUID) || CFEqual(want, kAudioServerPlugInDriverInterfaceUUID);
  CFRelease(want);
  if (!outInterface) return kAudioHardwareIllegalOperationError;
  if (!ok) { *outInterface = NULL; return E_NOINTERFACE; }
  atomic_fetch_add(&refs, 1);
  *outInterface = driver;
  return S_OK;
}
static ULONG AddRef(void *self) { return atomic_fetch_add(&refs, 1) + 1; }
static ULONG Release(void *self) { UInt32 r = atomic_load(&refs); if (r > 0) r = atomic_fetch_sub(&refs, 1) - 1; return r; }

// ---- driver --------------------------------------------------------------------------------------------------------
static OSStatus Initialize(AudioServerPlugInDriverRef d, AudioServerPlugInHostRef h) {
  host = h;
  mach_timebase_info_data_t tb; mach_timebase_info(&tb);
  ticks_per_frame = (1e9 * (Float64)tb.denom / (Float64)tb.numer) / VMIC_RATE;
  anchor = mach_absolute_time();
  vmic_ring_reset(&ring);
  return 0;
}
static OSStatus CreateDevice(AudioServerPlugInDriverRef d, CFDictionaryRef desc, const AudioServerPlugInClientInfo *c, AudioObjectID *o) {
  return kAudioHardwareUnsupportedOperationError;
}
static OSStatus DestroyDevice(AudioServerPlugInDriverRef d, AudioObjectID o) { return kAudioHardwareUnsupportedOperationError; }
static OSStatus AddDeviceClient(AudioServerPlugInDriverRef d, AudioObjectID o, const AudioServerPlugInClientInfo *c) { return 0; }
static OSStatus RemoveDeviceClient(AudioServerPlugInDriverRef d, AudioObjectID o, const AudioServerPlugInClientInfo *c) { return 0; }
static OSStatus PerformConfigChange(AudioServerPlugInDriverRef d, AudioObjectID o, UInt64 a, void *i) { return 0; }
static OSStatus AbortConfigChange(AudioServerPlugInDriverRef d, AudioObjectID o, UInt64 a, void *i) { return 0; }

static Boolean HasProperty(AudioServerPlugInDriverRef d, AudioObjectID o, pid_t pid, const AudioObjectPropertyAddress *a) {
  UInt32 sz = 0;
  return prop(o, a, 0, NULL, 0, &sz, NULL) == 0;
}
static OSStatus IsPropertySettable(AudioServerPlugInDriverRef d, AudioObjectID o, pid_t pid, const AudioObjectPropertyAddress *a, Boolean *out) {
  UInt32 sz = 0;
  OSStatus st = prop(o, a, 0, NULL, 0, &sz, NULL);
  if (st) return st;
  // The single fixed format and rate are "settable" to themselves, so apps that insist on setting them succeed.
  *out = a->mSelector == kAudioDevicePropertyNominalSampleRate || a->mSelector == kAudioStreamPropertyVirtualFormat ||
         a->mSelector == kAudioStreamPropertyPhysicalFormat;
  return 0;
}
static OSStatus GetPropertyDataSize(AudioServerPlugInDriverRef d, AudioObjectID o, pid_t pid, const AudioObjectPropertyAddress *a,
                                    UInt32 qSize, const void *q, UInt32 *outSize) {
  return prop(o, a, qSize, q, 0, outSize, NULL);
}
static OSStatus GetPropertyData(AudioServerPlugInDriverRef d, AudioObjectID o, pid_t pid, const AudioObjectPropertyAddress *a,
                                UInt32 qSize, const void *q, UInt32 inSize, UInt32 *outSize, void *out) {
  if (!out || !outSize) return kAudioHardwareIllegalOperationError;
  return prop(o, a, qSize, q, inSize, outSize, out);
}
static OSStatus SetPropertyData(AudioServerPlugInDriverRef d, AudioObjectID o, pid_t pid, const AudioObjectPropertyAddress *a,
                                UInt32 qSize, const void *q, UInt32 inSize, const void *in) {
  switch (a->mSelector) {
    case kAudioDevicePropertyNominalSampleRate:
      if (inSize < sizeof(Float64)) return kAudioHardwareBadPropertySizeError;
      return *(const Float64 *)in == VMIC_RATE ? 0 : kAudioDeviceUnsupportedFormatError;
    case kAudioStreamPropertyVirtualFormat:
    case kAudioStreamPropertyPhysicalFormat: {
      if (inSize < sizeof(AudioStreamBasicDescription)) return kAudioHardwareBadPropertySizeError;
      const AudioStreamBasicDescription *f = in;
      AudioStreamBasicDescription g = fmt();
      return f->mSampleRate == g.mSampleRate && f->mFormatID == g.mFormatID && f->mChannelsPerFrame == g.mChannelsPerFrame &&
             f->mBitsPerChannel == g.mBitsPerChannel && (f->mFormatFlags & kAudioFormatFlagIsFloat) ? 0 : kAudioDeviceUnsupportedFormatError;
    }
  }
  return kAudioHardwareUnknownPropertyError;
}

static OSStatus StartIO(AudioServerPlugInDriverRef d, AudioObjectID o, UInt32 client) {
  int i = dev_index(o);
  if (i < 0) return kAudioHardwareBadObjectError;
  pthread_mutex_lock(&lock); io_count[i]++; pthread_mutex_unlock(&lock);
  return 0;
}
static OSStatus StopIO(AudioServerPlugInDriverRef d, AudioObjectID o, UInt32 client) {
  int i = dev_index(o);
  if (i < 0) return kAudioHardwareBadObjectError;
  pthread_mutex_lock(&lock); if (io_count[i]) io_count[i]--; pthread_mutex_unlock(&lock);
  return 0;
}
// Stateless and identical for both devices: the most recent multiple of PERIOD frames since the shared anchor.
static OSStatus GetZeroTimeStamp(AudioServerPlugInDriverRef d, AudioObjectID o, UInt32 client, Float64 *sampleTime, UInt64 *hostTime, UInt64 *seed) {
  UInt64 now = mach_absolute_time();
  Float64 ticks_per_period = ticks_per_frame * PERIOD;
  UInt64 n = (UInt64)((Float64)(now - anchor) / ticks_per_period);
  *sampleTime = (Float64)(n * PERIOD);
  *hostTime = anchor + (UInt64)((Float64)n * ticks_per_period);
  *seed = 1;
  return 0;
}
static OSStatus WillDoIOOperation(AudioServerPlugInDriverRef d, AudioObjectID o, UInt32 client, UInt32 op, Boolean *will, Boolean *inPlace) {
  *will = (o == OBJ_MIC && op == kAudioServerPlugInIOOperationReadInput) || (o == OBJ_FEED && op == kAudioServerPlugInIOOperationWriteMix);
  *inPlace = true;
  return 0;
}
static OSStatus BeginIOOperation(AudioServerPlugInDriverRef d, AudioObjectID o, UInt32 client, UInt32 op, UInt32 n, const AudioServerPlugInIOCycleInfo *ci) { return 0; }
static OSStatus DoIOOperation(AudioServerPlugInDriverRef d, AudioObjectID o, AudioObjectID stream, UInt32 client, UInt32 op, UInt32 n,
                              const AudioServerPlugInIOCycleInfo *ci, void *main, void *secondary) {
  if (op == kAudioServerPlugInIOOperationReadInput && stream == OBJ_MIC_STREAM) {
    Float64 t = ci->mInputTime.mSampleTime;
    vmic_ring_read(&ring, t > 0 ? (uint64_t)t : 0, main, n);
  } else if (op == kAudioServerPlugInIOOperationWriteMix && stream == OBJ_FEED_STREAM) {
    Float64 t = ci->mOutputTime.mSampleTime;
    if (t >= 0) vmic_ring_write(&ring, (uint64_t)t, main, n);
  }
  return 0;
}
static OSStatus EndIOOperation(AudioServerPlugInDriverRef d, AudioObjectID o, UInt32 client, UInt32 op, UInt32 n, const AudioServerPlugInIOCycleInfo *ci) { return 0; }

static AudioServerPlugInDriverInterface vtable = {
  NULL, QueryInterface, AddRef, Release,
  Initialize, CreateDevice, DestroyDevice, AddDeviceClient, RemoveDeviceClient, PerformConfigChange, AbortConfigChange,
  HasProperty, IsPropertySettable, GetPropertyDataSize, GetPropertyData, SetPropertyData,
  StartIO, StopIO, GetZeroTimeStamp, WillDoIOOperation, BeginIOOperation, DoIOOperation, EndIOOperation};

// The factory named in Info.plist (CFPlugInFactories).
__attribute__((visibility("default"))) void *CallRecorderMic_Create(CFAllocatorRef alloc, CFUUIDRef type) {
  return CFEqual(type, kAudioServerPlugInTypeUUID) ? driver : NULL;
}
