// callrec: the helper inside Nate's Call Recorder.app. install.sh builds it into ~/Applications (see native/build.sh).
//
//   callrec record --dir D [--segment N] [--no-sys] [--no-mic] [--echo-cancel 0|1] [--keep-raw-mic] [--tap-exclude-pid P]...
//                                                   record D/mic.wav (us) + D/sys.wav (them), 16 kHz mono, until SIGTERM;
//                                                   segment N>=2 (a resumed call) writes mic.N.wav, sys.N.wav, mute.N.json,
//                                                   participants.N.json instead. The mic is echo-cancelled against the
//                                                   system audio unless --echo-cancel 0 (native/mic_aec.h); --keep-raw-mic
//                                                   also writes the unprocessed mic to mic-raw[.N].wav
//   callrec mic-users                               JSON: apps using the microphone right now (call detection)
//   callrec permissions                             ask for Microphone + System Audio Recording + Accessibility, print the result
//   callrec mute-state                              JSON: the call apps' mute button state right now (Accessibility probe)
//   callrec ax-dump                                 JSON: participant-name candidates read from the running call app (debug)
//   callrec                                         menu-bar app: timer, start/stop, notes, call detection
//
// System audio comes from a Core Audio process tap (macOS 14.2+): no audio driver, nothing joins the call.
// The tap API is newer than some installed SDKs, so it is bound at runtime (dlsym / NSClassFromString).
// WAV data is flushed every 100 ms (live assist tails it) and headers are rewritten every second, so a crash keeps
// everything recorded up to then.
#import <AppKit/AppKit.h>
#import <ApplicationServices/ApplicationServices.h>
#import <AVFoundation/AVFoundation.h>
#import <Carbon/Carbon.h>
#import <CoreAudio/CoreAudio.h>
#import <WebKit/WebKit.h>
#import <dlfcn.h>
#import <mach/mach_time.h>
#import <objc/runtime.h>
#import <sys/socket.h>
#import <sys/un.h>
#include "mic_aec.h"

// The Call Recorder Mic forwarder (native/vmic_forward.m, push-to-ask). Weak stubs ("not installed") stand in until
// build.sh links vmic_forward.m, whose strong definitions win at link time.
#if __has_include("vmic_forward.h")
#include "vmic_forward.h"
#endif
__attribute__((weak)) void vmic_start(void) {}
__attribute__((weak)) void vmic_set_zero(bool on) {}
__attribute__((weak)) int vmic_status(void) { return 0; }
__attribute__((weak)) float vmic_input_level(void) { return 0; }

// CATapDescription (macOS 14.2+), declared here so ARC applies init/ownership rules to the runtime-loaded class.
@protocol TapDescription
- (id)initMonoGlobalTapButExcludeProcesses:(NSArray *)processes;
- (id)initExcludingProcesses:(NSArray *)processes andDeviceUID:(NSString *)uid withStream:(NSInteger)stream;
- (void)setMono:(BOOL)b;
- (void)setUUID:(NSUUID *)u;
- (void)setName:(NSString *)n;
- (void)setPrivate:(BOOL)b;
- (void)setMuteBehavior:(NSInteger)m;
@end

#define FCC(s) ((UInt32)((s)[0] << 24 | (s)[1] << 16 | (s)[2] << 8 | (s)[3]))
static const double SR = 16000;
static NSString *const APP_NAME = @"Nate's Call Recorder";
static double host_now(void) { return [AVAudioTime secondsForHostTime:mach_absolute_time()]; }
static void emsg(NSString *s) { fprintf(stderr, "callrec: %s\n", s.UTF8String); }

static BOOL write_json(NSDictionary *d, NSString *path) {
  NSData *j = [NSJSONSerialization dataWithJSONObject:d options:NSJSONWritingPrettyPrinted error:nil];
  return [j writeToFile:path atomically:YES];
}

// ---------------------------------------------------------------- WAV track
static void wav_header(FILE *f, uint64_t frames) {
  uint32_t data = (uint32_t)MIN(frames * 2, 0xFFFFFFF0ull);
  uint8_t h[44];
  uint32_t v;
  uint16_t s;
  memcpy(h, "RIFF", 4); v = 36 + data; memcpy(h + 4, &v, 4); memcpy(h + 8, "WAVEfmt ", 8);
  v = 16; memcpy(h + 16, &v, 4); s = 1; memcpy(h + 20, &s, 2); s = 1; memcpy(h + 22, &s, 2);
  v = (uint32_t)SR; memcpy(h + 24, &v, 4); v = (uint32_t)SR * 2; memcpy(h + 28, &v, 4);
  s = 2; memcpy(h + 32, &s, 2); s = 16; memcpy(h + 34, &s, 2); memcpy(h + 36, "data", 4); memcpy(h + 40, &data, 4);
  fseek(f, 0, SEEK_SET);
  fwrite(h, 44, 1, f);
  fseek(f, 0, SEEK_END);
}

// The mic echo canceller (native/mic_aec.c), shared by both tracks: the sys track feeds its reference, the mic track
// is written through it. NULL = the raw mic is written (setting off, no system audio, or set-up failed).
static mic_aec *aec;

@interface Track : NSObject
@property double t0;
@property float peak;  // loudest sample since the last status write, 0..1 (the mic track: before echo cancellation)
@property int64_t offset;  // true clock index minus written-position of the last buffer, samples (diagnostics)
@property BOOL isRef;  // the sys track: its samples are the echo canceller's far-end reference
@property BOOL echoCancel;  // the mic track: written through the echo canceller (when it is set up)
- (instancetype)initWithPath:(NSString *)p t0:(double)t0;
- (BOOL)keepRawCopy:(NSString *)path;  // the mic track: also write the unprocessed mic there (A/B tests, debugging)
- (void)feed:(AVAudioPCMBuffer *)buf at:(double)hostSec;
- (void)pump;   // the mic track: write the frames whose echo reference has arrived since the last feed
- (void)drain;  // ... and at the end, everything still pending
- (void)sync;
- (void)flush;
- (double)seconds;
@end

@implementation Track {
  FILE *f, *rawF;
  uint64_t frames;   // samples fed: the track clock (what the WAV will hold once nothing is pending)
  uint64_t written;  // samples in the file
  AVAudioConverter *conv;
  AVAudioFormat *dst;
  NSLock *lock;
  int16_t *scratch;
  size_t scratchCap;
}
- (instancetype)initWithPath:(NSString *)p t0:(double)t0 {
  if (!(self = [super init])) return nil;
  f = fopen(p.fileSystemRepresentation, "wb");
  if (!f) return nil;
  _t0 = t0;
  lock = [NSLock new];
  dst = [[AVAudioFormat alloc] initWithCommonFormat:AVAudioPCMFormatInt16 sampleRate:SR channels:1 interleaved:YES];
  [self header];
  return self;
}
- (void)dealloc { free(scratch); }
- (BOOL)keepRawCopy:(NSString *)path {
  [lock lock];
  if (!rawF && (rawF = fopen(path.fileSystemRepresentation, "wb"))) wav_header(rawF, 0);
  [lock unlock];
  return rawF != NULL;
}
- (void)header {
  wav_header(f, written);
  if (rawF) wav_header(rawF, frames);
}
- (void)write:(const int16_t *)s n:(size_t)n {  // lock held
  fwrite(s, 2, n, f);
  written += n;
}
- (int16_t *)scratch:(size_t)n {
  if (n > scratchCap) { free(scratch); scratch = malloc(n * sizeof *scratch); scratchCap = scratch ? n : 0; }
  return scratch;
}
// Lock held: every sample of the track, in order, goes through here. at: the true clock index of s[0] from the
// buffer's timestamp, or -1 for padding.
- (void)put:(const int16_t *)s n:(size_t)n at:(int64_t)at {
  if (_isRef && aec && at >= 0) mic_aec_ref(aec, at, s, n);
  frames += n;
  if (rawF) fwrite(s, 2, n, rawF);
  if (_echoCancel && aec) {
    size_t cap = n + mic_aec_pending(aec) + 1024;
    int16_t *o = [self scratch:cap];
    if (o) { [self write:o n:mic_aec_mic(aec, s, n, at, o, cap)]; return; }
  }
  [self write:s n:n];
}
- (void)zeros:(int64_t)n {
  static int16_t z[4096];
  while (n > 0) {
    size_t k = (size_t)MIN(n, 4096);
    [self put:z n:k at:-1];
    n -= k;
  }
}
- (void)feed:(AVAudioPCMBuffer *)buf at:(double)hostSec {
  if (!buf.frameLength) return;
  [lock lock];
  if (!conv || ![conv.inputFormat isEqual:buf.format]) {
    conv = [[AVAudioConverter alloc] initFromFormat:buf.format toFormat:dst];
    conv.downmix = YES;
  }
  // Keep both tracks on one wall clock: start-up delay and device switches become silence, never a shift.
  int64_t expect = (int64_t)((hostSec - _t0) * SR);
  if (expect - (int64_t)frames > SR * 0.3) [self zeros:expect - (int64_t)frames];
  _offset = expect - (int64_t)frames;
  AVAudioPCMBuffer *out = [[AVAudioPCMBuffer alloc] initWithPCMFormat:dst
                                                        frameCapacity:(AVAudioFrameCount)(buf.frameLength * SR / buf.format.sampleRate) + 64];
  __block BOOL fed = NO;
  [conv convertToBuffer:out error:nil withInputFromBlock:^AVAudioBuffer *(AVAudioPacketCount n, AVAudioConverterInputStatus *st) {
    if (fed) { *st = AVAudioConverterInputStatus_NoDataNow; return nil; }
    fed = YES; *st = AVAudioConverterInputStatus_HaveData; return buf;
  }];
  int16_t *smp = out.int16ChannelData[0];
  float pk = _peak;
  for (AVAudioFrameCount i = 0; i < out.frameLength; i++) pk = MAX(pk, fabsf(smp[i] / 32768.f));
  _peak = pk;
  [self put:smp n:out.frameLength at:expect];
  [lock unlock];
}
- (void)pump {
  if (!_echoCancel || !aec) return;
  [lock lock];
  size_t cap = mic_aec_pending(aec) + 1024;
  int16_t *o = [self scratch:cap];
  if (o) [self write:o n:mic_aec_mic(aec, NULL, 0, -1, o, cap)];
  [lock unlock];
}
- (void)drain {
  if (!_echoCancel || !aec) return;
  [lock lock];
  size_t cap = mic_aec_pending(aec) + 1024;
  int16_t *o = [self scratch:cap];
  if (o) [self write:o n:mic_aec_drain(aec, o, cap)];
  [lock unlock];
}
- (void)sync { [lock lock]; [self header]; fflush(f); if (rawF) fflush(rawF); [lock unlock]; }
- (void)flush { [lock lock]; fflush(f); if (rawF) fflush(rawF); [lock unlock]; }
- (double)seconds { return frames / SR; }
@end

// ---------------------------------------------------------------- Core Audio helpers
static AudioObjectPropertyAddress addr(UInt32 sel) { return (AudioObjectPropertyAddress){sel, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain}; }

static AudioObjectID default_output(void) {
  AudioObjectPropertyAddress a = addr(kAudioHardwarePropertyDefaultOutputDevice);
  AudioObjectID dev = 0; UInt32 sz = sizeof dev;
  AudioObjectGetPropertyData(kAudioObjectSystemObject, &a, 0, NULL, &sz, &dev);
  return dev;
}

static NSString *device_str(AudioObjectID dev, UInt32 sel) {
  AudioObjectPropertyAddress a = addr(sel);
  CFStringRef s = NULL; UInt32 sz = sizeof s;
  if (AudioObjectGetPropertyData(dev, &a, 0, NULL, &sz, &s) || !s) return nil;
  return (__bridge_transfer NSString *)s;
}

// TCC preflight (private but long-stable): granted / denied / not asked / unknown
static NSString *tcc_status(NSString *service) {
  void *h = dlopen("/System/Library/PrivateFrameworks/TCC.framework/Versions/A/TCC", RTLD_LAZY);
  int (*pre)(CFStringRef, CFDictionaryRef) = h ? dlsym(h, "TCCAccessPreflight") : NULL;
  if (!pre) return @"unknown";
  int r = pre((__bridge CFStringRef)service, NULL);
  return r == 0 ? @"granted" : r == 1 ? @"denied" : @"not asked";
}

static NSString *mic_status(void) {
  switch ([AVCaptureDevice authorizationStatusForMediaType:AVMediaTypeAudio]) {
    case AVAuthorizationStatusAuthorized: return @"granted";
    case AVAuthorizationStatusNotDetermined: return @"not asked";
    default: return @"denied";
  }
}

// Apps that hold the microphone during a call. Prefix match, so helper processes (com.google.Chrome.helper) count.
static NSString *call_app_name(NSString *bid) {
  static NSDictionary *apps;
  if (!apps) apps = @{@"us.zoom.xos": @"Zoom", @"com.apple.FaceTime": @"FaceTime", @"com.apple.avconferenced": @"FaceTime",
                      @"com.apple.TelephonyUtilities": @"a phone call", @"com.google.Chrome": @"Chrome",
                      @"com.apple.Safari": @"Safari", @"com.apple.WebKit": @"Safari", @"company.thebrowser.Browser": @"Arc",
                      @"com.brave.Browser": @"Brave", @"com.microsoft.edgemac": @"Edge", @"org.mozilla.firefox": @"Firefox",
                      @"com.microsoft.teams": @"Teams", @"com.microsoft.teams2": @"Teams", @"com.tinyspeck.slackmacgap": @"Slack",
                      @"com.hnc.Discord": @"Discord", @"net.whatsapp.WhatsApp": @"WhatsApp", @"com.cisco.webexmeetingsapp": @"Webex",
                      @"com.webex.meetingmanager": @"Webex", @"com.skype.skype": @"Skype",
                      @"org.chromium.Chromium": @"Chromium", @"com.google.chrome.for.testing": @"Chromium"};
  for (NSString *k in apps)
    if ([bid isEqualToString:k] || [bid hasPrefix:[k stringByAppendingString:@"."]]) return apps[k];
  return nil;
}

// [{bundle, pid, app}] for every process currently reading the mic (macOS 14+; no permission needed).
static NSArray *mic_users(void) {
  NSMutableArray *out = [NSMutableArray array];
  AudioObjectPropertyAddress a = addr(FCC("prs#"));
  UInt32 sz = 0;
  if (AudioObjectGetPropertyDataSize(kAudioObjectSystemObject, &a, 0, NULL, &sz) || !sz) return out;
  NSMutableData *ids = [NSMutableData dataWithLength:sz];
  AudioObjectGetPropertyData(kAudioObjectSystemObject, &a, 0, NULL, &sz, ids.mutableBytes);
  AudioObjectID *p = ids.mutableBytes;
  for (UInt32 i = 0; i < sz / sizeof(AudioObjectID); i++) {
    UInt32 running = 0, s = sizeof running;
    AudioObjectPropertyAddress b = addr(FCC("piri"));
    if (AudioObjectGetPropertyData(p[i], &b, 0, NULL, &s, &running) || !running) continue;
    pid_t pid = 0; s = sizeof pid; b = addr(FCC("ppid"));
    AudioObjectGetPropertyData(p[i], &b, 0, NULL, &s, &pid);
    if (pid == getpid()) continue;
    NSString *bid = device_str(p[i], FCC("pbid")) ?: @"";
    NSString *app = call_app_name(bid);
    [out addObject:@{@"bundle": bid, @"pid": @(pid), @"app": app ?: [NSNull null]}];
  }
  return out;
}


// ---------------------------------------------------------------- call-app mute state (Accessibility, best effort)
// Reads the meeting app's own mute control: Google Meet's mic button ("Turn off microphone" = live, "Turn on
// microphone" = muted) in Chrome and other browsers, and Zoom / FaceTime's "Mute" / "Unmute" (audio) button or menu
// item. Needs the Accessibility permission; without it, or for any other app, nothing is marked.
static NSDictionary *mute_bundles(void) {
  return @{@"Chrome": @"com.google.Chrome", @"Arc": @"company.thebrowser.Browser", @"Edge": @"com.microsoft.edgemac",
           @"Brave": @"com.brave.Browser", @"Safari": @"com.apple.Safari", @"Zoom": @"us.zoom.xos", @"FaceTime": @"com.apple.FaceTime"};
}
static BOOL ax_trusted(void) { return AXIsProcessTrusted(); }
static BOOL ax_prompt(void) { return AXIsProcessTrustedWithOptions((__bridge CFDictionaryRef)@{(__bridge NSString *)kAXTrustedCheckOptionPrompt: @YES}); }

// 1 muted, 0 live, -1 not a mute control. Browsers: Google Meet's button; native apps: Zoom / FaceTime.
static int mute_from_label(NSString *app, NSString *label) {
  NSString *l = [label.lowercaseString stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
  if (!l.length) return -1;
  if (![app isEqual:@"Zoom"] && ![app isEqual:@"FaceTime"]) {
    if ([l hasPrefix:@"turn on microphone"]) return 1;
    if ([l hasPrefix:@"turn off microphone"]) return 0;
    return -1;
  }
  NSRange cut = [l rangeOfCharacterFromSet:[NSCharacterSet characterSetWithCharactersInString:@"(,"]];
  if (cut.location != NSNotFound) l = [[l substringToIndex:cut.location] stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceCharacterSet];
  BOOL bare = [app isEqual:@"FaceTime"];  // Zoom's bare "Mute" buttons also sit beside other participants: skip those
  if ([@[@"unmute audio", @"unmute my audio", @"unmute microphone"] containsObject:l] || (bare && [l isEqual:@"unmute"])) return 1;
  if ([@[@"mute audio", @"mute my audio", @"mute microphone"] containsObject:l] || (bare && [l isEqual:@"mute"])) return 0;
  return -1;
}

static NSString *ax_attr_str(AXUIElementRef e, CFStringRef attr) {
  CFTypeRef v = NULL;
  if (AXUIElementCopyAttributeValue(e, attr, &v) != kAXErrorSuccess || !v) return nil;
  id o = (__bridge_transfer id)v;
  return [o isKindOfClass:NSString.class] ? o : nil;
}
// The element's mute reading (1/0), -1 if it isn't a mute control, -2 if it no longer exists.
static int ax_read_mute(NSString *app, AXUIElementRef e) {
  CFTypeRef role = NULL;
  AXError err = AXUIElementCopyAttributeValue(e, kAXRoleAttribute, &role);
  if (role) CFRelease(role);
  if (err == kAXErrorInvalidUIElement || err == kAXErrorCannotComplete) return -2;
  for (NSString *a in @[(__bridge NSString *)kAXDescriptionAttribute, (__bridge NSString *)kAXTitleAttribute, (__bridge NSString *)kAXHelpAttribute]) {
    int m = mute_from_label(app, ax_attr_str(e, (__bridge CFStringRef)a));
    if (m >= 0) return m;
  }
  return -1;
}

static BOOL is_browser(NSString *app) { return app && mute_bundles()[app] && ![app isEqual:@"Zoom"] && ![app isEqual:@"FaceTime"]; }
static BOOL ax_menu_role(NSString *role) {
  return [@[@"AXMenuBar", @"AXMenuBarItem", @"AXMenu", @"AXMenuItem"] containsObject:role ?: @""];
}
// A Google Meet page: Chrome/Arc/Edge/Brave/Safari expose each shown tab as an AXWebArea titled after the page
// ("Meet - abc-defg-hij", "Meet") with its address in AXURL (a URL object in Chromium, sometimes a string).
static BOOL meet_web_area(AXUIElementRef e) {
  NSString *title = ax_attr_str(e, kAXTitleAttribute), *desc = ax_attr_str(e, kAXDescriptionAttribute);
  if ([title hasPrefix:@"Meet"] || [desc hasPrefix:@"Meet"]) return YES;
  CFTypeRef v = NULL;
  if (AXUIElementCopyAttributeValue(e, kAXURLAttribute, &v) != kAXErrorSuccess || !v) return NO;
  id o = (__bridge_transfer id)v;
  NSString *url = [o isKindOfClass:NSURL.class] ? [o absoluteString] : [o isKindOfClass:NSString.class] ? o : nil;
  return [url containsString:@"meet.google.com"];
}
// Where to look in `app`'s tree. Browsers: only the Google Meet page(s), never the menu bar, tab strip, toolbar or
// other pages (empty when no Meet page is shown). Native apps (Zoom, FaceTime): the whole app.
static NSArray *ax_roots(NSString *app, AXUIElementRef appEl) {
  if (!is_browser(app)) return @[(__bridge id)appEl];
  NSMutableArray *found = [NSMutableArray array];
  NSMutableArray *queue = [NSMutableArray array];
  CFTypeRef wins = NULL;  // windows only: the app's other child is the menu bar
  if (AXUIElementCopyAttributeValue(appEl, kAXWindowsAttribute, &wins) == kAXErrorSuccess && wins) {
    if (CFGetTypeID(wins) == CFArrayGetTypeID()) [queue addObjectsFromArray:(__bridge NSArray *)wins];
    CFRelease(wins);
  }
  for (NSUInteger i = 0; i < queue.count && i < 4000; i++) {
    AXUIElementRef e = (__bridge AXUIElementRef)queue[i];
    NSString *role = ax_attr_str(e, kAXRoleAttribute);
    if (ax_menu_role(role)) continue;
    if ([role isEqual:@"AXWebArea"]) {  // a page: never descend (a page's own frames are inside it)
      if (meet_web_area(e)) [found addObject:(__bridge id)e];
      continue;
    }
    CFTypeRef kids = NULL;
    if (AXUIElementCopyAttributeValue(e, kAXChildrenAttribute, &kids) == kAXErrorSuccess && kids) {
      if (CFGetTypeID(kids) == CFArrayGetTypeID()) [queue addObjectsFromArray:(__bridge NSArray *)kids];
      CFRelease(kids);
    }
  }
  return found;
}

// Breadth-first search for the mute control (bounded: big web pages are large). Browsers: inside the Meet page only.
// Zoom / FaceTime: the windows and the menu bar (their menu items say "Mute audio" too).
static AXUIElementRef ax_find_mute(NSString *app, AXUIElementRef root, int *state) {
  NSArray *roots = ax_roots(app, root);
  NSMutableArray *queue = [NSMutableArray arrayWithArray:roots];
  for (NSUInteger i = 0; i < queue.count && i < 12000; i++) {
    AXUIElementRef e = (__bridge AXUIElementRef)queue[i];
    if (i >= roots.count) {
      int m = ax_read_mute(app, e);
      if (m >= 0) { *state = m; return (AXUIElementRef)CFRetain(e); }
    }
    CFTypeRef kids = NULL;
    if (AXUIElementCopyAttributeValue(e, kAXChildrenAttribute, &kids) == kAXErrorSuccess && kids) {
      if (CFGetTypeID(kids) == CFArrayGetTypeID()) [queue addObjectsFromArray:(__bridge NSArray *)kids];
      CFRelease(kids);
    }
  }
  return NULL;
}

// One reading for `app` (a call_app_name): 1 muted, 0 live, -1 unknown. Caches the control between readings and
// searches again at most every 3 s when it is gone (tab switched, call left). Call from one serial queue only.
static int probe_mute(NSString *app) {
  static NSString *cachedApp;
  static pid_t cachedPid;
  static AXUIElementRef cached;
  static double lastSearch;
  NSString *bid = mute_bundles()[app ?: @""];
  if (!bid || !ax_trusted()) return -1;
  NSRunningApplication *ra = [NSRunningApplication runningApplicationsWithBundleIdentifier:bid].firstObject;
  if (!ra) return -1;
  if (cached && (![cachedApp isEqual:app] || cachedPid != ra.processIdentifier)) { CFRelease(cached); cached = NULL; }
  if (cached) {
    int m = ax_read_mute(app, cached);
    if (m >= 0) return m;
    CFRelease(cached); cached = NULL;
  }
  if (host_now() - lastSearch < 3 && [cachedApp isEqual:app] && cachedPid == ra.processIdentifier) return -1;
  lastSearch = host_now();
  cachedApp = app; cachedPid = ra.processIdentifier;
  AXUIElementRef root = AXUIElementCreateApplication(ra.processIdentifier);
  AXUIElementSetMessagingTimeout(root, 0.5);
  // Chromium builds its web-page accessibility tree only when asked; Safari and native apps always have one.
  AXUIElementSetAttributeValue(root, CFSTR("AXManualAccessibility"), kCFBooleanTrue);
  int m = -1;
  cached = ax_find_mute(app, root, &m);
  CFRelease(root);
  return m;
}

static int cmd_mute_state(void) {
  NSMutableArray *out = [NSMutableArray array];
  for (NSString *app in [mute_bundles().allKeys sortedArrayUsingSelector:@selector(compare:)]) {
    if (![NSRunningApplication runningApplicationsWithBundleIdentifier:mute_bundles()[app]].count) continue;
    int m = probe_mute(app);
    if (m == -1) { usleep(1500000); m = probe_mute(app); }  // first search can race Chromium building its tree
    [out addObject:@{@"app": app, @"muted": m < 0 ? [NSNull null] : @(m == 1)}];
  }
  NSDictionary *d = @{@"accessibility": ax_trusted() ? @"granted" : @"not granted", @"apps": out};
  printf("%s\n", [[NSString alloc] initWithData:[NSJSONSerialization dataWithJSONObject:d options:0 error:nil] encoding:NSUTF8StringEncoding].UTF8String);
  return 0;
}

// ---------------------------------------------------------------- participant names (Accessibility, best effort)
// Reads strings that may be people's names off the call app's window: Google Meet's people panel and the name labels on
// its video tiles (any browser), Zoom's participant list and tiles. Only candidates are collected here, with where they
// were seen ("panel" inside a people/participants list, "tile" next to a video, else "page"); callrec/participants.py
// decides which are names. Calendar attendees stay the primary source; this never fails a recording.
static BOOL names_app(NSString *app) { return app && mute_bundles()[app] && ![app isEqual:@"FaceTime"]; }

static BOOL panel_label(NSString *s) {
  NSString *l = s.lowercaseString;
  for (NSString *k in @[@"people", @"participant", @"in call", @"contributors"]) if ([l containsString:k]) return YES;
  return NO;
}

static BOOL video_like(AXUIElementRef e) {
  NSString *role = ax_attr_str(e, kAXRoleAttribute), *rd = ax_attr_str(e, kAXRoleDescriptionAttribute);
  return [role isEqual:(__bridge NSString *)kAXImageRole] || [rd.lowercaseString containsString:@"video"];
}

// Strings that can't be a name, dropped here to keep the file small: no letters ("3:09"), markup/JSON, Chrome's tab
// and control chrome, app and menu names, and the meeting apps' own button and panel labels (callrec/participants.py
// does the real filtering).
static BOOL ui_string(NSString *t) {
  if ([t rangeOfCharacterFromSet:NSCharacterSet.letterCharacterSet].location == NSNotFound) return YES;
  if ([t hasPrefix:@"{"] || [t hasPrefix:@"<"] || [t hasPrefix:@"http"]) return YES;
  for (NSString *k in @[@"Memory usage", @"(⌘", @"(ctrl", @"(⌃"]) if ([t containsString:k]) return YES;
  static NSSet *exact;
  static NSArray *prefixes;
  static dispatch_once_t once;
  dispatch_once(&once, ^{
    exact = [NSSet setWithArray:@[
      @"apple", @"chrome", @"google chrome", @"safari", @"arc", @"brave", @"brave browser", @"microsoft edge", @"edge",
      @"zoom", @"zoom.us", @"zoom workplace", @"meet", @"google meet", @"facetime", @"finder",
      @"file", @"edit", @"view", @"history", @"bookmarks", @"profiles", @"tab", @"window", @"help", @"develop",
      @"people", @"participants", @"chat", @"activities", @"host controls", @"meeting details", @"meeting tools",
      @"captions", @"reactions", @"reaction", @"settings", @"more options", @"more actions", @"close", @"back",
      @"leave call", @"leave", @"end", @"end call", @"present now", @"raise hand", @"lower hand", @"share screen",
      @"start video", @"stop video", @"mute", @"unmute", @"mute audio", @"unmute audio", @"record", @"apps",
      @"security", @"invite", @"you", @"me", @"pin", @"unpin", @"spotlight", @"gallery view", @"speaker view",
      @"contributors", @"in the meeting", @"in call", @"waiting room", @"search for people", @"add people",
      @"backgrounds and effects", @"switch account", @"main menu", @"new tab", @"address and search bar", @"reload",
      @"downloads", @"extensions", @"bookmark this tab", @"side panel", @"call controls", @"meeting", @"presentation"]];
    prefixes = @[@"turn on ", @"turn off ", @"your microphone", @"your camera", @"you're ", @"you are ",
                 @"more options for", @"pin ", @"unpin ", @"mute ", @"unmute ", @"remove ", @"open ", @"show ", @"hide ",
                 @"send a ", @"search ", @"meeting ", @"click to ", @"press ", @"use ", @"chat with", @"close "];
  });
  NSString *l = t.lowercaseString;
  if ([exact containsObject:l]) return YES;
  for (NSString *k in prefixes) if ([l hasPrefix:k]) return YES;
  return NO;
}

// Subtrees that hold controls, not people: menus, toolbars, tab strips, scroll bars.
static BOOL ax_chrome_role(NSString *role) {
  return ax_menu_role(role) || [@[@"AXToolbar", @"AXTabGroup", @"AXScrollBar", @"AXSplitter"] containsObject:role ?: @""];
}

// Where to read names. Browsers: the Meet page (ax_roots). Zoom: only its meeting windows ("Zoom Meeting",
// "Zoom Webinar") and its participants window, never the menu bar or the home window.
static NSArray *names_roots(NSString *app, AXUIElementRef appEl) {
  if (![app isEqual:@"Zoom"]) return ax_roots(app, appEl);
  NSMutableArray *found = [NSMutableArray array];
  CFTypeRef wins = NULL;
  if (AXUIElementCopyAttributeValue(appEl, kAXWindowsAttribute, &wins) == kAXErrorSuccess && wins) {
    if (CFGetTypeID(wins) == CFArrayGetTypeID())
      for (id w in (__bridge NSArray *)wins) {
        NSString *title = ax_attr_str((__bridge AXUIElementRef)w, kAXTitleAttribute).lowercaseString ?: @"";
        if ([title hasPrefix:@"zoom meeting"] || [title hasPrefix:@"zoom webinar"] || [title hasPrefix:@"participants"])
          [found addObject:w];
      }
    CFRelease(wins);
  }
  return found;
}

// [{text, role, ctx}] from one walk of the app's AX tree (bounded by node count and ~2 s), nil if it can't be read.
static NSArray *ax_candidates(NSString *app) {
  if (!names_app(app) || !ax_trusted()) return nil;
  NSRunningApplication *ra = [NSRunningApplication runningApplicationsWithBundleIdentifier:mute_bundles()[app]].firstObject;
  if (!ra) return nil;
  AXUIElementRef root = AXUIElementCreateApplication(ra.processIdentifier);
  AXUIElementSetMessagingTimeout(root, 0.5);
  AXUIElementSetAttributeValue(root, CFSTR("AXManualAccessibility"), kCFBooleanTrue);
  NSMutableArray *queue = [NSMutableArray array];
  NSArray *roots = names_roots(app, root);  // the Meet page / Zoom's meeting windows only (none: nothing to collect)
  for (id r in roots) [queue addObject:@[r, @"page"]];
  CFRelease(root);  // the queue holds it
  NSMutableArray *out = [NSMutableArray array];
  NSCharacterSet *ws = NSCharacterSet.whitespaceAndNewlineCharacterSet;
  double t0 = host_now();
  for (NSUInteger i = 0; i < queue.count && i < 12000 && host_now() - t0 < 2.0; i++) {
    AXUIElementRef e = (__bridge AXUIElementRef)queue[i][0];
    NSString *ctx = queue[i][1];
    NSString *role = ax_attr_str(e, kAXRoleAttribute) ?: @"";
    if (ax_chrome_role(role)) continue;  // menus, toolbars, tab strips: app commands, never people
    NSString *desc = ax_attr_str(e, kAXDescriptionAttribute), *title = ax_attr_str(e, kAXTitleAttribute);
    NSString *kidCtx = ctx;
    if ((desc && panel_label(desc)) || (title && panel_label(title))) kidCtx = @"panel";
    if (i >= roots.count) {
      NSMutableArray *texts = [NSMutableArray array];
      if (desc) [texts addObject:desc];
      if (title) [texts addObject:title];
      if ([role isEqual:(__bridge NSString *)kAXStaticTextRole]) { NSString *v = ax_attr_str(e, kAXValueAttribute); if (v) [texts addObject:v]; }
      for (NSString *x in texts) {
        NSString *t = [x stringByTrimmingCharactersInSet:ws];
        if (t.length && t.length <= 60 && !ui_string(t)) [out addObject:@{@"text": t, @"role": role, @"ctx": ctx}];
      }
    }
    CFTypeRef kids = NULL;
    if (AXUIElementCopyAttributeValue(e, kAXChildrenAttribute, &kids) == kAXErrorSuccess && kids) {
      if (CFGetTypeID(kids) == CFArrayGetTypeID()) {
        NSArray *k = (__bridge NSArray *)kids;
        NSString *c = kidCtx;
        if ([c isEqual:@"page"] && k.count <= 40)  // a video tile: its text children are name labels
          for (id x in k) if (video_like((__bridge AXUIElementRef)x)) { c = @"tile"; break; }
        for (id x in k) [queue addObject:@[x, c]];
      }
      CFRelease(kids);
    }
  }
  return out;
}

static int cmd_ax_dump(void) {
  NSString *app = nil;
  for (NSDictionary *u in mic_users()) if (u[@"app"] != [NSNull null] && names_app(u[@"app"])) { app = u[@"app"]; break; }
  if (!app)
    for (NSString *a in [mute_bundles().allKeys sortedArrayUsingSelector:@selector(compare:)])
      if (names_app(a) && [NSRunningApplication runningApplicationsWithBundleIdentifier:mute_bundles()[a]].count) { app = a; break; }
  NSArray *c = ax_candidates(app);
  if (!c) { usleep(1500000); c = ax_candidates(app); }  // Chromium builds its tree on the first request
  NSDictionary *d = @{@"accessibility": ax_trusted() ? @"granted" : @"not granted", @"app": app ?: [NSNull null], @"candidates": c ?: @[]};
  printf("%s\n", [[NSString alloc] initWithData:[NSJSONSerialization dataWithJSONObject:d options:NSJSONWritingPrettyPrinted error:nil]
                                       encoding:NSUTF8StringEncoding].UTF8String);
  return 0;
}

// ---------------------------------------------------------------- recorder
static Track *micT, *sysT;
static AVAudioEngine *engine;
static AudioObjectID tapID, aggID;
static AudioDeviceIOProcID procID;
static NSMutableDictionary *info;
static NSString *infoPath;
static NSMutableArray *sources;  // keeps the signal handlers alive
static double recT0;
static NSString *muteApp, *mutePath;  // the call app being probed; <dir>/mute.json
static NSMutableArray *muteSpans;     // [{start, end|null}] seconds on the tracks' clock, while the call app had us muted
static BOOL muteBusy, namesBusy;
static NSString *partPath;            // <dir>/participants[.N].json
static double namesLast;

static dispatch_queue_t ax_queue(void) {  // one serial queue for every Accessibility read
  static dispatch_queue_t q;
  if (!q) q = dispatch_queue_create("mute", DISPATCH_QUEUE_SERIAL);
  return q;
}

static void save_mute(void) {
  if (muteSpans.count) write_json(@{@"app": muteApp ?: @"", @"spans": muteSpans}, mutePath);
}

// Every ~3 s: collect participant-name candidates from the call app (union, first-seen time on this segment's clock).
static void poll_names(void) {
  if (namesBusy || !names_app(muteApp) || host_now() - namesLast < 3) return;
  namesBusy = YES;
  namesLast = host_now();
  NSString *app = muteApp, *path = partPath;
  double t = round((host_now() - recT0) * 10) / 10;
  dispatch_async(ax_queue(), ^{
    static NSMutableDictionary *seen;   // text -> {text, t, role, ctx}; touched only on this queue
    static NSMutableArray *order;
    if (!seen) { seen = [NSMutableDictionary dictionary]; order = [NSMutableArray array]; }
    @try {
      NSUInteger before = order.count;
      for (NSDictionary *c in ax_candidates(app) ?: @[]) {
        if (order.count >= 3000) break;
        NSString *key = [NSString stringWithFormat:@"%@\t%@", c[@"ctx"], c[@"text"]];
        if (seen[key]) continue;
        NSDictionary *x = @{@"text": c[@"text"], @"t": @(t), @"role": c[@"role"], @"ctx": c[@"ctx"]};
        seen[key] = x;
        [order addObject:x];
      }
      if (order.count > before && path) write_json(@{@"app": app, @"candidates": order}, path);
    } @catch (NSException *e) {
    }
    dispatch_async(dispatch_get_main_queue(), ^{ namesBusy = NO; });
  });
}

// Every second: read the call app's mute control off the main thread and record mute on/off as spans.
static void poll_mute(NSArray *users) {
  if (muteBusy || !ax_trusted()) return;
  for (NSDictionary *u in users)
    if (u[@"app"] != [NSNull null] && mute_bundles()[u[@"app"]]) { muteApp = u[@"app"]; break; }
  if (!muteApp) return;
  poll_names();
  muteBusy = YES;
  NSString *app = muteApp;
  dispatch_async(ax_queue(), ^{
    int m = probe_mute(app);
    double t = round((host_now() - recT0) * 10) / 10;
    dispatch_async(dispatch_get_main_queue(), ^{
      muteBusy = NO;
      if (m < 0) return;  // unknown (tab switched, control not found): keep the last state
      info[@"mute"] = [NSString stringWithFormat:@"%@: %@", app, m ? @"muted" : @"live"];
      NSMutableDictionary *open = [muteSpans.lastObject[@"end"] isKindOfClass:NSNull.class] ? muteSpans.lastObject : nil;
      if (m == 1 && !open) { [muteSpans addObject:[@{@"start": @(t), @"end": [NSNull null]} mutableCopy]]; save_mute(); }
      if (m == 0 && open) { open[@"end"] = @(t); save_mute(); }
    });
  });
}

static void save_info(void) {
  if (micT) { info[@"mic_seconds"] = @(round(micT.seconds * 10) / 10); info[@"mic_peak"] = @(round(micT.peak * 1000) / 1000); micT.peak = 0; }
  if (sysT) { info[@"sys_seconds"] = @(round(sysT.seconds * 10) / 10); info[@"sys_peak"] = @(round(sysT.peak * 1000) / 1000); sysT.peak = 0; }
  if (aec) {  // how the echo canceller is doing: attenuation of the mic while the far end plays (incl. our own talk)
    mic_aec_stats a = mic_aec_get_stats(aec);
    info[@"mic_echo_stats"] = @{@"frames": @(a.frames), @"ref_active": @(a.ref_active), @"ref_missing": @(a.ref_missing),
                                @"mic_skew_ms": @(a.mic_skew / 16), @"ref_jump_ms": @(a.ref_skew / 16),
                                @"delay_ms": @(a.delay / 16.0), @"delay_conf": @(round(a.delay_conf)), @"realigned": @(a.realigned),
                                @"track_offsets_ms": @[@(micT.offset / 16), @(sysT.offset / 16)],
                                @"attenuation_db": @(a.out_energy > 0 ? round(100 * log10(a.in_energy / a.out_energy)) / 10 : 0)};
  }
  info[@"inputs"] = mic_users();  // per-process input state minus ourselves: the callrec watcher stops us when the call ends
  info[@"accessibility"] = ax_trusted() ? @"granted" : @"not granted";  // for mute markers (mute.json)
  info[@"updated"] = @([[NSDate date] timeIntervalSince1970]);
  write_json(info, infoPath);
}

static NSString *start_mic(void) {
  engine = [AVAudioEngine new];
  AVAudioInputNode *in = engine.inputNode;
  // Always record the REAL mic: if the default input is the push-to-ask "Call Recorder Mic" (silent while ⌃⌥Space is
  // held), point the input node's AUHAL at a physical input instead, built-in preferred (docs/LIVE_ASSIST.md).
  extern AudioObjectID vmic_physical_input(void);  // native/vmic_forward.m
  AudioObjectID real = vmic_physical_input(), def = 0; UInt32 dsz = sizeof def;
  AudioObjectPropertyAddress da = addr(kAudioHardwarePropertyDefaultInputDevice);
  AudioObjectGetPropertyData(kAudioObjectSystemObject, &da, 0, NULL, &dsz, &def);
  if (real && real != def && AudioUnitSetProperty(in.audioUnit, kAudioOutputUnitProperty_CurrentDevice, kAudioUnitScope_Global, 0, &real, sizeof real))
    return @"could not switch the recorder to a physical microphone";
  AVAudioFormat *fmt = [in outputFormatForBus:0];
  if (fmt.sampleRate <= 0 || fmt.channelCount == 0) return @"no input device";
  Track *t = micT;
  [in installTapOnBus:0 bufferSize:4096 format:fmt block:^(AVAudioPCMBuffer *b, AVAudioTime *when) {
    [t feed:b at:when.hostTimeValid ? [AVAudioTime secondsForHostTime:when.hostTime] : host_now()];
  }];
  NSError *e = nil;
  if (![engine startAndReturnError:&e]) return [NSString stringWithFormat:@"mic start failed: %@", e.localizedDescription];
  AudioObjectPropertyAddress a = addr(kAudioHardwarePropertyDefaultInputDevice);
  AudioObjectID dev = 0; UInt32 sz = sizeof dev;
  AudioObjectGetPropertyData(kAudioObjectSystemObject, &a, 0, NULL, &sz, &dev);
  if (real) dev = real;
  info[@"mic_device"] = device_str(dev, kAudioObjectPropertyName) ?: @"?";
  return nil;
}

static void stop_sys(void) {
  OSStatus (*destroy)(AudioObjectID) = dlsym(RTLD_DEFAULT, "AudioHardwareDestroyProcessTap");
  if (aggID && procID) { AudioDeviceStop(aggID, procID); AudioDeviceDestroyIOProcID(aggID, procID); }
  if (aggID) AudioHardwareDestroyAggregateDevice(aggID);
  if (tapID && destroy) destroy(tapID);
  aggID = tapID = 0; procID = NULL;
}

// Processes whose output the system-audio tap leaves out: the pids given with `--tap-exclude-pid` (from the config's
// tap_exclude_pids: the e2e harness's speaker that plays "our" voice into the mic). Only processes with a Core Audio
// process object (those that have opened audio) can be excluded. (Our own menu-bar app is not excluded: the tap is of
// the output device only, so the push-to-ask forwarder's feed into the Call Recorder Mic plug-in is never in it, and
// excluding the forwarder's process made opening the Call Recorder Mic hang while recording.)
static NSArray<NSNumber *> *tapExcludePids;
static NSArray *tap_excluded_processes(void) {
  NSMutableArray *out = [NSMutableArray array];
  if (!tapExcludePids.count) return out;
  AudioObjectPropertyAddress a = addr(FCC("prs#"));  // kAudioHardwarePropertyProcessObjectList
  UInt32 sz = 0;
  if (AudioObjectGetPropertyDataSize(kAudioObjectSystemObject, &a, 0, NULL, &sz) || !sz) return out;
  NSMutableData *ids = [NSMutableData dataWithLength:sz];
  if (AudioObjectGetPropertyData(kAudioObjectSystemObject, &a, 0, NULL, &sz, ids.mutableBytes)) return out;
  AudioObjectID *p = ids.mutableBytes;
  for (UInt32 i = 0; i < sz / sizeof(AudioObjectID); i++) {
    pid_t pid = 0;
    UInt32 s = sizeof pid;
    AudioObjectPropertyAddress b = addr(FCC("ppid"));
    AudioObjectGetPropertyData(p[i], &b, 0, NULL, &s, &pid);
    if (pid > 0 && [tapExcludePids containsObject:@(pid)]) [out addObject:@(p[i])];
  }
  return out;
}

static NSString *start_sys(void) {
  OSStatus (*create)(id, AudioObjectID *) = dlsym(RTLD_DEFAULT, "AudioHardwareCreateProcessTap");
  Class C = NSClassFromString(@"CATapDescription");
  if (!create || !C) return @"unsupported: system audio needs macOS 14.2 or later";
  NSArray *excl = tap_excluded_processes();
  info[@"tap_excluded"] = @(excl.count);
  // What the output device plays (the speakers or headphones), not every process's output on every device: a global
  // tap also hears the push-to-ask forwarder feeding the raw mic into the Call Recorder Mic plug-in, which put our own
  // voice in the "Them" track and in the mic echo canceller's reference (it then cancelled our own speech).
  NSString *outUID = device_str(default_output(), kAudioDevicePropertyDeviceUID);
  id<TapDescription> desc;
  if (outUID && [C instancesRespondToSelector:@selector(initExcludingProcesses:andDeviceUID:withStream:)]) {
    desc = [(id<TapDescription>)[C alloc] initExcludingProcesses:excl andDeviceUID:outUID withStream:0];
    // Stereo, as the device plays it (the Track downmixes): CATapDescription's mono mixdown of a device tap came out
    // garbled (time-scrambled) in testing.
    info[@"tap"] = @"output device";
  } else {
    desc = [(id<TapDescription>)[C alloc] initMonoGlobalTapButExcludeProcesses:excl];
    info[@"tap"] = @"global";
  }
  NSUUID *uuid = [NSUUID UUID];
  [desc setUUID:uuid];
  [desc setName:APP_NAME];
  [desc setPrivate:YES];
  [desc setMuteBehavior:0];  // unmuted: you still hear the call
  OSStatus st = create(desc, &tapID);
  if (st) return [NSString stringWithFormat:@"tap create failed (%d)", (int)st];
  NSString *out = device_str(default_output(), kAudioDevicePropertyDeviceUID);
  if (!out) { stop_sys(); return @"no output device"; }
  NSDictionary *d = @{@"name": [APP_NAME stringByAppendingString:@" tap"], @"uid": NSUUID.UUID.UUIDString, @"master": out, @"private": @YES,
                      @"stacked": @NO, @"tapautostart": @YES, @"subdevices": @[@{@"uid": out}],
                      @"taps": @[@{@"drift": @(![info[@"tap"] isEqual:@"output device"]), @"uid": uuid.UUIDString}]};
  st = AudioHardwareCreateAggregateDevice((__bridge CFDictionaryRef)d, &aggID);
  if (st) { stop_sys(); return [NSString stringWithFormat:@"aggregate device failed (%d)", (int)st]; }
  AudioStreamBasicDescription asbd = {0};
  UInt32 sz = sizeof asbd;
  AudioObjectPropertyAddress a = addr(FCC("tfmt"));
  if (AudioObjectGetPropertyData(tapID, &a, 0, NULL, &sz, &asbd) || !asbd.mSampleRate) { stop_sys(); return @"tap format unavailable"; }
  AVAudioFormat *fmt = [[AVAudioFormat alloc] initWithStreamDescription:&asbd];
  info[@"tap_format"] = [NSString stringWithFormat:@"%.0f Hz, %u ch, flags %u, %u bytes/frame", asbd.mSampleRate,
                         (unsigned)asbd.mChannelsPerFrame, (unsigned)asbd.mFormatFlags, (unsigned)asbd.mBytesPerFrame];
  Track *t = sysT;
  st = AudioDeviceCreateIOProcIDWithBlock(&procID, aggID, dispatch_queue_create("sys", DISPATCH_QUEUE_SERIAL),
      ^(const AudioTimeStamp *now, const AudioBufferList *in, const AudioTimeStamp *inTime, AudioBufferList *o, const AudioTimeStamp *oTime) {
        AVAudioPCMBuffer *b = [[AVAudioPCMBuffer alloc] initWithPCMFormat:fmt bufferListNoCopy:in deallocator:nil];
        [t feed:b at:(inTime->mFlags & kAudioTimeStampHostTimeValid) ? [AVAudioTime secondsForHostTime:inTime->mHostTime] : host_now()];
      });
  if (st) { stop_sys(); return [NSString stringWithFormat:@"IOProc failed (%d)", (int)st]; }
  if ((st = AudioDeviceStart(aggID, procID))) { stop_sys(); return [NSString stringWithFormat:@"start failed (%d)", (int)st]; }
  info[@"out_device"] = device_str(default_output(), kAudioObjectPropertyName) ?: @"?";
  return nil;
}

static void stop_mic(void) {
  if (!engine) return;
  [engine.inputNode removeTapOnBus:0];
  [engine stop];
  engine = nil;
}

// ------------------------------------------------ device-change restarts (retry with backoff, gaps in recorder.json)
// A restart after a device change (AirPods connect / disconnect, default output or input switching) can fail while the
// new device is still coming up. The track is never given up on: retry after 0.5, 1, 2, 4 s, then every 5 s, while the
// other track keeps recording. Each failed stretch is a "gap" in recorder.json, {track, start, end|null, seconds,
// attempts, error}, start/end in seconds on the tracks' clock (the WAV holds silence there), so the transcript can say
// "(audio gap 3 s)". Test hooks (CALLREC_TEST=1 only): CALLREC_FAIL_SYS=N / CALLREC_FAIL_MIC=N fail the next N
// restarts of that track with an injected error; SIGUSR1 / SIGUSR2 simulate an output / input device change.
static NSMutableArray *gaps;               // the recorder.json "gaps" list
static NSUInteger restartGen[2];           // [0] sys, [1] mic: bumps on every device change; stale retries drop out
static int injectFail[2];
static double retry_delay(int attempt) {   // attempt 1 failed -> wait 0.5 s, then 1, 2, 4, then every 5 s
  static const double d[] = {0.5, 1, 2, 4};
  return attempt >= 1 && attempt <= 4 ? d[attempt - 1] : 5;
}
static NSMutableDictionary *open_gap(NSString *track) {
  for (NSMutableDictionary *g in gaps) if ([g[@"track"] isEqual:track] && [g[@"end"] isKindOfClass:NSNull.class]) return g;
  return nil;
}
static double track_clock(void) { return round((host_now() - recT0) * 10) / 10; }
static void restart_failed(BOOL isMic, double changedAt, int attempt, NSUInteger gen, NSString *e);
static void restart_track(BOOL isMic, double changedAt, int attempt, NSUInteger gen) {
  int k = isMic ? 1 : 0;
  if (gen != restartGen[k]) return;  // a newer device change took over
  NSString *name = isMic ? @"mic" : @"sys";
  NSString *e;
  if (injectFail[k] > 0) {
    injectFail[k]--;
    if (isMic) stop_mic(); else stop_sys();
    e = @"injected failure (CALLREC_FAIL)";
  } else if (isMic) {
    stop_mic();
    e = start_mic();
    if (e) stop_mic();
  } else {
    stop_sys();
    e = start_sys();
  }
  NSMutableDictionary *g = open_gap(name);
  if (!e) {
    info[name] = @"ok";
    if (attempt > 1 || g) emsg([NSString stringWithFormat:@"%@ restart attempt %d ok", name, attempt]);
    if (g) {
      double end = track_clock();
      g[@"end"] = @(end);
      g[@"seconds"] = @(round((end - [g[@"start"] doubleValue]) * 10) / 10);
      g[@"attempts"] = @(attempt);
    }
    save_info();
    return;
  }
  restart_failed(isMic, changedAt, attempt, gen, e);
}
static void restart_failed(BOOL isMic, double changedAt, int attempt, NSUInteger gen, NSString *e) {
  NSString *name = isMic ? @"mic" : @"sys";
  NSMutableDictionary *g = open_gap(name);
  emsg([NSString stringWithFormat:@"%@ restart attempt %d failed: %@ (retrying in %.1f s)", name, attempt, e, retry_delay(attempt)]);
  info[name] = [NSString stringWithFormat:@"retrying: %@", e];
  if (!g) {
    g = [@{@"track": name, @"start": @(changedAt), @"end": [NSNull null]} mutableCopy];
    [gaps addObject:g];
  }
  g[@"attempts"] = @(attempt);
  g[@"error"] = e;
  info[@"gaps"] = gaps;
  save_info();
  if ([e hasPrefix:@"unsupported"]) return;  // the OS can't do it: retrying won't help
  dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(retry_delay(attempt) * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
    restart_track(isMic, changedAt, attempt + 1, gen);
  });
}
static void device_changed(BOOL isMic) {
  int k = isMic ? 1 : 0;
  NSUInteger gen = ++restartGen[k];
  emsg([NSString stringWithFormat:@"%@ device changed: restarting", isMic ? @"input" : @"output"]);
  restart_track(isMic, track_clock(), 1, gen);
}

static void save_echo_delay(void);
static void finish(int code) {
  for (int k = 0; k < 2; k++) restartGen[k]++;  // no retries after this
  if (engine) [engine stop];
  stop_sys();
  [micT drain];
  save_echo_delay();
  [micT sync]; [sysT sync];
  NSMutableDictionary *open = [muteSpans.lastObject[@"end"] isKindOfClass:NSNull.class] ? muteSpans.lastObject : nil;
  if (open) { open[@"end"] = @(round((host_now() - recT0) * 10) / 10); save_mute(); }
  for (NSMutableDictionary *g in gaps)  // still down at the end: the gap runs to the end of the recording
    if ([g[@"end"] isKindOfClass:NSNull.class]) {
      g[@"end"] = @(track_clock());
      g[@"seconds"] = @(round(([g[@"end"] doubleValue] - [g[@"start"] doubleValue]) * 10) / 10);
      g[@"unrecovered"] = @YES;
    }
  info[@"stopped"] = @([[NSDate date] timeIntervalSince1970]);
  save_info();
  exit(code);
}

typedef struct { BOOL echoCancel, rawCopy; } RecOpts;
// The echo delay measured on each output device (keyed by its UID), so the next recording starts aligned:
// ~/.cache/call-recorder/echo-delay.json {uid: samples}.
static NSString *echo_delay_path(void) {
  return [NSHomeDirectory() stringByAppendingPathComponent:@".cache/call-recorder/echo-delay.json"];
}
static NSString *echoOutUID;
static NSDictionary *read_echo_delays(void) {
  NSData *j = [NSData dataWithContentsOfFile:echo_delay_path()];
  id d = j ? [NSJSONSerialization JSONObjectWithData:j options:0 error:nil] : nil;
  return [d isKindOfClass:NSDictionary.class] ? d : @{};
}
static void save_echo_delay(void) {
  if (!aec || !echoOutUID) return;
  mic_aec_stats st = mic_aec_get_stats(aec);
  if (!st.delay && !st.realigned && st.delay_conf < 12) return;  // nothing measured this time
  NSMutableDictionary *d = [read_echo_delays() mutableCopy];
  if ([d[echoOutUID] isEqual:@(st.delay)]) return;
  d[echoOutUID] = @(st.delay);
  [[NSFileManager defaultManager] createDirectoryAtPath:echo_delay_path().stringByDeletingLastPathComponent withIntermediateDirectories:YES attributes:nil error:nil];
  write_json(d, echo_delay_path());
}
// Mic echo cancellation (docs/LIVE_ASSIST.md): only with system audio running (it is the reference). Any failure
// records the raw mic instead, and recorder.json says why ("mic_echo_cancel").
static void setup_echo_cancel(RecOpts o, BOOL sysOK) {
  if (!o.echoCancel) { info[@"mic_echo_cancel"] = @"off"; return; }
  if (!sysOK) { info[@"mic_echo_cancel"] = @"fallback: raw mic (no system audio to cancel against)"; emsg(info[@"mic_echo_cancel"]); return; }
  // 10 ms frames, a 256 ms echo tail, 100 ms of reference look-ahead until the echo delay is measured, at most 250 ms
  // waiting for the reference; residual-echo suppression with the noise suppression capped at 3 dB.
  aec = mic_aec_new((int)SR, 160, 4096, 1600, 4000, 3);
  if ([NSProcessInfo.processInfo.environment[@"CALLREC_TEST"] isEqual:@"1"] && NSProcessInfo.processInfo.environment[@"CALLREC_FAIL_AEC"]) {
    mic_aec_free(aec); aec = NULL;  // test hook: the set-up failure path
  }
  info[@"mic_echo_cancel"] = aec ? @"on" : @"fallback: raw mic (echo canceller set-up failed)";
  echoOutUID = device_str(default_output(), kAudioDevicePropertyDeviceUID);
  NSDictionary *known = read_echo_delays();
  if (aec && echoOutUID && [known[echoOutUID] isKindOfClass:NSNumber.class]) mic_aec_set_lag(aec, [known[echoOutUID] longLongValue]);
  if (!aec) emsg(info[@"mic_echo_cancel"]);
}

static int cmd_record(NSString *dir, BOOL mic, BOOL sys, int segment, RecOpts opts) {
  [[NSFileManager defaultManager] createDirectoryAtPath:dir withIntermediateDirectories:YES
                                             attributes:@{NSFilePosixPermissions: @0700} error:nil];
  NSString *sfx = segment >= 2 ? [NSString stringWithFormat:@".%d", segment] : @"";  // a resumed call: segment files
  NSString *(^file)(NSString *, NSString *) = ^(NSString *base, NSString *ext) {
    return [dir stringByAppendingPathComponent:[NSString stringWithFormat:@"%@%@.%@", base, sfx, ext]];
  };
  infoPath = [dir stringByAppendingPathComponent:@"recorder.json"];
  double t0 = recT0 = host_now();
  mutePath = file(@"mute", @"json");
  partPath = file(@"participants", @"json");
  muteSpans = [NSMutableArray array];
  gaps = [NSMutableArray array];
  if ([NSProcessInfo.processInfo.environment[@"CALLREC_TEST"] isEqual:@"1"]) {
    injectFail[0] = [NSProcessInfo.processInfo.environment[@"CALLREC_FAIL_SYS"] intValue];
    injectFail[1] = [NSProcessInfo.processInfo.environment[@"CALLREC_FAIL_MIC"] intValue];
  }
  info = [@{@"gaps": gaps, @"pid": @(getpid()), @"started": @([[NSDate date] timeIntervalSince1970]), @"mic": @"off", @"sys": @"off", @"segment": @(MAX(1, segment)),
            @"mic_permission": mic_status(), @"sys_permission": tcc_status(@"kTCCServiceAudioCapture")} mutableCopy];
  if (sys) {
    sysT = [[Track alloc] initWithPath:file(@"sys", @"wav") t0:t0];
    sysT.isRef = YES;
    NSString *err = start_sys();
    info[@"sys"] = err ?: @"ok";
    if (mic) setup_echo_cancel(opts, !err);
    if (err) {
      emsg(err);
      if (![err hasPrefix:@"unsupported"]) restart_failed(NO, 0, 1, restartGen[0], err);  // keep trying; a gap from 0
    }
    // Follow the output device (AirPods connect, speakers to headphones): rebuild the tap, retrying until it works;
    // the gap becomes silence.
    AudioObjectPropertyAddress a = addr(kAudioHardwarePropertyDefaultOutputDevice);
    AudioObjectAddPropertyListenerBlock(kAudioObjectSystemObject, &a, dispatch_get_main_queue(), ^(UInt32 n, const AudioObjectPropertyAddress *x) {
      device_changed(NO);
    });
  }
  if (mic && !sys) setup_echo_cancel(opts, NO);
  if (mic) {
    micT = [[Track alloc] initWithPath:file(@"mic", @"wav") t0:t0];
    micT.echoCancel = aec != NULL;
    if (opts.rawCopy && aec && ![micT keepRawCopy:file(@"mic-raw", @"wav")]) emsg(@"could not open mic-raw.wav");
    void (^go)(void) = ^{
      NSString *err = start_mic();
      info[@"mic"] = err ?: @"ok";
      info[@"mic_permission"] = mic_status();
      if (err) {
        emsg(err);
        stop_mic();
        if (![mic_status() isEqual:@"denied"]) restart_failed(YES, track_clock(), 1, restartGen[1], err);  // no input yet: keep trying
      }
      save_info();
    };
    if ([mic_status() isEqual:@"not asked"])
      [AVCaptureDevice requestAccessForMediaType:AVMediaTypeAudio completionHandler:^(BOOL ok) { dispatch_async(dispatch_get_main_queue(), go); }];
    else go();
    [[NSNotificationCenter defaultCenter] addObserverForName:AVAudioEngineConfigurationChangeNotification object:nil queue:NSOperationQueue.mainQueue
                                                  usingBlock:^(NSNotification *n) {  // input device changed: restart on the new one
      if (n.object && n.object != engine) return;  // a stale engine from an earlier attempt
      device_changed(YES);
    }];
  }
  if ([NSProcessInfo.processInfo.environment[@"CALLREC_TEST"] isEqual:@"1"]) {  // simulated device changes (test only)
    int us[] = {SIGUSR1, SIGUSR2};
    if (!sources) sources = [NSMutableArray array];
    for (int i = 0; i < 2; i++) {
      signal(us[i], SIG_IGN);
      dispatch_source_t src = dispatch_source_create(DISPATCH_SOURCE_TYPE_SIGNAL, us[i], 0, dispatch_get_main_queue());
      BOOL isMic = i == 1;
      dispatch_source_set_event_handler(src, ^{ device_changed(isMic); });
      dispatch_resume(src);
      [sources addObject:src];
    }
  }
  save_info();
  if (!sources) sources = [NSMutableArray array];
  int sigs[] = {SIGINT, SIGTERM, SIGHUP};
  for (int i = 0; i < 3; i++) {
    signal(sigs[i], SIG_IGN);
    dispatch_source_t src = dispatch_source_create(DISPATCH_SOURCE_TYPE_SIGNAL, sigs[i], 0, dispatch_get_main_queue());
    dispatch_source_set_event_handler(src, ^{ finish(0); });
    dispatch_resume(src);
    [sources addObject:src];
  }
  // Live assist tails the growing wavs, so samples reach disk every 100 ms (the header still follows once a second).
  // The echo-cancelled mic waits for its reference (the sys track), so the pump writes what became ready since.
  [NSTimer scheduledTimerWithTimeInterval:0.1 repeats:YES block:^(NSTimer *tm) { [micT pump]; [micT flush]; [sysT flush]; }];
  [NSTimer scheduledTimerWithTimeInterval:1 repeats:YES block:^(NSTimer *tm) {
    [micT sync]; [sysT sync];
    save_info();  // every second: the callrec watcher stops us within ~1 s of the call app letting go of the mic
    poll_mute(info[@"inputs"]);  // also polls participant names every ~3 s
  }];
  [[NSRunLoop mainRunLoop] run];
  return 0;
}

static int cmd_permissions(void) {
  dispatch_semaphore_t sem = dispatch_semaphore_create(0);
  if ([mic_status() isEqual:@"not asked"])
    [AVCaptureDevice requestAccessForMediaType:AVMediaTypeAudio completionHandler:^(BOOL ok) { dispatch_semaphore_signal(sem); }];
  else dispatch_semaphore_signal(sem);
  dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, 120 * NSEC_PER_SEC));
  void *h = dlopen("/System/Library/PrivateFrameworks/TCC.framework/Versions/A/TCC", RTLD_LAZY);
  void (*req)(CFStringRef, CFDictionaryRef, void (^)(BOOL)) = h ? dlsym(h, "TCCAccessRequest") : NULL;
  if (req && ![tcc_status(@"kTCCServiceAudioCapture") isEqual:@"granted"]) {
    dispatch_semaphore_t s2 = dispatch_semaphore_create(0);
    req(CFSTR("kTCCServiceAudioCapture"), NULL, ^(BOOL ok) { dispatch_semaphore_signal(s2); });
    dispatch_semaphore_wait(s2, dispatch_time(DISPATCH_TIME_NOW, 120 * NSEC_PER_SEC));
  }
  ax_prompt();  // Accessibility: only for marking speech said while muted in the call app; optional
  printf("{\"mic\": \"%s\", \"system_audio\": \"%s\", \"accessibility\": \"%s\"}\n", mic_status().UTF8String,
         tcc_status(@"kTCCServiceAudioCapture").UTF8String, ax_trusted() ? "granted" : "not granted");
  return 0;
}

// ---------------------------------------------------------------- menu bar
@interface Bar : NSObject <NSApplicationDelegate, NSMenuDelegate>
@property BOOL opensWindowAtLaunch;
- (NSTask *)taskFor:(NSArray *)args;
- (void)call:(NSArray *)args then:(void (^)(NSString *out, int code))done;
- (void)call:(NSArray *)args input:(NSString *)input then:(void (^)(NSString *out, int code))done;
- (NSString *)audioDir;
- (NSDictionary *)metaFor:(NSString *)sid;
- (void)showSetup;
- (NSView *)setupContent;
- (void)openAppURL:(NSURL *)url;
- (NSDictionary *)rec;
- (BOOL)flag:(NSString *)k default:(BOOL)d;
- (void)setCfg:(NSString *)k to:(id)v;
@end

static NSString *S(id x) { return [x isKindOfClass:NSString.class] && [x length] ? x : nil; }  // JSON null/"" -> nil
static NSDictionary *D(id x) { return [x isKindOfClass:NSDictionary.class] ? x : nil; }

// ---------------------------------------------------------------- setup checklist (callrec doctor --json, live)
// A window listing each setup item with its status and a button that fixes it. The rows come from `callrec doctor
// --json`; the three permissions belong to this app, so it writes what macOS says to permissions.json first and the
// doctor (also `callrec doctor` in Terminal) reads that. Opens by itself on first launch and when a required item is
// missing; Setup Checklist… in the menu opens it any time.
static NSString *perms_file(void) {
  NSString *p = NSProcessInfo.processInfo.environment[@"CALLREC_PERMS"];
  return p.length ? p : [NSHomeDirectory() stringByAppendingPathComponent:@".cache/call-recorder/permissions.json"];
}
static void write_permissions(void) {
  NSDictionary *now = @{@"mic": mic_status(), @"system_audio": tcc_status(@"kTCCServiceAudioCapture"),
                        @"accessibility": ax_trusted() ? @"granted" : @"not granted"};
  static NSDictionary *last; static double lastT;
  if ([now isEqual:last] && host_now() - lastT < 600) return;
  last = now; lastT = host_now();
  [NSFileManager.defaultManager createDirectoryAtPath:perms_file().stringByDeletingLastPathComponent withIntermediateDirectories:YES attributes:nil error:nil];
  NSMutableDictionary *d = [now mutableCopy];
  d[@"ts"] = @([[NSDate date] timeIntervalSince1970]);
  write_json(d, perms_file());
}
// "callrec: x" / a Python traceback / nothing -> one sentence a teammate can act on.
static NSString *friendly_error(NSString *o) {
  NSString *t = [o ?: @"" stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
  NSString *low = t.lowercaseString;
  if ([low containsString:@"not logged in"] || [low containsString:@"please run /login"] || [low containsString:@"invalid api key"])
    return @"Claude Code is not logged in on this Mac, so summaries and Live Assist can't run. Open the Setup Checklist and click Log In.";
  if ([t hasPrefix:@"callrec: record, transcribe"])  // the usage text: this callrec predates the command the app ran
    return @"The callrec scripts on this Mac are older than the app. Update with ./install.sh and try again.";
  if ([t containsString:@"Traceback (most recent call last)"]) {
    NSString *lastLine = @"";
    for (NSString *ln in [t componentsSeparatedByString:@"\n"]) {
      NSString *s = [ln stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceCharacterSet];
      if (s.length) lastLine = s;
    }
    return [NSString stringWithFormat:@"Something went wrong inside callrec (%@). The Setup Checklist shows anything that is missing.", lastLine];
  }
  if ([t hasPrefix:@"callrec: "]) t = [t substringFromIndex:9];
  if (t.length > 900) t = [[t substringToIndex:900] stringByAppendingString:@"…"];
  return t.length ? t : @"No details were given. The Setup Checklist shows anything that is missing.";
}

@interface SetupFlipped : NSView
@end
@implementation SetupFlipped
- (BOOL)isFlipped { return YES; }  // rows start at the top of the scroll view
@end

@interface SetupWindow : NSObject <NSWindowDelegate>
@property (nonatomic, readonly) NSInteger missing;
@property (nonatomic, readonly) NSView *content;   // required items still to fix, as of the last check (-1: not checked)
- (instancetype)initWithBar:(Bar *)bar;
- (void)show;
- (NSView *)takeContent;
- (void)checkAtLaunch;
- (void)refresh;
@end

@implementation SetupWindow {
  __weak Bar *bar;
  NSWindow *win;
  NSStackView *rows;
  NSTextField *summary;
  NSArray *items;
  NSMutableSet *busy;     // item ids whose fix is running
  BOOL checking;
  BOOL embedded;   // content lives in the main window's Setup tab
  NSButton *doneButton;
  NSTimer *timer;
}
- (instancetype)initWithBar:(Bar *)b {
  if ((self = [super init])) { bar = b; busy = [NSMutableSet set]; _missing = -1; }
  return self;
}
- (void)check:(void (^)(void))then {
  if (checking) return;
  checking = YES;
  write_permissions();
  [bar call:@[@"doctor", @"--json"] then:^(NSString *o, int code) {
    self->checking = NO;
    NSDictionary *j = D([NSJSONSerialization JSONObjectWithData:[o dataUsingEncoding:NSUTF8StringEncoding] ?: [NSData data] options:0 error:nil]);
    if (j) {
      self->items = [j[@"items"] isKindOfClass:NSArray.class] ? j[@"items"] : @[];
      self->_missing = [j[@"needs_setup"] isKindOfClass:NSArray.class] ? [j[@"needs_setup"] count] : 0;
    } else {
      self->items = @[@{@"id": @"doctor", @"title": @"callrec", @"status": @"missing", @"required": @YES,
                        @"detail": friendly_error(o), @"hint": @"run install.sh again"}];
      self->_missing = 1;
    }
    [self render];
    if (then) then();
  }];
}
// First launch (no setup_seen in the config) or a required item missing: open the checklist, never during a call.
- (void)checkAtLaunch {
  [self check:^{
    if ([self->bar rec]) return;
    if (![self->bar flag:@"setup_seen" default:NO] || self->_missing > 0) [self->bar showSetup];
  }];
}
- (void)show {
  if (![bar flag:@"setup_seen" default:NO]) [bar setCfg:@"setup_seen" to:@YES];
  if (!win) [self build];
  [self render];
  [NSApp activateIgnoringOtherApps:YES];
  [win makeKeyAndOrderFront:nil];
  [self check:nil];
  [timer invalidate];
  timer = [NSTimer timerWithTimeInterval:4 target:self selector:@selector(poll) userInfo:nil repeats:YES];
  [NSRunLoop.mainRunLoop addTimer:timer forMode:NSRunLoopCommonModes];
}
// The checklist's content, moved into the main window's Setup tab (no separate window).
- (NSView *)takeContent {
  if (![bar flag:@"setup_seen" default:NO]) [bar setCfg:@"setup_seen" to:@YES];
  if (!win) [self build];
  [self render];
  if (!embedded) { embedded = YES; NSView *v = win.contentView; win.contentView = [NSView new]; _content = v; doneButton.hidden = YES; }
  [self check:nil];
  if (!timer) {
    timer = [NSTimer timerWithTimeInterval:4 target:self selector:@selector(poll) userInfo:nil repeats:YES];
    [NSRunLoop.mainRunLoop addTimer:timer forMode:NSRunLoopCommonModes];
  }
  return _content;
}
- (void)refresh { [self check:nil]; }
- (void)poll { if (win.isVisible || (embedded && _content.window.isVisible)) [self check:nil]; else { [timer invalidate]; timer = nil; } }
- (void)windowWillClose:(NSNotification *)n { [timer invalidate]; timer = nil; }

- (void)build {
  win = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 600, 700)
                                    styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskResizable
                                      backing:NSBackingStoreBuffered defer:NO];
  win.title = @"Setup Checklist";
  win.releasedWhenClosed = NO;
  win.delegate = self;
  win.minSize = NSMakeSize(480, 360);
  NSTextField *head = [NSTextField wrappingLabelWithString:[NSString stringWithFormat:
      @"Get %@ ready for your first call. Fix anything marked in red; grey items are optional extras. "
       "This list updates by itself.\nMake sure everyone on the call agrees to being recorded.", APP_NAME]];
  head.font = [NSFont systemFontOfSize:12];
  head.textColor = NSColor.secondaryLabelColor;
  rows = [NSStackView new];
  rows.orientation = NSUserInterfaceLayoutOrientationVertical;
  rows.alignment = NSLayoutAttributeLeading;
  rows.spacing = 10;
  rows.edgeInsets = NSEdgeInsetsMake(4, 0, 4, 0);
  NSScrollView *sv = [NSScrollView new];
  sv.hasVerticalScroller = YES;
  sv.drawsBackground = NO;
  NSView *doc = [SetupFlipped new];
  doc.translatesAutoresizingMaskIntoConstraints = NO;
  rows.translatesAutoresizingMaskIntoConstraints = NO;
  [doc addSubview:rows];
  sv.documentView = doc;
  [NSLayoutConstraint activateConstraints:@[
    [rows.leadingAnchor constraintEqualToAnchor:doc.leadingAnchor], [rows.trailingAnchor constraintEqualToAnchor:doc.trailingAnchor],
    [rows.topAnchor constraintEqualToAnchor:doc.topAnchor], [rows.bottomAnchor constraintEqualToAnchor:doc.bottomAnchor],
    [doc.widthAnchor constraintEqualToAnchor:sv.contentView.widthAnchor]]];
  summary = [NSTextField labelWithString:@""];
  summary.font = [NSFont systemFontOfSize:12 weight:NSFontWeightSemibold];
  NSButton *done = [NSButton buttonWithTitle:@"Done" target:win action:@selector(performClose:)];
  doneButton = done;
  done.keyEquivalent = @"\r";
  NSStackView *foot = [NSStackView stackViewWithViews:@[summary, [NSView new], done]];
  [foot setHuggingPriority:NSLayoutPriorityDefaultLow forOrientation:NSLayoutConstraintOrientationHorizontal];
  NSStackView *all = [NSStackView stackViewWithViews:@[head, sv, foot]];
  all.orientation = NSUserInterfaceLayoutOrientationVertical;
  all.alignment = NSLayoutAttributeLeading;
  all.spacing = 12;
  all.edgeInsets = NSEdgeInsetsMake(16, 18, 14, 18);
  all.translatesAutoresizingMaskIntoConstraints = NO;
  [win.contentView addSubview:all];
  [NSLayoutConstraint activateConstraints:@[
    [all.leadingAnchor constraintEqualToAnchor:win.contentView.leadingAnchor], [all.trailingAnchor constraintEqualToAnchor:win.contentView.trailingAnchor],
    [all.topAnchor constraintEqualToAnchor:win.contentView.topAnchor], [all.bottomAnchor constraintEqualToAnchor:win.contentView.bottomAnchor],
    [head.widthAnchor constraintEqualToAnchor:all.widthAnchor constant:-36], [sv.widthAnchor constraintEqualToAnchor:all.widthAnchor constant:-36],
    [foot.widthAnchor constraintEqualToAnchor:all.widthAnchor constant:-36]]];
  [sv setContentHuggingPriority:NSLayoutPriorityDefaultLow forOrientation:NSLayoutConstraintOrientationVertical];
  [win center];
}

- (NSView *)rowFor:(NSDictionary *)it {
  NSString *st = S(it[@"status"]) ?: @"unknown";
  NSString *sym = [st isEqual:@"ok"] ? @"checkmark.circle.fill" : [st isEqual:@"missing"] ? @"xmark.circle.fill"
                : [st isEqual:@"optional"] ? @"circle.dashed" : @"questionmark.circle";
  NSColor *col = [st isEqual:@"ok"] ? NSColor.systemGreenColor : [st isEqual:@"missing"] ? NSColor.systemRedColor
               : [st isEqual:@"optional"] ? NSColor.tertiaryLabelColor : NSColor.systemOrangeColor;
  NSImageView *iv = [NSImageView imageViewWithImage:[NSImage imageWithSystemSymbolName:sym accessibilityDescription:st] ?: [NSImage new]];
  iv.contentTintColor = col;
  iv.symbolConfiguration = [NSImageSymbolConfiguration configurationWithPointSize:16 weight:NSFontWeightRegular];
  [iv setContentHuggingPriority:NSLayoutPriorityRequired forOrientation:NSLayoutConstraintOrientationHorizontal];
  NSTextField *title = [NSTextField labelWithString:[NSString stringWithFormat:@"%@%@", S(it[@"title"]) ?: @"?",
                                                     [it[@"required"] boolValue] ? @"" : @"  (optional)"]];
  title.font = [NSFont systemFontOfSize:13 weight:NSFontWeightMedium];
  NSTextField *detail = [NSTextField wrappingLabelWithString:S(it[@"detail"]) ?: @""];
  detail.font = [NSFont systemFontOfSize:11];
  detail.textColor = NSColor.secondaryLabelColor;
  detail.selectable = NO;
  [detail setContentCompressionResistancePriority:NSLayoutPriorityDefaultLow forOrientation:NSLayoutConstraintOrientationHorizontal];
  NSStackView *text = [NSStackView stackViewWithViews:@[title, detail]];
  text.orientation = NSUserInterfaceLayoutOrientationVertical;
  text.alignment = NSLayoutAttributeLeading;
  text.spacing = 2;
  [text setHuggingPriority:NSLayoutPriorityDefaultLow forOrientation:NSLayoutConstraintOrientationHorizontal];
  NSMutableArray *views = [NSMutableArray array];  // the button or spinner, kept at the row's trailing edge
  NSDictionary *f = D(it[@"fix"]);
  NSString *iid = S(it[@"id"]) ?: @"";
  if ([busy containsObject:iid]) {
    NSProgressIndicator *spin = [NSProgressIndicator new];
    spin.style = NSProgressIndicatorStyleSpinning;
    spin.controlSize = NSControlSizeSmall;
    [spin startAnimation:nil];
    NSTextField *w = [NSTextField labelWithString:@"Working…"];
    w.font = [NSFont systemFontOfSize:11];
    [views addObjectsFromArray:@[spin, w]];
  } else if (f && S(f[@"label"]) && (![st isEqual:@"ok"] || [iid isEqual:@"selftest"] || [iid isEqual:@"openai"])) {
    NSButton *b = [NSButton buttonWithTitle:f[@"label"] target:self action:@selector(fix:)];
    b.identifier = iid;
    b.controlSize = NSControlSizeRegular;
    if ([st isEqual:@"missing"]) b.bezelColor = NSColor.controlAccentColor;
    [views addObject:b];
  }
  NSStackView *row = [NSStackView stackViewWithViews:@[iv, text]];
  for (NSView *v in views) [row addView:v inGravity:NSStackViewGravityTrailing];
  row.alignment = NSLayoutAttributeCenterY;
  row.spacing = 10;
  return row;
}

- (void)render {
  if (!win) return;
  for (NSView *v in rows.arrangedSubviews.copy) { [rows removeArrangedSubview:v]; [v removeFromSuperview]; }
  for (NSDictionary *it in items) {
    if (![it isKindOfClass:NSDictionary.class]) continue;
    NSView *r = [self rowFor:it];
    [rows addArrangedSubview:r];
    [r.widthAnchor constraintEqualToAnchor:rows.widthAnchor].active = YES;
  }
  if (!items) summary.stringValue = @"Checking…";
  else if (_missing > 0) summary.stringValue = [NSString stringWithFormat:@"%ld required item%@ to fix", (long)_missing, _missing == 1 ? @"" : @"s"];
  else summary.stringValue = @"Ready for your first call.";
  summary.textColor = _missing > 0 ? NSColor.systemRedColor : NSColor.systemGreenColor;
}

- (NSDictionary *)itemNamed:(NSString *)iid {
  for (NSDictionary *it in items) if ([S(it[@"id"]) isEqual:iid]) return it;
  return nil;
}
- (void)fix:(NSButton *)b {
  NSString *iid = b.identifier;
  NSDictionary *f = D([self itemNamed:iid][@"fix"]);
  NSString *kind = S(f[@"kind"]);
  id arg = f[@"arg"];
  if ([kind isEqual:@"perm"]) [self permission:S(arg)];
  else if ([kind isEqual:@"cli"] && [arg isKindOfClass:NSArray.class]) [self run:arg item:iid input:nil];
  else if ([kind isEqual:@"terminal"] && S(arg)) [self terminal:arg];
  else if ([kind isEqual:@"url"] && S(arg)) [bar openAppURL:[NSURL URLWithString:arg]];
  else if ([kind isEqual:@"key"] && S(arg)) [self askKey:arg item:iid];
  else if ([kind isEqual:@"folder"]) [self addProject:iid];
}
- (void)run:(NSArray *)args item:(NSString *)iid input:(NSString *)input {
  [busy addObject:iid];
  [self render];
  [bar call:args input:input then:^(NSString *o, int code) {
    [self->busy removeObject:iid];
    if (code) [self problem:[NSString stringWithFormat:@"%@ did not finish", S([self itemNamed:iid][@"title"]) ?: @"That step"] text:o];
    else if ([iid isEqual:@"selftest"]) [self problem:@"Self-Test Passed" text:@"Microphone, call audio and transcription all work. You are ready for a call."];
    [self check:nil];
  }];
}
- (void)problem:(NSString *)title text:(NSString *)o {
  NSAlert *a = [NSAlert new];
  a.messageText = title;
  a.informativeText = friendly_error(o);
  [a beginSheetModalForWindow:win completionHandler:nil];
}
// Microphone and System Audio: ask macOS directly the first time (its own prompt), else open the right Settings pane.
- (void)permission:(NSString *)which {
  NSDictionary *panes = @{@"mic": @"Privacy_Microphone", @"audio": @"Privacy_ScreenCapture", @"ax": @"Privacy_Accessibility"};
  void (^pane)(void) = ^{
    [NSWorkspace.sharedWorkspace openURL:[NSURL URLWithString:[@"x-apple.systempreferences:com.apple.preference.security?"
                                                                stringByAppendingString:panes[which] ?: @""]]];
  };
  if ([which isEqual:@"mic"] && [mic_status() isEqual:@"not asked"]) {
    [AVCaptureDevice requestAccessForMediaType:AVMediaTypeAudio completionHandler:^(BOOL ok) {
      dispatch_async(dispatch_get_main_queue(), ^{ [self check:nil]; });
    }];
  } else if ([which isEqual:@"audio"] && [tcc_status(@"kTCCServiceAudioCapture") isEqual:@"not asked"]) {
    void *h = dlopen("/System/Library/PrivateFrameworks/TCC.framework/Versions/A/TCC", RTLD_LAZY);
    void (*req)(CFStringRef, CFDictionaryRef, void (^)(BOOL)) = h ? dlsym(h, "TCCAccessRequest") : NULL;
    if (req) req(CFSTR("kTCCServiceAudioCapture"), NULL, ^(BOOL ok) { dispatch_async(dispatch_get_main_queue(), ^{ [self check:nil]; }); });
    else pane();
  } else if ([which isEqual:@"ax"]) {
    if (!ax_prompt()) pane();
  } else pane();
}
// Commands that need a real terminal (Homebrew, `claude auth login`): a .command file opened in Terminal.
- (void)terminal:(NSString *)cmd {
  NSString *sh = [NSString stringWithFormat:@"#!/bin/zsh\nexport PATH=\"$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH\"\n%@\n"
                   "echo\necho 'Done. Close this window; the Setup Checklist updates by itself.'\n", cmd];
  NSString *path = [NSTemporaryDirectory() stringByAppendingPathComponent:@"callrec-setup.command"];
  NSURL *term = [NSWorkspace.sharedWorkspace URLForApplicationWithBundleIdentifier:@"com.apple.Terminal"];
  if (![sh writeToFile:path atomically:YES encoding:NSUTF8StringEncoding error:nil] || !term) {
    [self problem:@"Could Not Open Terminal" text:[@"Run this in Terminal: " stringByAppendingString:cmd]];
    return;
  }
  [NSFileManager.defaultManager setAttributes:@{NSFilePosixPermissions: @0700} ofItemAtPath:path error:nil];
  [NSWorkspace.sharedWorkspace openURLs:@[[NSURL fileURLWithPath:path]] withApplicationAtURL:term
                          configuration:[NSWorkspaceOpenConfiguration configuration] completionHandler:nil];
}
// The key goes to `callrec keys set` on stdin (never argv, never shown); keys.env is mode 600.
- (void)askKey:(NSString *)provider item:(NSString *)iid {
  NSAlert *a = [NSAlert new];
  a.messageText = [NSString stringWithFormat:@"%@ API Key", [provider isEqual:@"openai"] ? @"OpenAI" : provider.capitalizedString];
  a.informativeText = @"Paste the key. It is saved on this Mac only (~/.config/call-recorder/keys.env) and never shown again.";
  NSSecureTextField *f = [[NSSecureTextField alloc] initWithFrame:NSMakeRect(0, 0, 300, 24)];
  a.accessoryView = f;
  [a addButtonWithTitle:@"Save"];
  [a addButtonWithTitle:@"Cancel"];
  a.window.initialFirstResponder = f;
  [a beginSheetModalForWindow:win completionHandler:^(NSModalResponse r) {
    NSString *k = [f.stringValue stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
    if (r == NSAlertFirstButtonReturn && k.length) [self run:@[@"keys", @"set", provider] item:iid input:[k stringByAppendingString:@"\n"]];
  }];
}
- (void)addProject:(NSString *)iid {
  NSOpenPanel *p = [NSOpenPanel openPanel];
  p.canChooseDirectories = YES; p.canChooseFiles = NO; p.allowsMultipleSelection = NO;
  p.message = @"Choose a project folder containing a .callrecorder.json file.";
  p.prompt = @"Register";
  [p beginSheetModalForWindow:win completionHandler:^(NSModalResponse r) {
    if (r == NSModalResponseOK && p.URL.path) [self run:@[@"projects", @"add", p.URL.path] item:iid input:nil];
  }];
}
@end
static NSString *clock_str(int s) {
  return s >= 3600 ? [NSString stringWithFormat:@"%d:%02d:%02d", s / 3600, s / 60 % 60, s % 60] : [NSString stringWithFormat:@"%d:%02d", s / 60, s % 60];
}
static NSString *dur_str(id v) {
  double s = [v respondsToSelector:@selector(doubleValue)] ? [v doubleValue] : 0;
  return s <= 0 ? nil : s < 60 ? [NSString stringWithFormat:@"%d s", (int)round(s)] : [NSString stringWithFormat:@"%d min", (int)round(s / 60)];
}

// ---------------------------------------------------------------- live assist panel (docs/LIVE_ASSIST.md)
// While a recording runs with `callrec assist` on (state.json "assist"), the panel is "armed": it talks to the engine
// over its Unix socket (JSON lines), shows one card at a time, and owns the global hotkeys and, if asked, a bare-arrow
// event tap. Disarmed, none of that exists: no socket, no hotkeys, no tap.

// "ctrl+opt+space" -> Carbon key code + modifiers. NO if it can't be read.
static BOOL parse_hotkey(NSString *spec, UInt32 *code, UInt32 *mods) {
  static NSDictionary *keys;
  if (!keys) {
    NSMutableDictionary *k = [@{@"space": @(kVK_Space), @"return": @(kVK_Return), @"enter": @(kVK_Return), @"tab": @(kVK_Tab),
                                @"esc": @(kVK_Escape), @"escape": @(kVK_Escape), @"delete": @(kVK_Delete), @"up": @(kVK_UpArrow),
                                @"down": @(kVK_DownArrow), @"left": @(kVK_LeftArrow), @"right": @(kVK_RightArrow),
                                @"↑": @(kVK_UpArrow), @"↓": @(kVK_DownArrow), @"←": @(kVK_LeftArrow), @"→": @(kVK_RightArrow),
                                @"/": @(kVK_ANSI_Slash), @".": @(kVK_ANSI_Period), @",": @(kVK_ANSI_Comma), @";": @(kVK_ANSI_Semicolon),
                                @"'": @(kVK_ANSI_Quote), @"-": @(kVK_ANSI_Minus), @"=": @(kVK_ANSI_Equal), @"`": @(kVK_ANSI_Grave)} mutableCopy];
    const UInt32 letters[] = {kVK_ANSI_A, kVK_ANSI_B, kVK_ANSI_C, kVK_ANSI_D, kVK_ANSI_E, kVK_ANSI_F, kVK_ANSI_G, kVK_ANSI_H, kVK_ANSI_I,
                              kVK_ANSI_J, kVK_ANSI_K, kVK_ANSI_L, kVK_ANSI_M, kVK_ANSI_N, kVK_ANSI_O, kVK_ANSI_P, kVK_ANSI_Q, kVK_ANSI_R,
                              kVK_ANSI_S, kVK_ANSI_T, kVK_ANSI_U, kVK_ANSI_V, kVK_ANSI_W, kVK_ANSI_X, kVK_ANSI_Y, kVK_ANSI_Z};
    const UInt32 digits[] = {kVK_ANSI_0, kVK_ANSI_1, kVK_ANSI_2, kVK_ANSI_3, kVK_ANSI_4, kVK_ANSI_5, kVK_ANSI_6, kVK_ANSI_7, kVK_ANSI_8, kVK_ANSI_9};
    const UInt32 fkeys[] = {kVK_F1, kVK_F2, kVK_F3, kVK_F4, kVK_F5, kVK_F6, kVK_F7, kVK_F8, kVK_F9, kVK_F10, kVK_F11, kVK_F12};
    for (int i = 0; i < 26; i++) k[[NSString stringWithFormat:@"%c", 'a' + i]] = @(letters[i]);
    for (int i = 0; i < 10; i++) k[[NSString stringWithFormat:@"%d", i]] = @(digits[i]);
    for (int i = 0; i < 12; i++) k[[NSString stringWithFormat:@"f%d", i + 1]] = @(fkeys[i]);
    keys = k;
  }
  NSDictionary *modNames = @{@"ctrl": @(controlKey), @"control": @(controlKey), @"⌃": @(controlKey), @"opt": @(optionKey),
                             @"option": @(optionKey), @"alt": @(optionKey), @"⌥": @(optionKey), @"cmd": @(cmdKey), @"command": @(cmdKey),
                             @"⌘": @(cmdKey), @"shift": @(shiftKey), @"⇧": @(shiftKey)};
  *code = UINT32_MAX; *mods = 0;
  for (NSString *raw in [spec.lowercaseString componentsSeparatedByString:@"+"]) {
    NSString *p = [raw stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceCharacterSet];
    if (modNames[p]) *mods |= [modNames[p] unsignedIntValue];
    else if (keys[p] && *code == UINT32_MAX) *code = [keys[p] unsignedIntValue];
    else return NO;
  }
  return *code != UINT32_MAX && *mods != 0;
}

// One socket connection. The reader thread owns the fd's lifetime; writes go through one serial queue.
@interface AssistConn : NSObject {
 @public
  int fd;
  BOOL closed;
}
@end
@implementation AssistConn
@end

// The panel: it can become key (without activating the app) only while the ask box is in use.
@interface AssistPanel : NSPanel
@property BOOL allowKey;
@end
@implementation AssistPanel
- (BOOL)canBecomeKeyWindow { return _allowKey; }
- (BOOL)canBecomeMainWindow { return NO; }
@end

enum { HK_DOWN = 1, HK_UP, HK_LEFT, HK_RIGHT, HK_FORMAT, HK_ASK, HK_PTT };

@interface Assist : NSObject <NSTextFieldDelegate>
@property(readonly) BOOL armed;
@property(readonly) NSString *format;
@property void (^onPtt)(BOOL held);  // the menu-bar cue
@property (readonly) BOOL pttActive;
@property BOOL standby;  // recording without live assist: the hotkeys only say how to turn it on
- (void)resetPanel;
- (void)updateArmed:(BOOL)armed sock:(NSString *)sock cfg:(NSDictionary *)cfg;
- (void)hotkey:(UInt32)hid down:(BOOL)down;
- (BOOL)askFocused;
- (void)tapDisabled;
- (void)send:(NSDictionary *)msg;
- (void)wantFormat:(NSString *)fmt;
@end

static OSStatus hotkey_handler(EventHandlerCallRef next, EventRef ev, void *ud) {
  EventHotKeyID hid = {0, 0};
  if (GetEventParameter(ev, kEventParamDirectObject, typeEventHotKeyID, NULL, sizeof hid, NULL, &hid) || hid.signature != 'CRas')
    return eventNotHandledErr;
  [(__bridge Assist *)ud hotkey:hid.id down:GetEventKind(ev) == kEventHotKeyPressed];
  return noErr;
}

// Bare arrows while armed: swallow unmodified arrow keys (never while you type in the ask box) and send the command.
static CGEventRef arrow_tap(CGEventTapProxy proxy, CGEventType type, CGEventRef e, void *ud) {
  Assist *a = (__bridge Assist *)ud;
  if (type == kCGEventTapDisabledByTimeout || type == kCGEventTapDisabledByUserInput) { [a tapDisabled]; return e; }
  if ((type != kCGEventKeyDown && type != kCGEventKeyUp) || !a.armed || a.askFocused) return e;
  int64_t kc = CGEventGetIntegerValueField(e, kCGKeyboardEventKeycode);
  NSString *cmd = kc == kVK_DownArrow ? @"down" : kc == kVK_UpArrow ? @"up" : kc == kVK_LeftArrow ? @"left" : kc == kVK_RightArrow ? @"right" : nil;
  if (!cmd) return e;
  if (CGEventGetFlags(e) & (kCGEventFlagMaskCommand | kCGEventFlagMaskControl | kCGEventFlagMaskAlternate | kCGEventFlagMaskShift)) return e;
  if (type == kCGEventKeyDown && !CGEventGetIntegerValueField(e, kCGKeyboardEventAutorepeat)) [a send:@{@"cmd": cmd}];
  return NULL;
}

// Panel colors: opaque in both appearances. Light values meet WCAG AA (most well past it) on their own
// backgrounds; dark keeps the system tints.
static NSColor *dyn_color(NSColor *light, NSColor *dark) {
  return [NSColor colorWithName:nil dynamicProvider:^NSColor *(NSAppearance *a) {
    return [[a bestMatchFromAppearancesWithNames:@[NSAppearanceNameAqua, NSAppearanceNameDarkAqua]] isEqual:NSAppearanceNameDarkAqua] ? dark : light;
  }];
}
static NSColor *rgba(int hex, CGFloat a) {
  return [NSColor colorWithSRGBRed:((hex >> 16) & 255) / 255.0 green:((hex >> 8) & 255) / 255.0 blue:(hex & 255) / 255.0 alpha:a];
}
#define PANEL_COLOR(name, light, dark) \
  static NSColor *name(void) { static NSColor *c; static dispatch_once_t o; dispatch_once(&o, ^{ c = dyn_color(light, dark); }); return c; }
PANEL_COLOR(panel_bg, rgba(0xFFFFFF, 1), rgba(0x1E1F22, 1))
PANEL_COLOR(band_bg, rgba(0xEDF2FA, 1), rgba(0x272C35, 1))
PANEL_COLOR(divider_color, rgba(0xD3DAE5, 1), rgba(0x3A404A, 1))
PANEL_COLOR(question_color, rgba(0x111111, 1), rgba(0xA9C1E8, 1))        // light: near-black, 17:1 on the band
PANEL_COLOR(answer_color, rgba(0x111111, 1), NSColor.labelColor)         // light: near-black, never the 85% grey
PANEL_COLOR(warn_fg, rgba(0x8F3A00, 1), NSColor.systemOrangeColor)      // 7:1 on its light fill
PANEL_COLOR(warn_bg, rgba(0xFFF0DD, 1), [NSColor.systemOrangeColor colorWithAlphaComponent:0.16])
PANEL_COLOR(hint_fg, rgba(0x0A4FB8, 1), NSColor.systemBlueColor)        // 6.9:1 on its light fill
PANEL_COLOR(hint_bg, rgba(0xE6F0FF, 1), [NSColor.systemBlueColor colorWithAlphaComponent:0.16])
PANEL_COLOR(hud_fg, rgba(0xFFFFFF, 1), rgba(0x111114, 1))
PANEL_COLOR(hud_bg, rgba(0x1F2024, 0.94), rgba(0xF2F3F5, 0.96))

// The panel body: a rounded near-opaque card, with the question on a tinted band above a hairline divider.
@interface AssistBG : NSView
@property CGFloat bandH;  // 0: no band
@end
@implementation AssistBG
- (BOOL)mouseDownCanMoveWindow { return YES; }
- (void)viewDidChangeEffectiveAppearance { self.needsDisplay = YES; }
- (void)drawRect:(NSRect)dirty {
  NSRect b = self.bounds;
  [[NSBezierPath bezierPathWithRoundedRect:b xRadius:12 yRadius:12] addClip];
  [panel_bg() set];
  NSRectFill(b);
  if (_bandH > 0) {
    [band_bg() set];
    NSRectFill(NSMakeRect(0, NSHeight(b) - _bandH, NSWidth(b), _bandH));
    [divider_color() set];
    NSRectFill(NSMakeRect(0, NSHeight(b) - _bandH - 1, NSWidth(b), 1));
  }
}
@end

// Thinking: three dots pulsing in turn while an answer is on its way. A 20 fps NSTimer that runs only while shown;
// drawn in drawRect (no sublayers) so it also renders in previews.
@interface AssistDots : NSView
@property double phase;
@end
@implementation AssistDots {
  NSTimer *timer;
  double t0;
}
- (BOOL)mouseDownCanMoveWindow { return YES; }
- (void)setHidden:(BOOL)h {
  [super setHidden:h];
  if (h) { [timer invalidate]; timer = nil; return; }
  if (timer) return;
  t0 = host_now();
  __weak AssistDots *w = self;
  timer = [NSTimer scheduledTimerWithTimeInterval:0.05 repeats:YES block:^(NSTimer *t) {
    AssistDots *s = w;
    if (!s) { [t invalidate]; return; }
    s.phase = (host_now() - s->t0) * 2 * M_PI / 1.2;  // one wave across the dots every 1.2 s
    s.needsDisplay = YES;
  }];
  [NSRunLoop.currentRunLoop addTimer:timer forMode:NSRunLoopCommonModes];
}
- (void)drawRect:(NSRect)dirty {
  const CGFloat d = 8, gap = 8;
  NSRect b = self.bounds;
  CGFloat x = floor(NSMidX(b) - (3 * d + 2 * gap) / 2), y = floor(NSMidY(b) - d / 2);
  for (int i = 0; i < 3; i++) {
    double a = 0.25 + 0.75 * MAX(0, sin(_phase - i * 0.9));
    [[answer_color() colorWithAlphaComponent:a * 0.6] set];
    [[NSBezierPath bezierPathWithOvalInRect:NSMakeRect(x + i * (d + gap), y, d, d)] fill];
  }
}
@end

// The hint pill: a short line ("3 / 7", "Auto on") for a moment, centered just outside the card (below it, or above
// when there is no room below) in a small window of its own, so it never covers the question or the answer. High contrast
// in both modes (near-black pill on a white card, light pill on a dark one) with a hairline edge and a soft shadow.
@interface AssistPill : NSView
@property(copy) NSString *text;
@end
@implementation AssistPill
- (NSDictionary *)attrs {
  return @{NSFontAttributeName: [NSFont systemFontOfSize:14 weight:NSFontWeightSemibold], NSForegroundColorAttributeName: hud_fg()};
}
- (NSSize)fittingSize { NSSize t = [_text ?: @"" sizeWithAttributes:[self attrs]]; return NSMakeSize(ceil(t.width) + 28, 28); }
- (BOOL)isOpaque { return NO; }
- (void)viewDidChangeEffectiveAppearance { self.needsDisplay = YES; }
- (void)drawRect:(NSRect)dirty {
  NSRect b = NSInsetRect(self.bounds, 0.5, 0.5);
  NSBezierPath *pill = [NSBezierPath bezierPathWithRoundedRect:b xRadius:NSHeight(b) / 2 yRadius:NSHeight(b) / 2];
  [hud_bg() set];
  [pill fill];
  [[NSColor.labelColor colorWithAlphaComponent:0.18] set];
  pill.lineWidth = 1;
  [pill stroke];
  NSDictionary *a = [self attrs];
  NSSize t = [_text ?: @"" sizeWithAttributes:a];
  [_text ?: @"" drawAtPoint:NSMakePoint(floor((NSWidth(self.bounds) - t.width) / 2), floor((NSHeight(self.bounds) - t.height) / 2)) withAttributes:a];
}
@end

// Push-to-ask state, full-bleed over the card while ⌃⌥Space is held: a red slab with a pulsing mic, "Listening to you —
// call is muted" and (optionally) a live level meter; on release "Got it…" in blue for a moment. Deliberately unlike
// the normal card (white / dark grey) in both appearances. 30 fps timer only while shown; drawn in drawRect.
@interface AssistPtt : NSView
@property BOOL listening;      // YES: red "Listening", NO: blue "Got it…"
@property BOOL showLevel;
@property CGFloat fontSize;    // the normal question font size
@property float (^levelProvider)(void);
@end
@implementation AssistPtt {
  NSTimer *timer;
  double t0;
  float lvl;
}
- (BOOL)mouseDownCanMoveWindow { return YES; }
- (void)viewDidChangeEffectiveAppearance { self.needsDisplay = YES; }
- (void)setHidden:(BOOL)h {
  [super setHidden:h];
  if (h) { [timer invalidate]; timer = nil; return; }
  if (timer) return;
  t0 = host_now();
  __weak AssistPtt *w = self;
  timer = [NSTimer scheduledTimerWithTimeInterval:1.0 / 30 repeats:YES block:^(NSTimer *t) {
    AssistPtt *s = w;
    if (!s) { [t invalidate]; return; }
    float v = s.levelProvider ? s.levelProvider() : 0;
    s->lvl = v > s->lvl ? v : s->lvl * 0.82f;  // fast attack, smooth release
    s.needsDisplay = YES;
  }];
  [NSRunLoop.currentRunLoop addTimer:timer forMode:NSRunLoopCommonModes];
}
- (void)setLevel:(float)v { lvl = v; }
- (void)drawRect:(NSRect)dirty {
  if (lvl == 0 && _levelProvider) lvl = _levelProvider();  // before the first timer tick (and in previews)
  NSRect b = self.bounds;
  BOOL dark = [self.effectiveAppearance bestMatchFromAppearancesWithNames:@[NSAppearanceNameAqua, NSAppearanceNameDarkAqua]] == NSAppearanceNameDarkAqua;
  NSColor *fill = _listening ? (dark ? rgba(0xD92D27, 1) : rgba(0xC4161C, 1)) : (dark ? rgba(0x2F6FDB, 1) : rgba(0x0A4FB8, 1));  // white text >= 5:1 on each
  [[NSBezierPath bezierPathWithRoundedRect:b xRadius:12 yRadius:12] addClip];
  [fill set];
  NSRectFill(b);
  NSColor *white = NSColor.whiteColor;
  // Everything scales with the panel's current size (the normal card's: your width, the compact height), 84 pt tall = 1.0.
  CGFloat sc = MAX(0.55, MIN(MIN(NSHeight(b) / 84, NSWidth(b) / 380), 1.6));
  BOOL lvOn = _listening && _showLevel;
  CGFloat R = 22 * sc, mh = 8 * sc, mpad = MIN(14 * sc, NSHeight(b) * 0.15);
  CGFloat lo = lvOn ? mpad + mh + 3 * sc : 0;  // bottom of the area above the meter
  CGFloat cx = 16 * sc + R, cy = lo + (NSHeight(b) - lo) / 2;
  if (_listening) {
    double ph = fmod(host_now() - t0, 1.0);  // a ring that expands and fades once a second
    CGFloat rr = R + 16 * sc * ph;
    [[white colorWithAlphaComponent:0.55 * (1 - ph)] set];
    NSBezierPath *ring = [NSBezierPath bezierPathWithOvalInRect:NSMakeRect(cx - rr, cy - rr, 2 * rr, 2 * rr)];
    ring.lineWidth = MAX(1.5, 3 * sc);
    [ring stroke];
    [white set];
    [[NSBezierPath bezierPathWithOvalInRect:NSMakeRect(cx - R, cy - R, 2 * R, 2 * R)] fill];
    NSImage *mic = [NSImage imageWithSystemSymbolName:@"mic.fill" accessibilityDescription:nil];
    mic = [mic imageWithSymbolConfiguration:[NSImageSymbolConfiguration configurationWithPointSize:24 * sc weight:NSFontWeightBold]];
    NSSize ms = mic.size;
    [fill set];
    NSImage *tint = [NSImage imageWithSize:ms flipped:NO drawingHandler:^BOOL(NSRect r) {
      [mic drawInRect:r]; [fill set]; NSRectFillUsingOperation(r, NSCompositingOperationSourceIn); return YES; }];
    [tint drawInRect:NSMakeRect(cx - ms.width / 2, cy - ms.height / 2, ms.width, ms.height)];
  }
  NSString *t = _listening ? @"Listening to you — call is muted" : @"Got it…";
  NSMutableParagraphStyle *ps = [NSMutableParagraphStyle new];
  ps.lineBreakMode = NSLineBreakByWordWrapping;
  CGFloat tx = _listening ? cx + R + 14 * sc : 16 * sc, tw = MAX(40, NSWidth(b) - tx - 12 * sc);
  CGFloat availH = MAX(16, NSHeight(b) - lo - 8 * sc), fsz = _fontSize > 0 ? _fontSize : 16;  // the normal question font size
  NSDictionary *a; NSRect tb;
  for (;; fsz -= 1) {  // shrink to fit (not below a readable 11 pt), then truncate
    a = @{NSFontAttributeName: [NSFont systemFontOfSize:fsz weight:NSFontWeightHeavy], NSForegroundColorAttributeName: white, NSParagraphStyleAttributeName: ps};
    tb = [t boundingRectWithSize:NSMakeSize(tw, 1000) options:NSStringDrawingUsesLineFragmentOrigin attributes:a];
    if (NSHeight(tb) <= availH || fsz <= 11) break;
  }
  CGFloat th = MIN(NSHeight(tb), availH);
  [t drawWithRect:NSMakeRect(tx, lo + (NSHeight(b) - lo) / 2 - th / 2, tw, th) options:NSStringDrawingUsesLineFragmentOrigin | NSStringDrawingTruncatesLastVisibleLine attributes:a];
  if (lvOn) {  // meter: a rounded track along the bottom, the fill follows the mic
    NSRect tr = NSMakeRect(16 * sc, mpad, NSWidth(b) - 32 * sc, mh);
    [[white colorWithAlphaComponent:0.28] set];
    [[NSBezierPath bezierPathWithRoundedRect:tr xRadius:mh / 2 yRadius:mh / 2] fill];
    CGFloat f = MIN(1, sqrt(MAX(0, lvl)) * 1.3);  // peak -> perceptual
    if (f > 0.02) {
      [white set];
      [[NSBezierPath bezierPathWithRoundedRect:NSMakeRect(NSMinX(tr), NSMinY(tr), MAX(mh, NSWidth(tr) * f), mh) xRadius:mh / 2 yRadius:mh / 2] fill];
    }
  }
}
@end

static BOOL pttflag(NSDictionary *cfg, NSString *k) { id v = cfg[k]; return [v respondsToSelector:@selector(boolValue)] ? [v boolValue] : YES; }  // ptt_sounds / ptt_show_level, default on

static NSTextField *small_label(CGFloat size, NSFontWeight w, NSColor *c) {
  NSTextField *t = [NSTextField labelWithString:@""];
  t.font = [NSFont systemFontOfSize:size weight:w];
  t.textColor = c;
  return t;
}

#define COMPACT_SIZE NSMakeSize(380, 84)  // idle / the floor: about one question line plus one answer line
// Sentence mode: one line per sentence, and a new line after a colon or semicolon that introduces a clause, so an
// answer scans at a glance (each line still wraps if long). Never inside "2.5", "e.g." / "U.S." / "Dr.", "3:30" or a URL
// (no space follows the mark there). A colon breaks only when at least three words follow it before the sentence ends.
static NSString *sentence_lines(NSString *body) {
  if (!body.length) return body;
  static NSSet *abbr;
  if (!abbr) abbr = [NSSet setWithArray:@[@"mr", @"mrs", @"ms", @"dr", @"prof", @"st", @"vs", @"etc", @"inc", @"ltd", @"co", @"corp",
                                          @"jr", @"sr", @"approx", @"no", @"fig", @"est", @"dept", @"mt", @"ft", @"vol", @"jan", @"feb",
                                          @"mar", @"apr", @"jun", @"jul", @"aug", @"sep", @"sept", @"oct", @"nov", @"dec"]];
  NSUInteger n = body.length;
  unichar *c = malloc(n * sizeof(unichar));
  [body getCharacters:c range:NSMakeRange(0, n)];
  NSCharacterSet *up = NSCharacterSet.uppercaseLetterCharacterSet, *dig = NSCharacterSet.decimalDigitCharacterSet;
  NSString *closers = @"\"')]}\u201D\u2019", *openers = @"\"'([\u201C\u2018$";
  NSMutableString *out = [NSMutableString stringWithCapacity:n + 16];
  NSUInteger i = 0;
  while (i < n) {
    unichar ch = c[i];
    BOOL end = ch == '.' || ch == '?' || ch == '!' || ch == 0x2026, clause = ch == ':' || ch == ';';
    if (!end && !clause) { [out appendFormat:@"%C", ch]; i++; continue; }
    NSUInteger j = i + 1;
    if (end) while (j < n && (c[j] == '.' || c[j] == '?' || c[j] == '!' || c[j] == 0x2026 || [closers rangeOfString:[NSString stringWithFormat:@"%C", c[j]]].location != NSNotFound)) j++;
    [out appendString:[NSString stringWithCharacters:c + i length:j - i]];
    NSUInteger k = j;
    while (k < n && (c[k] == ' ' || c[k] == '\t')) k++;
    BOOL brk = k > j && k < n && c[k] != '\n';
    if (brk && end) {
      unichar nx = c[k];
      brk = [up characterIsMember:nx] || [dig characterIsMember:nx] || [openers rangeOfString:[NSString stringWithFormat:@"%C", nx]].location != NSNotFound;
      if (brk && ch == '.') {  // the word before the period: an abbreviation or an initial is not a sentence end
        NSUInteger w = i;
        while (w > 0 && c[w - 1] != ' ' && c[w - 1] != '\n' && c[w - 1] != '(') w--;
        NSString *word = [NSString stringWithCharacters:c + w length:i - w];
        NSString *bare = [word stringByTrimmingCharactersInSet:[NSCharacterSet characterSetWithCharactersInString:@"\"'(\u201C\u2018"]];
        if ([bare containsString:@"."] || (bare.length == 1 && [up characterIsMember:[bare characterAtIndex:0]]) ||
            [abbr containsObject:bare.lowercaseString] || [bare containsString:@"/"])
          brk = NO;
      }
    } else if (brk && ch == ':') {  // only when a clause follows: three or more words before the sentence ends
      int words = 0;
      for (NSUInteger q = k; q < n && words < 3; q++) {
        if (c[q] == '.' || c[q] == '?' || c[q] == '!' || c[q] == '\n' || c[q] == ';') { if (q + 1 >= n || c[q + 1] == ' ' || c[q + 1] == '\n') break; }
        if (c[q] != ' ' && (q == k || c[q - 1] == ' ')) words++;
      }
      brk = words >= 3;
    }
    if (brk) [out appendString:@"\n"];
    else [out appendString:[NSString stringWithCharacters:c + j length:k - j]];
    i = k;
  }
  free(c);
  return out;
}

#define OFF_HINT @"Turn on Live Assist (menu) to use this"
#define OFF_HINT_PTT @"Turn on Live Assist to use push-to-ask"
static BOOL offHintPtt;  // the standby hint was raised by the push-to-ask key
static NSString *const PTT_OFF = @"Push-to-ask is off. Select Call Recorder Mic in Meet.";
static NSString *const AX_WARN = @"Bare arrow keys need Accessibility (System Settings › Privacy & Security)";

@implementation Assist {
  NSDictionary *cfg;
  NSString *sockPath;
  AssistConn *conn;
  BOOL connecting;
  double lastTry;
  NSUInteger gen;  // bumps on every arm/disarm: replies from an older connection are dropped
  dispatch_queue_t sockQ;
  NSMutableArray *hotkeys;  // EventHotKeyRef in NSValue
  NSString *hotSpec;
  CFMachPortRef tap;
  CFRunLoopSourceRef tapSrc;
  BOOL pttHeld;
  NSUInteger pttToken, gotToken;
  NSEventModifierFlags pttMods;  // the push-to-ask modifiers: once none is held, the key is surely up
  NSString *tapWarn, *hint, *mode;
  NSInteger pos, total;
  NSDictionary *card;
  NSString *cardId;
  BOOL navBase;            // the engine's first state is the baseline: only later changes flash the hud
  NSUInteger hudToken;
  AssistPanel *panel;
  AssistBG *bg;
  NSTextField *question, *autoDot, *strip, *ask;
  AssistPill *hud;
  NSPanel *hudWin;  // the pill's own borderless window, a child of the panel while shown
  AssistPtt *pttView;
  float pttTestLevel;  // preview only: >0 overrides the mic level
  BOOL engineHints;  // the engine sends its own {"type":"hint"} lines: the local nav flash stays quiet
  NSScrollView *scroll;
  NSTextView *answer;
  CGFloat bulletW;  // bullets: natural width of the longest line (0: not bullets), the block is centered on it
  NSDictionary *ack;    // {"type":"ack","id","title"}: a question being answered; shown over the card until one arrives
  NSUInteger ackToken;  // bumps per ack message: the 12 s watchdog only drops an ack nothing followed up
  AssistDots *dots;
  NSSize baseSize;  // width: the width you last dragged it to (else compact's); height is always fitted to the card
  NSUInteger offToken;  // bumps per "Live Assist is off" hint: only the last one's timer hides the panel
  BOOL fitting;     // a programmatic resize is in flight (its resize notifications must not re-fit)
  NSSize fitSize;   // the size last fitted to (0: none yet)
  NSString *fitId;  // the card that height was fitted for: a streaming card only grows, a new one may shrink
  BOOL fitPending;  // a debounced fit is scheduled
  double fitLast;   // when the last fit ran (host seconds)
  BOOL fitAnimating;  // an animated resize toward fitSize is in flight
  BOOL noDebounce;  // preview/tests: fit synchronously
}

- (instancetype)init {
  if (!(self = [super init])) return nil;
  sockQ = dispatch_queue_create("assist.sock", DISPATCH_QUEUE_SERIAL);
  hotkeys = [NSMutableArray array];
  EventTypeSpec types[] = {{kEventClassKeyboard, kEventHotKeyPressed}, {kEventClassKeyboard, kEventHotKeyReleased}};
  InstallEventHandler(GetApplicationEventTarget(), hotkey_handler, 2, types, (__bridge void *)self, NULL);
  // Failsafe: a missed push-to-ask release must never leave the call hearing silence.
  [NSNotificationCenter.defaultCenter addObserver:self selector:@selector(releasePtt) name:NSApplicationDidResignActiveNotification object:nil];
  return self;
}

// Cosmetic panel settings (config.json), re-read with every cfg update; the defaults are the original look.
- (double)num:(NSString *)k def:(double)d lo:(double)lo hi:(double)hi {
  id v = cfg[k];
  double x = [v respondsToSelector:@selector(doubleValue)] && ![v isKindOfClass:NSString.class] ? [v doubleValue] : d;
  return MIN(hi, MAX(lo, x));
}
- (CGFloat)fs:(CGFloat)size { return round(size * [self num:@"panel_font_scale" def:1 lo:0.5 hi:3]); }
- (void)updateArmed:(BOOL)armed sock:(NSString *)sock cfg:(NSDictionary *)c {
  cfg = c;
  if (panel) panel.alphaValue = [self num:@"panel_opacity" def:1 lo:0.2 hi:1];
  if (!armed || !sock) {
    if (_armed) [self disarm];
    if (_standby) [self syncHotkeys]; else [self unregisterHotkeys];
    return;
  }
  if (_armed && ![sock isEqual:sockPath]) [self disarm];
  if (!_armed) [self armWith:sock];
  [self syncHotkeys];
  [self syncTap];
  // The release event was lost: no push-to-ask modifier is down any more (session state too, which also sees
  // modifiers posted by assistive tools and the e2e harness).
  NSEventModifierFlags held = NSEvent.modifierFlags | (NSEventModifierFlags)CGEventSourceFlagsState(kCGEventSourceStateCombinedSessionState);
  if (pttHeld && !(held & pttMods)) [self pttUp];
  if (!conn && !connecting && host_now() - lastTry > 1) [self connect];
}

- (void)armWith:(NSString *)sock {
  _armed = YES;
  gen++;
  sockPath = sock;
  card = nil; ack = nil; tapWarn = hint = nil;
  mode = @"manual"; _format = [cfg[@"assist_format"] isEqual:@"bullets"] ? @"bullets" : @"sentences";
  pos = total = 0;
  [self buildPanel];
  [self render];
  [panel orderFrontRegardless];
}

- (void)disarm {
  _armed = NO;
  gen++;
  if (pttHeld) { pttHeld = NO; vmic_set_zero(false); }
  [self dropConn];
  connecting = NO;
  [self unregisterHotkeys];
  [self removeTap];
  if (panel.isKeyWindow) [panel makeFirstResponder:nil];
  panel.allowKey = NO;
  hudToken++; hud.hidden = YES; [panel removeChildWindow:hudWin]; [hudWin orderOut:nil];
  [panel orderOut:nil];  // kept, not released: a second window can't claim the "LiveAssistPanel" autosave name
}

- (void)releasePtt {
  if (pttHeld) [self pttUp];
}

// ---- socket
- (void)connect {
  connecting = YES;
  lastTry = host_now();
  NSUInteger g = gen;
  NSString *path = sockPath;
  dispatch_async(sockQ, ^{
    const char *p = path.fileSystemRepresentation;
    struct sockaddr_un sa = {0};
    sa.sun_family = AF_UNIX;
    int fd = strlen(p) < sizeof sa.sun_path ? socket(AF_UNIX, SOCK_STREAM, 0) : -1;
    BOOL ok = fd >= 0;
    if (ok) {
      strlcpy(sa.sun_path, p, sizeof sa.sun_path);
      int one = 1;
      setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof one);
      struct timeval tv = {1, 0};  // a stuck engine never blocks the write queue for long
      setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);
      ok = connect(fd, (struct sockaddr *)&sa, sizeof sa) == 0;
    }
    if (!ok) {
      if (fd >= 0) close(fd);
      dispatch_async(dispatch_get_main_queue(), ^{ if (g == self->gen) self->connecting = NO; });
      return;
    }
    AssistConn *c = [AssistConn new];
    c->fd = fd;
    dispatch_async(dispatch_get_main_queue(), ^{
      if (g != self->gen) { dispatch_async(self->sockQ, ^{ close(c->fd); c->closed = YES; }); return; }
      self->connecting = NO;
      self->conn = c;
      self->navBase = NO;
      self->engineHints = NO;
      [self send:@{@"cmd": @"hello"}];
      [NSThread detachNewThreadWithBlock:^{ [self readLoop:c gen:g]; }];
    });
  });
}

- (void)readLoop:(AssistConn *)c gen:(NSUInteger)g {
  NSMutableData *buf = [NSMutableData data];
  char tmp[8192];
  for (;;) {
    ssize_t n = read(c->fd, tmp, sizeof tmp);
    if (n < 0 && errno == EINTR) continue;
    if (n <= 0) break;
    @autoreleasepool {
      [buf appendBytes:tmp length:(NSUInteger)n];
      const char *b = buf.bytes;
      NSUInteger start = 0;
      for (NSUInteger i = 0; i < buf.length; i++) {
        if (b[i] != '\n') continue;
        NSDictionary *m = D([NSJSONSerialization JSONObjectWithData:[buf subdataWithRange:NSMakeRange(start, i - start)] options:0 error:nil]);
        start = i + 1;
        if (m) dispatch_async(dispatch_get_main_queue(), ^{ if (g == self->gen) [self handle:m]; });
      }
      [buf replaceBytesInRange:NSMakeRange(0, start) withBytes:NULL length:0];
      if (buf.length > (1 << 20)) buf.length = 0;  // no newline in 1 MB: not our protocol, drop it
    }
  }
  dispatch_async(sockQ, ^{ @synchronized(c) { close(c->fd); c->closed = YES; } });
  dispatch_async(dispatch_get_main_queue(), ^{
    if (self->conn != c) return;
    [self dropConn];  // socket lost: releases push-to-ask too
    [self render];
  });
}

- (void)dropConn {
  AssistConn *c = conn;
  conn = nil;
  ack = nil;  // no engine on the other end: nothing can follow up its ack (a restarted one resends its own on hello)
  if (pttHeld) { pttHeld = NO; hint = nil; vmic_set_zero(false); }
  if (c) @synchronized(c) { if (!c->closed) shutdown(c->fd, SHUT_RDWR); }  // the reader sees EOF and closes it
}

- (void)send:(NSDictionary *)msg {
  AssistConn *c = conn;
  if (!c) return;
  NSMutableData *d = [[NSJSONSerialization dataWithJSONObject:msg options:0 error:nil] mutableCopy];
  [d appendBytes:"\n" length:1];
  dispatch_async(sockQ, ^{
    if (c->closed) return;
    const char *p = d.bytes;
    size_t left = d.length;
    while (left) {
      ssize_t w = write(c->fd, p, left);
      if (w < 0 && errno == EINTR) continue;
      if (w <= 0) break;
      p += w; left -= (size_t)w;
    }
  });
}

static NSInteger num(id v, NSInteger d) { return [v respondsToSelector:@selector(integerValue)] ? [v integerValue] : d; }

- (NSString *)navKey { return [NSString stringWithFormat:@"%ld/%ld %@ %@", (long)pos, (long)total, mode, _format]; }

- (void)handle:(NSDictionary *)m {
  NSString *type = S(m[@"type"]);
  NSString *was = [self navKey];
  NSInteger wasTotal = total;
  if ([type isEqual:@"state"]) {
    if (S(m[@"mode"])) mode = m[@"mode"];
    if (S(m[@"format"])) _format = m[@"format"];
    pos = num(m[@"pos"], pos); total = num(m[@"total"], total);
  } else if ([type isEqual:@"card"]) {
    card = m;
    ack = nil;  // any card replaces the thinking state, in place
    pos = num(m[@"pos"], pos); total = num(m[@"total"], total);
  } else if ([type isEqual:@"ack"]) {
    ack = m;
    NSUInteger t = ++ackToken;
    // Watchdog: the engine ends every ack (its answer, "No answer", or ack_clear) and resends a live one every 5 s, so
    // an ack with no follow-up for 12 s means the engine is stuck or gone: drop it rather than pulse forever.
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(12 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
      if (t == self->ackToken && self->ack) { self->ack = nil; [self render]; }
    });
    if (_armed && !panel.visible) [panel orderFrontRegardless];
  } else if ([type isEqual:@"ack_clear"]) {
    if (!ack) return;
    NSString *aid = S(ack[@"id"]), *cid = S(m[@"id"]);
    if (aid && cid && ![aid isEqual:cid]) return;  // a stale clear for an ack already replaced
    ack = nil;  // back to the previous card, or the idle line if there was none
  } else if ([type isEqual:@"hint"]) {
    engineHints = YES;
    if (S(m[@"text"]).length) [self flashText:m[@"text"] seconds:[self num:@"panel_hint_seconds" def:1.5 lo:0.2 hi:30]];
    return;
  } else if ([type isEqual:@"warn"]) {
    if (S(m[@"text"]).length) [self flashText:m[@"text"] seconds:3];  // passing, never a standing strip
  } else if ([type isEqual:@"bye"]) {
    [self dropConn];
  }
  BOOL arrived = [type isEqual:@"card"] && total > wasTotal && pos == total;  // a new card, not navigation
  BOOL changed = ![[self navKey] isEqual:was];
  [self render];
  if (navBase && changed && !arrived && !engineHints) [self flashNav];
  if ([type isEqual:@"state"]) navBase = YES;
}

- (void)wantFormat:(NSString *)fmt {
  if (_armed && conn && ![fmt isEqual:_format]) [self send:@{@"cmd": @"format"}];
}

// ---- hotkeys
- (void)syncHotkeys {
  NSString *ptt = S(cfg[@"assist_ptt_hotkey"]) ?: @"ctrl+opt+space", *askKey = S(cfg[@"assist_ask_hotkey"]) ?: @"ctrl+opt+a";
  NSString *spec = [NSString stringWithFormat:@"%@|%@", ptt, askKey];
  if (hotSpec && [spec isEqual:hotSpec]) return;  // registered (or tried and reported) already
  [self unregisterHotkeys];
  hotSpec = spec;
  UInt32 co = controlKey | optionKey, pc, pm, ac, am;
  if (!parse_hotkey(ptt, &pc, &pm)) { emsg([@"bad assist_ptt_hotkey: " stringByAppendingString:ptt]); pc = kVK_Space; pm = co; }
  if (!parse_hotkey(askKey, &ac, &am)) { emsg([@"bad assist_ask_hotkey: " stringByAppendingString:askKey]); ac = kVK_ANSI_A; am = co; }
  pttMods = (pm & controlKey ? NSEventModifierFlagControl : 0) | (pm & optionKey ? NSEventModifierFlagOption : 0) |
            (pm & cmdKey ? NSEventModifierFlagCommand : 0) | (pm & shiftKey ? NSEventModifierFlagShift : 0);
  UInt32 list[][3] = {{HK_DOWN, kVK_DownArrow, co}, {HK_UP, kVK_UpArrow, co}, {HK_LEFT, kVK_LeftArrow, co}, {HK_RIGHT, kVK_RightArrow, co},
                      {HK_FORMAT, kVK_ANSI_F, co}, {HK_ASK, ac, am}, {HK_PTT, pc, pm}};
  for (int i = 0; i < 7; i++) {
    EventHotKeyRef ref = NULL;
    OSStatus st = RegisterEventHotKey(list[i][1], list[i][2], (EventHotKeyID){'CRas', list[i][0]}, GetApplicationEventTarget(), 0, &ref);
    if (st == noErr && ref) [hotkeys addObject:[NSValue valueWithPointer:ref]];
    else emsg([NSString stringWithFormat:@"live assist hotkey %u is taken (%d)", (unsigned)list[i][0], (int)st]);
  }
}

- (void)unregisterHotkeys {
  for (NSValue *v in hotkeys) UnregisterEventHotKey(v.pointerValue);
  [hotkeys removeAllObjects];
  hotSpec = nil;
}

- (void)hotkey:(UInt32)hid down:(BOOL)down {
  static NSUInteger hkN;
  [self panelLog:@{@"ev": @"hotkey", @"hid": @(hid), @"down": @(down), @"armed": @(_armed), @"n": @(++hkN)}];
  if (!_armed) { if (_standby && down) { offHintPtt = hid == HK_PTT; [self showOffHint]; } return; }
  if (hid == HK_PTT) { down ? [self pttDown] : [self pttUp]; return; }
  if (!down) return;
  if (hid == HK_ASK) { [self focusAsk]; return; }
  NSString *cmd = hid == HK_DOWN ? @"down" : hid == HK_UP ? @"up" : hid == HK_LEFT ? @"left" : hid == HK_RIGHT ? @"right" : hid == HK_FORMAT ? @"format" : nil;
  if (cmd) [self send:@{@"cmd": cmd}];
}

// A hotkey while live assist is off: the panel appears just long enough to say how to turn it on, even if hidden.
- (void)showOffHint {
  [self buildPanel];
  card = nil; ack = nil; hint = nil; tapWarn = nil;
  [self render];
  [panel orderFrontRegardless];
  NSUInteger t = ++offToken;
  dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(3 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
    if (t == self->offToken && !self->_armed) [self->panel orderOut:nil];
  });
}

// Menu: Reset Panel Size & Position. Forgets the dragged width and where it sat; back to the compact top right.
- (void)resetPanel {
  NSUserDefaults *ud = NSUserDefaults.standardUserDefaults;
  for (NSString *k in @[@"LiveAssistPanelBase", @"LiveAssistPanelSize"]) [ud removeObjectForKey:k];
  baseSize = COMPACT_SIZE;
  if (!panel) { [ud removeObjectForKey:@"NSWindow Frame LiveAssistPanel"]; return; }
  NSRect s = (panel.screen ?: NSScreen.mainScreen).visibleFrame;
  fitSize = NSZeroSize;
  fitId = nil;
  fitting = YES;
  [panel setFrame:NSMakeRect(NSMaxX(s) - baseSize.width - 16, NSMaxY(s) - 8 - baseSize.height, baseSize.width, baseSize.height) display:YES];
  fitting = NO;
  [self layout];
  [panel saveFrameUsingName:@"LiveAssistPanel"];
}

// Push-to-ask works only through Call Recorder Mic (it mutes your words to the call while you ask). Without it as the
// call app's input the press does nothing but say so, briefly.
- (void)pttDown {
  if (pttHeld) return;
  if (vmic_status() != 2) { [self flashText:PTT_OFF seconds:3]; return; }
  pttHeld = YES;
  pttToken++;
  vmic_set_zero(true);
  [self send:@{@"cmd": @"ptt_down"}];
  hint = @"Listening to you, not the call";
  if (pttflag(cfg, @"ptt_sounds")) [[NSSound soundNamed:@"Tink"] play];  // local output only; the call hears the silent virtual mic
  [self buildPanel];
  [panel orderFrontRegardless];  // even if it was hidden
  [self render];
  if (_onPtt) _onPtt(YES);
}

- (BOOL)pttActive { return pttHeld; }

// Show the PTT slab (listening: red; else the "Got it…" blue one). nil hides it.
- (void)showPtt:(BOOL)listening {
  if (!pttView) {
    pttView = [[AssistPtt alloc] initWithFrame:bg.bounds];
    pttView.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
    pttView.hidden = YES;
    __weak Assist *w = self;
    pttView.levelProvider = ^float{ Assist *s = w; return s ? (s->pttTestLevel > 0 ? s->pttTestLevel : vmic_input_level()) : 0; };
    [bg addSubview:pttView positioned:NSWindowAbove relativeTo:nil];
  }
  pttView.frame = bg.bounds;
  pttView.listening = listening;
  pttView.showLevel = pttflag(cfg, @"ptt_show_level");
  pttView.fontSize = [self fs:16];
  pttView.hidden = NO;
  pttView.needsDisplay = YES;
  [self fit];  // the slab takes the panel's current base size, never a card's enlarged one
}

- (void)pttUp {
  if (!pttHeld) return;
  pttHeld = NO;
  vmic_set_zero(false);
  [self send:@{@"cmd": @"ptt_up"}];
  hint = nil;
  pttToken++;
  if (pttflag(cfg, @"ptt_sounds")) [[NSSound soundNamed:@"Pop"] play];
  [self showPtt:NO];  // "Got it…" at once, then the normal card
  if (_onPtt) _onPtt(NO);
  [self render];
  NSUInteger tk = ++gotToken;
  dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.9 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
    if (tk == self->gotToken && !self->pttHeld) { self->pttView.hidden = YES; [self fit]; }
  });
}

// ---- bare-arrow event tap (Accessibility)
- (void)syncTap {
  id v = cfg[@"assist_bare_arrows"];
  BOOL want = _armed && [v respondsToSelector:@selector(boolValue)] && [v boolValue];
  NSString *was = tapWarn;
  if (!want) { [self removeTap]; tapWarn = nil; }
  else if (!tap) {
    if (ax_trusted())
      tap = CGEventTapCreate(kCGSessionEventTap, kCGHeadInsertEventTap, kCGEventTapOptionDefault,
                             CGEventMaskBit(kCGEventKeyDown) | CGEventMaskBit(kCGEventKeyUp), arrow_tap, (__bridge void *)self);
    if (tap) {
      tapSrc = CFMachPortCreateRunLoopSource(NULL, tap, 0);
      CFRunLoopAddSource(CFRunLoopGetMain(), tapSrc, kCFRunLoopCommonModes);
      CGEventTapEnable(tap, true);
    }
    tapWarn = tap ? nil : AX_WARN;
  }
  if (was != tapWarn) [self render];
}

- (void)removeTap {
  if (tap) CGEventTapEnable(tap, false);
  if (tapSrc) { CFRunLoopRemoveSource(CFRunLoopGetMain(), tapSrc, kCFRunLoopCommonModes); CFRelease(tapSrc); tapSrc = NULL; }
  if (tap) { CFMachPortInvalidate(tap); CFRelease(tap); tap = NULL; }
}

- (void)tapDisabled { if (tap && _armed) CGEventTapEnable(tap, true); }

// ---- ask box
- (BOOL)askFocused { return panel.isKeyWindow; }

- (void)focusAsk {
  ask.hidden = NO;
  [self layout];
  panel.allowKey = YES;
  [panel makeKeyAndOrderFront:nil];  // a non-activating panel: the call app stays the active app
  [panel makeFirstResponder:ask];
}

- (void)endAsk {
  [panel makeFirstResponder:nil];
  panel.allowKey = NO;
  ask.hidden = YES;
  [self layout];
  if (panel.isKeyWindow) { [panel orderOut:nil]; if (_armed) [panel orderFrontRegardless]; }  // hand the keyboard back
  NSRunningApplication *front = NSWorkspace.sharedWorkspace.frontmostApplication;
  if (front && front.processIdentifier != getpid()) [front activateWithOptions:0];
}

- (BOOL)control:(NSControl *)c textView:(NSTextView *)tv doCommandBySelector:(SEL)sel {
  if (sel == @selector(insertNewline:)) {
    NSString *q = [ask.stringValue stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
    if (q.length) { [self send:@{@"cmd": @"ask", @"text": q}]; ask.stringValue = @""; }
    [self endAsk];
    return YES;
  }
  if (sel == @selector(cancelOperation:)) { [self endAsk]; return YES; }
  return NO;
}

// ---- panel
// Question on a tinted band, divider, then the answer (scrolls when long), all centered. No chrome: an AUTO dot
// is the only marker; position, mode and format flash briefly when they change. A TERM card's term is a big heading.
// The size follows the card (see fit), never below the size you last dragged it to.
- (void)buildPanel {
  if (panel) return;
  NSRect r = NSMakeRect(0, 0, 380, 170);
  panel = [[AssistPanel alloc] initWithContentRect:r styleMask:NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel | NSWindowStyleMaskResizable
                                           backing:NSBackingStoreBuffered defer:NO];
  panel.level = NSFloatingWindowLevel;
  panel.floatingPanel = YES;
  panel.hidesOnDeactivate = NO;
  panel.releasedWhenClosed = NO;
  panel.becomesKeyOnlyIfNeeded = YES;
  panel.sharingType = NSWindowSharingNone;  // never in a screen share or recording
  panel.collectionBehavior = NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorFullScreenAuxiliary | NSWindowCollectionBehaviorIgnoresCycle;
  panel.movableByWindowBackground = YES;
  panel.opaque = NO;
  panel.backgroundColor = NSColor.clearColor;
  panel.hasShadow = YES;
  panel.alphaValue = [self num:@"panel_opacity" def:1 lo:0.2 hi:1];
  panel.minSize = NSMakeSize(300, 72);
  bg = [[AssistBG alloc] initWithFrame:r];
  panel.contentView = bg;

  question = [NSTextField wrappingLabelWithString:@""];
  question.selectable = NO;
  question.font = [NSFont systemFontOfSize:16 weight:NSFontWeightBold];
  question.textColor = question_color();
  question.alignment = NSTextAlignmentCenter;
  question.maximumNumberOfLines = 3;
  question.cell.truncatesLastVisibleLine = YES;
  autoDot = small_label(9, NSFontWeightRegular, NSColor.systemRedColor);
  autoDot.stringValue = @"●";
  autoDot.toolTip = @"AUTO is on";

  answer = [[NSTextView alloc] initWithFrame:r];
  answer.editable = NO;
  answer.selectable = NO;
  answer.drawsBackground = NO;
  answer.textContainerInset = NSMakeSize(0, 2);
  answer.textContainer.lineFragmentPadding = 0;
  answer.textContainer.widthTracksTextView = YES;
  answer.verticallyResizable = YES;
  answer.horizontallyResizable = NO;
  answer.autoresizingMask = NSViewWidthSizable;
  answer.maxSize = NSMakeSize(CGFLOAT_MAX, CGFLOAT_MAX);
  scroll = [[NSScrollView alloc] initWithFrame:r];
  scroll.drawsBackground = NO;
  scroll.borderType = NSNoBorder;
  scroll.hasVerticalScroller = YES;
  scroll.autohidesScrollers = YES;
  scroll.scrollerStyle = NSScrollerStyleOverlay;
  scroll.documentView = answer;

  strip = [NSTextField wrappingLabelWithString:@""];
  strip.selectable = NO;
  strip.drawsBackground = YES;
  strip.wantsLayer = YES;
  strip.layer.cornerRadius = 4;
  strip.layer.masksToBounds = YES;
  ask = [NSTextField textFieldWithString:@""];
  ask.placeholderString = @"Ask… (Return sends, Esc goes back)";
  ask.font = [NSFont systemFontOfSize:12];
  ask.bezelStyle = NSTextFieldRoundedBezel;
  ask.delegate = self;
  ask.hidden = YES;
  hud = [[AssistPill alloc] initWithFrame:NSZeroRect];
  hud.wantsLayer = YES;
  hud.shadow = [NSShadow new];
  hud.layer.shadowOpacity = 0.25;
  hud.layer.shadowRadius = 4;
  hud.layer.shadowOffset = CGSizeMake(0, -1);
  hud.hidden = YES;
  hudWin = [[NSPanel alloc] initWithContentRect:NSMakeRect(0, 0, 10, 10) styleMask:NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel
                                        backing:NSBackingStoreBuffered defer:YES];
  hudWin.opaque = NO;
  hudWin.backgroundColor = NSColor.clearColor;
  hudWin.hasShadow = NO;
  hudWin.ignoresMouseEvents = YES;
  hudWin.releasedWhenClosed = NO;
  hudWin.level = panel.level;
  hudWin.sharingType = panel.sharingType;
  hudWin.collectionBehavior = panel.collectionBehavior;
  hudWin.contentView.wantsLayer = YES;
  [hudWin.contentView addSubview:hud];
  dots = [[AssistDots alloc] initWithFrame:NSZeroRect];
  dots.hidden = YES;
  for (NSView *x in @[question, autoDot, scroll, dots, strip, ask]) [bg addSubview:x];
  [NSNotificationCenter.defaultCenter addObserver:self selector:@selector(layout) name:NSWindowDidResizeNotification object:panel];
  [NSNotificationCenter.defaultCenter addObserver:self selector:@selector(panelResignedKey) name:NSWindowDidResignKeyNotification object:panel];
  [NSNotificationCenter.defaultCenter addObserver:self selector:@selector(userResized) name:NSWindowDidEndLiveResizeNotification object:panel];
  // First run: top right, under the menu bar, at the compact size. Then wherever you left it (the autosaved frame
  // keeps the position), at your base size: the one you last dragged it to (LiveAssistPanelBase; the older
  // LiveAssistPanelSize was also only ever written by your drags, so it carries over). Auto-growth is never saved as yours.
  NSRect s = NSScreen.mainScreen.visibleFrame;
  BOOL restored = [panel setFrameUsingName:@"LiveAssistPanel"];
  if (!restored) [panel setFrameTopLeftPoint:NSMakePoint(NSMaxX(s) - 380 - 16, NSMaxY(s) - 8)];
  NSUserDefaults *ud = NSUserDefaults.standardUserDefaults;
  NSString *saved = [ud stringForKey:@"LiveAssistPanelBase"] ?: [ud stringForKey:@"LiveAssistPanelSize"];
  baseSize = saved ? NSSizeFromString(saved) : COMPACT_SIZE;
  baseSize.width = MAX(panel.minSize.width, baseSize.width);
  baseSize.height = COMPACT_SIZE.height;
  NSRect f = panel.frame;
  [panel setFrame:NSMakeRect(NSMinX(f), NSMaxY(f) - baseSize.height, baseSize.width, baseSize.height) display:NO];
  [panel setFrameAutosaveName:@"LiveAssistPanel"];
}

// You dragged an edge (only a live resize ends here; fitting the card never does): that width is your preferred one.
// The height is never kept: it always refits to the card.
- (void)userResized {
  baseSize = panel.frame.size;
  [NSUserDefaults.standardUserDefaults setObject:NSStringFromSize(baseSize) forKey:@"LiveAssistPanelBase"];
  fitSize = NSZeroSize;
  [self layout];
}

// Fits the panel to what it shows. WIDTH: your last dragged width is the preferred one; a card that would be tall
// there widens the panel (centered, kept on screen) just enough, up to 45% of the screen, and a short one returns to
// it. HEIGHT: always the card's own, from the compact minimum up to 70% of the screen, then the answer scrolls; a
// stale tall height is never kept. Growing snaps, so streamed words land below a still question; shrinking eases.
// A streaming card never shrinks the panel (no bounce as the "…" comes and goes); a new card or a finished one may.
// Debounced: at most one resize per ~150 ms (the first runs at once), so a streaming answer, or a placeholder replaced
// by the real question and then its card, resizes once and smoothly instead of twitching on every word.
- (void)fit {
  if (fitting || panel.inLiveResize) return;
  if (noDebounce) { [self fitNow]; return; }
  // A new card fits at once (no debounce), so its text never draws clipped in the old, smaller frame. The debounce
  // still paces a streaming card's own growth.
  if (![[self fitCardId] isEqual:fitId ?: @""]) { [self fitNow]; return; }
  if (fitPending) return;
  double wait = [self num:@"panel_resize_debounce_ms" def:150 lo:0 hi:5000] / 1000 - (host_now() - fitLast);
  if (wait <= 0) { [self fitNow]; return; }
  fitPending = YES;
  dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(wait * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
    self->fitPending = NO;
    [self fitNow];
  });
}
- (NSString *)fitCardId {
  NSDictionary *c = ack ? nil : card;
  return ack ? [@"ack:" stringByAppendingString:S(ack[@"id"]) ?: @""] : S(c[@"id"]) ?: @"";
}
- (BOOL)waitingQuestion { return ack && [S(ack[@"state"]) isEqual:@"waiting_question"] && !S(ack[@"title"]).length; }
- (void)fitNow {
  if (fitting || panel.inLiveResize) return;
  fitLast = host_now();
  NSRect f = panel.frame;
  NSRect vis = (panel.screen ?: NSScreen.mainScreen).visibleFrame;
  CGFloat room = NSMaxY(f) - NSMinY(vis);  // below the top edge, on screen
  CGFloat minH = [self num:@"panel_min_height" def:COMPACT_SIZE.height lo:40 hi:2000];
  CGFloat maxH = MAX(minH, MIN(floor(NSHeight(vis) * [self num:@"panel_max_height_fraction" def:0.7 lo:0.2 hi:1]), room));
  CGFloat maxW = MAX(baseSize.width, MIN(floor(NSWidth(vis) * [self num:@"panel_max_width_fraction" def:0.45 lo:0.2 hi:1]), NSWidth(vis)));
  CGFloat comfy = MIN(maxH, MAX(minH, floor(NSHeight(vis) * 0.3)));  // taller than this at your width: widen first
  CGFloat w = baseSize.width, need = [self needForWidth:w];
  if (need > comfy + 0.5 && maxW > w + 0.5) {
    CGFloat atMax = [self needForWidth:maxW];
    if (atMax > comfy + 0.5) { w = maxW; need = atMax; }
    else {  // the narrowest width at which it fits comfortably
      CGFloat lo = w, hi = maxW;
      while (hi - lo > 4) { CGFloat mid = floor((lo + hi) / 2); if ([self needForWidth:mid] <= comfy + 0.5) hi = mid; else lo = mid; }
      w = ceil(hi);
      need = [self needForWidth:w];
    }
  }
  CGFloat h = ceil(MIN(maxH, MAX(minH, need)));
  w = ceil(w);
  // Waiting for the end of the question: a fixed compact placeholder at your width, whatever came before.
  if (self.waitingQuestion) { w = ceil(baseSize.width); h = ceil(MIN(maxH, MAX(minH, [self needForWidth:w]))); }
  BOOL pttShown = pttView && !pttView.hidden;
  if (pttShown) { w = ceil(baseSize.width); h = ceil(MAX(minH, baseSize.height)); }  // push-to-ask card: the base size, not the card's
  NSDictionary *c = ack ? nil : card;
  BOOL streaming = !pttShown && [c[@"streaming"] respondsToSelector:@selector(boolValue)] && [c[@"streaming"] boolValue];
  NSString *cid = [self fitCardId];
  if (streaming && [cid isEqual:fitId ?: @""]) {  // streaming: stable; grow only when needed, a line ahead
    if (h > NSHeight(f) + 0.5) h = MIN(maxH, h + 24);
    h = MAX(h, NSHeight(f)); w = MAX(w, NSWidth(f));
  }
  fitId = cid;
  BOOL same = fabs(h - NSHeight(f)) < 0.5 && fabs(w - NSWidth(f)) < 0.5;
  if (same) { fitSize = NSMakeSize(w, h); return; }
  BOOL shrink = h <= NSHeight(f) + 0.5 && w <= NSWidth(f) + 0.5;
  if (fitAnimating && fabs(h - fitSize.height) < 0.5 && fabs(w - fitSize.width) < 0.5) return;  // already easing there
  fitSize = NSMakeSize(w, h);
  CGFloat x = round(NSMidX(f) - w / 2);
  x = MAX(NSMinX(vis), MIN(x, NSMaxX(vis) - w));
  NSRect to = NSMakeRect(x, NSMaxY(f) - h, w, h);
  fitting = YES;
  // Growing snaps in the same pass as the new text (an eased grow would show the text clipped for a frame or two);
  // shrinking eases (top edge fixed).
  if (panel.visible && !noDebounce && shrink) {
    fitAnimating = YES;
    [NSAnimationContext runAnimationGroup:^(NSAnimationContext *ctx) {
      ctx.duration = 0.16;
      ctx.timingFunction = [CAMediaTimingFunction functionWithName:kCAMediaTimingFunctionEaseOut];
      [self->panel.animator setFrame:to display:YES];
    } completionHandler:^{ self->fitAnimating = NO; [self layout]; }];
  } else {
    if (fitAnimating) [NSAnimationContext runAnimationGroup:^(NSAnimationContext *ctx) {  // supersede an easing shrink
      ctx.duration = 0;
      [self->panel.animator setFrame:to display:NO];
    }];
    [panel setFrame:to display:YES];
  }
  fitting = NO;
  [self layout];
}

// The question band's height at panel width W (0: no band), and the qw/line it was measured with.
- (CGFloat)bandHeightForWidth:(CGFloat)W qw:(CGFloat *)qwOut qh:(CGFloat *)qhOut {
  const CGFloat pad = 12, bandPad = 10;
  NSFont *qf = question.font;
  CGFloat line = ceil(qf.ascender - qf.descender + qf.leading);
  [autoDot sizeToFit];
  CGFloat dw = NSWidth(autoDot.frame);
  if (question.hidden && autoDot.hidden) return 0;
  CGFloat side = pad + dw + 6, qw = MAX(40, W - 2 * side), qh = line;
  if (!question.hidden) {
    NSInteger lines = MAX(1, question.maximumNumberOfLines);
    qh = MIN(lines * line, MAX(line, ceil([question.cell cellSizeForBounds:NSMakeRect(0, 0, qw, CGFLOAT_MAX)].height)));
  }
  if (qwOut) *qwOut = qw;
  if (qhOut) *qhOut = qh;
  return qh + 2 * bandPad;
}

// The panel height that shows everything at panel width W without scrolling (mirrors -layout).
- (CGFloat)needForWidth:(CGFloat)W {
  const CGFloat pad = 12;
  CGFloat y = 8;
  if (!ask.hidden) y += 22 + 6;
  if (!strip.hidden) y += ceil([strip sizeThatFits:NSMakeSize(W - 2 * pad, CGFLOAT_MAX)].height) + 2 + 6;
  CGFloat bandH = [self bandHeightForWidth:W qw:NULL qh:NULL];
  CGFloat ah;
  if (!dots.hidden) ah = 28;
  else {
    CGFloat aw = W - 2 * pad, tw = bulletW > 0 ? MIN(aw, aw - 2 * floor(MAX(0, aw - ceil(bulletW)) / 2)) : aw;
    NSRect r = [answer.textStorage boundingRectWithSize:NSMakeSize(MAX(1, tw), CGFLOAT_MAX)
                                                options:NSStringDrawingUsesLineFragmentOrigin | NSStringDrawingUsesFontLeading];
    ah = ceil(NSHeight(r)) + 4 + 2;
  }
  return y + ah + (bandH > 0 ? bandH + 1 + 8 : 10) + 2;
}

// Clicking back into the call app: the panel may not take the keyboard again until the next ⌃⌥A.
- (void)panelResignedKey {
  panel.allowKey = NO;
  if (!ask.hidden) { ask.hidden = YES; [self layout]; }
}

- (void)layout {
  if (!panel) return;
  NSRect b = bg.bounds;
  const CGFloat pad = 12, W = NSWidth(b), H = NSHeight(b);
  CGFloat y = 8;
  // The hint pill sits just outside the card, centered (below it, or above it near the bottom of the screen): it never
  // covers the card's text and takes no room in it, so it never resizes the panel.
  if (!hud.hidden) {
    NSSize ps = hud.fittingSize;
    const CGFloat m = 6, gap = 4;  // m: room for the pill's shadow
    CGFloat hw = MIN(W - 2 * pad, ps.width);
    NSRect f = panel.frame, vis = (panel.screen ?: NSScreen.mainScreen).visibleFrame;
    CGFloat ww = hw + 2 * m, wh = ps.height + 2 * m, wy = NSMinY(f) - gap - wh + m;
    if (wy < NSMinY(vis)) wy = NSMaxY(f) + gap - m;
    [hudWin setFrame:NSMakeRect(round(NSMidX(f) - ww / 2), wy, ww, wh) display:NO];
    hud.frame = NSMakeRect(m, m, hw, ps.height);
    hud.needsDisplay = YES;
  }
  if (!ask.hidden) {
    ask.frame = NSMakeRect(pad, y, W - 2 * pad, 22);
    y += 22 + 6;
  }
  if (!strip.hidden) {
    CGFloat sh = ceil([strip sizeThatFits:NSMakeSize(W - 2 * pad, CGFLOAT_MAX)].height) + 2;
    strip.frame = NSMakeRect(pad, y, W - 2 * pad, sh);
    y += sh + 6;
  }
  // The band: the question centered, the AUTO dot top right. The question keeps the same margin on both sides
  // whether or not the dot shows, so it stays truly centered.
  NSFont *qf = question.font;
  const CGFloat bandPad = 10, line = ceil(qf.ascender - qf.descender + qf.leading);
  [autoDot sizeToFit];
  CGFloat dw = NSWidth(autoDot.frame);
  autoDot.frame = NSMakeRect(W - pad - dw, H - bandPad - line / 2 - NSHeight(autoDot.frame) / 2, dw, NSHeight(autoDot.frame));
  CGFloat qw = 0, qh = 0, bandH = [self bandHeightForWidth:W qw:&qw qh:&qh];
  BOOL band = bandH > 0;
  if (band && !question.hidden) {
    question.frame = NSMakeRect(pad + dw + 6, H - bandPad - qh, qw, qh);
    question.preferredMaxLayoutWidth = qw;
  }
  if (bg.bandH != bandH) { bg.bandH = bandH; bg.needsDisplay = YES; }
  CGFloat top = band ? H - bandH - 1 - 8 : H - 10;
  scroll.frame = NSMakeRect(pad, y, W - 2 * pad, MAX(0, top - y));
  // Bullets: a block as wide as its longest line (at most the panel), centered, bullets left-aligned inside it.
  CGFloat aw = NSWidth(scroll.contentView.bounds);
  answer.textContainerInset = NSMakeSize(bulletW > 0 ? floor(MAX(0, aw - ceil(bulletW)) / 2) : 0, 2);
  answer.frame = NSMakeRect(0, 0, aw, NSHeight(answer.frame));
  [answer sizeToFit];
  [answer.layoutManager ensureLayoutForTextContainer:answer.textContainer];
  if (!dots.hidden) {  // where the answer's first line will land, so the card replaces the dots without a jump
    const CGFloat dh = 28;
    dots.frame = NSMakeRect(pad, MAX(y, top - dh), W - 2 * pad, dh);
  }
  [panel invalidateShadow];
  [self fit];
}

// Position, mode and format: shown for about a second when they change, then faded out.
- (void)flashNav {
  NSMutableArray *parts = [NSMutableArray array];
  if (total > 0) [parts addObject:[NSString stringWithFormat:@"%ld/%ld", (long)pos, (long)total]];
  [parts addObject:[mode isEqual:@"auto"] ? @"AUTO" : @"Manual"];
  [parts addObject:[_format isEqual:@"bullets"] ? @"Bullets" : @"Sentences"];
  [self flashText:[parts componentsJoinedByString:@"  ·  "] seconds:[self num:@"panel_hint_seconds" def:1.5 lo:0.2 hi:30]];
}

// The hint pill: one short line over the top of the card, shown for a moment, then faded out.
- (void)flashText:(NSString *)text seconds:(double)secs {
  if (!panel) return;
  [self panelLog:@{@"ev": @"flash", @"text": text ?: @""}];
  hud.text = text;
  NSUInteger t = ++hudToken;
  hud.hidden = NO;
  hud.alphaValue = 1;
  [self layout];
  if (panel.visible && hudWin.parentWindow != panel) [panel addChildWindow:hudWin ordered:NSWindowAbove];
  if (panel.visible) [hudWin orderFrontRegardless];
  dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(secs * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
    if (t != self->hudToken) return;
    [NSAnimationContext runAnimationGroup:^(NSAnimationContext *ctx) {
      ctx.duration = 0.35;
      self->hud.animator.alphaValue = 0;
    } completionHandler:^{
      if (t != self->hudToken) return;
      self->hud.hidden = YES;
      [self->panel removeChildWindow:self->hudWin];
      [self->hudWin orderOut:nil];
    }];
  });
}

- (void)render {
  if (!panel) return;
  // Thinking: the question on the band (no band at all when it is still empty) and the pulsing dots below it, until
  // the answer card replaces them in the same spot.
  NSDictionary *c = ack ? nil : card;
  NSString *title = ack ? S(ack[@"title"]) : S(c[@"title"]), *body = S(c[@"text"]);
  BOOL term = [S(c[@"kind"]) isEqual:@"TERM"];  // the term itself is the heading, bigger than any question
  // Waiting for the other side to finish the question (↓ pressed mid-sentence): a calm placeholder over the dots, at
  // a fixed compact size; the real question, then its card, replace it in place.
  BOOL waiting = self.waitingQuestion;
  if (waiting) title = @"Waiting for the end of the question…";
  question.hidden = !title.length;
  question.stringValue = title ?: @"";
  question.font = waiting ? [NSFont systemFontOfSize:[self fs:14] weight:NSFontWeightRegular] : [NSFont systemFontOfSize:[self fs:term ? 22 : 16] weight:NSFontWeightBold];
  question.textColor = waiting ? NSColor.secondaryLabelColor : question_color();
  question.maximumNumberOfLines = waiting ? 1 : term ? 2 : 3;
  autoDot.hidden = ![mode isEqual:@"auto"] || (ack && !title.length);
  dots.hidden = !ack;

  // Bullets: one per line ("a • b" and "- a - b" from the model both arrive inline sometimes).
  BOOL bulleted = body && [body rangeOfString:@"^\\s*(•|- )|\\n\\s*- |\\s•\\s" options:NSRegularExpressionSearch].location != NSNotFound;
  if (bulleted) {
    body = [body stringByReplacingOccurrencesOfString:@"\\s*•\\s*" withString:@"\n• " options:NSRegularExpressionSearch range:NSMakeRange(0, body.length)];
    body = [body stringByReplacingOccurrencesOfString:@"(^|\\n)\\s*- " withString:@"$1• " options:NSRegularExpressionSearch range:NSMakeRange(0, body.length)];
    body = [body stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
  } else if (body) {
    if (![cfg[@"panel_line_breaks"] isEqual:@NO]) body = sentence_lines(body);  // answers and definitions: a line per sentence / clause (the panel height follows)
  }
  BOOL streaming = [c[@"streaming"] respondsToSelector:@selector(boolValue)] && [c[@"streaming"] boolValue];
  // The answer is the thing to read at a glance: bigger than the question, regular weight, near-black in light mode.
  NSFont *af = [NSFont systemFontOfSize:[self fs:bulleted ? 18 : 19]];
  NSMutableParagraphStyle *ps = [NSMutableParagraphStyle new];
  ps.lineSpacing = 2;
  ps.paragraphSpacing = bulleted ? 3 : 0;
  ps.alignment = bulleted ? NSTextAlignmentLeft : NSTextAlignmentCenter;
  bulletW = 0;
  if (bulleted) {
    NSDictionary *fa = @{NSFontAttributeName: af};
    ps.headIndent = ceil([@"• " sizeWithAttributes:fa].width);
    for (NSString *l in [body componentsSeparatedByString:@"\n"]) bulletW = MAX(bulletW, [l sizeWithAttributes:fa].width + 1);
    if (streaming) bulletW += [@" …" sizeWithAttributes:fa].width;
  }
  NSMutableAttributedString *s = [NSMutableAttributedString new];
  if (ack) {
    // empty: the dots show in the answer's place
  } else if (!card) {
    [s appendAttributedString:[[NSAttributedString alloc] initWithString:
      (!_armed ? (offHintPtt ? OFF_HINT_PTT : OFF_HINT) : conn ? @"Listening. ⌃⌥↓ answers the last question, ⌃⌥↑ turns AUTO on, hold ⌃⌥Space to ask out loud."
            : @"Connecting to live assist…") attributes:@{NSFontAttributeName: [NSFont systemFontOfSize:13], NSForegroundColorAttributeName: NSColor.secondaryLabelColor, NSParagraphStyleAttributeName: ps}]];
  } else {
    if (body) [s appendAttributedString:[[NSAttributedString alloc] initWithString:body attributes:@{NSFontAttributeName: af, NSForegroundColorAttributeName: answer_color(), NSParagraphStyleAttributeName: ps}]];
    if (streaming) [s appendAttributedString:[[NSAttributedString alloc] initWithString:body ? @" …" : @"…"
                                                                           attributes:@{NSFontAttributeName: af, NSForegroundColorAttributeName: NSColor.tertiaryLabelColor, NSParagraphStyleAttributeName: ps}]];
  }
  [answer.textStorage setAttributedString:s];

  // The strip, kept small: the push-to-ask hint (blue) while you hold the key, or a setup warning (orange).
  NSMutableArray *warns = [NSMutableArray array];
  if (tapWarn.length) [warns addObject:tapWarn];
  NSMutableAttributedString *st = [NSMutableAttributedString new];
  NSFont *sf = [NSFont systemFontOfSize:[self fs:10] weight:NSFontWeightSemibold];
  if (hint) [st appendAttributedString:[[NSAttributedString alloc] initWithString:hint attributes:@{NSFontAttributeName: sf, NSForegroundColorAttributeName: hint_fg()}]];
  if (warns.count) {
    NSString *w = [warns componentsJoinedByString:@" · "];
    if (hint) w = [@"\n" stringByAppendingString:w];
    [st appendAttributedString:[[NSAttributedString alloc] initWithString:w attributes:@{NSFontAttributeName: sf, NSForegroundColorAttributeName: warn_fg()}]];
  }
  strip.hidden = !st.length;
  strip.attributedStringValue = st;
  strip.backgroundColor = warns.count ? warn_bg() : hint_bg();
  [self layout];
  if (pttHeld) [self showPtt:YES];
  else if (pttView && !pttView.hidden && pttView.listening) { pttView.hidden = YES; [self fit]; }  // released by a failsafe path

  // A new card starts at the top; a streaming one follows its newest words.
  NSString *cid = S(c[@"id"]) ?: @"";
  if (streaming) [answer scrollRangeToVisible:NSMakeRange(answer.string.length, 0)];
  else if (![cid isEqual:cardId ?: @""]) [answer scrollPoint:NSZeroPoint];
  cardId = cid;
  [self panelLog:@{@"ev": @"render", @"armed": @(_armed), @"mode": mode ?: @"", @"pos": @(pos), @"total": @(total),
                   @"ack": @(ack != nil), @"id": cid, @"format": _format ?: @"", @"kind": S(c[@"kind"]) ?: @"", @"title": title ?: @"",
                   @"text": body ?: @"", @"streaming": @(streaming), @"hint": hint ?: @""}];
}

// Debug/test only: with config "assist_panel_log" (true, or a file path) every distinct rendered state and hud flash is
// appended as a JSON line (default ~/.cache/call-recorder/panel.jsonl). The panel is excluded from screen capture, so
// this is how tests/e2e sees what was on screen.
- (void)panelLog:(NSDictionary *)rec {
  id flag = cfg[@"assist_panel_log"];
  if (!flag || ([flag respondsToSelector:@selector(boolValue)] && ![flag boolValue] && !S(flag))) return;
  static NSString *last;
  NSMutableDictionary *r = [rec mutableCopy];
  NSData *key = [NSJSONSerialization dataWithJSONObject:r options:NSJSONWritingSortedKeys error:nil];
  NSString *ks = key ? [[NSString alloc] initWithData:key encoding:NSUTF8StringEncoding] : @"";
  if ([ks isEqual:last]) return;
  last = ks;
  r[@"t"] = @([[NSDate date] timeIntervalSince1970]);
  NSString *path = S(flag).length ? [S(flag) stringByExpandingTildeInPath] : [@"~/.cache/call-recorder/panel.jsonl" stringByExpandingTildeInPath];
  NSData *d = [NSJSONSerialization dataWithJSONObject:r options:0 error:nil];
  if (!d) return;
  NSFileHandle *fh = [NSFileHandle fileHandleForWritingAtPath:path];
  if (!fh) { [[NSFileManager defaultManager] createFileAtPath:path contents:nil attributes:nil]; fh = [NSFileHandle fileHandleForWritingAtPath:path]; }
  [fh seekToEndOfFile];
  [fh writeData:d];
  [fh writeData:[@"\n" dataUsingEncoding:NSUTF8StringEncoding]];
  [fh closeFile];
}
@end

#include "app_window.h"

@implementation Bar {
  NSStatusItem *item;
  NSDictionary *cfg, *state;
  NSMutableSet *dismissed;
  NSPanel *panel;
  NSString *panelKind;
  NSTimer *panelTimer;
  NSString *endedSeen;  // last state.ended id we asked about (the callrec watcher auto-stopped that call)
  NSNumber *readySeen;  // last state.last.ready we showed a "Transcript ready" card for
  NSImage *icon, *recIcon;
  NSTextField *cardLabel;   // the card's text
  NSComboBox *companyBox;   // the company step on the card
  NSString *companySid;
  NSArray *companySug;
  NSString *offerApp;       // the call app a "Record this call?" / "Same call?" card is about
  NSString *resumeSid;      // the call the "Same call?" card would resume
  NSString *asking;         // call app whose `resumable` check is in flight
  double assistBusy;        // host_now() when a `callrec assist on/off` started, 0 when none runs
  Assist *assist;           // the live assist panel, hotkeys and socket (armed only while it runs for this recording)
  SetupWindow *setup;       // Setup Checklist… (callrec doctor)
  AppWindow *mainWindow;    // Calls / Meetings / Prep; closes back to the menu bar without stopping recording
}

- (NSString *)cfgPath {
  NSString *p = NSProcessInfo.processInfo.environment[@"CALLREC_CONFIG"];
  return p.length ? p : [NSHomeDirectory() stringByAppendingPathComponent:@".config/call-recorder/config.json"];
}
- (void)reloadCfgIfChanged {
  static NSDate *seen;
  NSDate *m = [[NSFileManager defaultManager] attributesOfItemAtPath:self.cfgPath error:nil].fileModificationDate;
  if (m && ![m isEqual:seen]) { seen = m; [self loadCfg]; }
}
- (void)loadCfg { cfg = D([NSJSONSerialization JSONObjectWithData:[NSData dataWithContentsOfFile:self.cfgPath] ?: [NSData data] options:0 error:nil]) ?: @{}; }
- (void)setCfg:(NSString *)k to:(id)v {
  [self loadCfg];  // never write back a stale copy over a change made from the terminal
  NSMutableDictionary *m = [cfg mutableCopy]; m[k] = v; cfg = m;
  write_json(m, self.cfgPath);
}
- (BOOL)flag:(NSString *)k default:(BOOL)d { id v = cfg[k]; return [v respondsToSelector:@selector(boolValue)] ? [v boolValue] : d; }
- (double)resumeWindow { id v = cfg[@"resume_window_min"]; return 60 * ([v respondsToSelector:@selector(doubleValue)] ? MAX(0, [v doubleValue]) : 15); }
- (NSString *)audioDir {
  [self reloadCfgIfChanged];
  return [(S(NSProcessInfo.processInfo.environment[@"CALLREC_DIR"]) ?: S(cfg[@"audio_dir"]) ?: @"~/call-recorder") stringByExpandingTildeInPath];
}

- (NSTask *)taskFor:(NSArray *)args {
  [self reloadCfgIfChanged];
  NSTask *t = [NSTask new];
  t.executableURL = [NSURL fileURLWithPath:S(cfg[@"python"]) ?: @"/usr/bin/python3"];
  t.arguments = [@[@"-m", @"callrec"] arrayByAddingObjectsFromArray:args];
  NSMutableDictionary *env = [NSProcessInfo.processInfo.environment mutableCopy];
  env[@"PATH"] = [NSString stringWithFormat:@"%@/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", NSHomeDirectory()];
  if (S(cfg[@"repo"])) env[@"PYTHONPATH"] = [cfg[@"repo"] stringByExpandingTildeInPath];
  t.environment = env;
  return t;
}

// Run the callrec CLI (cfg.python -m callrec, with PYTHONPATH = cfg.repo); the reply (stdout) arrives on the main queue.
- (void)call:(NSArray *)args then:(void (^)(NSString *out, int code))done { [self call:args input:nil then:done]; }
- (void)call:(NSArray *)args input:(NSString *)input then:(void (^)(NSString *out, int code))done {
  NSTask *t = [self taskFor:args];
  // Drain the pipe on its own thread while the child runs: reading only at exit deadlocks once the child writes more
  // than the pipe buffer (64 KB: a traceback, a verbose install-mic). The reply is delivered once both the output is
  // at EOF and the child has exited.
  NSPipe *p = [NSPipe pipe];
  t.standardOutput = p; t.standardError = p;
  dispatch_group_t g = dispatch_group_create();
  __block NSData *outData = nil;
  __block int status = -1;
  NSFileHandle *rh = p.fileHandleForReading;
  dispatch_group_enter(g);
  dispatch_group_enter(g);
  t.terminationHandler = ^(NSTask *x) { status = x.terminationStatus; dispatch_group_leave(g); };
  NSPipe *in = input ? [NSPipe pipe] : nil;  // stdin for secrets (`keys set`): never on the command line
  if (in) t.standardInput = in;
  NSError *e = nil;
  if (![t launchAndReturnError:&e]) {  // callers still hear back (and clear their busy flags); they show the error
    NSString *msg = [@"Could not run callrec: " stringByAppendingString:e.localizedDescription ?: @"launch failed"];
    if (done) dispatch_async(dispatch_get_main_queue(), ^{ done(msg, 127); });
    else [self alert:@"Could not run callrec" text:e.localizedDescription];
    return;
  }
  if (in) {
    NSFileHandle *wh = in.fileHandleForWriting;
    [wh writeData:[input dataUsingEncoding:NSUTF8StringEncoding]];
    [wh closeFile];
  }
  dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
    outData = [rh readDataToEndOfFile];
    dispatch_group_leave(g);
  });
  dispatch_group_notify(g, dispatch_get_main_queue(), ^{
    NSString *o = [[NSString alloc] initWithData:outData ?: [NSData data] encoding:NSUTF8StringEncoding] ?: @"";
    if (done) done(o, status);
  });
}

- (void)loadIcons {
  NSImage *base = [NSImage imageNamed:@"menubar-template"];  // Resources/menubar-template.png + @2x (see build.sh)
  if (!base) base = [NSImage imageWithSystemSymbolName:@"mic.fill" accessibilityDescription:APP_NAME];
  base.size = NSMakeSize(18, 18);
  base.template = YES;  // black glyph that macOS tints for light / dark menu bars
  base.accessibilityDescription = APP_NAME;
  icon = base;
  recIcon = [NSImage imageWithSize:NSMakeSize(18, 18) flipped:NO drawingHandler:^BOOL(NSRect r) {
    [base drawInRect:r];
    [NSColor.systemRedColor set];
    NSRectFillUsingOperation(r, NSCompositingOperationSourceAtop);  // same glyph, solid red: recording
    return YES;
  }];
  recIcon.accessibilityDescription = @"Recording";
}

- (void)applicationDidFinishLaunching:(NSNotification *)n {
  [self loadCfg];
  [self loadIcons];
  dismissed = [NSMutableSet set];
  assist = [Assist new];
  __weak id wself = self;
  assist.onPtt = ^(BOOL held) { [wself tick]; };
  if (vmic_status() != 0) vmic_start();  // Call Recorder Mic installed: forward the real mic into it while a call app uses it
  item = [NSStatusBar.systemStatusBar statusItemWithLength:NSVariableStatusItemLength];
  item.button.imagePosition = NSImageLeft;
  item.menu = [NSMenu new];
  item.menu.delegate = self;
  [self readState];
  endedSeen = S(D(state[@"ended"])[@"id"]);  // don't re-ask or re-announce after a restart
  readySeen = D(state[@"last"])[@"ready"];
  [self tick];
  // Twice a second, in every run-loop mode: the timer keeps moving while the menu is open or an alert is up.
  [NSRunLoop.mainRunLoop addTimer:[NSTimer timerWithTimeInterval:0.5 target:self selector:@selector(tick) userInfo:nil repeats:YES]
                          forMode:NSRunLoopCommonModes];
  [NSTimer scheduledTimerWithTimeInterval:2 target:self selector:@selector(detect) userInfo:nil repeats:YES];
  // Accessibility is only for mute markers and participant names read from the call app. Ask once per build (a rebuild
  // of this ad-hoc-signed app resets the grant); if it's denied, nothing is marked.
  NSString *ver = [NSBundle.mainBundle objectForInfoDictionaryKey:@"CFBundleVersion"] ?: @"?";
  if (!ax_trusted() && ![S(cfg[@"ax_prompted"]) isEqual:ver]) { [self setCfg:@"ax_prompted" to:ver]; ax_prompt(); }
  setup = [[SetupWindow alloc] initWithBar:self];
  mainWindow = [[AppWindow alloc] initWithBar:self];
  if (self.opensWindowAtLaunch) [self openLibrary];
  write_permissions();  // for `callrec doctor` in Terminal: the permissions are this app's, not Terminal's
  dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{ [self->setup checkAtLaunch]; });
}
- (void)showSetup { [mainWindow showSetupTab]; }
- (NSView *)setupContent { return [setup takeContent]; }
- (BOOL)applicationShouldHandleReopen:(NSApplication *)app hasVisibleWindows:(BOOL)visible {
  [self openLibrary];
  return YES;
}
- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication *)app { return NO; }
- (void)applicationWillTerminate:(NSNotification *)note { [mainWindow shutdown]; }
- (void)openAppURL:(NSURL *)url { [mainWindow openURL:url]; }
// callrec://open[/<call id>] (from `callrec open`) and callrec://setup: show the app window instead of a browser.
- (void)application:(NSApplication *)app openURLs:(NSArray<NSURL *> *)urls {
  for (NSURL *u in urls) {
    if (![u.scheme isEqual:@"callrec"]) continue;
    if ([u.host isEqual:@"setup"]) { [self showSetup]; continue; }
    if ([u.host isEqual:@"meetings"]) { [mainWindow showMeetings]; continue; }
    NSString *sid = [u.path stringByTrimmingCharactersInSet:[NSCharacterSet characterSetWithCharactersInString:@"/"]];
    [mainWindow openCall:sid.length ? sid : nil];
  }
}

// A pid from state.json is alive only if it is a real positive number and kill(pid, 0) succeeds or fails with EPERM
// (exists, not ours). ESRCH, a missing pid, 0 or a negative value (kill(0/-n) signals a process group) is not alive.
static BOOL pid_alive(id v) {
  if (![v respondsToSelector:@selector(longLongValue)]) return NO;
  long long n = [v longLongValue];
  if (n <= 0 || n > INT32_MAX) return NO;
  if (kill((pid_t)n, 0) == 0) return YES;
  return errno == EPERM;
}
- (NSDictionary *)rec {
  NSDictionary *r = D(state[@"recording"]);
  return (r && pid_alive(r[@"pid"])) ? r : nil;
}
// state.assist while its engine runs, else nil.
- (NSDictionary *)assistState {
  NSDictionary *a = D(state[@"assist"]);
  return (a && pid_alive(a[@"pid"])) ? a : nil;
}
- (NSDictionary *)processing {
  NSDictionary *p = D(state[@"processing"]);
  return (p && pid_alive(p[@"pid"])) ? p : nil;
}
// The last stopped call, while it can still be resumed (state.last_stop within resume_window_min), else nil.
- (NSDictionary *)lastStop {
  NSDictionary *l = D(state[@"last_stop"]);
  if (!S(l[@"id"]) || ![l[@"ts"] respondsToSelector:@selector(doubleValue)]) return nil;
  return [[NSDate date] timeIntervalSince1970] - [l[@"ts"] doubleValue] < self.resumeWindow ? l : nil;
}
- (NSString *)progressText {  // "transcribing 42%" -> "Transcribing 42%"
  NSString *p = S(self.processing[@"progress"]) ?: @"starting";
  if ([p isEqual:@"summarising"]) p = @"summarizing";
  return [[p substringToIndex:1].uppercaseString stringByAppendingString:[p substringFromIndex:1]];
}

- (void)setTitle:(NSString *)t {
  item.button.attributedTitle = [[NSAttributedString alloc] initWithString:t attributes:@{
    NSFontAttributeName: [NSFont monospacedDigitSystemFontOfSize:12 weight:NSFontWeightMedium], NSBaselineOffsetAttributeName: @0.5}];
}

- (void)readState {
  NSData *d = [NSData dataWithContentsOfFile:[self.audioDir stringByAppendingPathComponent:@"state.json"]];
  state = d ? D([NSJSONSerialization JSONObjectWithData:d options:0 error:nil]) : nil;
}

- (void)tick {
  [self readState];
  NSDictionary *r = self.rec;
  if (r) {
    item.button.image = recIcon;
    [self setTitle:[@" " stringByAppendingString:clock_str((int)([[NSDate date] timeIntervalSince1970] - [r[@"started"] doubleValue]))]];
    item.button.toolTip = [NSString stringWithFormat:@"Recording%@", S(r[@"company"]) ? [@" with " stringByAppendingString:r[@"company"]] : @""];
  } else if (self.processing) {
    item.button.image = icon;
    NSRange pct = [S(self.processing[@"progress"]) ?: @"" rangeOfString:@"\\d+%" options:NSRegularExpressionSearch];
    [self setTitle:pct.location == NSNotFound ? @" …" : [@" " stringByAppendingString:[self.processing[@"progress"] substringWithRange:pct]]];
    item.button.toolTip = self.progressText;
  } else {
    item.button.image = icon;
    item.button.title = @"";
    item.button.toolTip = APP_NAME;
  }
  if (assist.pttActive) {  // push-to-ask held: unmistakable in the menu bar
    item.button.attributedTitle = [[NSAttributedString alloc] initWithString:@" ● Ask" attributes:@{
      NSFontAttributeName: [NSFont systemFontOfSize:12 weight:NSFontWeightBold], NSForegroundColorAttributeName: NSColor.systemRedColor, NSBaselineOffsetAttributeName: @0.5}];
    item.button.contentTintColor = NSColor.systemRedColor;
    item.button.toolTip = @"Push-to-ask: the call hears silence while you hold the key";
  } else item.button.contentTintColor = nil;
  // Live assist is armed while a recording runs and its engine is up: panel, socket, hotkeys (all torn down otherwise).
  NSDictionary *as = r ? self.assistState : nil;
  assist.standby = r != nil && as == nil;
  [self reloadCfgIfChanged];  // a setting changed from the terminal reaches the panel without a relaunch
  [assist updateArmed:as != nil sock:[S(as[@"sock"]) stringByExpandingTildeInPath] cfg:cfg];
  // The call ended and callrec stopped the recording at once (state.ended is written in the same update that clears
  // state.recording). If nothing identified who it was with, ask, exactly as a manual stop does.
  NSDictionary *e = D(state[@"ended"]);
  if (S(e[@"id"]) && ![e[@"id"] isEqual:endedSeen]) {
    endedSeen = e[@"id"];
    BOOL fresh = [[NSDate date] timeIntervalSince1970] - [e[@"ts"] doubleValue] < 600;
    if ([panelKind isEqual:@"start"] || [panelKind isEqual:@"resume"]) [self hidePanel];
    if (!S(e[@"company"]) && fresh) [self askCompany:e[@"id"] text:@"Call ended · recording stopped. Who was it with?"];
  }
  // A call finished processing: offer to open it in the library (waits while another card is up).
  NSDictionary *last = D(state[@"last"]);
  NSNumber *ready = [last[@"ready"] isKindOfClass:NSNumber.class] ? last[@"ready"] : nil;
  if (ready && ![ready isEqual:readySeen] && !panel && !r) {
    readySeen = ready;
    if ([[NSDate date] timeIntervalSince1970] - ready.doubleValue < 600)
      [self offer:[NSString stringWithFormat:@"Transcript ready: %@", [self titleForCall:S(last[@"id"])] ?: S(last[@"label"]) ?: @"your call"]
           button:@"View Transcript" cancel:@"Dismiss" action:@selector(viewLast) kind:@"ready"];
  }
}

// ---- recent calls, read straight from <audio_dir>/<id>/meta.json (newest first, processed calls only)
- (NSDictionary *)metaFor:(NSString *)sid {
  NSString *p = [[self.audioDir stringByAppendingPathComponent:sid] stringByAppendingPathComponent:@"meta.json"];
  NSData *d = [NSData dataWithContentsOfFile:p];
  return d ? D([NSJSONSerialization JSONObjectWithData:d options:0 error:nil]) : nil;
}
- (NSString *)titleForCall:(NSString *)sid {  // "Acme · Today at 2:10 PM · 24 min"
  NSDictionary *m = sid ? [self metaFor:sid] : nil;
  if (!m) return nil;
  NSString *eventTitle = S(D(m[@"event"])[@"title"]);
  NSString *who = [m[@"key"] isEqual:@"personal"] ? eventTitle ?: @"Personal" : S(m[@"label"]) ?: S(m[@"key"]) ?: eventTitle ?: @"Unfiled";
  static NSDateFormatter *f;
  if (!f) { f = [NSDateFormatter new]; f.dateStyle = NSDateFormatterMediumStyle; f.timeStyle = NSDateFormatterShortStyle; f.doesRelativeDateFormatting = YES; }
  NSMutableArray *parts = [NSMutableArray arrayWithObject:who];
  if ([m[@"started"] respondsToSelector:@selector(doubleValue)]) [parts addObject:[f stringFromDate:[NSDate dateWithTimeIntervalSince1970:[m[@"started"] doubleValue]]]];
  if (dur_str(m[@"duration"])) [parts addObject:dur_str(m[@"duration"])];
  return [parts componentsJoinedByString:@" · "];
}
- (NSArray *)recentCalls:(NSUInteger)n {
  NSFileManager *fm = NSFileManager.defaultManager;
  NSArray *names = [[fm contentsOfDirectoryAtPath:self.audioDir error:nil] sortedArrayUsingSelector:@selector(compare:)];
  NSMutableArray *out = [NSMutableArray array];
  for (NSString *sid in names.reverseObjectEnumerator) {
    if ([sid rangeOfString:@"^\\d{4}-\\d\\d-\\d\\d-\\d{6}$" options:NSRegularExpressionSearch].location == NSNotFound) continue;
    NSString *dir = [self.audioDir stringByAppendingPathComponent:sid];
    if (![fm fileExistsAtPath:[dir stringByAppendingPathComponent:@"transcript.md"]]) continue;
    [out addObject:sid];
    if (out.count >= n) break;
  }
  return out;
}

- (void)menuNeedsUpdate:(NSMenu *)m {
  [self loadCfg];
  [self readState];
  [m removeAllItems];
  m.autoenablesItems = NO;
  NSDictionary *r = self.rec;
  NSMenuItem *(^add)(NSMenu *, NSString *, SEL, NSString *) = ^(NSMenu *into, NSString *title, SEL act, NSString *key) {
    NSMenuItem *i = [into addItemWithTitle:title action:act keyEquivalent:key ?: @""];
    i.target = self;
    return i;
  };
  NSMenuItem *(^info)(NSString *) = ^(NSString *title) {
    NSMenuItem *i = [m addItemWithTitle:title action:nil keyEquivalent:@""];
    i.enabled = NO;
    return i;
  };
  if (r) {
    int s = (int)([[NSDate date] timeIntervalSince1970] - [r[@"started"] doubleValue]);
    info([NSString stringWithFormat:@"Recording %@ · %@", S(r[@"company"]) ? [@"with " stringByAppendingString:r[@"company"]] : @"(Not Identified Yet)", clock_str(s)]);
    if (S(r[@"sys"]) && ![r[@"sys"] isEqual:@"ok"]) info(@"Microphone Only (No Call Audio)");
    add(m, @"Stop Recording", @selector(stop), @"s");
    add(m, @"Add Note…", @selector(note), @"n");
    add(m, @"Live Assist", @selector(toggleAssist), nil).state = self.assistState != nil;
  } else {
    if (self.processing) info([NSString stringWithFormat:@"Processing Last Call: %@", self.progressText]);
    add(m, @"Start Recording", @selector(start), @"r");
    NSDictionary *ls = self.lastStop;
    if (ls) {
      NSMenuItem *i = add(m, @"Resume Last Call", @selector(resumeLast), nil);
      i.toolTip = [NSString stringWithFormat:@"Continue %@ in the same recording", [self titleForCall:ls[@"id"]] ?: S(ls[@"label"]) ?: ls[@"id"]];
    }
  }
  [m addItem:NSMenuItem.separatorItem];

  add(m, @"Open Call Library", @selector(openLibrary), @"l");
  add(m, @"Meetings…", @selector(showMeetings), nil);
  add(m, @"Prep Cards & Terms…", @selector(prepUI), nil);
  [setup refresh];  // async: the count below is from the previous check
  add(m, setup.missing > 0 ? [NSString stringWithFormat:@"Setup Checklist (%ld to Fix)…", (long)setup.missing] : @"Setup Checklist…",
      @selector(showSetup), nil);
  NSMenu *recent = [NSMenu new];
  recent.autoenablesItems = NO;
  NSArray *ids = [self recentCalls:8];
  for (NSString *sid in ids) add(recent, [self titleForCall:sid] ?: sid, @selector(openCall:), nil).representedObject = sid;
  if (!ids.count) [recent addItemWithTitle:@"No calls yet" action:nil keyEquivalent:@""].enabled = NO;
  [m addItemWithTitle:@"Recent Calls" action:nil keyEquivalent:@""].submenu = recent;
  NSDictionary *last = D(state[@"last"]);
  NSDictionary *lm = [self metaFor:S(last[@"id"]) ?: @""];
  if (!r && lm && !S(lm[@"filed"]) && !S(lm[@"hub"]) && !S(lm[@"key"]) && [lm[@"status"] isEqual:@"done"])
    add(m, @"File Last Call…", @selector(fileLast), nil);
  [m addItem:NSMenuItem.separatorItem];

  NSMenu *set = [NSMenu new];
  set.autoenablesItems = NO;
  BOOL detect = [self flag:@"detect" default:YES];
  add(set, @"Offer to Record When a Call Starts", @selector(toggleDetect), nil).state = detect;
  NSMenuItem *ar = add(set, @"Record Automatically When a Call Starts", @selector(toggleAuto), nil);
  ar.state = detect && [self flag:@"auto_record" default:NO];
  ar.enabled = detect;
  ar.indentationLevel = 1;
  NSMenuItem *as = add(set, @"Stop When the Call Ends", @selector(toggleAutoStop), nil);
  as.state = [self flag:@"auto_stop" default:YES];
  as.toolTip = @"Stops as soon as the call app lets go of the microphone (auto_stop in config.json).";
  add(set, @"Summarize Calls with Claude", @selector(toggleSummary), nil).state = [self flag:@"summary" default:YES];
  NSMenuItem *ec = add(set, @"Cancel Speaker Echo in My Track", @selector(toggleEchoCancel), nil);
  ec.state = [self flag:@"mic_echo_cancel" default:YES];
  ec.toolTip = @"On laptop speakers the other side's voice comes back into your mic. This removes it from your recorded "
               @"track (the call itself is unchanged). Applies from the next recording (mic_echo_cancel in config.json).";
  [set addItem:NSMenuItem.separatorItem];
  add(set, @"Live Assist by Default", @selector(toggleAssistDefault), nil).state = [self flag:@"assist_default" default:NO];
  add(set, @"Bare Arrow Keys While Assist Is Armed", @selector(toggleBareArrows), nil).state = [self flag:@"assist_bare_arrows" default:NO];
  add(set, @"Bullet-Point Answers", @selector(toggleBullets), nil).state = [cfg[@"assist_format"] isEqual:@"bullets"];
  add(set, @"Filler Phrase When Answer Is Slow", @selector(toggleFiller), nil).state = [self flag:@"assist_filler" default:YES];
  if (vmic_status() == 0) add(set, @"Install Call Recorder Mic…", @selector(installMic), nil);
  [set addItem:NSMenuItem.separatorItem];
  add(set, @"Reset Panel Size & Position", @selector(resetAssistPanel), nil);
  add(set, @"Show Recordings in Finder", @selector(openFolder), nil);
  [m addItemWithTitle:@"Settings" action:nil keyEquivalent:@""].submenu = set;
  add(m, [NSString stringWithFormat:@"About %@", APP_NAME], @selector(about), nil);
  [m addItem:NSMenuItem.separatorItem];
  add(m, [NSString stringWithFormat:@"Quit %@", APP_NAME], @selector(quit), @"q");
}

- (void)alert:(NSString *)title text:(NSString *)text {
  [NSApp activateIgnoringOtherApps:YES];
  NSAlert *a = [NSAlert new];
  a.messageText = title; a.informativeText = friendly_error(text);  // never a raw traceback or an empty box
  [a addButtonWithTitle:@"OK"];
  [a addButtonWithTitle:@"Setup Checklist…"];
  if ([a runModal] == NSAlertSecondButtonReturn) [self showSetup];
}

- (void)start { [self startFor:nil]; }
- (void)startFor:(NSString *)app {
  [self hidePanel];
  NSMutableArray *args = [@[@"start", @"--quiet"] mutableCopy];
  if (app) [args addObjectsFromArray:@[@"--app", app]];
  [self call:args then:^(NSString *o, int code) {
    if (code) [self alert:@"Recording Did Not Start" text:o];
    [self tick];
  }];
}

- (void)resumeCall:(NSString *)sid {
  [self hidePanel];
  if (!sid) return;
  [self call:@[@"resume", sid, @"--quiet"] then:^(NSString *o, int code) {
    if (code) [self alert:@"Could Not Resume the Call" text:o];
    [self tick];
  }];
}
- (void)resumeLast { [self resumeCall:S(self.lastStop[@"id"])]; }
- (void)resumeDetected { [self resumeCall:resumeSid]; }
- (void)newDetected { [self startFor:offerApp]; }

- (void)stop {
  [self hidePanel];
  NSDictionary *r = self.rec;
  NSString *sid = r[@"id"], *company = S(r[@"company"]);
  [self call:@[@"stop", @"--detach"] then:^(NSString *o, int code) {
    if (code) { [self alert:@"Could Not Stop the Recording" text:o]; return; }
    NSDictionary *m = sid ? [self metaFor:sid] : nil;
    if (!company && !S(m[@"key"])) [self askCompany:sid text:@"Recording stopped. Who was it with?"];
  }];
}

// Who was the call with? A corner card (never steals focus from the call). Suggestions come from callrec: the call's
// matched candidates first (calendar attendees, names seen in the call), then each integration's recent list.
- (void)askCompany:(NSString *)sid text:(NSString *)text {
  if (!sid) return;
  [self call:@[@"suggest", @"--json", @"--call", sid] then:^(NSString *o, int code) {
    NSRange j = [o rangeOfString:@"["];
    NSArray *sug = j.location == NSNotFound ? nil :
      [NSJSONSerialization JSONObjectWithData:[[o substringFromIndex:j.location] dataUsingEncoding:NSUTF8StringEncoding] options:0 error:nil];
    if (![sug isKindOfClass:NSArray.class]) sug = @[];
    NSMutableArray *ok = [NSMutableArray array];
    for (id s in sug) if (S(D(s)[@"key"]) && S(D(s)[@"label"])) [ok addObject:s];
    NSComboBox *box = [[NSComboBox alloc] initWithFrame:NSMakeRect(0, 0, 308, 26)];
    box.completes = YES;
    box.placeholderString = @"acme.com, an email, or a name";
    for (NSDictionary *s in ok) [box addItemWithObjectValue:s[@"label"]];
    if (ok.count) [box selectItemAtIndex:0];
    [self card:@"company" text:text ?: @"Who was the call with? Pick one or type a website, an email or a name."
     accessory:box buttons:@[@[@"Save", @"companySave"], @[@"Personal", @"companyPersonal"], @[@"Later", @"hidePanel"]] sound:YES];
    self->companySid = sid; self->companySug = ok; self->companyBox = box;
  }];
}
- (void)fileCompany:(NSString *)choice {
  NSString *sid = companySid;
  [self hidePanel];
  [self call:@[@"file", sid, choice] then:^(NSString *out, int c) {
    if (c) [self alert:@"Could Not File the Call" text:out];
  }];
}
- (void)companySave {
  NSString *v = [companyBox.stringValue stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceCharacterSet];
  for (NSDictionary *s in companySug) if ([s[@"label"] isEqual:v]) { v = s[@"key"]; break; }
  if (!v.length) { NSBeep(); [panel makeFirstResponder:companyBox]; return; }
  [self fileCompany:v];
}
- (void)companyPersonal { [self fileCompany:@"personal"]; }

- (void)fileLast { [self askCompany:D(state[@"last"])[@"id"] text:@"Who was the last call with? Pick one or type a website, an email or a name."]; }

- (void)note {
  [NSApp activateIgnoringOtherApps:YES];
  NSAlert *a = [NSAlert new];
  a.messageText = @"Add a Note";
  a.informativeText = @"Saved with the current time into this call's record and its summary.";
  NSTextField *f = [[NSTextField alloc] initWithFrame:NSMakeRect(0, 0, 360, 60)];
  a.accessoryView = f;
  [a addButtonWithTitle:@"Add Note"];
  [a addButtonWithTitle:@"Cancel"];
  [a.window setInitialFirstResponder:f];
  if ([a runModal] == NSAlertFirstButtonReturn && f.stringValue.length) [self call:@[@"note", f.stringValue] then:nil];
}

// Every call entry point (recent calls and post-call offers too) shares the app's library window.
- (void)openCallId:(NSString *)sid { [mainWindow openCall:sid]; }
- (void)openLibrary { [self openCallId:nil]; }
- (void)showMeetings { [mainWindow showMeetings]; }
- (void)openCall:(NSMenuItem *)i { [self openCallId:i.representedObject]; }
- (void)viewLast { [self hidePanel]; [self openCallId:S(D(state[@"last"])[@"id"])]; }
- (void)resetAssistPanel { [assist resetPanel]; }
- (void)openFolder { [NSWorkspace.sharedWorkspace openURL:[NSURL fileURLWithPath:self.audioDir]]; }
- (void)toggleDetect { [self setCfg:@"detect" to:@(![self flag:@"detect" default:YES])]; }
- (void)toggleAuto { [self setCfg:@"auto_record" to:@(![self flag:@"auto_record" default:NO])]; }
- (void)toggleSummary { [self setCfg:@"summary" to:@(![self flag:@"summary" default:YES])]; }
- (void)toggleEchoCancel { [self setCfg:@"mic_echo_cancel" to:@(![self flag:@"mic_echo_cancel" default:YES])]; }
- (void)toggleAutoStop { [self setCfg:@"auto_stop" to:@(![self flag:@"auto_stop" default:YES])]; }
- (void)toggleAssistDefault { [self setCfg:@"assist_default" to:@(![self flag:@"assist_default" default:NO])]; }
- (void)toggleFiller { [self setCfg:@"assist_filler" to:@(![self flag:@"assist_filler" default:YES])]; }
- (void)toggleBareArrows {
  BOOL on = ![self flag:@"assist_bare_arrows" default:NO];
  [self setCfg:@"assist_bare_arrows" to:@(on)];
  if (on && !ax_trusted()) ax_prompt();
  [self tick];
}
- (void)toggleBullets {
  NSString *f = [cfg[@"assist_format"] isEqual:@"bullets"] ? @"sentences" : @"bullets";
  [self setCfg:@"assist_format" to:f];
  [assist wantFormat:f];  // a running engine switches too (it saves the same value)
}
- (void)toggleAssist {
  if (assistBusy && host_now() - assistBusy < 15) return;  // one `callrec assist on/off` at a time: a double click must not undo itself
  assistBusy = host_now();
  [self readState];        // decide from state.json as it is now, not as of the last tick
  NSString *sid = S(self.rec[@"id"]);
  NSArray *args = self.assistState ? @[@"assist", @"off"] : sid ? @[@"assist", @"on", sid] : @[@"assist", @"on"];
  [self call:args then:^(NSString *o, int code) {
    self->assistBusy = 0;
    if (code) [self alert:@"Live Assist" text:o];
    [self tick];
  }];
}
- (void)prepUI { [mainWindow showPrep]; }
// Opens Terminal on `callrec install-mic` (it asks for your password: the plug-in goes into /Library/Audio/Plug-Ins/HAL).
- (void)installMic {
  NSString *(^q)(NSString *) = ^(NSString *x) { return [NSString stringWithFormat:@"'%@'", [x stringByReplacingOccurrencesOfString:@"'" withString:@"'\\''"]]; };
  NSString *repo = S(cfg[@"repo"]) ? [cfg[@"repo"] stringByExpandingTildeInPath] : nil;
  NSString *sh = [NSString stringWithFormat:@"#!/bin/zsh\nexport PATH=\"$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH\"\n%@%@ -m callrec install-mic\n",
                  repo ? [NSString stringWithFormat:@"PYTHONPATH=%@ ", q(repo)] : @"", q(S(cfg[@"python"]) ?: @"/usr/bin/python3")];
  NSString *path = [NSTemporaryDirectory() stringByAppendingPathComponent:@"callrec-install-mic.command"];
  NSURL *term = [NSWorkspace.sharedWorkspace URLForApplicationWithBundleIdentifier:@"com.apple.Terminal"];
  if (![sh writeToFile:path atomically:YES encoding:NSUTF8StringEncoding error:nil] || !term) { [self alert:@"Could Not Open Terminal" text:nil]; return; }
  [NSFileManager.defaultManager setAttributes:@{NSFilePosixPermissions: @0755} ofItemAtPath:path error:nil];
  [NSWorkspace.sharedWorkspace openURLs:@[[NSURL fileURLWithPath:path]] withApplicationAtURL:term configuration:[NSWorkspaceOpenConfiguration configuration]
                      completionHandler:nil];
}
- (void)about {
  [NSApp activateIgnoringOtherApps:YES];
  NSString *credits = @"Records your calls on this Mac: your microphone and the call audio, as separate tracks. Nothing joins the call. "
                       "Transcripts and summaries are written locally and stay on this Mac unless a project you registered "
                       "(callrec projects add) files them; audio never leaves this Mac.";
  [NSApp orderFrontStandardAboutPanelWithOptions:@{
    NSAboutPanelOptionApplicationName: APP_NAME,
    NSAboutPanelOptionCredits: [[NSAttributedString alloc] initWithString:credits attributes:@{
      NSFontAttributeName: [NSFont systemFontOfSize:11], NSForegroundColorAttributeName: NSColor.secondaryLabelColor}]}];
}
- (void)quit { [NSApp terminate:nil]; }

// A small floating card in the top-right corner that never steals focus from the call (click it to type).
- (void)offer:(NSString *)text button:(NSString *)btn cancel:(NSString *)cancel action:(SEL)act kind:(NSString *)kind {
  if ([panelKind isEqual:kind]) return;
  [self card:kind text:text accessory:nil buttons:@[@[btn, NSStringFromSelector(act)], @[cancel, @"dismissPanel"]] sound:YES];
  if ([kind isEqual:@"ready"]) {  // an announcement, not a question: it goes away on its own
    panelTimer = [NSTimer scheduledTimerWithTimeInterval:120 repeats:NO block:^(NSTimer *t) { [self hidePanel]; }];
  }
}
// buttons: [[title, selector name]], the first is the default (rightmost, Return).
- (void)card:(NSString *)kind text:(NSString *)text accessory:(NSView *)acc buttons:(NSArray *)buttons sound:(BOOL)sound {
  [self hidePanel];
  panelKind = kind;
  const CGFloat pad = 16;
  NSMutableArray *btns = [NSMutableArray array];
  CGFloat bw = 14 + 14;
  for (NSUInteger i = 0; i < buttons.count; i++) {
    NSButton *b = [NSButton buttonWithTitle:buttons[i][0] target:self action:NSSelectorFromString(buttons[i][1])];
    CGFloat w = MAX(84, ceil(b.fittingSize.width) + 8);
    b.frame = NSMakeRect(0, 10, w, 30);
    bw += w + 4;
    [btns addObject:b];
  }
  const CGFloat W = MIN(440, MAX(340, bw));  // wide enough for three buttons ("Resume …", "New Recording", "Not Now")
  NSTextField *l = [NSTextField wrappingLabelWithString:text];
  l.font = [NSFont systemFontOfSize:13 weight:[kind isEqual:@"company"] ? NSFontWeightSemibold : NSFontWeightRegular];
  l.preferredMaxLayoutWidth = W - 2 * pad;
  CGFloat lh = MAX(20, ceil([l sizeThatFits:NSMakeSize(W - 2 * pad, CGFLOAT_MAX)].height));
  CGFloat ah = acc ? NSHeight(acc.frame) + 10 : 0, H = 10 + 30 + 10 + ah + lh + 12;
  panel = [[NSPanel alloc] initWithContentRect:NSMakeRect(0, 0, W, H)
                                     styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskNonactivatingPanel | NSWindowStyleMaskUtilityWindow | NSWindowStyleMaskHUDWindow
                                       backing:NSBackingStoreBuffered defer:NO];
  panel.title = APP_NAME;
  panel.level = NSFloatingWindowLevel;
  panel.hidesOnDeactivate = NO;
  panel.releasedWhenClosed = NO;
  panel.collectionBehavior = NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorFullScreenAuxiliary;  // over a full-screen call too
  l.frame = NSMakeRect(pad, H - 12 - lh, W - 2 * pad, lh);
  [panel.contentView addSubview:l];
  cardLabel = l;
  if (acc) { acc.frame = NSMakeRect(pad, 50, W - 2 * pad, NSHeight(acc.frame)); [panel.contentView addSubview:acc]; }
  CGFloat x = W - 14;
  for (NSUInteger i = 0; i < btns.count; i++) {
    NSButton *b = btns[i];
    x -= NSWidth(b.frame);
    b.frame = NSMakeRect(x, 10, NSWidth(b.frame), 30);
    x -= 4;
    if (i == 0) b.keyEquivalent = @"\r";
    [panel.contentView addSubview:b];
  }
  NSRect s = NSScreen.mainScreen.visibleFrame;
  [panel setFrameTopLeftPoint:NSMakePoint(NSMaxX(s) - W - 16, NSMaxY(s) - 8)];
  [panel orderFrontRegardless];
  if (sound) [[NSSound soundNamed:@"Tink"] play];
}
- (void)hidePanel {
  [panelTimer invalidate]; panelTimer = nil;
  [panel orderOut:nil]; panel = nil; panelKind = nil; cardLabel = nil; companyBox = nil;
}
- (void)dismissPanel {
  if ([panelKind isEqual:@"start"] || [panelKind isEqual:@"resume"])
    for (NSDictionary *u in mic_users()) if (u[@"app"] != [NSNull null]) [dismissed addObject:u[@"app"]];
  [self hidePanel];
}
- (void)startDetected { [self startFor:offerApp]; }

static NSString *short_label(NSString *s) {
  return s.length <= 18 ? s : [[s substringToIndex:17] stringByAppendingString:@"…"];
}

// A call app took the mic while nothing is recording. If callrec says it looks like the call that just stopped (same
// calendar event / Meet link, else the same app, within resume_window_min), offer Resume first; else offer to record.
- (void)offerFor:(NSString *)app {
  if (asking) return;
  asking = app;
  [self call:@[@"resumable", @"--app", app, @"--json"] then:^(NSString *o, int code) {
    self->asking = nil;
    if (self.rec || [self->dismissed containsObject:app]) return;
    NSRange j = [o rangeOfString:@"{"];
    NSDictionary *res = j.location == NSNotFound || code ? nil :
      D([NSJSONSerialization JSONObjectWithData:[[o substringFromIndex:j.location] dataUsingEncoding:NSUTF8StringEncoding] options:0 error:nil]);
    BOOL autoRec = [self flag:@"auto_record" default:NO];
    self->offerApp = app;
    if (S(res[@"id"])) {
      NSString *why = S(res[@"why"]) ?: @"app";
      if (autoRec && ([why isEqual:@"event"] || [why isEqual:@"meet"])) {
        [self->dismissed addObject:app];
        [self resumeCall:res[@"id"]];
        return;
      }
      if (autoRec) {  // same app only: a new recording, as auto-record always did
        [self->dismissed addObject:app];
        [self startFor:app];
        return;
      }
      if ([self->panelKind isEqual:@"resume"] && [self->resumeSid isEqual:res[@"id"]]) return;
      self->resumeSid = res[@"id"];
      NSString *label = S(res[@"label"]) ?: @"the last call";
      [self card:@"resume" text:[NSString stringWithFormat:@"%@ is using the microphone. Same call as %@?", app, label] accessory:nil
         buttons:@[@[[@"Resume " stringByAppendingString:short_label(label)], @"resumeDetected"], @[@"New Recording", @"newDetected"],
                   @[@"Not Now", @"dismissPanel"]] sound:YES];
      return;
    }
    if (autoRec) {
      [self->dismissed addObject:app];
      [self startFor:app];
      return;
    }
    [self offer:[NSString stringWithFormat:@"%@ is using the microphone. Record this call?", app] button:@"Record" cancel:@"Not Now"
         action:@selector(startDetected) kind:@"start"];
  }];
}

// "Offer to Record When a Call Starts" is cfg.detect; it is re-read here every 2 s, so a change made in config.json
// (or from another copy of the menu) takes effect at once instead of at the next menu open.
- (void)detect {
  [self loadCfg];
  [self tick];
  BOOL offering = [panelKind isEqual:@"start"] || [panelKind isEqual:@"resume"];
  if (![self flag:@"detect" default:YES]) { if (offering) [self hidePanel]; return; }
  NSMutableSet *apps = [NSMutableSet set];
  for (NSDictionary *u in mic_users()) if (u[@"app"] != [NSNull null]) [apps addObject:u[@"app"]];
  [dismissed intersectSet:apps];  // an app that let go of the mic can prompt again next time
  if (!self.rec) {
    NSMutableSet *fresh = [apps mutableCopy];
    [fresh minusSet:dismissed];
    if (!fresh.count) { if (offering) [self hidePanel]; return; }
    NSString *app = [[fresh allObjects] sortedArrayUsingSelector:@selector(compare:)][0];
    if (offering && [offerApp isEqual:app]) return;  // already asking about this app
    [self offerFor:app];
  } else if (offering) {
    [self hidePanel];  // ending is handled by `callrec watch`, which runs beside every recording
  }
}
@end

// ---------------------------------------------------------------- main
int main(int argc, const char *argv[]) {
  umask(077);  // recordings, recorder.json, logs, panel.jsonl and sockets: owner-only (children inherit it)
  @autoreleasepool {
    NSMutableArray *a = [NSMutableArray array];
    for (int i = 1; i < argc; i++) if (strncmp(argv[i], "-psn_", 5)) [a addObject:@(argv[i])];
    NSString *cmd = a.firstObject ?: @"menubar";
    if ([cmd isEqual:@"mic-users"]) {
      NSData *j = [NSJSONSerialization dataWithJSONObject:mic_users() options:0 error:nil];
      printf("%s\n", [[NSString alloc] initWithData:j encoding:NSUTF8StringEncoding].UTF8String);
      return 0;
    }
    if ([cmd isEqual:@"permissions"]) return cmd_permissions();
    if ([cmd isEqual:@"mute-state"]) return cmd_mute_state();
    if ([cmd isEqual:@"ax-dump"]) return cmd_ax_dump();
    if ([cmd isEqual:@"record"]) {
      NSUInteger i = [a indexOfObject:@"--dir"];
      if (i == NSNotFound || i + 1 >= a.count) { emsg(@"usage: callrec record --dir D [--segment N] [--no-sys] [--no-mic]"); return 2; }
      NSUInteger si = [a indexOfObject:@"--segment"];
      int seg = (si != NSNotFound && si + 1 < a.count) ? [a[si + 1] intValue] : 1;
      NSUInteger ei = [a indexOfObject:@"--echo-cancel"];
      RecOpts o = {.echoCancel = ei == NSNotFound || ei + 1 >= a.count || [a[ei + 1] intValue] != 0, .rawCopy = [a containsObject:@"--keep-raw-mic"]};
      NSMutableArray *ex = [NSMutableArray array];
      for (NSUInteger k = 0; k + 1 < a.count; k++)
        if ([a[k] isEqual:@"--tap-exclude-pid"] && [a[k + 1] intValue] > 0) [ex addObject:@([a[k + 1] intValue])];
      tapExcludePids = ex;
      [NSApplication sharedApplication];  // a run loop + an app identity for the permission prompts
      return cmd_record([a[i + 1] stringByExpandingTildeInPath], ![a containsObject:@"--no-mic"], ![a containsObject:@"--no-sys"], seg, o);
    }
    if ([cmd isEqual:@"menubar"]) {
      NSApplication *app = [NSApplication sharedApplication];
      app.activationPolicy = NSApplicationActivationPolicyAccessory;
      Bar *bar = [Bar new];
      bar.opensWindowAtLaunch = !a.count;  // Finder / Launchpad opens Calls; the login item's explicit `menubar` stays quiet
      app.delegate = bar;
      [app run];
      return 0;
    }
    emsg(@"usage: callrec [menubar | record --dir D [--segment N] | mic-users | mute-state | ax-dump | permissions]");
    return 2;
  }
}
