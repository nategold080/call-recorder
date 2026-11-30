// Feeds fake Accessibility labels through callrec.m's mute_from_label and the poll_mute span rule (mirrored here, so
// callrec.m stays untouched). Built and run by tests/test_mute_ax.py; prints PASS/FAIL lines, exits non-zero on failure.
#define main callrec_main
#include "../native/callrec.m"
#undef main

static int failures;
static void check(BOOL ok, NSString *what) {
  printf("%s %s\n", ok ? "PASS" : "FAIL", what.UTF8String);
  if (!ok) failures++;
}

// The same open/close rule as poll_mute: muted opens a span unless one is open, live closes it, -1 keeps the state.
static void feed(NSMutableArray *spans, int m, double t) {
  if (m < 0) return;
  NSMutableDictionary *open = [spans.lastObject[@"end"] isKindOfClass:NSNull.class] ? spans.lastObject : nil;
  if (m == 1 && !open) [spans addObject:[@{@"start": @(t), @"end": [NSNull null]} mutableCopy]];
  if (m == 0 && open) open[@"end"] = @(t);
}

int main(void) {
  @autoreleasepool {
    // Meet's button names the action: "Turn off microphone" = live now, "Turn on microphone" = muted now.
    check(mute_from_label(@"Chrome", @"Turn off microphone") == 0, @"Meet 'Turn off microphone' -> live (0)");
    check(mute_from_label(@"Chrome", @"Turn on microphone (⌘ + d)") == 1, @"Meet 'Turn on microphone (⌘ + d)' -> muted (1)");
    check(mute_from_label(@"Chrome", @"Mute test participant's microphone") == -1, @"Meet 'Mute <other>'s microphone' -> -1");
    check(mute_from_label(@"Chrome", @"You can't unmute someone else") == -1, @"Meet 'You can't unmute someone else' -> -1");
    check(mute_from_label(@"Chrome", @"Your microphone is off.") == -1, @"Meet status text -> -1");
    check(mute_from_label(@"Zoom", @"Unmute audio") == 1, @"Zoom 'Unmute audio' -> muted (1)");
    check(mute_from_label(@"Zoom", @"Mute audio") == 0, @"Zoom 'Mute audio' -> live (0)");
    check(mute_from_label(@"Zoom", @"Mute") == -1, @"Zoom bare 'Mute' (another participant) -> -1");

    // Synthetic label sequence: one span [101.1, 269.1].
    NSArray *seq = @[@[@1.1, @"Turn off microphone"], @[@38.1, @"3:10"], @[@69.1, @"Mute test participant's microphone"],
                     @[@101.1, @"Turn on microphone (⌘ + d)"], @[@105.1, @"Are you talking? Your mic is off."], @[@150.0, @""],
                     @[@200.0, @"Turn on microphone (⌘ + d)"], @[@267.1, @"You can't unmute someone else"],
                     @[@269.1, @"Turn off microphone (⌘ + d)"], @[@270.1, @"Your microphone is on."], @[@300.0, @"Turn off microphone"]];
    NSMutableArray *spans = [NSMutableArray array];
    for (NSArray *r in seq) feed(spans, mute_from_label(@"Chrome", r[1]), [r[0] doubleValue]);
    BOOL one = spans.count == 1 && fabs([spans[0][@"start"] doubleValue] - 101.1) < 1e-9 &&
               [spans[0][@"end"] isKindOfClass:NSNumber.class] && fabs([spans[0][@"end"] doubleValue] - 269.1) < 1e-9;
    check(one, [NSString stringWithFormat:@"Meet sequence -> one span [101.1, 269.1] (got %@)",
                                          [spans componentsJoinedByString:@" "].description]);
    // Unknown readings never open or close a span; a span still open at the end stays open.
    NSMutableArray *s2 = [NSMutableArray array];
    feed(s2, 1, 5); feed(s2, -1, 6); feed(s2, 1, 7);
    check(s2.count == 1 && [s2[0][@"end"] isKindOfClass:NSNull.class], @"repeat muted / -1 keep one open span");
  }
  printf("%s\n", failures ? "FAILED" : "OK");
  return failures ? 1 : 0;
}
