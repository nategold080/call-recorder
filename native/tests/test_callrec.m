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

    yes(retry_delay(1) == 0.5 && retry_delay(2) == 1 && retry_delay(3) == 2 && retry_delay(4) == 4 && retry_delay(5) == 5 && retry_delay(40) == 5,
        @"backoff 0.5, 1, 2, 4, then 5 s");
    printf(fails ? "%d FAILED\n" : "all passed\n", fails);
  }
  return fails ? 1 : 0;
}
