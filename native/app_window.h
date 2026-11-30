// The app's Calls / Prep window. Included after Bar and SetupWindow are declared in callrec.m.
// Recording and Live Assist remain owned by Bar; this window only owns its local Prep server.
#include <errno.h>
#include <stdlib.h>
#include <sys/stat.h>

static NSString *app_resolved_path(NSString *path) {
  NSString *parent = [NSURL fileURLWithPath:path].path;
  NSMutableArray *tail = [NSMutableArray array];
  for (;;) {
    char *resolved = realpath(parent.fileSystemRepresentation, NULL);
    if (resolved) {
      NSString *result = [NSString stringWithUTF8String:resolved];
      free(resolved);
      for (NSString *part in tail.reverseObjectEnumerator) result = [result stringByAppendingPathComponent:part];
      return result;
    }
    if (errno != ENOENT || parent.length <= 1) return nil;
    struct stat st;
    if (lstat(parent.fileSystemRepresentation, &st) == 0 && S_ISLNK(st.st_mode)) return nil;  // dangling link
    // Foundation leaves the whole path unresolved when its final file doesn't exist. Resolve the nearest
    // existing ancestor instead, so a missing file under an escaping symlink is still classified correctly.
    [tail addObject:parent.lastPathComponent];
    parent = parent.stringByDeletingLastPathComponent;
  }
}
static BOOL app_local_file(NSURL *url, NSString *audioDir) {
  if (!url.isFileURL || !audioDir.length) return NO;
  NSString *root = app_resolved_path(audioDir), *path = app_resolved_path(url.path);
  return root && path && ([path isEqual:root] || [path hasPrefix:[root stringByAppendingString:@"/"]]);
}
static BOOL app_loopback_url(NSURL *url) {
  NSString *scheme = url.scheme.lowercaseString, *host = url.host.lowercaseString;
  return ([scheme isEqual:@"http"] || [scheme isEqual:@"https"]) &&
    ([host isEqual:@"127.0.0.1"] || [host isEqual:@"localhost"] || [host isEqual:@"::1"] || [host isEqual:@"[::1]"]);
}

@interface AppWindow : NSObject <NSWindowDelegate, WKNavigationDelegate, WKUIDelegate>
- (instancetype)initWithBar:(Bar *)bar;
- (void)openCall:(NSString *)sid;
- (void)showPrep;
- (void)showSetupTab;
- (void)openURL:(NSURL *)url;
- (void)shutdown;
@end

@implementation AppWindow {
  __weak Bar *bar;
  NSWindow *win;
  NSSegmentedControl *tabs;
  WKWebView *callsView, *prepView;
  NSView *setupView;
  NSTextField *status;
  NSString *callsStatus, *prepStatus;
  BOOL buildingCalls, stopping;
  NSUInteger libraryRequest;
  NSString *wantedCall;
  NSTask *prepTask;
  NSPipe *prepInput;
  NSURL *prepURL;
}

- (instancetype)initWithBar:(Bar *)b {
  if ((self = [super init])) bar = b;
  return self;
}

- (WKWebView *)webView {
  WKWebViewConfiguration *config = [WKWebViewConfiguration new];
  // Keep local Prep's token cookie in this app session, separate from the system browser.
  config.websiteDataStore = WKWebsiteDataStore.nonPersistentDataStore;
  // The same HTML also runs in a browser. Its existing Calls/Prep buttons select the native tabs here, and are hidden
  // because the window's own Calls/Prep/Setup control already does that (two sets of tabs looked duplicated).
  NSString *script = @"for (const [id, tab] of [['bcalls', 'calls'], ['bprep', 'prep']]) {"
    "const b = document.getElementById(id); if (b) b.addEventListener('click', e => {"
    "e.preventDefault(); e.stopImmediatePropagation(); location.href = 'callrec-app://' + tab; }, true); }"
    "{ const n = document.getElementById('bcalls'); if (n && n.parentElement) n.parentElement.style.display = 'none'; }"
    // The Prep tab is its own view here, so the call list beside it is just clutter.
    "if (location.hostname === '127.0.0.1') { const s = document.getElementById('side'); if (s) s.style.display = 'none'; }";
  [config.userContentController addUserScript:[[WKUserScript alloc] initWithSource:script
      injectionTime:WKUserScriptInjectionTimeAtDocumentEnd forMainFrameOnly:YES]];
  WKWebView *view = [[WKWebView alloc] initWithFrame:NSZeroRect configuration:config];
  view.navigationDelegate = self;
  view.UIDelegate = self;
  return view;
}

- (void)build {
  win = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 1100, 760)
      styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskResizable
      backing:NSBackingStoreBuffered defer:NO];
  win.title = APP_NAME;
  win.minSize = NSMakeSize(760, 480);
  win.releasedWhenClosed = NO;
  win.delegate = self;
  [win center];
  [win setFrameAutosaveName:@"CallRecorderMainWindow"];
  tabs = [NSSegmentedControl segmentedControlWithLabels:@[@"Calls", @"Prep", @"Setup"]
      trackingMode:NSSegmentSwitchTrackingSelectOne target:self action:@selector(selectTab:)];
  tabs.selectedSegment = 0;
  tabs.segmentStyle = NSSegmentStyleRounded;
  NSButton *refresh = [NSButton buttonWithTitle:@"Refresh" target:self action:@selector(refresh:)];
  NSStackView *head = [NSStackView stackViewWithViews:@[tabs, [NSView new], refresh]];
  head.edgeInsets = NSEdgeInsetsMake(10, 16, 10, 16);
  head.spacing = 12;
  NSView *content = [NSView new];
  callsView = [self webView]; prepView = [self webView];
  setupView = [NSView new];  // filled with the Setup Checklist's content on first use
  for (NSView *v in @[callsView, prepView, setupView]) {
    v.translatesAutoresizingMaskIntoConstraints = NO;
    [content addSubview:v];
    [NSLayoutConstraint activateConstraints:@[
      [v.leadingAnchor constraintEqualToAnchor:content.leadingAnchor], [v.trailingAnchor constraintEqualToAnchor:content.trailingAnchor],
      [v.topAnchor constraintEqualToAnchor:content.topAnchor], [v.bottomAnchor constraintEqualToAnchor:content.bottomAnchor]]];
  }
  status = [NSTextField labelWithString:@""];
  status.font = [NSFont systemFontOfSize:11];
  status.textColor = NSColor.secondaryLabelColor;
  status.lineBreakMode = NSLineBreakByTruncatingTail;
  for (NSView *v in @[head, content, status]) {
    v.translatesAutoresizingMaskIntoConstraints = NO;
    [win.contentView addSubview:v];
  }
  [NSLayoutConstraint activateConstraints:@[
    [head.topAnchor constraintEqualToAnchor:win.contentView.topAnchor],
    [head.leadingAnchor constraintEqualToAnchor:win.contentView.leadingAnchor],
    [head.trailingAnchor constraintEqualToAnchor:win.contentView.trailingAnchor],
    [content.topAnchor constraintEqualToAnchor:head.bottomAnchor],
    [content.leadingAnchor constraintEqualToAnchor:win.contentView.leadingAnchor],
    [content.trailingAnchor constraintEqualToAnchor:win.contentView.trailingAnchor],
    [content.bottomAnchor constraintEqualToAnchor:status.topAnchor constant:-5],
    [status.leadingAnchor constraintEqualToAnchor:win.contentView.leadingAnchor constant:16],
    [status.trailingAnchor constraintEqualToAnchor:win.contentView.trailingAnchor constant:-16],
    [status.bottomAnchor constraintEqualToAnchor:win.contentView.bottomAnchor constant:-5]]];
  [self updateTab];
  [self buildMenu];
}

- (void)buildMenu {
  NSMenu *menu = [NSMenu new];
  NSMenu *(^submenu)(NSString *) = ^(NSString *title) {
    NSMenu *sub = [[NSMenu alloc] initWithTitle:title];
    [menu addItemWithTitle:title action:nil keyEquivalent:@""].submenu = sub;
    return sub;
  };
  NSMenu *app = submenu(APP_NAME);
  [app addItemWithTitle:[@"About " stringByAppendingString:APP_NAME] action:@selector(about) keyEquivalent:@""].target = bar;
  [app addItem:NSMenuItem.separatorItem];
  [app addItemWithTitle:[@"Hide " stringByAppendingString:APP_NAME] action:@selector(hide:) keyEquivalent:@"h"];
  [app addItemWithTitle:@"Show All" action:@selector(unhideAllApplications:) keyEquivalent:@""];
  [app addItem:NSMenuItem.separatorItem];
  [app addItemWithTitle:[@"Quit " stringByAppendingString:APP_NAME] action:@selector(terminate:) keyEquivalent:@"q"];
  NSMenu *file = submenu(@"File");
  [file addItemWithTitle:@"Open Call Library" action:@selector(openLibrary) keyEquivalent:@"l"].target = bar;
  [file addItemWithTitle:@"Prep Cards & Terms…" action:@selector(prepUI) keyEquivalent:@"p"].target = bar;
  [file addItemWithTitle:@"Setup Checklist…" action:@selector(showSetup) keyEquivalent:@","].target = bar;
  [file addItemWithTitle:@"Close Window" action:@selector(performClose:) keyEquivalent:@"w"];
  NSMenu *edit = submenu(@"Edit");
  for (NSArray *spec in @[@[@"Undo", @"undo:", @"z"], @[@"Cut", @"cut:", @"x"], @[@"Copy", @"copy:", @"c"],
                          @[@"Paste", @"paste:", @"v"], @[@"Select All", @"selectAll:", @"a"]])
    [edit addItemWithTitle:spec[0] action:NSSelectorFromString(spec[1]) keyEquivalent:spec[2]];
  NSMenu *windows = submenu(@"Window");
  [windows addItemWithTitle:@"Minimize" action:@selector(performMiniaturize:) keyEquivalent:@"m"];
  [windows addItemWithTitle:@"Zoom" action:@selector(performZoom:) keyEquivalent:@""];
  NSApp.windowsMenu = windows;
  NSApp.mainMenu = menu;
}

- (void)show {
  if (!win) [self build];
  [NSApp setActivationPolicy:NSApplicationActivationPolicyRegular];
  if (win.isMiniaturized) [win deminiaturize:nil];
  [win makeKeyAndOrderFront:nil];
  [NSApp activateIgnoringOtherApps:YES];
}
- (void)windowWillClose:(NSNotification *)note {
  [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];
}
- (void)updateTab {
  callsView.hidden = tabs.selectedSegment != 0;
  prepView.hidden = tabs.selectedSegment != 1;
  setupView.hidden = tabs.selectedSegment != 2;
  status.stringValue = tabs.selectedSegment == 0 ? callsStatus ?: @"" : tabs.selectedSegment == 1 ? prepStatus ?: @"" : @"";
}
- (void)selectTab:(id)sender {
  if (tabs.selectedSegment == 0) [self openCall:nil];
  else if (tabs.selectedSegment == 1) [self showPrep];
  else [self showSetupTab];
}
- (void)refresh:(id)sender {
  if (tabs.selectedSegment == 0) [self openCall:wantedCall];
  else if (tabs.selectedSegment == 1) {
    if (prepTask.running && prepURL) [prepView loadRequest:[NSURLRequest requestWithURL:prepURL]];
    else [self showPrep];
  } else [self showSetupTab];
}

- (void)showSetupTab {
  [self show];
  tabs.selectedSegment = 2;
  if (!setupView.subviews.count) {
    NSView *v = [bar setupContent];
    if (v) {
      v.translatesAutoresizingMaskIntoConstraints = NO;
      [setupView addSubview:v];
      [NSLayoutConstraint activateConstraints:@[
        [v.leadingAnchor constraintEqualToAnchor:setupView.leadingAnchor], [v.trailingAnchor constraintEqualToAnchor:setupView.trailingAnchor],
        [v.topAnchor constraintEqualToAnchor:setupView.topAnchor], [v.bottomAnchor constraintEqualToAnchor:setupView.bottomAnchor]]];
    }
  } else [bar setupContent];  // refresh
  [self updateTab];
}
- (void)openCall:(NSString *)sid {
  [self show];
  tabs.selectedSegment = 0;
  wantedCall = [sid copy];
  libraryRequest++;
  callsStatus = @"Loading calls…";
  [self updateTab];
  [self loadCalls];
}
- (void)loadCalls {
  if (buildingCalls || stopping) return;
  buildingCalls = YES;
  NSUInteger request = libraryRequest;
  NSString *root = [bar audioDir];
  NSString *requestedCall = wantedCall;
  NSArray *args = requestedCall ? @[@"open", requestedCall, @"--no-browser"] : @[@"open", @"--no-browser"];
  [bar call:args then:^(NSString *out, int code) {
    self->buildingCalls = NO;
    if (self->stopping) return;
    if (request != self->libraryRequest) { [self loadCalls]; return; }
    NSString *path = [out stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
    NSURL *url = path.isAbsolutePath ? [NSURL fileURLWithPath:path] : nil;
    if (code || !app_local_file(url, root) || ![NSFileManager.defaultManager fileExistsAtPath:path]) {
      self->callsStatus = [@"Could not open Calls. " stringByAppendingString:friendly_error(out)];
    } else {
      self->callsStatus = @"";
      // Prep can rebuild the shared index too. Keep an explicit call selection in the URL as well as the HTML.
      if (requestedCall.length && ![requestedCall isEqual:@"latest"]) {
        NSURLComponents *parts = [NSURLComponents componentsWithURL:url resolvingAgainstBaseURL:NO];
        parts.fragment = requestedCall;
        url = parts.URL;
      }
      [self->callsView loadFileURL:url allowingReadAccessToURL:[NSURL fileURLWithPath:root isDirectory:YES]];
    }
    [self updateTab];
  }];
}

- (void)showPrep {
  [self show];
  tabs.selectedSegment = 1;
  [self updateTab];
  if (prepTask) return;  // includes the startup interval: repeated clicks cannot spawn another server
  prepStatus = @"Opening Prep…";
  [self updateTab];
  NSTask *task = [bar taskFor:@[@"prep", @"ui", @"--no-browser", @"--exit-on-stdin-close"]];
  NSPipe *output = [NSPipe pipe];
  prepInput = [NSPipe pipe];
  task.standardInput = prepInput;
  task.standardOutput = output;
  task.standardError = output;
  prepTask = task;
  NSError *error = nil;
  if (![task launchAndReturnError:&error]) {
    prepTask = nil; prepInput = nil;
    prepStatus = [@"Could not open Prep. " stringByAppendingString:error.localizedDescription ?: @"Click Refresh to retry."];
    [self updateTab];
    return;
  }
  NSFileHandle *reader = output.fileHandleForReading;
  dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
    NSMutableData *line = [NSMutableData data];
    BOOL ready = NO;
    for (;;) {
      NSData *data = [reader availableData];
      if (!data.length) break;
      // The CLI prints one URL only after it has bound the listening socket. Drain remaining output, too.
      if (!ready && line.length < 16384) {
        [line appendBytes:data.bytes length:MIN(data.length, 16384 - line.length)];
        NSString *text = [[NSString alloc] initWithData:line encoding:NSUTF8StringEncoding];
        NSArray *lines = [text componentsSeparatedByString:@"\n"];
        for (NSUInteger i = 0; i + 1 < lines.count && !ready; i++) {
          NSURL *url = [NSURL URLWithString:lines[i]];
          if (app_loopback_url(url) && url.port && url.query.length) {
            ready = YES;
            dispatch_async(dispatch_get_main_queue(), ^{
              if (self->prepTask != task || self->stopping) return;
              self->prepURL = url;
              self->prepStatus = @"";
              [self->prepView loadRequest:[NSURLRequest requestWithURL:url]];
              [self updateTab];
            });
          }
        }
      }
    }
    [task waitUntilExit];
    [reader closeFile];
    dispatch_async(dispatch_get_main_queue(), ^{
      if (self->prepTask != task || self->stopping) return;
      self->prepTask = nil; self->prepInput = nil; self->prepURL = nil;
      self->prepStatus = ready ? @"Prep has stopped. Click Refresh to reopen it." :
        [@"Could not open Prep. " stringByAppendingString:friendly_error([[NSString alloc] initWithData:line encoding:NSUTF8StringEncoding])];
      [self updateTab];
    });
  });
  dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 15 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
    if (self->prepTask == task && !self->prepURL) {
      [self stopPrep];
      self->prepStatus = @"Prep did not start. Click Refresh to retry, or check Setup.";
      [self updateTab];
    }
  });
}

- (void)stopPrep {
  NSTask *task = prepTask;
  prepTask = nil; prepURL = nil;
  [prepInput.fileHandleForWriting closeFile];
  prepInput = nil;
  if (!task) return;
  if (task.running) [task terminate];
  // Reap the owned child before app termination. A broken server must not hold up Quit indefinitely.
  for (int i = 0; i < 100 && task.running; i++) usleep(10000);
  if (task.running) kill(task.processIdentifier, SIGKILL);
  [task waitUntilExit];
}
- (void)shutdown { stopping = YES; [self stopPrep]; }

- (void)openURL:(NSURL *)url {
  if (!url) return;
  if (app_local_file(url, bar.audioDir)) {
    if ([url.lastPathComponent isEqual:@"index.html"] && [url.fragment isEqual:@"prep"]) { [self showPrep]; return; }
    [self show]; tabs.selectedSegment = 0; [self updateTab];
    [callsView loadFileURL:url allowingReadAccessToURL:[NSURL fileURLWithPath:bar.audioDir isDirectory:YES]];
  } else if (app_loopback_url(url)) {
    [self show]; tabs.selectedSegment = 1; [self updateTab];
    [prepView loadRequest:[NSURLRequest requestWithURL:url]];
  } else [NSWorkspace.sharedWorkspace openURL:url];
}
- (void)webView:(WKWebView *)view decidePolicyForNavigationAction:(WKNavigationAction *)action
    decisionHandler:(void (^)(WKNavigationActionPolicy))decide {
  NSURL *url = action.request.URL;
  if ([url.scheme isEqual:@"callrec-app"]) {
    decide(WKNavigationActionPolicyCancel);
    if ([url.host isEqual:@"prep"]) [self showPrep];
    else if ([url.host isEqual:@"calls"]) [self openCall:nil];
    return;
  }
  BOOL local = app_local_file(url, bar.audioDir) || app_loopback_url(url) || [url.absoluteString isEqual:@"about:blank"];
  if (!local) {
    decide(WKNavigationActionPolicyCancel);
    // OAuth and external websites always use the system browser, never an embedded sign-in page.
    if (url) [NSWorkspace.sharedWorkspace openURL:url];
  } else if (!action.targetFrame) {
    decide(WKNavigationActionPolicyCancel);
    [self openURL:url];
  } else decide(WKNavigationActionPolicyAllow);
}
- (WKWebView *)webView:(WKWebView *)view createWebViewWithConfiguration:(WKWebViewConfiguration *)configuration
    forNavigationAction:(WKNavigationAction *)action windowFeatures:(WKWindowFeatures *)features {
  [self openURL:action.request.URL];
  return nil;
}
- (void)webView:(WKWebView *)view didFailProvisionalNavigation:(WKNavigation *)navigation withError:(NSError *)error {
  if (error.code == NSURLErrorCancelled) return;
  NSString *message = [@"Could not load this page. Click Refresh to retry. " stringByAppendingString:error.localizedDescription];
  if (view == callsView) callsStatus = message; else prepStatus = message;
  [self updateTab];
}
- (void)webView:(WKWebView *)view didFailNavigation:(WKNavigation *)navigation withError:(NSError *)error {
  [self webView:view didFailProvisionalNavigation:navigation withError:error];
}
- (void)webView:(WKWebView *)view didFinishNavigation:(WKNavigation *)navigation {
  if (view == callsView) callsStatus = @""; else prepStatus = @"";
  [self updateTab];
}
- (void)webViewWebContentProcessDidTerminate:(WKWebView *)view {
  if (view == callsView) callsStatus = @"Calls stopped responding. Click Refresh to reload.";
  else prepStatus = @"Prep stopped responding. Click Refresh to reload.";
  [self updateTab];
}
- (void)webView:(WKWebView *)view runJavaScriptConfirmPanelWithMessage:(NSString *)message
    initiatedByFrame:(WKFrameInfo *)frame completionHandler:(void (^)(BOOL))completion {
  NSAlert *alert = [NSAlert new];
  alert.messageText = message;
  [alert addButtonWithTitle:@"OK"]; [alert addButtonWithTitle:@"Cancel"];
  [alert beginSheetModalForWindow:win completionHandler:^(NSModalResponse result) { completion(result == NSAlertFirstButtonReturn); }];
}
- (void)webView:(WKWebView *)view runJavaScriptAlertPanelWithMessage:(NSString *)message
    initiatedByFrame:(WKFrameInfo *)frame completionHandler:(void (^)(void))completion {
  NSAlert *alert = [NSAlert new];
  alert.messageText = message;
  [alert beginSheetModalForWindow:win completionHandler:^(NSModalResponse result) { completion(); }];
}
- (void)webView:(WKWebView *)view runOpenPanelWithParameters:(WKOpenPanelParameters *)parameters
    initiatedByFrame:(WKFrameInfo *)frame completionHandler:(void (^)(NSArray<NSURL *> *))completion {
  NSOpenPanel *panel = [NSOpenPanel openPanel];
  panel.allowsMultipleSelection = parameters.allowsMultipleSelection;
  panel.canChooseDirectories = parameters.allowsDirectories;
  panel.canChooseFiles = YES;
  [panel beginSheetModalForWindow:win completionHandler:^(NSModalResponse result) { completion(result == NSModalResponseOK ? panel.URLs : nil); }];
}
@end
