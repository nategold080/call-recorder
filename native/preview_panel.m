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
- (void)showOffHint;
- (void)showPtt:(BOOL)listening;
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
    // (b) a long answer: widens first (centered, up to 45% of the screen), then grows taller (up to 70%), then scrolls
    NSString *longText = @"Calls that ring past four seconds roll to the AI receptionist, which books, reschedules and answers pricing "
      "from your own docs. Anything it can't answer becomes a text to the on-call manager with the caller's name, number and "
      "a one-line summary, so nobody waits on hold. Most practices see voicemail drop by about two thirds in the first month, "
      "and the front desk handles only the calls that need a person. Setup takes an afternoon: we import your FAQ, your "
      "calendar and your transfer rules, then run a week in shadow mode before it answers anything live.";
    NSString *veryLong = [NSString stringWithFormat:@"%@ %@ %@", longText, longText, longText];
    [a handle:@{@"type": @"card", @"id": @"c1", @"kind": @"ANSWER", @"source": @"our docs", @"title": q, @"text": veryLong, @"streaming": @NO, @"pos": @2, @"total": @2}];
    snap(a, dir, [pre stringByAppendingString:@"-b-long-wide-tall-light"], NSAppearanceNameAqua);
    snap(a, dir, [pre stringByAppendingString:@"-b-long-wide-tall-dark"], NSAppearanceNameDarkAqua);
    // (c) a medium answer: only widens (fits the base height at a wider width)
    [a handle:@{@"type": @"card", @"id": @"c2", @"kind": @"ANSWER", @"source": @"our docs", @"title": @"Do you integrate with Dentrix?",
                @"text": @"Yes, read and write, through the Dentrix API, including appointments and recalls.", @"streaming": @NO, @"pos": @3, @"total": @3}];
    snap(a, dir, [pre stringByAppendingString:@"-c-medium-wide"], NSAppearanceNameAqua);
    // (d) a short answer: back at the base
    [a handle:@{@"type": @"card", @"id": @"c3", @"kind": @"CARD", @"source": @"prepared", @"title": @"Price?", @"text": @"$299 a month.", @"streaming": @NO, @"pos": @4, @"total": @4}];
    snap(a, dir, [pre stringByAppendingString:@"-d-short-base"], NSAppearanceNameAqua);
    // (e) the engine's hint on ←: "3 / 7", over the top of the card
    [a handle:@{@"type": @"card", @"id": @"c4", @"kind": @"ANSWER", @"source": @"our docs", @"title": q, @"text": longText, @"streaming": @NO, @"pos": @3, @"total": @7}];
    [a handle:@{@"type": @"hint", @"text": @"3 / 7"}];
    snap(a, dir, [pre stringByAppendingString:@"-e-hint-light"], NSAppearanceNameAqua);
    snap(a, dir, [pre stringByAppendingString:@"-e-hint-dark"], NSAppearanceNameDarkAqua);
    [a handle:@{@"type": @"hint", @"text": @"Auto on"}];
    snap(a, dir, [pre stringByAppendingString:@"-e-hint-auto-dark"], NSAppearanceNameDarkAqua);
    // v8: idle compact; a short answer at a user-set wide width; a long answer; the assist-off hint
    NSPanel *p = [a valueForKey:@"panel"];
    NSString *v8 = @"panelv8";
    Assist *i = [Assist new];
    [i buildPanel];
    [i setValue:@YES forKey:@"_armed"];  // armed, no connection yet: the idle line
    [i handle:@{@"type": @"state", @"mode": @"manual", @"format": @"sentences", @"pos": @0, @"total": @0}];
    snap(i, dir, [v8 stringByAppendingString:@"-idle-compact"], NSAppearanceNameAqua);
    NSPanel *ip = [i valueForKey:@"panel"];
    NSRect f = ip.frame;
    [i setValue:@YES forKey:@"fitting"];  // stands in for inLiveResize: the drag's own resizes must not re-fit
    [ip setFrame:NSMakeRect(NSMinX(f), NSMaxY(f) - 300, 520, 300) display:NO];  // you drag it big and wide
    [i setValue:@NO forKey:@"fitting"];
    [i userResized];
    [i handle:@{@"type": @"card", @"id": @"c5", @"kind": @"CARD", @"source": @"prepared", @"title": @"Do you integrate with Dentrix?", @"text": @"Yes, read and write, through the Dentrix API.", @"streaming": @NO, @"pos": @1, @"total": @1}];
    snap(i, dir, [v8 stringByAppendingString:@"-short-wide-pref"], NSAppearanceNameAqua);
    [i handle:@{@"type": @"card", @"id": @"c6", @"kind": @"ANSWER", @"source": @"our docs", @"title": q, @"text": veryLong, @"streaming": @NO, @"pos": @2, @"total": @2}];
    snap(i, dir, [v8 stringByAppendingString:@"-long"], NSAppearanceNameAqua);
    [i handle:@{@"type": @"card", @"id": @"c7", @"kind": @"CARD", @"source": @"prepared", @"title": @"Price?", @"text": @"$299 a month.", @"streaming": @NO, @"pos": @3, @"total": @3}];
    snap(i, dir, [v8 stringByAppendingString:@"-short-after-long"], NSAppearanceNameAqua);
    Assist *o = [Assist new];
    [o showOffHint];
    snap(o, dir, [v8 stringByAppendingString:@"-off-hint"], NSAppearanceNameAqua);
    // v9: sentence mode puts each sentence / clause on its own line; the waiting-for-the-question placeholder
    Assist *v = [Assist new];
    [v buildPanel];
    @try { [v setValue:@YES forKey:@"noDebounce"]; } @catch (NSException *x) {}  // fit at once (no run loop here)
    [v handle:@{@"type": @"state", @"mode": @"manual", @"format": @"sentences", @"pos": @1, @"total": @1}];
    [v handle:@{@"type": @"card", @"id": @"s1", @"kind": @"ANSWER", @"source": @"our docs", @"title": q, @"text":
                  @"Calls past four seconds roll to the AI receptionist, e.g. after hours. It books, reschedules and quotes "
                   "pricing from your docs: about 2.5 times faster than voicemail. Anything else goes to the on-call manager; "
                   "nobody waits on hold. Setup takes an afternoon.", @"streaming": @NO, @"pos": @1, @"total": @1}];
    snap(v, dir, [pre stringByAppendingString:@"v9-sentences"], NSAppearanceNameAqua);
    [v handle:@{@"type": @"card", @"id": @"s2", @"kind": @"TERM", @"source": @"definition", @"title": @"EBITDA", @"text":
                  @"Earnings before interest, taxes, depreciation and amortization. It shows operating profit before financing "
                   "and accounting choices. Buyers often price a business as a multiple of it, e.g. 4 to 6 times.", @"streaming": @NO, @"pos": @2, @"total": @2}];
    snap(v, dir, [pre stringByAppendingString:@"v9-definition"], NSAppearanceNameAqua);
    [v handle:@{@"type": @"ack", @"id": @"k_9", @"title": @"", @"state": @"waiting_question"}];
    [[v valueForKey:@"dots"] setValue:@(M_PI / 2 + 0.9) forKey:@"phase"];
    snap(v, dir, [pre stringByAppendingString:@"v9-waiting-light"], NSAppearanceNameAqua);
    snap(v, dir, [pre stringByAppendingString:@"v9-waiting-dark"], NSAppearanceNameDarkAqua);
    [v handle:@{@"type": @"ack", @"id": @"k_9", @"title": @"What does onboarding look like for a three-location practice?"}];
    snap(v, dir, [pre stringByAppendingString:@"v9-waiting-then-question"], NSAppearanceNameAqua);
    // push-to-ask: held (red, mic, meter) and just released ("Got it…")
    Assist *h = [Assist new];
    [h buildPanel];
    [h handle:@{@"type": @"state", @"mode": @"manual", @"format": @"sentences", @"pos": @1, @"total": @1}];
    [h handle:@{@"type": @"card", @"id": @"p1", @"kind": @"CARD", @"source": @"prepared", @"title": @"Price?", @"text": @"$299 a month.", @"streaming": @NO, @"pos": @1, @"total": @1}];
    [h setValue:@0.45 forKey:@"pttTestLevel"];
    [h showPtt:YES];
    snap(h, dir, @"ptt-listening-light", NSAppearanceNameAqua);
    snap(h, dir, @"ptt-listening-dark", NSAppearanceNameDarkAqua);
    [h showPtt:NO];
    snap(h, dir, @"ptt-gotit-light", NSAppearanceNameAqua);
    // sized: a long card would enlarge the panel; the slab must keep the base size (default, then a small user size)
    NSString *longT = @"Calls past four seconds roll to the AI receptionist, e.g. after hours. It books, reschedules and quotes pricing from your docs: about 2.5 times faster than voicemail. Anything else goes to the on-call manager; nobody waits on hold. Setup takes an afternoon.";
    for (NSString *sz in @[@"default", @"small"]) {
      Assist *z = [Assist new];
      [z buildPanel];
      if ([sz isEqual:@"small"]) { [z setValue:[NSValue valueWithSize:NSMakeSize(260, 64)] forKey:@"baseSize"]; [[z valueForKey:@"panel"] setFrame:NSMakeRect(100, 500, 260, 64) display:NO]; }
      [z setValue:@YES forKey:@"noDebounce"];
      [z handle:@{@"type": @"state", @"mode": @"manual", @"format": @"sentences", @"pos": @1, @"total": @1}];
      [z handle:@{@"type": @"card", @"id": @"z1", @"kind": @"ANSWER", @"source": @"our docs", @"title": q, @"text": longT, @"streaming": @NO, @"pos": @1, @"total": @1}];
      [z setValue:@0.45 forKey:@"pttTestLevel"];
      [z showPtt:YES];
      snap(z, dir, [NSString stringWithFormat:@"ptt-listening-sized-%@-light", sz], NSAppearanceNameAqua);
      snap(z, dir, [NSString stringWithFormat:@"ptt-listening-sized-%@-dark", sz], NSAppearanceNameDarkAqua);
      [z showPtt:NO];
      snap(z, dir, [NSString stringWithFormat:@"ptt-gotit-sized-%@-light", sz], NSAppearanceNameAqua);
    }
    (void)p;
    for (NSString *k in @[@"LiveAssistPanelBase", @"LiveAssistPanelSize", @"NSWindow Frame LiveAssistPanel"]) [ud removeObjectForKey:k];
  }
  return 0;
}
