// callrec: the helper inside Nate's Call Recorder.app. install.sh builds it into ~/Applications (see native/build.sh).
//
//   callrec record --dir D [--segment N] [--no-sys] [--no-mic]
//                                                   record D/mic.wav (us) + D/sys.wav (them), 16 kHz mono, until SIGTERM;
//                                                   segment N>=2 (a resumed call) writes mic.N.wav, sys.N.wav, mute.N.json,
//                                                   participants.N.json instead
//   callrec mic-users                               JSON: apps using the microphone right now (call detection)
//   callrec permissions                             ask for Microphone + System Audio Recording + Accessibility, print the result
//   callrec mute-state                              JSON: the call apps' mute button state right now (Accessibility probe)
//   callrec ax-dump                                 JSON: participant-name candidates read from the running call app (debug)
//   callrec                                         menu-bar app: timer, start/stop, notes, call detection
//
// System audio comes from a Core Audio process tap (macOS 14.2+): no audio driver, nothing joins the call.
// The tap API is newer than some installed SDKs, so it is bound at runtime (dlsym / NSClassFromString).
// WAV headers are rewritten every second, so a crash keeps everything recorded up to then.
#import <AppKit/AppKit.h>
#import <ApplicationServices/ApplicationServices.h>
#import <AVFoundation/AVFoundation.h>
#import <CoreAudio/CoreAudio.h>
#import <dlfcn.h>
#import <mach/mach_time.h>
#import <objc/runtime.h>

// CATapDescription (macOS 14.2+), declared here so ARC applies init/ownership rules to the runtime-loaded class.
@protocol TapDescription
- (id)initMonoGlobalTapButExcludeProcesses:(NSArray *)processes;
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
@interface Track : NSObject
@property double t0;
@property float peak;  // loudest sample since the last status write, 0..1
- (instancetype)initWithPath:(NSString *)p t0:(double)t0;
- (void)feed:(AVAudioPCMBuffer *)buf at:(double)hostSec;
- (void)sync;
- (double)seconds;
@end

@implementation Track {
  FILE *f;
  uint64_t frames;
  AVAudioConverter *conv;
  AVAudioFormat *dst;
  NSLock *lock;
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
- (void)header {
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
- (void)zeros:(int64_t)n {
  static int16_t z[4096];
  while (n > 0) {
    size_t k = (size_t)MIN(n, 4096);
    fwrite(z, 2, k, f);
    frames += k;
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
  fwrite(smp, 2, out.frameLength, f);
  frames += out.frameLength;
  [lock unlock];
}
- (void)sync { [lock lock]; [self header]; fflush(f); [lock unlock]; }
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
                      @"com.webex.meetingmanager": @"Webex", @"com.skype.skype": @"Skype"};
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

// Breadth-first search of the app's windows and menu bar for its mute control (bounded: big web pages are large).
static AXUIElementRef ax_find_mute(NSString *app, AXUIElementRef root, int *state) {
  NSMutableArray *queue = [NSMutableArray arrayWithObject:(__bridge id)root];
  for (NSUInteger i = 0; i < queue.count && i < 12000; i++) {
    AXUIElementRef e = (__bridge AXUIElementRef)queue[i];
    if (i) {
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

// [{text, role, ctx}] from one walk of the app's AX tree (bounded by node count and ~2 s), nil if it can't be read.
static NSArray *ax_candidates(NSString *app) {
  if (!names_app(app) || !ax_trusted()) return nil;
  NSRunningApplication *ra = [NSRunningApplication runningApplicationsWithBundleIdentifier:mute_bundles()[app]].firstObject;
  if (!ra) return nil;
  AXUIElementRef root = AXUIElementCreateApplication(ra.processIdentifier);
  AXUIElementSetMessagingTimeout(root, 0.5);
  AXUIElementSetAttributeValue(root, CFSTR("AXManualAccessibility"), kCFBooleanTrue);
  NSMutableArray *queue = [NSMutableArray arrayWithObject:@[(__bridge id)root, @"page"]];
  CFRelease(root);  // the queue holds it
  NSMutableArray *out = [NSMutableArray array];
  NSCharacterSet *ws = NSCharacterSet.whitespaceAndNewlineCharacterSet;
  double t0 = host_now();
  for (NSUInteger i = 0; i < queue.count && i < 12000 && host_now() - t0 < 2.0; i++) {
    AXUIElementRef e = (__bridge AXUIElementRef)queue[i][0];
    NSString *ctx = queue[i][1];
    NSString *role = ax_attr_str(e, kAXRoleAttribute) ?: @"";
    NSString *desc = ax_attr_str(e, kAXDescriptionAttribute), *title = ax_attr_str(e, kAXTitleAttribute);
    NSString *kidCtx = ctx;
    if ((desc && panel_label(desc)) || (title && panel_label(title))) kidCtx = @"panel";
    if (i) {
      NSMutableArray *texts = [NSMutableArray array];
      if (desc) [texts addObject:desc];
      if (title) [texts addObject:title];
      if ([role isEqual:(__bridge NSString *)kAXStaticTextRole]) { NSString *v = ax_attr_str(e, kAXValueAttribute); if (v) [texts addObject:v]; }
      for (NSString *x in texts) {
        NSString *t = [x stringByTrimmingCharactersInSet:ws];
        if (t.length && t.length <= 60) [out addObject:@{@"text": t, @"role": role, @"ctx": ctx}];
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
  info[@"inputs"] = mic_users();  // per-process input state minus ourselves: the callrec watcher stops us when the call ends
  info[@"accessibility"] = ax_trusted() ? @"granted" : @"not granted";  // for mute markers (mute.json)
  info[@"updated"] = @([[NSDate date] timeIntervalSince1970]);
  write_json(info, infoPath);
}

static NSString *start_mic(void) {
  engine = [AVAudioEngine new];
  AVAudioInputNode *in = engine.inputNode;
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

static NSString *start_sys(void) {
  OSStatus (*create)(id, AudioObjectID *) = dlsym(RTLD_DEFAULT, "AudioHardwareCreateProcessTap");
  Class C = NSClassFromString(@"CATapDescription");
  if (!create || !C) return @"unsupported: system audio needs macOS 14.2 or later";
  id<TapDescription> desc = [(id<TapDescription>)[C alloc] initMonoGlobalTapButExcludeProcesses:@[]];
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
                      @"taps": @[@{@"drift": @YES, @"uid": uuid.UUIDString}]};
  st = AudioHardwareCreateAggregateDevice((__bridge CFDictionaryRef)d, &aggID);
  if (st) { stop_sys(); return [NSString stringWithFormat:@"aggregate device failed (%d)", (int)st]; }
  AudioStreamBasicDescription asbd = {0};
  UInt32 sz = sizeof asbd;
  AudioObjectPropertyAddress a = addr(FCC("tfmt"));
  if (AudioObjectGetPropertyData(tapID, &a, 0, NULL, &sz, &asbd) || !asbd.mSampleRate) { stop_sys(); return @"tap format unavailable"; }
  AVAudioFormat *fmt = [[AVAudioFormat alloc] initWithStreamDescription:&asbd];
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

static void finish(int code) {
  if (engine) [engine stop];
  stop_sys();
  [micT sync]; [sysT sync];
  NSMutableDictionary *open = [muteSpans.lastObject[@"end"] isKindOfClass:NSNull.class] ? muteSpans.lastObject : nil;
  if (open) { open[@"end"] = @(round((host_now() - recT0) * 10) / 10); save_mute(); }
  info[@"stopped"] = @([[NSDate date] timeIntervalSince1970]);
  save_info();
  exit(code);
}

static int cmd_record(NSString *dir, BOOL mic, BOOL sys, int segment) {
  [[NSFileManager defaultManager] createDirectoryAtPath:dir withIntermediateDirectories:YES attributes:nil error:nil];
  NSString *sfx = segment >= 2 ? [NSString stringWithFormat:@".%d", segment] : @"";  // a resumed call: segment files
  NSString *(^file)(NSString *, NSString *) = ^(NSString *base, NSString *ext) {
    return [dir stringByAppendingPathComponent:[NSString stringWithFormat:@"%@%@.%@", base, sfx, ext]];
  };
  infoPath = [dir stringByAppendingPathComponent:@"recorder.json"];
  double t0 = recT0 = host_now();
  mutePath = file(@"mute", @"json");
  partPath = file(@"participants", @"json");
  muteSpans = [NSMutableArray array];
  info = [@{@"pid": @(getpid()), @"started": @([[NSDate date] timeIntervalSince1970]), @"mic": @"off", @"sys": @"off", @"segment": @(MAX(1, segment)),
            @"mic_permission": mic_status(), @"sys_permission": tcc_status(@"kTCCServiceAudioCapture")} mutableCopy];
  if (sys) {
    sysT = [[Track alloc] initWithPath:file(@"sys", @"wav") t0:t0];
    NSString *err = start_sys();
    info[@"sys"] = err ?: @"ok";
    if (err) emsg(err);
    // Follow the output device (AirPods connect, speakers to headphones): rebuild the tap; the gap becomes silence.
    AudioObjectPropertyAddress a = addr(kAudioHardwarePropertyDefaultOutputDevice);
    AudioObjectAddPropertyListenerBlock(kAudioObjectSystemObject, &a, dispatch_get_main_queue(), ^(UInt32 n, const AudioObjectPropertyAddress *x) {
      stop_sys();
      NSString *e = start_sys();
      info[@"sys"] = e ?: @"ok";
      if (e) emsg(e);
    });
  }
  if (mic) {
    micT = [[Track alloc] initWithPath:file(@"mic", @"wav") t0:t0];
    void (^go)(void) = ^{
      NSString *err = start_mic();
      info[@"mic"] = err ?: @"ok";
      info[@"mic_permission"] = mic_status();
      if (err) emsg(err);
      save_info();
    };
    if ([mic_status() isEqual:@"not asked"])
      [AVCaptureDevice requestAccessForMediaType:AVMediaTypeAudio completionHandler:^(BOOL ok) { dispatch_async(dispatch_get_main_queue(), go); }];
    else go();
    [[NSNotificationCenter defaultCenter] addObserverForName:AVAudioEngineConfigurationChangeNotification object:nil queue:NSOperationQueue.mainQueue
                                                  usingBlock:^(NSNotification *n) {  // input device changed: restart on the new one
      [engine.inputNode removeTapOnBus:0];
      [engine stop];
      NSString *err = start_mic();
      info[@"mic"] = err ?: @"ok";
    }];
  }
  save_info();
  sources = [NSMutableArray array];
  int sigs[] = {SIGINT, SIGTERM, SIGHUP};
  for (int i = 0; i < 3; i++) {
    signal(sigs[i], SIG_IGN);
    dispatch_source_t src = dispatch_source_create(DISPATCH_SOURCE_TYPE_SIGNAL, sigs[i], 0, dispatch_get_main_queue());
    dispatch_source_set_event_handler(src, ^{ finish(0); });
    dispatch_resume(src);
    [sources addObject:src];
  }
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
@end

static NSString *S(id x) { return [x isKindOfClass:NSString.class] && [x length] ? x : nil; }  // JSON null/"" -> nil
static NSDictionary *D(id x) { return [x isKindOfClass:NSDictionary.class] ? x : nil; }
static NSString *clock_str(int s) {
  return s >= 3600 ? [NSString stringWithFormat:@"%d:%02d:%02d", s / 3600, s / 60 % 60, s % 60] : [NSString stringWithFormat:@"%d:%02d", s / 60, s % 60];
}
static NSString *dur_str(id v) {
  double s = [v respondsToSelector:@selector(doubleValue)] ? [v doubleValue] : 0;
  return s <= 0 ? nil : s < 60 ? [NSString stringWithFormat:@"%d s", (int)round(s)] : [NSString stringWithFormat:@"%d min", (int)round(s / 60)];
}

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
}

- (NSString *)cfgPath {
  NSString *p = NSProcessInfo.processInfo.environment[@"CALLREC_CONFIG"];
  return p.length ? p : [NSHomeDirectory() stringByAppendingPathComponent:@".config/call-recorder/config.json"];
}
- (void)loadCfg { cfg = D([NSJSONSerialization JSONObjectWithData:[NSData dataWithContentsOfFile:self.cfgPath] ?: [NSData data] options:0 error:nil]) ?: @{}; }
- (void)setCfg:(NSString *)k to:(id)v {
  [self loadCfg];  // never write back a stale copy over a change made from the terminal
  NSMutableDictionary *m = [cfg mutableCopy]; m[k] = v; cfg = m;
  write_json(m, self.cfgPath);
}
- (BOOL)flag:(NSString *)k default:(BOOL)d { id v = cfg[k]; return [v respondsToSelector:@selector(boolValue)] ? [v boolValue] : d; }
- (double)resumeWindow { id v = cfg[@"resume_window_min"]; return 60 * ([v respondsToSelector:@selector(doubleValue)] ? MAX(0, [v doubleValue]) : 15); }
- (NSString *)audioDir { return [(S(cfg[@"audio_dir"]) ?: @"~/call-recorder") stringByExpandingTildeInPath]; }

// Run the callrec CLI (cfg.python -m callrec, with PYTHONPATH = cfg.repo); the reply (stdout) arrives on the main queue.
- (void)call:(NSArray *)args then:(void (^)(NSString *out, int code))done {
  NSTask *t = [NSTask new];
  t.executableURL = [NSURL fileURLWithPath:S(cfg[@"python"]) ?: @"/usr/bin/python3"];
  t.arguments = [@[@"-m", @"callrec"] arrayByAddingObjectsFromArray:args];
  NSMutableDictionary *env = [NSProcessInfo.processInfo.environment mutableCopy];
  env[@"PATH"] = [NSString stringWithFormat:@"%@/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin", NSHomeDirectory()];
  if (S(cfg[@"repo"])) env[@"PYTHONPATH"] = [cfg[@"repo"] stringByExpandingTildeInPath];
  t.environment = env;
  NSPipe *p = [NSPipe pipe];
  t.standardOutput = p; t.standardError = p;
  t.terminationHandler = ^(NSTask *x) {
    NSString *o = [[NSString alloc] initWithData:[p.fileHandleForReading readDataToEndOfFile] encoding:NSUTF8StringEncoding] ?: @"";
    dispatch_async(dispatch_get_main_queue(), ^{ if (done) done(o, x.terminationStatus); });
  };
  NSError *e = nil;
  if (![t launchAndReturnError:&e]) [self alert:@"Could not run callrec" text:e.localizedDescription];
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
}

- (NSDictionary *)rec {
  NSDictionary *r = D(state[@"recording"]);
  return (r && kill([r[@"pid"] intValue], 0) == 0) ? r : nil;
}
- (NSDictionary *)processing {
  NSDictionary *p = D(state[@"processing"]);
  return (p && kill([p[@"pid"] intValue], 0) == 0) ? p : nil;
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
  NSString *who = [m[@"key"] isEqual:@"personal"] ? @"Personal" : S(m[@"label"]) ?: S(m[@"key"]) ?: S(D(m[@"event"])[@"title"]) ?: @"Unfiled";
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
  [set addItem:NSMenuItem.separatorItem];
  add(set, @"Show Recordings in Finder", @selector(openFolder), nil);
  [m addItemWithTitle:@"Settings" action:nil keyEquivalent:@""].submenu = set;
  add(m, [NSString stringWithFormat:@"About %@", APP_NAME], @selector(about), nil);
  [m addItem:NSMenuItem.separatorItem];
  add(m, [NSString stringWithFormat:@"Quit %@", APP_NAME], @selector(quit), @"q");
}

- (void)alert:(NSString *)title text:(NSString *)text {
  [NSApp activateIgnoringOtherApps:YES];
  NSAlert *a = [NSAlert new];
  a.messageText = title; a.informativeText = text ?: @"";
  [a runModal];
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

// Everything that shows a call opens the call library in the browser (callrec open), never the .md file.
- (void)openCallId:(NSString *)sid {
  [self call:sid ? @[@"open", sid] : @[@"open"] then:^(NSString *o, int code) {
    if (code) [self alert:@"Could Not Open the Call Library" text:o];
  }];
}
- (void)openLibrary { [self openCallId:nil]; }
- (void)openCall:(NSMenuItem *)i { [self openCallId:i.representedObject]; }
- (void)viewLast { [self hidePanel]; [self openCallId:S(D(state[@"last"])[@"id"])]; }
- (void)openFolder { [NSWorkspace.sharedWorkspace openURL:[NSURL fileURLWithPath:self.audioDir]]; }
- (void)toggleDetect { [self setCfg:@"detect" to:@(![self flag:@"detect" default:YES])]; }
- (void)toggleAuto { [self setCfg:@"auto_record" to:@(![self flag:@"auto_record" default:NO])]; }
- (void)toggleSummary { [self setCfg:@"summary" to:@(![self flag:@"summary" default:YES])]; }
- (void)toggleAutoStop { [self setCfg:@"auto_stop" to:@(![self flag:@"auto_stop" default:YES])]; }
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
      [NSApplication sharedApplication];  // a run loop + an app identity for the permission prompts
      return cmd_record([a[i + 1] stringByExpandingTildeInPath], ![a containsObject:@"--no-mic"], ![a containsObject:@"--no-sys"], seg);
    }
    if ([cmd isEqual:@"menubar"]) {
      NSApplication *app = [NSApplication sharedApplication];
      app.activationPolicy = NSApplicationActivationPolicyAccessory;
      Bar *bar = [Bar new];
      app.delegate = bar;
      [app run];
      return 0;
    }
    emsg(@"usage: callrec [menubar | record --dir D [--segment N] | mic-users | mute-state | ax-dump | permissions]");
    return 2;
  }
}
