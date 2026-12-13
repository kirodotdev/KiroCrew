# Computer use

Computer use lets the agent read and drive your real desktop applications — the
work that does not live in a web page. It reads a window as a structured outline
of its controls, then clicks, types, sets values, scrolls, and drags.

It is **off by default** and you turn it on in **Settings → Computer Use**.
Granting it means granting full desktop observation plus the ability to
synthesize input, so treat the switch as a security ceiling rather than a
preference.

The enable does not live in `config.json`. It sits in its own protected file
precisely because `config.json` is writable by the agent's own shell, so an
enable stored there could be flipped by a prompt injection rather than by you.

## Turning it on

Open **Settings → Computer Use** and choose **Set up Computer Use**. A short
setup dialog walks you through what this computer needs, one step at a time:

1. **Give Kiro Crew access to your computer.** Turn on Computer Use switches the feature on.
   Your open chats restart so they pick up the new tools; your messages stay.
   Not now closes the dialog and changes nothing.
2. **Install the driver**, when this computer uses the open-source driver (see
   [The driver](#the-driver)).
3. **The desktop session check**, with the open-source driver on Windows and
   Linux. On macOS the built-in driver needs no setup step; its two privacy
   permissions show on the Setup card (see [macOS](#macos)).
4. **Verify**, with the open-source driver. Kiro Crew lists your windows, reads
   one window's controls and takes one picture. The check never clicks or types.
5. **Ready.** With the open-source driver, the dialog says Ready only after the
   check passed. With the built-in driver, Ready means Computer Use is on and
   Kiro Crew runs in a desktop session it supports. On macOS its two permissions
   show on the Setup card. No desktop check runs yet.

The dialog keeps its place on the gateway, so you can close it at any point and
pick up where you left off. If an agent's computer-use call was refused because
setup is not finished, the chat shows a **Set up Computer Use** button under that
call, which opens the same dialog.

The **Setup** card on the same Settings page shows the state at a glance: whether
Computer Use is on, the driver and its version, each permission, the desktop
session, and anything that works differently on this computer. It offers one
button for whatever is missing, **Restart driver** when the driver is installed,
and a folded **Diagnostics** list to include when you report a problem.

To turn Computer Use off again, use the **Enable Computer Use** switch at the top
of the page. Nothing else turns it on or off, and an agent cannot.

## The driver

Kiro Crew has two drivers: the **built-in driver** (its own, on macOS and
Windows, and on Linux when you choose it) and the **open-source driver** (the
MIT-licensed cua-driver project). On Linux it uses the open-source driver by
default. On Windows it uses the built-in driver
unless you set `"driver": "upstream"` in `computer_use.json` in Kiro Crew's data
folder; the setup dialog then installs the open-source driver. On macOS Kiro Crew
uses the built-in driver; the open-source driver is not offered on macOS yet, and choosing it there
shows as not supported. The open-source driver is not bundled: the install
downloads one pinned release from the project's official GitHub releases, and
Kiro Crew checks its size and checksums before it
runs anything. A file that does not match is never run, and the check repeats
every time the driver starts. The driver's telemetry and update checks are
turned off, and the agent never talks to the driver directly: every call still
goes through Kiro Crew's own checks first.

## macOS

macOS asks for two permissions in **System Settings → Privacy & Security**:

| Permission | What it is for |
|---|---|
| **Accessibility** | Reading the buttons and fields of an app window, and clicking or typing in them. |
| **Screen Recording** (Screen & System Audio Recording) | Taking a picture of the one window the agent is working in, to check what happened. |

The grant belongs to the app that started Kiro Crew (for example the Kiro Crew
app, or Terminal when you started it from a shell), so that is the entry to turn
on. The Setup card shows what Kiro Crew can read about both permissions and
names that app. The reading is advisory: macOS does not always report a grant
given to the app that started Kiro Crew, so a "not detected" reading never
blocks Computer Use on its own. When a permission reads as missing, the card has
an **Open … Settings** button for it that opens the right pane once per click.
Kiro Crew never changes these settings for you.

A picture is kept only when its window stayed put while it was taken. When the
window moves, changes size or closes in that moment, for example while you drag
it or while the app opens, Kiro Crew takes the picture once more. If the window
changed again, the agent gets the controls it read and is told the picture was
left out. A picture that shows nothing, all one colour or fully transparent, is
left out too, and the agent is told so.

macOS delivers a click to the target application alone, so your own pointer does
not move and you can keep working while the agent drives another window. One
route deliberately warps the real cursor, for a click that has to be physically
real. The agent has to name that route explicitly, it is never chosen
automatically, and it should warn you first. When the agent types into the app
you have in front, your keyboard focus moves to the field it typed into. In both
cases the cursor or focus stays where the action left it, and the tool result
says so. When macOS cannot tell whether that app is the one in front, the result
says your focus may have moved.

A shortcut such as Command-S goes to the app in the background as a key press
whose release carries no Command, because an iPad-style app that is not in front
would otherwise keep repeating the shortcut.

A single click on a row or cell of a list, such as a file in a Finder window,
selects it, as your own click would, and does not open it; a double click opens it.
When the app does not take the selection, the row reports that it is disabled, or the
agent cannot tell whether a click would select it, the click is refused and nothing
is opened in its place. When other items stay selected with it, the result says so
and does not report the selection as confirmed.

While an app in front shows an alert or a dialog that waits for an answer, such as
"Do you want to save the changes", that dialog is the window the agent reads and
works in: it presses the dialog's buttons and fills its fields. A click that moves
your real pointer onto the dialog is still refused. With the app in the background,
macOS shows such a dialog as an ordinary untitled window, and the agent keeps
reading the app's main window, which takes no input while the dialog is open. A file
panel that a sandboxed app shows is drawn by macOS for it, so the agent cannot reach
that one.

## Windows

Windows has no permission screen for this. With the built-in driver, setup only
checks that Kiro Crew runs in your signed-in desktop session; no desktop check
runs yet. With the open-source driver, setup installs it when needed, checks the
session, then verifies.

Every computer-use call needs your signed-in Windows desktop. Kiro Crew started as
a service, or over SSH, runs in Session 0, which has no desktop, so every call is
refused as not supported on this platform, with the reason. That includes
`kirocrew computer call` run from such a shell. Calls are refused the same way
when Kiro Crew cannot read which session it runs in, and setup then says no
desktop session was found.

With the open-source driver, clicks, typing and scrolling are delivered to the
window in the background, so your pointer does not move. Some windows (browsers,
some toolkits) refuse background input. The agent can then click the control
itself rather than a point in the window; a refused drag, key press, typing or
scroll is reported. The agent cannot have this driver bring a window forward
instead: input sent that way could land in a window kept on top, Kiro Crew's own
included.

Kiro Crew's own Windows driver has no per-process input delivery, so a keystroke
takes your keyboard focus. A click at a point on the screen presses the control
Windows reports there (a button, check box, radio button, list or tree item, menu
item, tab or link) if the agent last read it there, without moving your cursor, or it is
refused. In a web page Windows can first report a control hidden under another
element: the click checks again before it presses, is refused when the two answers
differ, and worked when tried again in the case that was checked. The agent is told
which control it pressed. A right
click on a control is refused unless the agent asks for it as a real-cursor gesture.
Only a click or drag the agent asks for by name as a real-cursor gesture
**moves your real cursor**, and the window under it may then come to the front
with keyboard focus. The app a keystroke types into takes your keyboard focus, so
its window can come to the front too. An action on a control the agent read never
brings a window forward itself, but the app it acts on can: pressing a control in
a background browser window brought that window to the front with keyboard focus,
your cursor unmoved. Focus and cursor stay where the action left them. The tool
result says when Kiro Crew moved your cursor or took your keyboard focus, but it
does not see an app bringing itself forward, and the audit log records each
cursor move. Because a key press takes your keyboard focus, the Setup card's
Diagnostics list shows clicking and typing without taking focus as No on the
built-in driver.

The built-in driver never takes a picture of a layered window, such as a
see-through overlay or a floating widget, because asking one to draw itself for a
picture can crash its app. The agent still reads the window's controls, and the
result says why there is no picture.

## Linux

Linux uses the open-source driver. Setup installs it, then detects your desktop:
an X11 session, or a Wayland desktop with XWayland, plus the accessibility
(AT-SPI) bus that apps use to describe their controls. On Wayland only apps that
run under XWayland are visible; native Wayland windows are not listed or
captured, and a Wayland session with no X server at all is reported as not
supported.

Clicking a control, typing into a field and setting a value happen in the
background. Background key presses, scrolling and coordinate clicks or drags
need a virtual input device (write access to `/dev/uinput`); when it is missing
they are refused by name rather than faked, and the agent can click the control
itself instead (a drag has no such route). The Setup card lists what is not available on
your desktop.

### The built-in Linux driver

Kiro Crew also has its own Linux driver. It is off unless you choose it: set
`"driver": "native"` in `computer_use.json` in Kiro Crew's data folder. The
setting `auto` keeps the open-source driver.

The built-in driver works only on an X11 desktop session. On a Wayland desktop,
including apps that run under XWayland, it refuses every call and says why; use
the open-source driver there. It also needs the accessibility (AT-SPI) bus.

- Reading an app's controls, clicking a button, typing into a text field and
  setting a value go through the accessibility bus. Your pointer does not
  move. Typing replaces selected text, as a key press would. If the app then
  takes only part of the text, or none of it, the result says how many selected
  characters were removed. The removed text is not put back.
- Clicking a text field gives it keyboard focus, which can bring its window to
  the front, and the result says so.
- A click or drag at a point is posted to the app's own window, so your
  pointer does not move. X11 cannot confirm a posted click arrived, and many
  apps (GTK and Qt among them) ignore posted clicks.
- A key press, and typing into a control that cannot take text directly, give
  the app keyboard focus first, and the result says so, even when the call
  then fails.
- Giving a text field focus leaves its caret and any selected text as they
  were, so the next key does not replace what it holds; a field that selects
  all its text on focus and will not undo it gets no keys.
- A key such as `@` is pressed as your keyboard layout types it. One your
  layout reaches only with AltGr is refused, and nothing is sent.
- Keys and `global` clicks are refused while another program holds the
  keyboard or the pointer, such as a password prompt, a screen locker or an
  open menu.
- The `global` click method moves your real pointer, and the result says so,
  even when the click fails after the pointer moved. The agent has to name it.
- A screenshot is taken only when no other window covers the app's window,
  including the app's own dialogs and menus and a window of another program
  embedded in it.
- A text field Kiro Crew cannot prove is not a password field (GTK 4 and Qt
  apps, among others) is treated as one: it is not typed into, a click on it
  by its element is refused, and the window is not captured.
- A Flatpak app's controls cannot be read, because it reaches the
  accessibility bus through a proxy. Clicks at a point still work.
- A scaled desktop (a scale factor above 1) is not supported yet.

If the driver cannot be used at all, every computer-use tool returns a "not
supported on this platform" refusal that says why.

## Keep the screen awake while it drives

Turn on **Keep the screen awake while Computer Use runs** in Settings > Computer Use >
**More**,
and while the agent drives your desktop Kiro Crew keeps the computer and its display
awake, since most of the agent's actions do not count as you being at the computer.
It is off by default, and it does not depend on **Prevent sleep while running**.
Only you can turn it on; an agent cannot. A hold that is already running when you
turn it off ends within five minutes. Things go back to normal
when the agent says it is done, five minutes after its last action if it stops
without saying so, or when Kiro Crew stops. On a Mac or a
Windows PC this also keeps the screen saver, and the screen lock that comes with it,
from starting until then; on a Mac that includes a lock your organization sets. On
Windows a lock your organization enforces after a set idle time may still apply. On
Linux the desktop environment decides whether it honours the request.

**Prevent sleep while running**, and the keep-awake that phone access over Tailscale
holds (`dashboard.tailscale.keep_awake`), keep the computer itself awake, not its
display, so on a Mac they do not stop the screen from locking. For a run you start
yourself without this setting, `caffeinate -d` in Terminal keeps the display on until
you stop it, and the Mac's Lock Screen settings choose when the screen saver starts
and the display turns off.

## Troubleshooting

**I turned the permission on, but the Mac card still says it is missing.**
macOS applies a new permission only to a freshly started process: quit and
reopen the app the card names (the one that started Kiro Crew). Make sure the
switch you turned on is for that app.

**macOS says the open-source driver is not supported.** It is not offered on
macOS yet. Choose **Use the built-in driver** in the setup dialog, or set the
driver to **auto** or **native**.

**The driver is not answering.** Choose **Restart driver** on the dialog or the
Setup card. If it keeps happening, include the **Diagnostics** list when you
report it.

**An app stopped responding while the agent used it.** On Windows, Kiro Crew
checks that the app's window answers before each action into it. When it does
not, or when an earlier action is still stuck in it, the agent is told the app
is not responding and that nothing was sent, and it waits a few seconds or tells
you instead of trying another way. Where the system's UI Automation client
supports it, an action the app takes but never confirms ends within about 5
seconds, and the agent is told it may have landed, so it checks the window
before it repeats it; where it does not, that action waits until the app
answers. A picture of a window that stops answering while it is taken
is given up after 5 seconds, and the agent still gets the controls it read. An
action still waiting on a stuck app holds one of the four places where actions
run. With four stuck, the agent's next actions wait behind them, and after 90
seconds each one reports that the gateway is not reachable. Closing chats is not
held up. When Kiro Crew stops, an action still waiting its turn is not started:
the agent is told that Kiro Crew is stopping and nothing was sent. Stopping
waits only for the actions already running, and for at most ten seconds. Close
the app, or force it to quit, and computer use answers again. On macOS, a click
the app takes but does not answer within about 2 seconds, such as one that opens
an alert, ends there: the agent is told it may have landed and checks the window
before it clicks again, and it does not try another way to click the same
control.

**The driver download failed.** Nothing was installed. A network that blocks
GitHub downloads stops the install: allow `github.com` and
`objects.githubusercontent.com`, then choose **Try the install again**.

**Setup says the driver was stopped as soon as it started.** The download and
every check passed, but the system stopped the driver the moment it ran (on
Linux this shows as "signal 9", on Windows as "access denied" or "blocked by
policy"). On a managed computer this is usually endpoint security software that
has not been told to allow it. Ask your IT team to allow the open-source driver. Until then,
on Windows choose **Use the built-in driver**, which sets the driver back to
**auto**: Computer Use keeps working on the built-in driver. Kiro Crew tries the
open-source driver once per install, **Restart driver** or Kiro Crew restart,
and never tries to get around the block.

**Windows says there is no desktop to control (Session 0).** Kiro Crew is
running as a background service, which has no desktop. Start Kiro Crew from your
signed-in Windows desktop instead, then choose **Check again**.

**Windows says it is not taking input for this session.** The screen is locked,
the session is disconnected, or a sign-in or elevation prompt is showing. Until
that clears, Windows refuses every keystroke and every click or drag made with
your real cursor, and a click at a point on the screen can be refused too. Each
time it stops and tells you nothing was sent and why. Unlock the
session, reconnect to it, or answer or close the prompt, then ask the agent to
try again. Pressing or selecting a control the agent read, setting a field's
value and scrolling send no keyboard or mouse input and were checked working on a
locked screen. A click at a point the window still owns sends no mouse input
either, so it is not stopped: on a locked screen and in a disconnected session it
moved the selection to the item it pressed. Toggling and expanding a control are
not stopped either, but were not checked there. Reading a window and taking a
screenshot keep working too.

**The log shows "Windows fatal exception: code 0x8001010d" after a click.**
That line and the short stack after it are harmless: a click at a point in some
Windows apps makes Windows raise and handle an error inside the call. It does not
stop the click, and Kiro Crew keeps running.

**macOS says Kiro Crew is running outside the Mac's desktop session.** Kiro
Crew was started where macOS gives it no desktop, for example over SSH, so it
cannot see or reach any window and every computer-use call is refused with that
reason. That includes `kirocrew computer call` run from such a shell. Start Kiro
Crew from Terminal at the Mac's desktop. For the login service, run `kirocrew
service install` again while you are signed in at the Mac. If another user is
signed in at the Mac, or nobody is, setup says so too: switch back to your user,
or sign in, then choose **Check again**. `kirocrew computer setup` reads the
session of the shell you run it in, which can differ from the gateway's.

**On a Mac, every app reads as having no window and the agent says the screen is
locked.** While the Mac's screen is locked, macOS shows Kiro Crew no app's windows,
so the agent cannot read any window until someone unlocks the Mac. From macOS 14
the screen saver and the display going to sleep can lock it too, even with no
password set. Unlock the Mac, then ask the agent to try again. To keep it from
locking while the agent works, turn on **Keep the screen awake while Computer Use
runs** (see
[Keep the screen awake while it drives](#keep-the-screen-awake-while-it-drives)).

**Linux says no desktop session was found.** Start Kiro Crew from inside your
graphical session, so it sees `DISPLAY` or `WAYLAND_DISPLAY` and the
accessibility bus. A gateway started over SSH or from a system service has
neither.

**The built-in Linux driver says this is a Wayland session.** Log in with an X11
session (on the login screen, pick one such as "GNOME on Xorg"), or set the
driver back to `auto`.

**Setup keeps failing.** **Reset setup** removes the driver Kiro Crew installed
and starts the walk over. It does not remove any permission you granted.

## What is off limits

- **Password fields are redacted.** They render as `<secure>` in the outline, and
  a window containing one is not captured as an image.
- **Kiro Crew's own dashboard is refused**, for reading as well as typing.
  Driving it would let the agent change its own security settings, including this
  one. On macOS the refusal covers every window of the dashboard's process, not
  just the visible one, and the refusal names the target so it is clear why.
- **Apps are started by name only.** The agent can launch an app by the name the
  system shows for it, such as Calculator. A path or a web address is refused on
  every platform, before anything is looked up. A command line is never run
  either: it matches no installed app's name, so nothing starts.
- **An allowed-apps list matches installed programs.** When `allowed_apps` is not
  empty, an entry on Windows covers a window only when the program file Windows
  reports for it is under Program Files, System32, directly in the Windows folder
  or in the Store package folder, the path to it goes through no link, and your
  Windows account cannot change it or any folder that holds it, up to that install
  folder. A folder your account owns, or could rename or give new permissions,
  counts as one it can change, and so does one whose permissions cannot be checked.
  Where Windows does not let your account read a folder's permissions, as with the
  Store package folder, Kiro Crew asks Windows directly whether your account could
  change it, without changing anything. A
  per-user install, a copy in another folder or on another drive, a gateway running
  with administrator rights or as 32-bit Python on 64-bit Windows, and the
  downloaded driver are refused with a reason that says what to do: install the app
  for all users, fix the permissions of the folder the reason names, restore the
  default permissions of the system program that shows a window such as Settings,
  start the app from its install folder rather than through a link, run the gateway
  as a standard user on 64-bit Python, use the built-in driver, or empty
  `allowed_apps` and block apps with `extra_denied_apps` instead. Under a non-empty
  list the downloaded driver on Windows starts no app. When the built-in driver
  cannot load, the refusal says so rather than suggesting another driver. On a
  32-bit gateway on 64-bit Windows, windows of packaged apps such as Settings are
  listed under their host's name rather than their title, whatever the list holds.
  On macOS and Linux an entry still matches the app's name for now.

## How it drives a window

The agent reads the window first and prefers to address a control by its position
in that outline rather than by pixel coordinates. That is what makes the
protections above enforceable: a password field is refused by its identity in the
tree, which pixels cannot express. Coordinates remain available for canvases,
sliders, and custom-drawn interfaces that expose no usable control.

After every action that worked, the agent gets one `Effect:` line saying what the
action did, then the window as it is now. It says `confirmed` only when the control
read back the state the action wrote, which today is a value change in a native
macOS control, a macOS row or cell a click selected, a macOS scroll whose scroll bar
moved, or a Windows scroll whose scroll position moved. A scroll whose position stayed says `no change seen`: on
macOS that is one already at the end, and on Windows one at the end or one the app
ignored. Everything else says `could not confirm`
with the reason, so the agent checks the window for the change instead of assuming
it. Web content and document windows never confirm: a web page can show a value it
did not take, and an app may not save an edit made this way. When a macOS value
change provably did not apply, because the control still holds its old value, the
action is refused and the agent is told to click the field and type instead.

Text the agent types goes in as characters. A line break in it is a newline
character, and each app handles that its own way: one starts a new line, another
ignores it, a chat box may send the message. So the agent presses Return as its own
key when it means Enter.

## Related docs

- [Configuration](configuration.md): the config file and what is deliberately not in it
- [Blocked commands](blocked-commands.md): the other refusals and how to read them
- [Dashboard](dashboard.md): Settings and where the tabs live
