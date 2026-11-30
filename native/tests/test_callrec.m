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
    yes(app_loopback_url([NSURL URLWithString:@"http://127.0.0.1:12345/?token=fake"]), @"local Prep stays in app");
    yes(app_loopback_url([NSURL URLWithString:@"http://localhost:12345/"]), @"localhost stays in app");
    yes(!app_loopback_url([NSURL URLWithString:@"https://127.0.0.1.example.com/"]), @"lookalike host goes to browser");
    yes(!app_loopback_url([NSURL URLWithString:@"https://accounts.google.com/o/oauth2/auth"]), @"Google OAuth stays in browser");
    yes(!app_loopback_url([NSURL URLWithString:@"https://example.com/"]), @"external websites go to browser");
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
    if (oldConfig) setenv("CALLREC_CONFIG", oldConfig.UTF8String, 1); else unsetenv("CALLREC_CONFIG");
    if (oldDir) setenv("CALLREC_DIR", oldDir.UTF8String, 1); else unsetenv("CALLREC_DIR");
    [fm removeItemAtPath:root error:nil];

    yes(retry_delay(1) == 0.5 && retry_delay(2) == 1 && retry_delay(3) == 2 && retry_delay(4) == 4 && retry_delay(5) == 5 && retry_delay(40) == 5,
        @"backoff 0.5, 1, 2, 4, then 5 s");
    printf(fails ? "%d FAILED\n" : "all passed\n", fails);
  }
  return fails ? 1 : 0;
}
