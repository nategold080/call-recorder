// The app's Calls / Meetings / Prep window. Included after Bar and SetupWindow are declared in callrec.m.
// Recording and Live Assist remain owned by Bar; this window only owns its local Prep server.
#include <errno.h>
#include <math.h>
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
static BOOL app_library_file(NSURL *url, NSString *audioDir) {
  return app_local_file(url, audioDir) && [app_resolved_path(url.path)
      isEqual:app_resolved_path([audioDir stringByAppendingPathComponent:@"index.html"])];
}
static BOOL app_call_id(id value) {
  NSString *sid = S(value);
  return sid.length == 17 && [sid rangeOfString:@"^[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{6}$"
      options:NSRegularExpressionSearch].location == 0;
}
static BOOL app_external_web_url(NSURL *url) {
  NSString *scheme = url.scheme.lowercaseString;
  return ([scheme isEqual:@"https"] || [scheme isEqual:@"http"]) && url.host.length && !url.user && !url.password;
}
static BOOL app_same_prep_origin(NSURL *url, NSURL *origin) {
  return app_loopback_url(url) && app_loopback_url(origin) &&
      [url.scheme.lowercaseString isEqual:origin.scheme.lowercaseString] &&
      [url.host.lowercaseString isEqual:origin.host.lowercaseString] &&
      (url.port == origin.port || [url.port isEqual:origin.port]);
}
static NSArray<NSString *> *app_project_choices(NSArray *projects) {
  NSMutableArray *choices = [NSMutableArray arrayWithObject:@"personal"];
  for (id value in projects) {
    NSDictionary *p = D(value);
    NSString *name = S(p[@"name"]);
    if (!name) continue;
    NSString *target = S(p[@"target"]) ?: [name stringByAppendingString:@":key"];
    if (![choices containsObject:target]) [choices addObject:target];
  }
  return choices;
}
static NSString *app_project_target(NSDictionary *meta, NSArray *choices) {
  NSString *key = S(meta[@"key"]), *integration = S(meta[@"integration"]);
  if ([key isEqual:@"personal"]) return @"personal";
  if (integration && key) {
    if ([choices containsObject:integration]) return integration;
    return [NSString stringWithFormat:@"%@:%@", integration, key];
  }
  return key ?: @"";
}
static NSString *app_project_hint(void) {
  return @"Assigning changes where future updates are filed; prior project copies remain. Personal keeps future updates in your local library. For project:key, replace key with the contact or filing key.";
}
// Today includes a meeting spanning midnight; the other sections show future days and past days.
static NSInteger app_meeting_section(NSDictionary *meeting, NSDate *now, NSCalendar *calendar) {
  double today = [calendar startOfDayForDate:now].timeIntervalSince1970;
  double tomorrow = [calendar dateByAddingUnit:NSCalendarUnitDay value:1
      toDate:[calendar startOfDayForDate:now] options:0].timeIntervalSince1970;
  double start = [meeting[@"start"] doubleValue], end = [meeting[@"end"] doubleValue];
  if (start < tomorrow && (start >= today || end > today)) return 0;
  return start >= tomorrow ? 1 : 2;
}

// WKUserContentController retains its handler. Forward weakly so closing the app can release this window.
@interface AppSelectionBridge : NSObject <WKScriptMessageHandler>
@property (nonatomic, weak) id<WKScriptMessageHandler> target;
@end
@implementation AppSelectionBridge
- (void)userContentController:(WKUserContentController *)controller didReceiveScriptMessage:(WKScriptMessage *)message {
  [self.target userContentController:controller didReceiveScriptMessage:message];
}
@end

@interface AppWindow : NSObject <NSWindowDelegate, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler>
- (instancetype)initWithBar:(Bar *)bar;
- (void)openCall:(NSString *)sid;
- (void)showMeetings;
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
  NSView *callsPane, *setupView;
  NSScrollView *meetingsView;
  NSStackView *meetingRows;
  NSTextField *status;
  NSTextField *selectedCallLabel, *projectMessage;
  NSComboBox *projectPicker;
  NSButton *assignButton;
  NSArray *projectChoices;
  NSString *callsStatus, *meetingsStatus, *prepStatus;
  NSString *selectedCall, *startingMeeting;
  NSArray *meetings;
  BOOL loadingMeetings, calendarConnected, loadingProjects, filingCall;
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

- (WKWebView *)webViewForCalls:(BOOL)isCalls {
  WKWebViewConfiguration *config = [WKWebViewConfiguration new];
  // Keep local Prep's token cookie in this app session, separate from the system browser.
  config.websiteDataStore = WKWebsiteDataStore.nonPersistentDataStore;
  // The same HTML also runs in a browser. Its existing Calls/Prep buttons select the native tabs here, and are hidden
  // because the window's own tab control already does that.
  NSString *script = @"for (const [id, tab] of [['bcalls', 'calls'], ['bprep', 'prep']]) {"
    "const b = document.getElementById(id); if (b) b.addEventListener('click', e => {"
    "e.preventDefault(); e.stopImmediatePropagation(); location.href = 'callrec-app://' + tab; }, true); }"
    "{ const n = document.getElementById('bcalls'); if (n && n.parentElement) n.parentElement.style.display = 'none'; }"
    // The Prep tab is its own view here, so the call list beside it is just clutter.
    "if (location.hostname === '127.0.0.1') { const s = document.getElementById('side'); if (s) s.style.display = 'none'; }";
  [config.userContentController addUserScript:[[WKUserScript alloc] initWithSource:script
      injectionTime:WKUserScriptInjectionTimeAtDocumentEnd forMainFrameOnly:YES]];
  if (isCalls) {
    AppSelectionBridge *bridge = [AppSelectionBridge new];
    bridge.target = self;
    [config.userContentController addScriptMessageHandler:bridge name:@"callrecSelection"];
    // route() selects the first call on a wide window even when the hash is empty. Read that selection too.
    NSString *selection = @"(() => { const sync = () => {"
      "const id = typeof cur === 'string' ? cur : '';"
      "const c = typeof CALLS !== 'undefined' && Array.isArray(CALLS) ? CALLS.find(c => c.id === id) : null;"
      "window.webkit.messageHandlers.callrecSelection.postMessage({id: c ? c.id : '', title: c ? (c.title || c.company) : ''});"
      "}; addEventListener('hashchange', () => setTimeout(sync, 0)); sync(); })();";
    [config.userContentController addUserScript:[[WKUserScript alloc] initWithSource:selection
        injectionTime:WKUserScriptInjectionTimeAtDocumentEnd forMainFrameOnly:YES]];
  }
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
  tabs = [NSSegmentedControl segmentedControlWithLabels:@[@"Calls", @"Meetings", @"Prep", @"Setup"]
      trackingMode:NSSegmentSwitchTrackingSelectOne target:self action:@selector(selectTab:)];
  tabs.selectedSegment = 0;
  tabs.segmentStyle = NSSegmentStyleRounded;
  NSButton *refresh = [NSButton buttonWithTitle:@"Refresh" target:self action:@selector(refresh:)];
  NSStackView *head = [NSStackView stackViewWithViews:@[tabs, [NSView new], refresh]];
  head.edgeInsets = NSEdgeInsetsMake(10, 16, 10, 16);
  head.spacing = 12;
  NSView *content = [NSView new];
  callsView = [self webViewForCalls:YES]; prepView = [self webViewForCalls:NO];
  callsPane = [self buildCallsPane];
  meetingsView = [self buildMeetingsPane];
  setupView = [NSView new];  // filled with the Setup Checklist's content on first use
  for (NSView *v in @[callsPane, meetingsView, prepView, setupView]) {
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

- (NSView *)buildCallsPane {
  NSView *pane = [NSView new];
  selectedCallLabel = [NSTextField labelWithString:@"Select a recorded call to assign it to a project."];
  selectedCallLabel.font = [NSFont systemFontOfSize:12 weight:NSFontWeightMedium];
  selectedCallLabel.lineBreakMode = NSLineBreakByTruncatingTail;
  projectPicker = [NSComboBox new];
  projectPicker.editable = YES;
  projectPicker.completes = NO;
  projectPicker.placeholderString = @"Choose a project, or enter project:key";
  projectPicker.accessibilityLabel = @"Project for selected call";
  [projectPicker addItemWithObjectValue:@"personal"];
  projectPicker.stringValue = @"personal";
  assignButton = [NSButton buttonWithTitle:@"Assign Project" target:self action:@selector(assignProject:)];
  assignButton.enabled = NO;
  NSStackView *pick = [NSStackView stackViewWithViews:@[
      [NSTextField labelWithString:@"Project:"], projectPicker, assignButton]];
  pick.spacing = 10;
  [projectPicker setContentHuggingPriority:NSLayoutPriorityDefaultLow forOrientation:NSLayoutConstraintOrientationHorizontal];
  projectMessage = [NSTextField wrappingLabelWithString:app_project_hint()];
  projectMessage.font = [NSFont systemFontOfSize:11];
  projectMessage.textColor = NSColor.secondaryLabelColor;
  NSStackView *header = [NSStackView stackViewWithViews:@[selectedCallLabel, pick, projectMessage]];
  header.orientation = NSUserInterfaceLayoutOrientationVertical;
  header.alignment = NSLayoutAttributeLeading;
  header.spacing = 6;
  header.edgeInsets = NSEdgeInsetsMake(10, 16, 10, 16);
  for (NSView *v in @[header, callsView]) {
    v.translatesAutoresizingMaskIntoConstraints = NO;
    [pane addSubview:v];
  }
  [NSLayoutConstraint activateConstraints:@[
    [header.topAnchor constraintEqualToAnchor:pane.topAnchor],
    [header.leadingAnchor constraintEqualToAnchor:pane.leadingAnchor],
    [header.trailingAnchor constraintEqualToAnchor:pane.trailingAnchor],
    [selectedCallLabel.widthAnchor constraintEqualToAnchor:header.widthAnchor constant:-32],
    [pick.widthAnchor constraintEqualToAnchor:header.widthAnchor constant:-32],
    [projectMessage.widthAnchor constraintEqualToAnchor:header.widthAnchor constant:-32],
    [projectPicker.widthAnchor constraintGreaterThanOrEqualToConstant:240],
    [callsView.topAnchor constraintEqualToAnchor:header.bottomAnchor],
    [callsView.leadingAnchor constraintEqualToAnchor:pane.leadingAnchor],
    [callsView.trailingAnchor constraintEqualToAnchor:pane.trailingAnchor],
    [callsView.bottomAnchor constraintEqualToAnchor:pane.bottomAnchor]]];
  return pane;
}

- (NSScrollView *)buildMeetingsPane {
  NSScrollView *scroll = [NSScrollView new];
  scroll.hasVerticalScroller = YES;
  scroll.drawsBackground = NO;
  NSView *doc = [SetupFlipped new];
  doc.translatesAutoresizingMaskIntoConstraints = NO;
  meetingRows = [NSStackView new];
  meetingRows.orientation = NSUserInterfaceLayoutOrientationVertical;
  meetingRows.alignment = NSLayoutAttributeLeading;
  meetingRows.spacing = 12;
  meetingRows.edgeInsets = NSEdgeInsetsMake(18, 24, 24, 24);
  meetingRows.translatesAutoresizingMaskIntoConstraints = NO;
  [doc addSubview:meetingRows];
  scroll.documentView = doc;
  [NSLayoutConstraint activateConstraints:@[
    [meetingRows.leadingAnchor constraintEqualToAnchor:doc.leadingAnchor],
    [meetingRows.trailingAnchor constraintEqualToAnchor:doc.trailingAnchor],
    [meetingRows.topAnchor constraintEqualToAnchor:doc.topAnchor],
    [meetingRows.bottomAnchor constraintEqualToAnchor:doc.bottomAnchor],
    [doc.widthAnchor constraintEqualToAnchor:scroll.contentView.widthAnchor]]];
  return scroll;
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
  [file addItemWithTitle:@"Meetings…" action:@selector(showMeetings) keyEquivalent:@""].target = self;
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
  callsPane.hidden = tabs.selectedSegment != 0;
  meetingsView.hidden = tabs.selectedSegment != 1;
  prepView.hidden = tabs.selectedSegment != 2;
  setupView.hidden = tabs.selectedSegment != 3;
  status.stringValue = tabs.selectedSegment == 0 ? callsStatus ?: @"" :
      tabs.selectedSegment == 1 ? meetingsStatus ?: @"" : tabs.selectedSegment == 2 ? prepStatus ?: @"" : @"";
}
- (void)selectTab:(id)sender {
  if (tabs.selectedSegment == 0) [self openCall:nil];
  else if (tabs.selectedSegment == 1) [self showMeetings];
  else if (tabs.selectedSegment == 2) [self showPrep];
  else [self showSetupTab];
}
- (void)refresh:(id)sender {
  if (tabs.selectedSegment == 0) [self openCall:selectedCall ?: wantedCall];
  else if (tabs.selectedSegment == 1) [self loadMeetings];
  else if (tabs.selectedSegment == 2) {
    if (prepTask.running && prepURL) [prepView loadRequest:[NSURLRequest requestWithURL:prepURL]];
    else [self showPrep];
  } else [self showSetupTab];
}

- (void)showSetupTab {
  [self show];
  tabs.selectedSegment = 3;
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

- (void)clearCallSelection {
  selectedCall = nil;
  selectedCallLabel.stringValue = @"Select a recorded call to assign it to a project.";
  assignButton.enabled = NO;
}
- (void)userContentController:(WKUserContentController *)controller didReceiveScriptMessage:(WKScriptMessage *)message {
  // A transcript, another local service, or an iframe must never choose the call that a native action will file.
  if (stopping || buildingCalls || message.webView != callsView || !message.frameInfo.isMainFrame ||
      ![message.name isEqual:@"callrecSelection"] || !app_library_file(message.frameInfo.request.URL, bar.audioDir) ||
      !app_library_file(callsView.URL, bar.audioDir)) return;
  NSDictionary *body = D(message.body);
  if (!app_call_id(body[@"id"])) { [self clearCallSelection]; return; }
  BOOL changed = ![selectedCall isEqual:body[@"id"]];
  selectedCall = [body[@"id"] copy];
  if (changed) projectPicker.stringValue = app_project_target([bar metaFor:selectedCall], projectChoices);
  selectedCallLabel.stringValue = [NSString stringWithFormat:@"Selected call: %@ · %@", S(body[@"title"]) ?: @"Recorded call", selectedCall];
  assignButton.enabled = !loadingProjects && !filingCall && !buildingCalls;
}
- (void)loadProjects {
  if (loadingProjects || stopping) return;
  loadingProjects = YES;
  assignButton.enabled = NO;
  projectMessage.stringValue = @"Loading projects…";
  [bar call:@[@"projects", @"list", @"--json"] then:^(NSString *out, int code) {
    self->loadingProjects = NO;
    if (self->stopping) return;
    id json = [NSJSONSerialization JSONObjectWithData:[out dataUsingEncoding:NSUTF8StringEncoding] ?: NSData.data options:0 error:nil];
    if (code || ![json isKindOfClass:NSArray.class]) {
      self->projectMessage.stringValue = [@"Could not load projects. " stringByAppendingString:
          code ? friendly_error(out) : @"Click Refresh to retry. You can still enter a project target."];
    } else {
      NSString *typed = self->projectPicker.stringValue;
      NSDictionary *meta = self->selectedCall ? [self->bar metaFor:self->selectedCall] : nil;
      NSString *previous = app_project_target(meta, self->projectChoices);
      [self->projectPicker removeAllItems];
      self->projectChoices = app_project_choices(json);
      [self->projectPicker addItemsWithObjectValues:self->projectChoices];
      self->projectPicker.stringValue = self->selectedCall && [typed isEqual:previous] ? app_project_target(meta, self->projectChoices) : typed;
      self->projectMessage.stringValue = [json count] ? app_project_hint() :
          [@"No projects registered yet. Create one with callrec projects init. " stringByAppendingString:app_project_hint()];
    }
    self->assignButton.enabled = self->selectedCall.length && !self->filingCall && !self->buildingCalls;
  }];
}
- (void)assignProject:(id)sender {
  if (filingCall || !app_call_id(selectedCall) || !app_library_file(callsView.URL, bar.audioDir)) return;
  NSString *target = [projectPicker.stringValue stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
  if (!target.length) {
    projectMessage.stringValue = @"Choose a project, enter project:key, or choose personal.";
    return;
  }
  NSString *sid = selectedCall;
  filingCall = YES;
  assignButton.enabled = NO;
  assignButton.title = @"Assigning…";
  projectMessage.stringValue = [NSString stringWithFormat:@"Assigning %@ to %@…", sid, target];
  [bar call:@[@"file", sid, target] then:^(NSString *out, int code) {
    self->filingCall = NO;
    if (self->stopping) return;
    self->assignButton.title = @"Assign Project";
    self->assignButton.enabled = self->selectedCall.length && !self->loadingProjects && !self->buildingCalls;
    if (code) {
      self->projectMessage.stringValue = [@"Could not assign this call. " stringByAppendingString:friendly_error(out)];
      return;
    }
    self->projectMessage.stringValue = [NSString stringWithFormat:@"Assigned %@ to %@. Prior project copies remain; future updates use this target.", sid, target];
    // The user may have selected another call while the hook was running. Refresh without changing that selection.
    if (self->tabs.selectedSegment == 0) {
      self->wantedCall = self->selectedCall ?: sid;
      self->libraryRequest++;
      [self clearCallSelection];
      self->callsStatus = @"Refreshing calls…";
      [self updateTab];
      [self loadCalls];
    }
  }];
}

- (void)showMeetings {
  [self show];
  tabs.selectedSegment = 1;
  [self updateTab];
  [self loadMeetings];
}
- (void)addMeetingView:(NSView *)view {
  [meetingRows addArrangedSubview:view];
  view.translatesAutoresizingMaskIntoConstraints = NO;
  [view.widthAnchor constraintEqualToAnchor:meetingRows.widthAnchor constant:-48].active = YES;
}
- (NSTextField *)meetingLabel:(NSString *)text size:(CGFloat)size weight:(NSFontWeight)weight {
  NSTextField *label = [NSTextField wrappingLabelWithString:text];
  label.font = [NSFont systemFontOfSize:size weight:weight];
  return label;
}
- (NSString *)timeForMeeting:(NSDictionary *)meeting {
  NSDate *start = [NSDate dateWithTimeIntervalSince1970:[meeting[@"start"] doubleValue]];
  NSDate *end = [NSDate dateWithTimeIntervalSince1970:[meeting[@"end"] doubleValue]];
  NSDateFormatter *date = [NSDateFormatter new];
  date.dateStyle = NSDateFormatterMediumStyle;
  date.timeStyle = NSDateFormatterShortStyle;
  date.doesRelativeDateFormatting = YES;
  NSDateFormatter *time = [NSDateFormatter new];
  time.timeStyle = NSDateFormatterShortStyle;
  NSString *until = [NSCalendar.currentCalendar isDate:start inSameDayAsDate:end] ? [time stringFromDate:end] : [date stringFromDate:end];
  return [NSString stringWithFormat:@"%@ – %@", [date stringFromDate:start], until];
}
- (NSView *)rowForMeeting:(NSDictionary *)meeting {
  NSTextField *title = [self meetingLabel:S(meeting[@"title"]) ?: @"Untitled meeting" size:16 weight:NSFontWeightSemibold];
  NSTextField *time = [self meetingLabel:[self timeForMeeting:meeting] size:12 weight:NSFontWeightRegular];
  time.textColor = NSColor.secondaryLabelColor;
  NSMutableArray *names = [NSMutableArray array];
  for (id value in [meeting[@"attendees"] isKindOfClass:NSArray.class] ? meeting[@"attendees"] : @[]) {
    NSDictionary *a = D(value);
    NSString *name = S(a[@"name"]), *email = S(a[@"email"]);
    NSString *text = name && email ? [NSString stringWithFormat:@"%@ <%@>", name, email] : name ?: email;
    if (text) [names addObject:[text stringByAppendingString:[a[@"self"] respondsToSelector:@selector(boolValue)] && [a[@"self"] boolValue] ? @" (you)" : @""]];
  }
  NSTextField *people = [self meetingLabel:names.count ? [@"Attendees: " stringByAppendingString:[names componentsJoinedByString:@", "]] :
      @"No attendees listed" size:12 weight:NSFontWeightRegular];
  people.textColor = NSColor.secondaryLabelColor;
  BOOL starting = [startingMeeting isEqual:meeting[@"id"]];
  NSButton *record = [NSButton buttonWithTitle:starting ? @"Starting…" : @"Record" target:self action:@selector(recordMeeting:)];
  record.identifier = meeting[@"id"];
  record.enabled = !startingMeeting && !loadingMeetings;
  NSMutableArray *actions = [NSMutableArray arrayWithObject:record];
  NSMutableArray *callIds = [NSMutableArray array];
  for (id sid in [meeting[@"call_ids"] isKindOfClass:NSArray.class] ? meeting[@"call_ids"] : @[]) if (app_call_id(sid)) [callIds addObject:sid];
  if ([meeting[@"recorded"] boolValue] || callIds.count) {
    NSTextField *recorded = [NSTextField labelWithString:callIds.count > 1 ? [NSString stringWithFormat:@"Recorded · %lu calls", (unsigned long)callIds.count] : @"Recorded"];
    recorded.textColor = NSColor.systemGreenColor;
    [actions addObject:recorded];
    if (callIds.count) {
      NSButton *open = [NSButton buttonWithTitle:@"Open recorded call" target:self action:@selector(openRecordedMeeting:)];
      open.identifier = [[callIds sortedArrayUsingSelector:@selector(compare:)] lastObject];
      open.toolTip = @"Open the most recent recording of this meeting";
      [actions addObject:open];
    }
  }
  NSStackView *buttons = [NSStackView stackViewWithViews:actions];
  buttons.spacing = 10;
  NSStackView *row = [NSStackView stackViewWithViews:@[title, time, people, buttons]];
  row.orientation = NSUserInterfaceLayoutOrientationVertical;
  row.alignment = NSLayoutAttributeLeading;
  row.spacing = 7;
  row.edgeInsets = NSEdgeInsetsMake(14, 16, 14, 16);
  row.wantsLayer = YES;
  row.layer.cornerRadius = 8;
  row.layer.backgroundColor = NSColor.controlBackgroundColor.CGColor;
  NSURL *link = S(meeting[@"meet"]) ? [NSURL URLWithString:meeting[@"meet"]] : nil;
  if (app_external_web_url(link)) {
    NSButton *open = [NSButton buttonWithTitle:@"Open meeting link" target:self action:@selector(openMeetingLink:)];
    open.identifier = link.absoluteString;
    open.toolTip = link.absoluteString;
    NSTextField *url = [self meetingLabel:link.absoluteString size:11 weight:NSFontWeightRegular];
    url.textColor = NSColor.secondaryLabelColor;
    [row addArrangedSubview:url];
    [row addArrangedSubview:open];
    [url.widthAnchor constraintEqualToAnchor:row.widthAnchor constant:-32].active = YES;
  } else {
    NSTextField *noLink = [self meetingLabel:@"No meeting link" size:11 weight:NSFontWeightRegular];
    noLink.textColor = NSColor.secondaryLabelColor;
    [row addArrangedSubview:noLink];
  }
  for (NSView *v in @[title, time, people]) [v.widthAnchor constraintEqualToAnchor:row.widthAnchor constant:-32].active = YES;
  return row;
}
- (void)renderMeetings {
  for (NSView *view in meetingRows.arrangedSubviews.copy) { [meetingRows removeArrangedSubview:view]; [view removeFromSuperview]; }
  [self addMeetingView:[self meetingLabel:@"Meetings" size:24 weight:NSFontWeightSemibold]];
  NSTextField *range = [self meetingLabel:@"Your calendar, from the past 7 days through the next 7 days." size:12 weight:NSFontWeightRegular];
  range.textColor = NSColor.secondaryLabelColor;
  [self addMeetingView:range];
  if (loadingMeetings || !meetings || !calendarConnected || !meetings.count) {
    NSString *text = loadingMeetings ? @"Loading meetings…" : !meetings ? meetingsStatus : !calendarConnected ?
        @"Google Calendar is disconnected. Connect Calendar in Setup to see your meetings." : @"No meetings in the past or next 7 days.";
    [self addMeetingView:[self meetingLabel:text ?: @"Click Refresh to load meetings." size:14 weight:NSFontWeightRegular]];
    if (!loadingMeetings && !calendarConnected && meetings) {
      NSButton *setup = [NSButton buttonWithTitle:@"Open Setup" target:self action:@selector(showSetupTab)];
      [meetingRows addArrangedSubview:setup];
    }
    return;
  }
  NSArray *sectionNames = @[@"Today", @"Upcoming", @"Recent"];
  NSDate *now = NSDate.date;
  for (NSInteger section = 0; section < 3; section++) {
    NSMutableArray *group = [NSMutableArray array];
    for (NSDictionary *meeting in meetings) if (app_meeting_section(meeting, now, NSCalendar.currentCalendar) == section) [group addObject:meeting];
    [group sortUsingComparator:^NSComparisonResult(NSDictionary *a, NSDictionary *b) {
      NSComparisonResult order = [a[@"start"] compare:b[@"start"]];
      return section == 2 ? -order : order;
    }];
    [self addMeetingView:[self meetingLabel:sectionNames[section] size:17 weight:NSFontWeightSemibold]];
    if (!group.count) {
      NSArray *empty = @[@"No meetings today.", @"No upcoming meetings in the next 7 days.", @"No earlier meetings in the past 7 days."];
      [self addMeetingView:[self meetingLabel:empty[section] size:12 weight:NSFontWeightRegular]];
    }
    for (NSDictionary *meeting in group) [self addMeetingView:[self rowForMeeting:meeting]];
  }
}
- (void)loadMeetings {
  if (loadingMeetings || stopping) return;
  loadingMeetings = YES;
  meetingsStatus = @"Loading meetings…";
  [self renderMeetings];
  [self updateTab];
  [bar call:@[@"meetings", @"--json"] then:^(NSString *out, int code) {
    self->loadingMeetings = NO;
    if (self->stopping) return;
    NSDictionary *json = D([NSJSONSerialization JSONObjectWithData:[out dataUsingEncoding:NSUTF8StringEncoding] ?: NSData.data options:0 error:nil]);
    if (code || ![json[@"connected"] isKindOfClass:NSNumber.class] || ![json[@"meetings"] isKindOfClass:NSArray.class]) {
      self->meetings = nil;
      self->meetingsStatus = [@"Could not load meetings. " stringByAppendingString:code ? friendly_error(out) : @"Click Refresh to retry, or check Setup."];
    } else {
      self->calendarConnected = [json[@"connected"] boolValue];
      NSMutableArray *valid = [NSMutableArray array];
      BOOL invalid = NO;
      for (id value in json[@"meetings"]) {
        NSDictionary *m = D(value);
        if (!S(m[@"id"]) || ![m[@"start"] isKindOfClass:NSNumber.class] || ![m[@"end"] isKindOfClass:NSNumber.class] ||
            !isfinite([m[@"start"] doubleValue]) || !isfinite([m[@"end"] doubleValue]) || [m[@"end"] doubleValue] < [m[@"start"] doubleValue] ||
            ![m[@"recorded"] isKindOfClass:NSNumber.class]) { invalid = YES; continue; }
        [valid addObject:m];
      }
      self->meetings = self->calendarConnected ? valid : @[];
      self->meetingsStatus = invalid ? @"Some meetings could not be shown. Click Refresh to retry." : @"";
      if (self->calendarConnected && invalid && !valid.count) {
        self->meetings = nil;
        self->meetingsStatus = @"Could not read these meetings. Click Refresh to retry, or check Setup.";
      }
    }
    [self renderMeetings];
    [self updateTab];
  }];
}
- (void)recordMeeting:(NSButton *)sender {
  if (startingMeeting || loadingMeetings || stopping) return;
  NSDictionary *meeting = nil;
  for (NSDictionary *candidate in meetings) if ([candidate[@"id"] isEqual:sender.identifier]) { meeting = candidate; break; }
  if (!meeting) return;
  startingMeeting = [sender.identifier copy];
  meetingsStatus = [NSString stringWithFormat:@"Starting recording for %@…", S(meeting[@"title"]) ?: @"this meeting"];
  [self renderMeetings];
  [self updateTab];
  [bar call:@[@"start", @"--event", startingMeeting] then:^(NSString *out, int code) {
    self->startingMeeting = nil;
    if (self->stopping) return;
    if (code) {
      self->meetingsStatus = [@"Could not start recording. " stringByAppendingString:friendly_error(out)];
      [self renderMeetings];
      [self updateTab];
    } else [self loadMeetings];
  }];
}
- (void)openRecordedMeeting:(NSButton *)sender {
  if (app_call_id(sender.identifier)) [self openCall:sender.identifier];
}
- (void)openMeetingLink:(NSButton *)sender {
  NSURL *url = [NSURL URLWithString:sender.identifier];
  if (app_external_web_url(url)) [NSWorkspace.sharedWorkspace openURL:url];
}

- (void)openCall:(NSString *)sid {
  [self show];
  tabs.selectedSegment = 0;
  wantedCall = [sid copy];
  [self clearCallSelection];
  libraryRequest++;
  callsStatus = @"Loading calls…";
  [self updateTab];
  [self loadCalls];
  [self loadProjects];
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
  tabs.selectedSegment = 2;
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
    [self clearCallSelection];
    [self show]; tabs.selectedSegment = 0; [self updateTab];
    [callsView loadFileURL:url allowingReadAccessToURL:[NSURL fileURLWithPath:bar.audioDir isDirectory:YES]];
    [self loadProjects];
  } else if (app_same_prep_origin(url, prepURL)) {
    [self show]; tabs.selectedSegment = 2; [self updateTab];
    [prepView loadRequest:[NSURLRequest requestWithURL:url]];
  } else [NSWorkspace.sharedWorkspace openURL:url];
}
- (BOOL)trustedFrame:(WKFrameInfo *)frame inView:(WKWebView *)view {
  if (!frame.isMainFrame) return NO;
  if (view == callsView) return app_library_file(frame.request.URL, bar.audioDir) && app_library_file(view.URL, bar.audioDir);
  return view == prepView && app_same_prep_origin(frame.request.URL, prepURL) && app_same_prep_origin(view.URL, prepURL);
}
- (void)webView:(WKWebView *)view decidePolicyForNavigationAction:(WKNavigationAction *)action
    decisionHandler:(void (^)(WKNavigationActionPolicy))decide {
  NSURL *url = action.request.URL;
  if ([url.scheme isEqual:@"callrec-app"]) {
    decide(WKNavigationActionPolicyCancel);
    if (![self trustedFrame:action.sourceFrame inView:view]) return;
    if ([url.host isEqual:@"prep"]) [self showPrep];
    else if ([url.host isEqual:@"calls"]) [self openCall:nil];
    return;
  }
  BOOL local = (view == callsView && app_local_file(url, bar.audioDir)) ||
      (view == prepView && app_same_prep_origin(url, prepURL)) || [url.absoluteString isEqual:@"about:blank"];
  if (!local) {
    decide(WKNavigationActionPolicyCancel);
    // External links use the browser only after an explicit click from the trusted main document.
    if (action.navigationType == WKNavigationTypeLinkActivated && [self trustedFrame:action.sourceFrame inView:view] &&
        app_external_web_url(url)) [NSWorkspace.sharedWorkspace openURL:url];
  } else if (!action.targetFrame) {
    decide(WKNavigationActionPolicyCancel);
    if ([self trustedFrame:action.sourceFrame inView:view]) [self openURL:url];
  } else {
    if (view == callsView && action.targetFrame.isMainFrame && !app_library_file(url, bar.audioDir)) [self clearCallSelection];
    decide(WKNavigationActionPolicyAllow);
  }
}
- (WKWebView *)webView:(WKWebView *)view createWebViewWithConfiguration:(WKWebViewConfiguration *)configuration
    forNavigationAction:(WKNavigationAction *)action windowFeatures:(WKWindowFeatures *)features {
  if (action.navigationType == WKNavigationTypeLinkActivated && [self trustedFrame:action.sourceFrame inView:view] &&
      app_external_web_url(action.request.URL)) [NSWorkspace.sharedWorkspace openURL:action.request.URL];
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
  if (view == callsView) { [self clearCallSelection]; callsStatus = @"Calls stopped responding. Click Refresh to reload."; }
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
