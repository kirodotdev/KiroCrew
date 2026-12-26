// The Ask app's decisions, in plain C with no AppKit, so a test can drive them
// (website/electron/test/ask-app-handoff.test.js compiles a small harness
// around this header). main.m feeds in what AppKit and the kernel report and
// does what each call answers; this file holds no system call.
//
// The hand-off: an activation (launch, Dock click, Cmd-Tab) hides the app and
// gives activation back to the app the person was in. At launch that is the
// app in front before this app checked in with LaunchServices, since a launch
// LaunchServices started makes this app the front one as it checks in. The ask
// link is opened once, on whichever comes first: the app resigning active, or
// a short fallback, since macOS can leave a hidden app with no window the
// active app.
//
// The end: the app quits as soon as its containing app exits, watched by pid
// once it runs. A hand-off whose containing app is not watched yet arms a
// check: still absent then, the app quits; running, its pid is watched. So no
// path leaves the app running with no containing app.
//
// The person's Quit: while the containing app runs, the app first opens the
// quit link at it, so the panel ends a voice session it holds, and quits once
// that open answered or a short fallback ran. With no containing app running
// it opens nothing, since the link would start that app.

#ifndef ASK_HANDOFF_H
#define ASK_HANDOFF_H

#include <stdbool.h>

typedef struct AskHandOff {
  // A containing app was found: the ask link has somewhere to go.
  bool container;
  // An activation hid the app and the ask link is not opened yet.
  bool owed;
  // The containing app ended, or was never there: quit.
  bool gone;
  // The containing app's pid whose exit is watched, 0 for none.
  int watched;
  // The last other app that was active, never this app or its container, or
  // at launch the app in front then (AskFrontAtLaunch); 0 when none is known.
  int person;
  // The person's Quit opened the quit link and waits for that open to answer.
  bool telling;
} AskHandOff;

typedef struct AskActions {
  // Hide the app and give activation to `yieldTo`, or when that is 0 give it up
  // and let the system choose.
  bool hide;
  int yieldTo;
  // Start the short fallback for a resign-active that never comes.
  bool armHandOff;
  // Stop that fallback: the link was opened.
  bool cancelHandOff;
  bool openAsk;
  // Start the check for a containing app that never started.
  bool armWait;
  // Watch this pid's exit, 0 for none.
  int watch;
  bool quit;
  // Open the quit link at the containing app and start the fallback that lets
  // the quit go on when that open never answers; the quit waits meanwhile.
  bool openQuit;
  // Let the quit that waited for the quit link go on.
  bool replyQuit;
} AskActions;

static inline AskActions AskNone(void) {
  AskActions a = {0};
  return a;
}

static inline AskActions AskQuit(AskHandOff *s) {
  AskActions a = AskNone();
  s->gone = true;
  s->owed = false;
  a.cancelHandOff = true;
  a.quit = true;
  return a;
}

// The app the person was in as this app starts, before any workspace notice
// reaches it. `atLaunch` is the app in front as it finishes launching, and
// `beforeCheckIn` the one main() read before NSApplication existed: creating
// NSApplication checks this app in with LaunchServices, and a launch that
// LaunchServices started (the Dock, Finder, Spotlight, `open`, Settings'
// Open) brings this app to the front right then, so by `atLaunch` the front
// app is this one and the other app's deactivation was posted before any
// observer existed. A launch nothing brought forward leaves `atLaunch` the
// person's app. The later read wins unless it is this app (`ownPid`) or none
// (0); the containing app is set aside once it is known.
static inline AskActions AskFrontAtLaunch(AskHandOff *s, int beforeCheckIn, int atLaunch, int ownPid) {
  int front = atLaunch > 0 && atLaunch != ownPid ? atLaunch : beforeCheckIn;
  s->person = front > 0 && front != ownPid ? front : 0;
  return AskNone();
}

// The app finished launching; `found` is whether a containing app was found.
static inline AskActions AskLaunched(AskHandOff *s, bool found) {
  if (!found) return AskQuit(s);
  s->container = true;
  return AskNone();
}

// The app became active: at launch, on a Dock click or on Cmd-Tab.
static inline AskActions AskActivated(AskHandOff *s) {
  AskActions a = AskNone();
  if (!s->container || s->gone) return a;
  s->owed = true;
  a.hide = true;
  a.yieldTo = s->person;
  a.armHandOff = true;
  return a;
}

// Opens the ask link once per activation: on resign-active or the fallback.
static inline AskActions AskHandOffNow(AskHandOff *s) {
  AskActions a = AskNone();
  if (!s->owed || s->gone) return a;
  s->owed = false;
  a.cancelHandOff = true;
  a.openAsk = true;
  a.armWait = s->watched == 0;
  return a;
}

static inline AskActions AskResignedActive(AskHandOff *s) { return AskHandOffNow(s); }

static inline AskActions AskHandOffFallback(AskHandOff *s) { return AskHandOffNow(s); }

// Another app became active (`pid`), or deactivated as this one came to the
// front. The containing app is never the one to give activation back to.
static inline AskActions AskOtherApp(AskHandOff *s, int pid, bool isContainer) {
  if (pid > 0 && !isContainer) s->person = pid;
  return AskNone();
}

// An app that is not the containing app terminated.
static inline AskActions AskOtherAppEnded(AskHandOff *s, int pid) {
  if (pid > 0 && pid == s->person) s->person = 0;
  return AskNone();
}

// The containing app runs as `pid`.
static inline AskActions AskContainerRunning(AskHandOff *s, int pid) {
  AskActions a = AskNone();
  if (pid <= 0 || s->gone || pid == s->watched) return a;
  s->watched = pid;
  a.watch = pid;
  return a;
}

// The containing app exited: seen by its pid, or by the workspace.
static inline AskActions AskContainerEnded(AskHandOff *s) {
  if (s->gone) return AskNone();
  return AskQuit(s);
}

// The check after a hand-off; `runningPid` is the containing app's pid, 0 when
// it is not running.
static inline AskActions AskWaitOver(AskHandOff *s, int runningPid) {
  if (s->gone) return AskNone();
  if (runningPid > 0) return AskContainerRunning(s, runningPid);
  return AskQuit(s);
}

// The app is about to quit: the person's Quit (the Dock's, Cmd-Q, a quit Apple
// Event, a logout), or its own once the containing app is gone, which asks
// nothing more. `runningPid` is the containing app's pid, 0 when it is not
// running: only a running app is told, since the link would start one that is
// not.
static inline AskActions AskQuitAsked(AskHandOff *s, int runningPid) {
  AskActions a = AskNone();
  if (s->gone) return a;
  s->gone = true;
  s->owed = false;
  a.cancelHandOff = true;
  if (runningPid > 0) {
    s->telling = true;
    a.openQuit = true;
  }
  return a;
}

// The quit link's open answered, or its fallback ran: the quit goes on, once.
static inline AskActions AskQuitTold(AskHandOff *s) {
  AskActions a = AskNone();
  if (!s->telling) return a;
  s->telling = false;
  a.replyQuit = true;
  return a;
}

#endif
