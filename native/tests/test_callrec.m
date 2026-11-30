// Unit checks for callrec.m helpers that need no devices: sentence line breaks, pid liveness, umask, retry backoff.
//   native/tests/run.sh   (builds this and runs it, then the device-change harness)
#define main callrec_main
#include "../callrec.m"
#undef main

static int fails;
static void eq(NSString *got, NSString *want, NSString *what) {
  if (![got isEqual:want]) { fails++; printf("FAIL %s\n  got:  %s\n  want: %s\n", what.UTF8String, [got stringByReplacingOccurrencesOfString:@"\n" withString:@"⏎"].UTF8String, [want stringByReplacingOccurrencesOfString:@"\n" withString:@"⏎"].UTF8String); }
  else printf("ok   %s\n", what.UTF8String);
}
static void yes(BOOL v, NSString *what) { if (!v) { fails++; printf("FAIL %s\n", what.UTF8String); } else printf("ok   %s\n", what.UTF8String); }

int main(void) {
  @autoreleasepool {
    eq(sentence_lines(@"It costs $299 a month. Setup takes a day! Want a demo?"), @"It costs $299 a month.\nSetup takes a day!\nWant a demo?", @"sentence ends");
    eq(sentence_lines(@"Growth was 2.5 percent in the U.S. last year. Then it fell."), @"Growth was 2.5 percent in the U.S. last year.\nThen it fell.", @"numbers and U.S.");
    eq(sentence_lines(@"Use a store, e.g. Shopify. It works."), @"Use a store, e.g. Shopify.\nIt works.", @"e.g.");
    eq(sentence_lines(@"Ask Dr. Smith or J. Doe. Both know."), @"Ask Dr. Smith or J. Doe.\nBoth know.", @"titles and initials");
    eq(sentence_lines(@"See https://example.com/a.b?x=1 for details. Thanks."), @"See https://example.com/a.b?x=1 for details.\nThanks.", @"URL");
    eq(sentence_lines(@"Setup takes an afternoon: we import your FAQ and calendar. Done."), @"Setup takes an afternoon:\nwe import your FAQ and calendar.\nDone.", @"colon clause");
    eq(sentence_lines(@"Price: $299. Call at 3:30 today."), @"Price: $299.\nCall at 3:30 today.", @"short colon, time");
    eq(sentence_lines(@"It is fast; it is cheap."), @"It is fast;\nit is cheap.", @"semicolon");
    eq(sentence_lines(@"He said \"yes.\" Then left."), @"He said \"yes.\"\nThen left.", @"closing quote");
    eq(sentence_lines(@"lower case after. no break"), @"lower case after. no break", @"lowercase next word");
    eq(sentence_lines(@"Streaming text that ends mid. "), @"Streaming text that ends mid. ", @"trailing space while streaming");

    yes(!pid_alive(nil), @"missing pid is not alive");
    yes(!pid_alive(NSNull.null), @"null pid is not alive");
    yes(!pid_alive(@0), @"pid 0 is not alive");
    yes(!pid_alive(@(-1)), @"negative pid is not alive");
    yes(!pid_alive(@"abc"), @"garbage pid is not alive");
    yes(pid_alive(@(getpid())), @"own pid is alive");
    yes(pid_alive(@1), @"launchd (EPERM) is alive");
    pid_t c = fork();
    if (c == 0) _exit(0);
    waitpid(c, NULL, 0);
    yes(!pid_alive(@(c)), @"reaped child (ESRCH) is not alive");

    // Navigation stays inside the configured library, including when a filename tries to escape via a symlink.
    NSString *root = [NSTemporaryDirectory() stringByAppendingPathComponent:NSUUID.UUID.UUIDString];
    NSString *library = [root stringByAppendingPathComponent:@"calls"];
    NSString *outside = [root stringByAppendingPathComponent:@"outside"];
    NSFileManager *fm = NSFileManager.defaultManager;
    [fm createDirectoryAtPath:library withIntermediateDirectories:YES attributes:nil error:nil];
    [fm createDirectoryAtPath:outside withIntermediateDirectories:YES attributes:nil error:nil];
    [fm createSymbolicLinkAtPath:[library stringByAppendingPathComponent:@"escape"] withDestinationPath:outside error:nil];
    yes(app_local_file([NSURL fileURLWithPath:[library stringByAppendingPathComponent:@"index.html"]], library), @"library file stays in app");
    yes(app_local_file([NSURL fileURLWithPath:[library stringByAppendingPathComponent:@"fake-call/mic.m4a"]], library), @"call audio stays in app");
    yes(!app_local_file([NSURL fileURLWithPath:[library stringByAppendingString:@"-other/index.html"]], library), @"similar directory prefix is outside library");
    yes(!app_local_file([NSURL fileURLWithPath:[library stringByAppendingPathComponent:@"../outside/index.html"]], library), @"parent traversal is outside library");
    yes(!app_local_file([NSURL fileURLWithPath:[library stringByAppendingPathComponent:@"escape/index.html"]], library), @"symlink escape is outside library");
    NSURL *indexURL = [NSURL fileURLWithPath:[library stringByAppendingPathComponent:@"index.html"]];
    yes(app_library_file(indexURL, library), @"selection bridge accepts the library index");
    yes(!app_library_file([NSURL fileURLWithPath:[library stringByAppendingPathComponent:@"fake-call/index.html"]], library), @"selection bridge rejects a call's own HTML");
    yes(!app_library_file([NSURL fileURLWithPath:[library stringByAppendingPathComponent:@"escape/index.html"]], library), @"selection bridge rejects an escaping symlink");
    yes(!app_library_file([NSURL URLWithString:@"http://127.0.0.1:12345/index.html"], library), @"selection bridge rejects local web servers");
    yes(app_call_id(@"2026-11-30-123456"), @"canonical recorded call id is accepted");
    yes(!app_call_id(@"../2026-11-30-123456") && !app_call_id(@"latest") && !app_call_id(NSNull.null), @"native filing rejects traversal, aliases and null ids");
    yes(app_loopback_url([NSURL URLWithString:@"http://127.0.0.1:12345/?token=fake"]), @"local Prep stays in app");
    yes(app_loopback_url([NSURL URLWithString:@"http://localhost:12345/"]), @"localhost stays in app");
    yes(!app_loopback_url([NSURL URLWithString:@"https://127.0.0.1.example.com/"]), @"lookalike host goes to browser");
    yes(!app_loopback_url([NSURL URLWithString:@"https://accounts.google.com/o/oauth2/auth"]), @"Google OAuth stays in browser");
    yes(!app_loopback_url([NSURL URLWithString:@"https://example.com/"]), @"external websites go to browser");
    NSURL *prepOrigin = [NSURL URLWithString:@"http://127.0.0.1:12345/?token=fake"];
    yes(app_same_prep_origin([NSURL URLWithString:@"http://127.0.0.1:12345/cards"], prepOrigin), @"Prep navigation keeps its server origin");
    yes(!app_same_prep_origin([NSURL URLWithString:@"http://127.0.0.1:12346/cards"], prepOrigin), @"another local service cannot enter Prep");
    yes(!app_same_prep_origin([NSURL URLWithString:@"https://127.0.0.1:12345/cards"], prepOrigin), @"Prep origin includes the scheme");
    yes(app_external_web_url([NSURL URLWithString:@"https://meet.google.com/abc-defg-hij"]), @"meeting links accept HTTPS");
    yes(!app_external_web_url([NSURL URLWithString:@"javascript:alert(1)"]) &&
        !app_external_web_url([NSURL URLWithString:@"file:///tmp/meeting.html"]) &&
        !app_external_web_url([NSURL URLWithString:@"https://name:secret@example.com/"]), @"meeting links reject executable, local and credential-bearing URLs");

    NSArray *choices = app_project_choices(@[@{@"name": @"Research", @"target": @"Research"},
        @{@"name": @"CRM", @"target": NSNull.null}, @{@"name": @"Research", @"target": @"Research"}, NSNull.null]);
    yes([choices isEqual:@[@"personal", @"Research", @"CRM:key"]], @"project picker preserves builtin targets and hook key syntax");
    eq(app_project_target(@{@"integration": @"Research", @"key": @"Research"}, choices), @"Research", @"assigned builtin uses its plain project name");
    eq(app_project_target(@{@"integration": @"CRM", @"key": @"example.com"}, choices), @"CRM:example.com", @"assigned hook retains its filing key");
    eq(app_project_target(@{@"key": @"personal"}, choices), @"personal", @"personal assignment is selectable");

    NSCalendar *calendar = [[NSCalendar alloc] initWithCalendarIdentifier:NSCalendarIdentifierGregorian];
    calendar.timeZone = [NSTimeZone timeZoneWithName:@"America/New_York"];
    NSDateComponents *components = [NSDateComponents new];
    components.year = 2026; components.month = 11; components.day = 1; components.hour = 12;
    NSDate *now = [calendar dateFromComponents:components];  // daylight saving ends on this date
    double today = [calendar startOfDayForDate:now].timeIntervalSince1970;
    double tomorrow = [calendar dateByAddingUnit:NSCalendarUnitDay value:1 toDate:[calendar startOfDayForDate:now] options:0].timeIntervalSince1970;
    yes(app_meeting_section(@{@"start": @(today + 3600), @"end": @(today + 7200)}, now, calendar) == 0, @"today meeting is in Today");
    yes(app_meeting_section(@{@"start": @(tomorrow - 1800), @"end": @(tomorrow)}, now, calendar) == 0, @"Today uses calendar midnight across daylight saving");
    yes(app_meeting_section(@{@"start": @(today - 1800), @"end": @(today + 1800)}, now, calendar) == 0, @"overnight meeting spanning today is in Today");
    yes(app_meeting_section(@{@"start": @(tomorrow), @"end": @(tomorrow + 1800)}, now, calendar) == 1, @"tomorrow meeting is Upcoming");
    yes(app_meeting_section(@{@"start": @(today - 3600), @"end": @(today)}, now, calendar) == 2, @"meeting ending at today's midnight is Recent");
    NSString *oldConfig = NSProcessInfo.processInfo.environment[@"CALLREC_CONFIG"];
    NSString *oldDir = NSProcessInfo.processInfo.environment[@"CALLREC_DIR"];
    NSString *configPath = [root stringByAppendingPathComponent:@"config.json"];
    write_json(@{@"audio_dir": library}, configPath);
    setenv("CALLREC_CONFIG", configPath.UTF8String, 1);
    unsetenv("CALLREC_DIR");
    Bar *bar = [Bar new];
    eq(bar.audioDir, library, @"native library uses the isolated config directory");
    setenv("CALLREC_DIR", outside.UTF8String, 1);
    eq(bar.audioDir, outside, @"native library honors CALLREC_DIR like Python");
    setenv("CALLREC_DIR", library.UTF8String, 1);
    NSString *sid = @"2026-11-30-123456";
    NSString *callDir = [library stringByAppendingPathComponent:sid];
    [fm createDirectoryAtPath:callDir withIntermediateDirectories:YES attributes:nil error:nil];
    NSString *callMeta = [callDir stringByAppendingPathComponent:@"meta.json"];
    write_json(@{@"key": @"personal", @"event": @{@"title": @"Design review"}}, callMeta);
    eq([bar titleForCall:sid], @"Design review", @"menu uses the meeting title for a personal call");
    write_json(@{@"key": @"personal"}, callMeta);
    eq([bar titleForCall:sid], @"Personal", @"personal calls without meetings keep their title");
    write_json(@{@"key": @"Research", @"label": @"Research", @"event": @{@"title": @"Design review"}}, callMeta);
    eq([bar titleForCall:sid], @"Research", @"filed call menu keeps its project label");
    if (oldConfig) setenv("CALLREC_CONFIG", oldConfig.UTF8String, 1); else unsetenv("CALLREC_CONFIG");
    if (oldDir) setenv("CALLREC_DIR", oldDir.UTF8String, 1); else unsetenv("CALLREC_DIR");
    [fm removeItemAtPath:root error:nil];

    yes(retry_delay(1) == 0.5 && retry_delay(2) == 1 && retry_delay(3) == 2 && retry_delay(4) == 4 && retry_delay(5) == 5 && retry_delay(40) == 5,
        @"backoff 0.5, 1, 2, 4, then 5 s");
    printf(fails ? "%d FAILED\n" : "all passed\n", fails);
  }
  return fails ? 1 : 0;
}
