// Ask {{productName}}: the small Mac app a person clicks to show the desktop
// agent's panel over the app they are using.
//
// It is a launcher that stays running hidden, so it has a Dock dot, a Cmd-Tab
// entry and Quit. It never captures the screen, sends input, asks for a
// permission or starts a process: every grant stays with the app that holds
// it (Kiro Crew), and the only thing this app does is open payload-free
// links at that app.
//
// - On launch, on a Dock click and on Cmd-Tab it hides itself and gives
//   activation back to the app the person was in (the last other app that
//   was active, never its containing app; at launch the app in front before
//   this one checked in with LaunchServices), or gives it up when none is
//   known: macOS can leave a hidden app with no window the active app. It
//   then opens `kirocrew://ask` at its own containing bundle with
//   `activates = NO`, on resigning active or after a short fallback,
//   whichever comes first, so the panel shows over that app and it stays in
//   front. The gateway's read of the front app passes over this app either
//   way: it has no window, and its id is a Kiro Crew one.
// - The containing bundle is the nearest `.app` above this bundle's own path,
//   found by path alone: nothing outside this bundle is read, so a copy in
//   Downloads, Desktop or Documents raises no folder prompt. Its id is the one
//   the build stamped into this app's own Info.plist
//   (`AskContainerBundleIdentifier`), taken only when it is this app's id
//   minus `.ask`, and a running app is the container only when both its
//   resolved path and its id match. The link is never resolved by its scheme
//   or by a bundle id, which two copies of a channel share, and no Apple Event
//   is sent, which would raise an Automation prompt.
// - It quits as soon as its containing app exits: a dispatch source watches
//   that app's pid once it runs, beside the workspace's termination
//   notification. A hand-off before it runs arms a 60 s check that quits when
//   it never started.
// - The person's Quit (the Dock's, Cmd-Q, a quit Apple Event) quits this app
//   and, while the containing app runs, first opens `kirocrew://ask/quit` at
//   it, also with `activates = NO`, so its panel ends a voice session it holds.
//   The quit waits for that open to answer, or kQuitLinkWaitSeconds at most.
//   With the containing app not running nothing is opened: the link would
//   start it.
//
// What to do on each of those events is decided in handoff.h, which a test
// drives without AppKit. Foundation, AppKit and libdispatch only, with no
// timer but the hand-off fallback, that one check and the quit's wait.
// website/electron/test/ask-app-packaging.test.js pins what it imports.

#import <AppKit/AppKit.h>

#import "handoff.h"

static NSString *const kAskIdSuffix = @".ask";
static NSString *const kContainerIdKey = @"AskContainerBundleIdentifier";
static NSString *const kAskLink = @"kirocrew://ask";
static NSString *const kQuitLink = @"kirocrew://ask/quit";
static const NSTimeInterval kContainerWaitSeconds = 60.0;
static const NSTimeInterval kHandOffFallbackSeconds = 0.5;
static const NSTimeInterval kQuitLinkWaitSeconds = 1.0;

// The id of the app this one was built to sit in, from this bundle's own
// Info.plist, or nil when it is missing or is not this app's id minus `.ask`.
static NSString *ContainerId(NSBundle *bundle) {
  NSString *ownId = bundle.bundleIdentifier;
  if (![ownId hasSuffix:kAskIdSuffix] || ownId.length <= kAskIdSuffix.length) return nil;
  NSString *wantedId = [ownId substringToIndex:ownId.length - kAskIdSuffix.length];
  return [[bundle objectForInfoDictionaryKey:kContainerIdKey] isEqual:wantedId] ? wantedId : nil;
}

// The nearest `.app` above this bundle, by path alone, or nil when there is
// none. It reads no file of that bundle.
static NSURL *ContainingApp(NSBundle *bundle) {
  NSURL *url = bundle.bundleURL.URLByResolvingSymlinksInPath.URLByDeletingLastPathComponent;
  while (url.path.length > 1) {
    if ([url.pathExtension isEqualToString:@"app"]) return url;
    url = url.URLByDeletingLastPathComponent;
  }
  return nil;
}

@interface AskAppDelegate : NSObject <NSApplicationDelegate>
// The pid of the app in front before NSApplication existed, 0 for none.
@property(nonatomic) int frontBeforeCheckIn;
@end

@implementation AskAppDelegate {
  NSURL *_container;
  NSString *_containerId;
  AskHandOff _state;
  // The containing app's exit, from the kernel, once it runs.
  dispatch_source_t _containerExit;
}

// The running app at the containing path with the stamped id. An app at that
// path with another id is never the container.
- (BOOL)isContainer:(NSRunningApplication *)app {
  if (![app.bundleIdentifier isEqualToString:_containerId]) return NO;
  NSURL *url = app.bundleURL.URLByResolvingSymlinksInPath;
  return url != nil && [url.path isEqualToString:_container.path];
}

- (BOOL)isSelf:(NSRunningApplication *)app {
  return app.processIdentifier == [NSRunningApplication currentApplication].processIdentifier;
}

- (NSRunningApplication *)runningContainer {
  for (NSRunningApplication *app in [NSWorkspace sharedWorkspace].runningApplications) {
    if (!app.terminated && [self isContainer:app]) return app;
  }
  return nil;
}

// Does what handoff.h answered, in this order.
- (void)apply:(AskActions)actions {
  if (actions.watch > 0) [self watchContainer:actions.watch];
  if (actions.hide) {
    [NSApp hide:nil];
    [self giveActivationTo:actions.yieldTo];
  }
  if (actions.cancelHandOff) {
    [NSObject cancelPreviousPerformRequestsWithTarget:self selector:@selector(handOffFallback) object:nil];
  }
  if (actions.armHandOff) {
    [NSObject cancelPreviousPerformRequestsWithTarget:self selector:@selector(handOffFallback) object:nil];
    [self performSelector:@selector(handOffFallback) withObject:nil afterDelay:kHandOffFallbackSeconds];
  }
  if (actions.openAsk) [self openAskLink];
  if (actions.armWait) {
    [NSObject cancelPreviousPerformRequestsWithTarget:self selector:@selector(waitOver) object:nil];
    [self performSelector:@selector(waitOver) withObject:nil afterDelay:kContainerWaitSeconds];
  }
  if (actions.quit) [NSApp terminate:nil];
  if (actions.openQuit) [self openQuitLink];
  if (actions.replyQuit) {
    [NSObject cancelPreviousPerformRequestsWithTarget:self selector:@selector(quitLinkAnswered) object:nil];
    [NSApp replyToApplicationShouldTerminate:YES];
  }
}

// Hands activation to the app the person was in. Since macOS 14 an app may
// activate another only as the active app, which this one is here; it yields
// first so the request is honored. With no such app, it gives activation up,
// which hands the front to no one: macOS can keep this app, hidden and with
// no window, the active app, and the fallback then opens the link.
- (void)giveActivationTo:(int)pid {
  NSRunningApplication *person = pid > 0 ? [NSRunningApplication runningApplicationWithProcessIdentifier:pid] : nil;
  if (person == nil || person.terminated) {
    [NSApp deactivate];
    return;
  }
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wunguarded-availability-new"
  if ([NSApp respondsToSelector:@selector(yieldActivationToApplication:)]) {
    [NSApp yieldActivationToApplication:person];
    [person activateFromApplication:[NSRunningApplication currentApplication] options:0];
  } else {
    [person activateWithOptions:0];
  }
#pragma clang diagnostic pop
}

// The kernel reports the pid's exit even when the workspace's notification
// is late; for a pid that already exited the source fires at once.
- (void)watchContainer:(int)pid {
  if (_containerExit) dispatch_source_cancel(_containerExit);
  _containerExit = dispatch_source_create(DISPATCH_SOURCE_TYPE_PROC, (uintptr_t)pid, DISPATCH_PROC_EXIT,
                                          dispatch_get_main_queue());
  if (!_containerExit) {
    [self apply:AskContainerEnded(&_state)];
    return;
  }
  dispatch_source_set_event_handler(_containerExit, ^{
    [self apply:AskContainerEnded(&self->_state)];
  });
  dispatch_resume(_containerExit);
}

- (void)openAskLink {
  NSWorkspaceOpenConfiguration *configuration = [NSWorkspaceOpenConfiguration configuration];
  configuration.activates = NO;
  [[NSWorkspace sharedWorkspace] openURLs:@[ [NSURL URLWithString:kAskLink] ]
                     withApplicationAtURL:_container
                            configuration:configuration
                        completionHandler:^(NSRunningApplication *app, NSError *error) {
                          dispatch_async(dispatch_get_main_queue(), ^{
                            if (app != nil && !app.terminated && [self isContainer:app]) {
                              [self apply:AskContainerRunning(&self->_state, app.processIdentifier)];
                            }
                          });
                        }];
}

- (void)handOffFallback {
  [self apply:AskHandOffFallback(&_state)];
}

// While a quit waits, AppKit runs the main run loop in its modal panel mode, so
// the fallback is scheduled in the common modes; the main queue runs in them.
- (void)openQuitLink {
  [self performSelector:@selector(quitLinkAnswered)
             withObject:nil
             afterDelay:kQuitLinkWaitSeconds
                inModes:@[ NSRunLoopCommonModes ]];
  NSWorkspaceOpenConfiguration *configuration = [NSWorkspaceOpenConfiguration configuration];
  configuration.activates = NO;
  [[NSWorkspace sharedWorkspace] openURLs:@[ [NSURL URLWithString:kQuitLink] ]
                     withApplicationAtURL:_container
                            configuration:configuration
                        completionHandler:^(NSRunningApplication *app, NSError *error) {
                          dispatch_async(dispatch_get_main_queue(), ^{
                            [self quitLinkAnswered];
                          });
                        }];
}

- (void)quitLinkAnswered {
  [self apply:AskQuitTold(&_state)];
}

- (NSApplicationTerminateReply)applicationShouldTerminate:(NSApplication *)sender {
  AskActions actions = AskQuitAsked(&_state, [self runningContainer].processIdentifier);
  [self apply:actions];
  return actions.openQuit ? NSTerminateLater : NSTerminateNow;
}

- (void)waitOver {
  [self apply:AskWaitOver(&_state, [self runningContainer].processIdentifier)];
}

- (void)otherAppActive:(NSNotification *)note {
  NSRunningApplication *app = note.userInfo[NSWorkspaceApplicationKey];
  if (app == nil || [self isSelf:app]) return;
  [self apply:AskOtherApp(&_state, app.processIdentifier, [self isContainer:app])];
}

- (void)appTerminated:(NSNotification *)note {
  NSRunningApplication *app = note.userInfo[NSWorkspaceApplicationKey];
  if (app == nil) return;
  if ([self isContainer:app]) {
    [self apply:AskContainerEnded(&_state)];
  } else {
    [self apply:AskOtherAppEnded(&_state, app.processIdentifier)];
  }
}

// The app in front here is the person's only when nothing brought this app
// forward. A launch LaunchServices started (the Dock, Finder, Spotlight,
// `open`, Settings' Open) made this app the front one as NSApplication checked
// it in, before this method, and posted the person's app's deactivation before
// these observers existed; main() read the app in front before that check-in,
// and handoff.h picks between the two reads.
- (void)applicationWillFinishLaunching:(NSNotification *)note {
  NSNotificationCenter *center = [NSWorkspace sharedWorkspace].notificationCenter;
  for (NSNotificationName name in @[ NSWorkspaceDidActivateApplicationNotification,
                                     NSWorkspaceDidDeactivateApplicationNotification ]) {
    [center addObserver:self selector:@selector(otherAppActive:) name:name object:nil];
  }
  [center addObserver:self
             selector:@selector(appTerminated:)
                 name:NSWorkspaceDidTerminateApplicationNotification
               object:nil];
  [self apply:AskFrontAtLaunch(&_state, self.frontBeforeCheckIn,
                               [NSWorkspace sharedWorkspace].frontmostApplication.processIdentifier,
                               [NSRunningApplication currentApplication].processIdentifier)];
}

- (void)applicationDidFinishLaunching:(NSNotification *)note {
  NSBundle *bundle = [NSBundle mainBundle];
  _containerId = ContainerId(bundle);
  _container = _containerId ? ContainingApp(bundle) : nil;
  [self apply:AskLaunched(&_state, _container != nil)];
  if (!_container) return;
  // The person's app was read before the container was known.
  NSRunningApplication *person = [NSRunningApplication runningApplicationWithProcessIdentifier:_state.person];
  if (person != nil && [self isContainer:person]) _state.person = 0;
  [self apply:AskContainerRunning(&_state, [self runningContainer].processIdentifier)];
  [self apply:AskActivated(&_state)];
}

- (void)applicationDidBecomeActive:(NSNotification *)note {
  [self apply:AskActivated(&_state)];
}

- (BOOL)applicationShouldHandleReopen:(NSApplication *)sender hasVisibleWindows:(BOOL)visible {
  [self apply:AskActivated(&_state)];
  return NO;
}

- (void)applicationDidResignActive:(NSNotification *)note {
  [self apply:AskResignedActive(&_state)];
}

@end

int main(int argc, const char *argv[]) {
  @autoreleasepool {
    // Before NSApplication exists: creating it checks this app in with
    // LaunchServices, which brings a launch it started to the front there.
    int frontBeforeCheckIn = [NSWorkspace sharedWorkspace].frontmostApplication.processIdentifier;
    NSApplication *app = [NSApplication sharedApplication];
    AskAppDelegate *delegate = [[AskAppDelegate alloc] init];
    delegate.frontBeforeCheckIn = frontBeforeCheckIn;
    app.delegate = delegate;
    [app setActivationPolicy:NSApplicationActivationPolicyRegular];
    [app run];
  }
  return 0;
}
