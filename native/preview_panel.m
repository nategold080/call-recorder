// Renders the live assist panel offscreen to PNGs, without the app, a socket or an engine (the panel is hidden from
// screen capture, so screenshots can't show it). Feeds events straight to -handle:.
//   clang -fobjc-arc -fmodules -mmacosx-version-min=13.0 -framework AppKit -framework AVFoundation -framework CoreAudio \
//     -framework ApplicationServices -framework Carbon native/preview_panel.m native/vmic_forward.m -o /tmp/preview_panel
//   /tmp/preview_panel <out-dir> [prefix]
#define main callrec_main
#include "callrec.m"
#undef main

@interface Assist (Preview)
- (void)buildPanel;
- (void)handle:(NSDictionary *)m;
- (void)userResized;
@end

static void snap(Assist *a, NSString *dir, NSString *name, NSString *appearance) {
  NSPanel *p = [a valueForKey:@"panel"];
  NSView *v = p.contentView;
  p.appearance = [NSAppearance appearanceNamed:appearance];
  [v layoutSubtreeIfNeeded];
  __block NSBitmapImageRep *rep;
  [p.appearance performAsCurrentDrawingAppearance:^{
    rep = [v bitmapImageRepForCachingDisplayInRect:v.bounds];
    [v cacheDisplayInRect:v.bounds toBitmapImageRep:rep];
  }];
  NSString *path = [dir stringByAppendingPathComponent:[name stringByAppendingString:@".png"]];
  [[rep representationUsingType:NSBitmapImageFileTypePNG properties:@{}] writeToFile:path atomically:YES];
  printf("%s %.0fx%.0f\n", path.UTF8String, NSWidth(p.frame), NSHeight(p.frame));
}

int main(int argc, const char *argv[]) {
  @autoreleasepool {
    NSString *dir = argc > 1 ? @(argv[1]) : @".", *pre = argc > 2 ? @(argv[2]) : @"panel";
    [NSApplication sharedApplication];
    NSUserDefaults *ud = NSUserDefaults.standardUserDefaults;
    for (NSString *k in @[@"LiveAssistPanelBase", @"LiveAssistPanelSize", @"NSWindow Frame LiveAssistPanel"]) [ud removeObjectForKey:k];
    Assist *a = [Assist new];
    [a buildPanel];
    [a handle:@{@"type": @"state", @"mode": @"manual", @"format": @"sentences", @"pos": @1, @"total": @1}];
    NSString *q = @"How do you handle overflow traffic when the front desk is slammed?";
    // (a) thinking: the question, three dots (phase frozen mid-pulse)
    [a handle:@{@"type": @"ack", @"id": @"k_1", @"title": q}];
    [[a valueForKey:@"dots"] setValue:@(M_PI / 2 + 0.9) forKey:@"phase"];
    snap(a, dir, [pre stringByAppendingString:@"-a-ack-light"], NSAppearanceNameAqua);
    snap(a, dir, [pre stringByAppendingString:@"-a-ack-dark"], NSAppearanceNameDarkAqua);
    [a handle:@{@"type": @"ack", @"id": @"k_2", @"title": @""}];
    snap(a, dir, [pre stringByAppendingString:@"-a-ack-notitle"], NSAppearanceNameAqua);
    // (b) a long answer: grows past the compact base, same width
    NSString *longText = @"Calls that ring past four seconds roll to the AI receptionist, which books, reschedules and answers pricing "
      "from your own docs. Anything it can't answer becomes a text to the on-call manager with the caller's name, number and "
      "a one-line summary, so nobody waits on hold. Most practices see voicemail drop by about two thirds in the first month, "
      "and the front desk handles only the calls that need a person. Setup takes an afternoon: we import your FAQ, your "
      "calendar and your transfer rules, then run a week in shadow mode before it answers anything live.";
    [a handle:@{@"type": @"card", @"id": @"c1", @"kind": @"ANSWER", @"source": @"our docs", @"title": q, @"text": longText, @"streaming": @NO, @"pos": @2, @"total": @2}];
    snap(a, dir, [pre stringByAppendingString:@"-b-long-light"], NSAppearanceNameAqua);
    snap(a, dir, [pre stringByAppendingString:@"-b-long-dark"], NSAppearanceNameDarkAqua);
    // (c) you drag it bigger, then a short answer: it stays at your size
    NSPanel *p = [a valueForKey:@"panel"];
    NSRect f = p.frame;
    [a setValue:@YES forKey:@"fitting"];  // stands in for inLiveResize: the drag's own resizes must not re-fit
    [p setFrame:NSMakeRect(NSMinX(f), NSMaxY(f) - 260, 460, 260) display:NO];
    [a setValue:@NO forKey:@"fitting"];
    [a userResized];
    [a handle:@{@"type": @"card", @"id": @"c2", @"kind": @"CARD", @"source": @"prepared", @"title": @"Do you integrate with Dentrix?", @"text": @"Yes, read and write, through the Dentrix API.", @"streaming": @NO, @"pos": @3, @"total": @3}];
    snap(a, dir, [pre stringByAppendingString:@"-c-short-after-resize"], NSAppearanceNameAqua);
    [a handle:@{@"type": @"card", @"id": @"c3", @"kind": @"ANSWER", @"source": @"our docs", @"title": q, @"text": longText, @"streaming": @NO, @"pos": @4, @"total": @4}];
    snap(a, dir, [pre stringByAppendingString:@"-c-long-after-resize"], NSAppearanceNameAqua);
    for (NSString *k in @[@"LiveAssistPanelBase", @"LiveAssistPanelSize", @"NSWindow Frame LiveAssistPanel"]) [ud removeObjectForKey:k];
  }
  return 0;
}
