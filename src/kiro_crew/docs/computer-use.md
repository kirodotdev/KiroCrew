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
2. **Verify**, on Linux and macOS. Kiro Crew lists your windows, reads one
   window's controls and takes one picture. The check never clicks or types. It
   checks only a window it may use and keeps no picture (see
   [The built-in Linux driver](#the-built-in-linux-driver) and
   [The desktop check on macOS](#the-desktop-check-on-macos)). On macOS its two
   privacy permissions show on the Settings page, under **More** (see [macOS](#macos)).
3. **Ready.** On Linux and macOS the dialog says Ready only after the check
   passed. On Windows, Ready means Computer Use is on and Kiro Crew runs in a
   desktop session it supports. No desktop check runs there yet.

The dialog keeps its place on the gateway, so you can close it at any point and
pick up where you left off. If an agent's computer-use call was refused because
setup is not finished, the chat shows a **Set up Computer Use** button under that
call, which opens the same dialog.

The **Setup** row on the same Settings page shows the state in a word, and what is
wrong with one button for whatever is missing. **More** on that page has the rest:
each permission (on macOS until the desktop check passed), **Run check** once
Computer Use is ready or after a failed check (on Linux and macOS), and a folded
**Diagnostics** list to include when you report a problem. That list has the driver,
the desktop session, what the agent can do on this computer, and anything that works
differently here.

An agent can move your real pointer when a target needs it, on every system. On
Windows and Linux its typing also takes your keyboard focus. The line under the
switch says so.

The page itself says little on purpose. What its other rows do:

- **Automatic screenshots in chats**: Kiro Crew also takes a picture of the window the agent
  works in and gives the agent the file, so the picture can go to the AI model. The
  agent reads the window's controls first. A picture shows only that window, and a
  window with a password field is never captured. With this off, no picture comes by
  itself, but the agent can still ask for one. **Screenshots in Ask Kiro Crew** is the
  switch for the [desktop agent](#the-desktop-agent-mac): while it is off, that
  agent gets none.
- Under **More**, **Controls read per window** is the most controls the agent gets
  from one window (raise it for crowded apps), and **Screenshot width** is the longest
  edge of a picture in pixels (raise it when small text is unreadable). Higher numbers
  use more tokens.

To turn Computer Use off again, use the **Enable Computer Use** switch at the top
of the page. Nothing else turns it on or off, and an agent cannot.

The private desktop of a Linux computer with no desktop session has its own
switch, `virtual_desktop` in `computer_use.json`. Only Start and Stop for the
private desktop on this Settings page change it. A save of the file through the
settings API that names it is refused, and so is a hand edit of it under
**Settings → Security**.

## The driver

Kiro Crew drives the desktop with its own built-in driver on macOS, Windows and
Linux. Nothing is downloaded and there is no driver to choose. The agent never
talks to the driver directly: every call still goes through Kiro Crew's own
checks first.

### If you used the downloaded driver

Earlier releases could download the open-source driver and run it on Windows and
Linux when `computer_use.json` held `"driver": "upstream"`. Kiro Crew no longer
runs the downloaded driver, and it no longer reads `driver` in
`computer_use.json`. The setting stays in the file and does nothing.

- **Windows:** Computer Use now runs the built-in Windows driver. A key press
  takes your keyboard focus, and the result says so. A click at a point presses
  the control Windows reports there, or it is refused. A drag, a right or middle
  click and a click where Windows reports no control work only as a real-cursor
  gesture the agent asks for by name, which moves your cursor (see
  [Windows](#windows)).
- **Linux:** the built-in Linux driver has been the default for two releases,
  and it is now the only one. A key press takes your keyboard focus. On a Wayland
  desktop, apps under XWayland get no key presses, no clicks at a point and no
  screenshots. A `DISPLAY` that names a network X server (such as `ssh -Y`) or a
  socket path is refused. A window that another window covers is not captured. See
  [Linux](#linux) for the rest.
- **macOS:** `"driver": "upstream"` used to keep Computer Use off with a reason.
  Computer Use now runs the built-in macOS driver once you turn it on.

The setup dialog no longer has **Install driver**, **Restart driver** or
**Use the built-in driver**. **Reset setup** now forgets only the desktop check's
result, so setup asks for the check again.

At the next start, Kiro Crew removes the downloaded driver's files from
`computer-use/` in its data folder (`~/.kiro/crew` by default) and logs one line
that says so. Nothing else is touched: `computer_use.json` and the desktop check's
result stay, and a `driver` folder that holds a file of your own stays whole. A file that is in use, such as one an old driver process
still holds on Windows, is removed at a later start. A link in place of one of
those files or folders is left as it is and never followed.

If a later Kiro Crew no longer removes them, you can delete them yourself while
Kiro Crew is stopped. In `computer-use/` in Kiro Crew's data folder, delete the
folder `driver/0.47.8`, every folder in `driver` whose name starts with
`.staging-`, the `home` folder, and the files `install.json`, `install.tmp`,
`setup-state.json` and `setup-state.tmp`. Delete `driver` itself only if it is
then empty. Leave `desktop-check.json` and `computer_use.json` as they
are.

## macOS

macOS asks for two permissions in **System Settings → Privacy & Security**:

| Permission | What it is for |
|---|---|
| **Accessibility** | Reading the buttons and fields of an app window, and clicking or typing in them. |
| **Screen Recording** (Screen & System Audio Recording) | Taking a picture of the one window the agent is working in, to check what happened. |

The grant belongs to the app that started Kiro Crew (for example the Kiro Crew
app, or Terminal when you started it from a shell), so that is the entry to turn
on. **More** shows what Kiro Crew can read about both permissions. While
one reads as missing, it says under that permission's row what to do, in
the setup dialog's words: turn it on for the app macOS records, with an icon for
what kind of app it is: the Kiro Crew app, a terminal, another app, or a program
that is not an app. For any of these but the Kiro Crew app, the info icon beside
it says that macOS gives the permission to the app that started Kiro Crew. When
another app, such as a launcher, opened the Kiro Crew app and that app started its
own gateway, macOS checks that app's permission, not Kiro Crew's. There are two ways
on. Turn the permission on for the app the card names, or do what the line under it
says: quit Kiro Crew, which stops a reply in progress, and open it from the Dock or the
Applications folder. macOS then checks Kiro Crew's own permission, so turn that one on.
Where the card has no such line, turn the permission on for the app it names. When
macOS names no app, the card names the permission alone, and its info icon adds
that this app may be Terminal or the desktop app. Sometimes macOS holds Kiro
Crew's own program responsible instead: when it runs as a background service, or
after the app that started it quit. Then no other app can take the grant for it,
so the card says to start Kiro Crew from the desktop app or a terminal you keep
open, and that your open chats restart and your messages stay. It offers no
button for the permission then. The reading is advisory: it answers for the app
macOS holds responsible for the program that reads it, so
`kirocrew computer doctor` run in another terminal reads that terminal's
permissions, not those of the app that started Kiro Crew. A "not detected" reading
never blocks Computer Use on its own: once the desktop check passed, the card says
Ready and shows no permission row. Otherwise, when a permission reads as missing, the card offers,
under that permission's row, the buttons for the first one, Accessibility before
Screen Recording:
**Open System Settings**, which opens that permission's pane once per click,
and, in the Kiro Crew desktop app when the app started Kiro
Crew itself, **Ask macOS for Accessibility** or **Ask macOS for Screen Recording**:
a click has macOS show its own request for the app and opens System Settings with a
small guide under it, and you turn the switch on there. macOS
shows that request only once, so the app asks at most once for each permission each time it opens,
and only right after your click. When Kiro Crew was started some other way, from
a terminal say, or macOS names no app, the app cannot ask for it, so there is no
such button. Once it has asked, the button goes away and Open System Settings is
the way in. If the app finds at your click that it did not start Kiro Crew, the line
under the button says to click Open System Settings and turn the permission on for
the app macOS names. Kiro Crew never changes these settings for you. Until Accessibility
is on, Kiro Crew sends no accessibility request, so macOS never asks for
Accessibility on its own. That is not the card's reading: before it sends, Kiro Crew
asks macOS in its own process, which answers for the same app macOS checks each
request against. macOS reacts only to a Kiro Crew process's first look at the
permission. When that look is Kiro Crew's own check, macOS shows nothing and lists
the app that started Kiro Crew under Accessibility, switched off. So **Run check**
has macOS ask only when nothing in Kiro Crew has looked since it started; otherwise
choose **Open System Settings** and turn that app on there.

Before the desktop check passed, a permission that reads as missing makes the card
say **Needs permission**, with the dialog's heading for that permission under it,
such as "Turn on Accessibility for Terminal", and **Continue setup** opens the setup dialog on that
permission: Accessibility first, then Screen Recording. Each step says what to
turn on, with the card's info icon or line, and offers **Open System Settings**,
which opens that permission's pane, and **Run check**, in case the permission
works although it reads as missing. Where the card has
it, the **Ask macOS** button takes the place of Run check until the app
has asked, or of Open System Settings when a check did not pass. When macOS holds Kiro Crew's own program responsible, no switch can
help, so the step asks you to start Kiro Crew from the desktop app or a terminal
you keep open, as the card does, and says that your open chats restart and your
messages stay. Its one button is **Close**. The dialog moves on
by itself once macOS reports the switch on: it reads the permissions again every 5 seconds,
for 3 minutes after your last click. It does not read them when you come back
to its window, so after that choose **Run check**. When you turn
Screen Recording on while the dialog is open, its next step asks you to quit and
reopen that app, because macOS applies Screen Recording only to an app started
after the change. The step says what the restart does: your open chats restart
and your messages stay. Its one button is **Close**: it offers no check, which
would run before the restart. Quit and reopen the app yourself. If Kiro Crew does
not start again with that app, start it yourself.
Once Kiro Crew is running again, the
open dialog moves on to **Run check**; choose it. If you closed the dialog,
choose **Continue setup** on the card, which opens it at Run check.
While only that restart is missing, the card says **Needs restart** and which app to quit
and reopen, or, in the desktop app, **Permissions** below it has **Restart Kiro Crew**.

A picture is kept only when its window stayed put while it was taken. When the
window moves, changes size or closes in that moment, for example while you drag
it or while the app opens, Kiro Crew takes the picture once more. If the window
changed again, the agent gets the controls it read and is told the picture was
left out. A picture that shows nothing, all one colour or fully transparent, is
left out too, and the agent is told so.

macOS delivers a click to the target application alone, so your own pointer does
not move while the agent drives another window. A click at a point presses the button, link, check
box or menu item there when the agent last read one at that point, and says which one. Where there is
none, as on a drawing, the app gets the click as an event, which many apps ignore: the result says so
and names the way that reaches them. Such a click or drag must stay
inside the window the agent read: a point outside it is refused, because the app
would get the click somewhere the agent has not seen, and so is a point under a
popup or another window the app opened over it, such as a browser's address-bar
dropdown, because that window would take the click. While something records or
shares a window of an app, macOS adds a small sharing indicator to the app: the
agent reads the app's own window instead, and a real-cursor click on the indicator
is refused. A click or drag at a point is
also refused for an app built with Tk (such as IDLE), LibreOffice or a GTK app such
as GnuCash or GIMP, because those apps act where your real pointer is or ignore the
click; the agent addresses their controls by element instead, or asks to move the
real cursor. That window can still come in
front of yours: an app can bring itself forward while it handles an action, or
as it finishes starting when the agent opens it. When that happens, your next
keystrokes go to that app, so check which window is in front before you type. The
tool result says when the app the agent works in came to the front, and the audit
log records it. One
route deliberately warps the real cursor, for a click that has to be physically
real. The agent has to name that route explicitly, it is never chosen
automatically, and it should warn you first. Two chats never move your cursor at
the same time: a second real-cursor click or drag waits until the first one
finishes, and is refused with nothing sent if that takes longer than 15 seconds.
When the agent types into the app
you have in front, your keyboard focus moves to the field it typed into. In both
cases the cursor or focus stays where the action left it, the tool result says
so, and the audit log records it. When macOS cannot tell whether that app is the one in front, the result
says your focus may have moved.

When the agent opens an app, macOS starts it behind the app you are using, so
your typing keeps going where it was. Some apps still bring themselves to the
front as they finish starting.

The agent sees whether a switch, a check box or a radio button is on, in apps and on web
pages. After each action it is told what is different in the window, or that nothing is. What
you typed in a field is not repeated there.

A Cmd shortcut that belongs to one of an app's menus, such as Cmd+S for File > Save, works
while the app is in the background: it goes to the window the agent works in, and the app
you have in front stays in front. Shortcuts that quit the app or close, hide or minimize its
window are refused there. Browsers, Electron apps and the app you have in front still get
the shortcut. Some apps, Finder and TextEdit for example, do not name what their menu items
do: there only the usual editing shortcuts are sent, such as New, Save, Undo, Copy and Paste. If
you gave Close one of exactly those shortcuts in such an app, the agent cannot tell, and
sending it closes the window; the app still asks about unsaved changes as it does when you
press it. A shortcut the agent does send to an app in the background goes as a key press
whose release carries no Cmd, because an iPad-style app that is not in front would otherwise
keep repeating it.

Keys follow your keyboard layout: a shortcut such as Cmd+A is pressed as your
current keyboard layout types it, so on a French layout it is the key marked A, not
the key where A sits on a US keyboard. A character your layout does not type with
or without Shift, or any letter, digit or punctuation key when Kiro Crew cannot read
the layout, is refused and nothing is sent. Typed text is not affected.

A single click on a row or cell of a list, such as a file in a Finder window,
selects it, as your own click would, and does not open it; a double click opens it.
When the app does not take the selection, the row reports that it is disabled, or the
agent cannot tell whether a click would select it, the click is refused and nothing
is opened in its place. When other items stay selected with it, the result says so
and does not report the selection as confirmed.

While an app in front shows an alert or a dialog that waits for an answer, such as
"Do you want to save the changes", that dialog is the window the agent reads and
works in: it presses the dialog's buttons and fills its fields. It does that through
the dialog's controls, never at a screen position: a click or drag aimed at a point on
the dialog is refused with nothing sent, whatever click method the agent names. With
the app in the background, macOS shows such a dialog as an ordinary untitled window,
and the agent keeps reading the app's main window, which takes no input while the
dialog is open. A file panel that a sandboxed app shows is drawn by macOS for it, so
the agent cannot reach that one.

With **Show cursor motion** turned on in Settings > Computer Use > **More**, a
tinted cursor shows where a click that moves your real cursor is about to land.
It is drawn just above the window the agent works in, so any window you keep in
front of that one, such as the app you are using, covers it, and it disappears
when that window closes or leaves the screen. The same setting draws it on Windows.

The agent reads and acts in one window at a time. When that window has just
closed, or on Windows and Linux is minimized, the call is refused and the agent lists the
apps again, instead of reading or clicking in another window of the same app.

On a Mac the app can be on another desktop, or in full screen on its own. The agent
reads it, presses, types and clicks there, while your screen, your pointer and the app
in front of you stay as they are. Two things need the desktop you are looking at: a
click with the real pointer, and a new drawing over the app. Both are refused with that
reason. A web page there is not redrawn until you look at it, so the agent gets no screenshot
of it and its text comes some seconds late; the agent is told so and still types and
clicks in it. A few apps do not hand out their window while it is on another desktop, and the
agent then asks you to switch to it. If the app also has a window on the desktop you are
looking at, the agent uses that one. A window there with Kiro Crew in its title is never
read or used; the app's other windows are.

On a Mac the agent can also pick the window. When an app has several, the agent's list of
apps names each one, and the agent works in the one you mean, also while another one of that
app is in front. If that window is closed meanwhile, nothing is done in another one.

On a Mac it also does not matter whether an app is hidden or its window is in the Dock. The
agent reads it, presses its buttons and fills its fields there, and you see nothing of it.
It takes no screenshot of such a window and works from its text. Two things work only on a
window that is on the screen: a click at a point, and typing into a window that is in the
Dock or into a page the app draws, such as a slide. For these the agent shows the window for
a moment and puts it back, and once for the first press on a web page. The app does not
come to the front. If you go to its window meanwhile, it stays open, and the agent says so. A
click with the real pointer and a new drawing over such a window are refused. An app that is
open without any window is in the agent's list too, with that said.

A window with only a few controls in an app built on Electron (such as Slack or
VS Code) can take about two seconds to read the first time, while computer use
checks whether the app needs its accessibility turned on. When that check finds
nothing more, the same app's small windows are read without the wait for the next
minute. A small window of any other app, such as an alert, is read at once.

On a Mac, the agent's first press on a web page takes about four seconds in Chrome and in
apps built on Electron. The page ignores such a press until the app's full accessibility
support is on, so Kiro Crew turns it on first. It stays on until you quit that app, which
costs the app some extra work on large pages. Reading a page does not turn it on, except in
a Chrome window that shows the agent no page at all.

### The desktop check on macOS

With the built-in macOS driver, setup says Ready only after a desktop check
passed. Choose **Run check** in the setup dialog. Kiro Crew lists your windows,
picks the first one it may use (so Kiro Crew's own window and any app you blocked
for Computer Use are skipped), reads its controls and takes one picture of it,
which it only measures: the picture is never saved or shown. It takes no picture
of a window that shows a password field, so the check fails: close the password
dialog, then run the check again. A picture that comes back all one colour, or a
window that moves or closes while it is taken, also fails the check, which says so. The check never clicks, types or moves your pointer.

Taking that picture is when macOS may ask for Screen Recording, and then, from
macOS 15, whether the app may capture the screen. Stay at the Mac and choose
**Allow**. The check waits up to 20 seconds. If macOS is still waiting for your
answer then, setup says to answer the question macOS shows; choose **Run check**
once you have answered. A declined
question can make the check fail: turn the app on in **System Settings → Privacy
& Security → Screen & System Audio Recording**, then run the check again. A failed
check says what the check needs: a window of another app open for the check to
read. While a permission reads as missing, setup asks for that permission instead,
because the check cannot pass without it. When the check found no window at all, setup
says so there too, because a permission can read as missing and still work. The check's own reason, which names the window
and what it found, is in the **Diagnostics** list under **More**. The check runs
only when you choose **Run check**, so these questions appear only after your
click.

Kiro Crew remembers the result in `computer-use/desktop-check.json` in its data
folder, for this install: whether the Kiro Crew app started it, the Python
program it runs on, the macOS version, and the app macOS gives the permissions
to. The agent cannot change that file. When you start Kiro Crew another way
(from a terminal instead of the app, from another terminal or an editor's
terminal, or as a background service), use another copy of the app, update macOS
to a new major version, or update Kiro Crew, setup asks for the check again. If
macOS does not say which app it gives the permissions to, a result counts only
while macOS still does not say.

### Managed Macs

On a Mac enrolled in device management, an administrator can set the
permissions up ahead of time with a configuration profile. macOS accepts these
settings only from device management, never from a profile someone opens by
hand.

- **Accessibility:** a Privacy Preferences Policy Control payload
  (`com.apple.TCC.configuration-profile-policy`) with an `Accessibility` entry
  for the app macOS holds responsible for the permissions, which the Settings page
  names. For the Kiro Crew desktop app, `Identifier` is the app's bundle id,
  the `identifier` in what `codesign --display -r -` prints for the installed
  app, for example `/Applications/KiroCrew.app`; `IdentifierType` is
  `bundleID`, `Authorization` is `Allow`, and `CodeRequirement` is the whole
  requirement that command prints. That requirement names the app's
  signing team, so the entry still matches after a signed update. When people
  start Kiro Crew from a terminal instead, the entry names that terminal.
- **Screen Recording:** a profile cannot turn it on. A `ScreenCapture` entry
  whose `Authorization` is `AllowStandardUserToSetSystemService` lets a person
  without an administrator account turn the switch on themselves.
- **The screen capture alert:** from macOS 15.1, a key in the Restrictions
  payload (`com.apple.applicationaccess`) stops macOS from showing its alert
  when an app captures the screen. Apple's device management reference for
  that payload names the key. With it set, the desktop check's picture brings
  no such question either; Screen Recording still has to be on.

## Windows

Windows has no permission screen for this. Setup only checks that Kiro Crew runs
in your signed-in desktop session; no desktop check runs yet.

Every computer-use call needs your signed-in Windows desktop. Kiro Crew started as
a service, or over SSH, runs in Session 0, which has no desktop, so every call is
refused as not supported on this platform, with the reason. That includes
`kirocrew computer call` run from such a shell. Calls are refused the same way
when Kiro Crew cannot read which session it runs in, and setup then says no
desktop session was found.

The Windows driver has no per-process input delivery, so a keystroke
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
with keyboard focus. Two chats never move your cursor at the same time: a second
real-cursor gesture waits until the first one finishes, and is refused with
nothing sent if that takes longer than 15 seconds. The app a keystroke types into takes your keyboard focus, so
its window can come to the front too. An action on a control the agent read never
brings a window forward itself, but the app it acts on can: pressing a control in
a background browser window brought that window to the front with keyboard focus,
your cursor unmoved. Browsers and apps built with WPF or XAML can also come
forward when the agent sets a value in them, although setting a value sends no
keystrokes, and an app the agent opens can take the front. Focus and cursor stay
where the action left them. The tool
result says when Kiro Crew moved your cursor or took your keyboard focus, and
when the window the agent works in came to the front during the call or as it
started. The audit log records each cursor move and each keyboard focus take,
with the app that took your focus and whether an action or an app launch was under
way. The agent cannot press the
Windows shortcuts that act on your whole desktop instead of in its app (show the
desktop, switch apps or virtual desktops, start a taskbar app, open Start, Search,
Run, Task Manager, File Explorer, Settings or another system panel, or lock the
screen): they are refused before anything is sent. Because a key press takes
your keyboard focus, the **Diagnostics** list under **More** shows clicking and typing
without taking focus as No.

When the agent opens an app, Windows is asked to show the
app's window without making it the active one, so your keyboard focus stays in
your window. The new window still opens on top of yours. An app can still come
forward: one that starts through a small launcher, as Microsoft Store apps do,
opens its window from another process, and any app can bring itself forward
later.

The driver never takes a picture of a layered window, such as a
see-through overlay or a floating widget, because asking one to draw itself for a
picture can crash its app. The agent still reads the window's controls, and the
result says why there is no picture.

## Linux

Linux uses Kiro Crew's built-in driver (see
[The built-in Linux driver](#the-built-in-linux-driver)). Setup installs nothing:
it checks your desktop session, then runs the desktop check.

### The built-in Linux driver

The built-in driver drives an X11 desktop session, and it always needs the
accessibility (AT-SPI) bus. It treats the session as Wayland when
`WAYLAND_DISPLAY` is set, when `XDG_SESSION_TYPE` is `wayland`, or when the X
server is XWayland. On a Wayland desktop, on any compositor, the built-in driver
only observes: it never sends keystrokes or clicks at a point and never captures
a window. The agent sees each app's windows and controls, and clicks a button,
types into a text field, sets a value, scrolls and performs an action by
addressing the control. Clicking a text field gives it keyboard focus, which can
bring its window to the front, and the result says so. A click or drag at a
point, a middle click, a right click on a control that has no menu, a key press
and typing outside a text field are refused, and a requested screenshot is
answered with a note that the tree is complete. **Diagnostics** shows reading the
window as the one capability.

- With no `DISPLAY` set, it reads native Wayland windows through the
  accessibility bus alone, and **Diagnostics** says to log in with an X11 session
  for keystrokes, clicks at a point and window capture. The desktop's own shell,
  such as the GNOME top bar or the Plasma panels, is not listed, as on X11.
- With `DISPLAY` set, or on XWayland, it lists the apps that run under XWayland
  and the native Wayland windows together. An XWayland app that
  publishes no accessibility tree, such as a Tk, Java or Wine app, is still
  listed, and reading it says it has no tree, since nothing else reaches it
  there. For screenshots of XWayland apps, log in with an X11 session. If you
  run an X server of its own (such as Xvfb) inside
  a Wayland session, start Kiro Crew without the Wayland variables to drive that
  X server with input; this does not help on XWayland, which Kiro Crew recognises
  without them.

One listing reads a bounded number of apps and windows, hidden windows
included: up to 32 windows of each app, out of its first 400 top-level
windows, and each app gets a few seconds of the listing's time, so one slow app
does not hold up the rest. When it could not read every app in full, such as an
app that does not answer in time or one with more windows than that, the app
list ends with a note that some windows may be missing, and looking up an app
that is not in the list says the same, so an open app never reads as closed.
Launching an app that is running in such an app is refused rather than starting
a second copy, and a launch whose window does not appear adds the same note.
Close windows you do not need, then list again.

A `DISPLAY` that names an X server over the network, such as an `ssh -Y` one, or
by a socket path is refused as on an X11 desktop, because Kiro Crew does not use
such a server. The refusal says to run Kiro Crew on the computer whose desktop it
should control, with a local `DISPLAY` such as `:0`.

When Kiro Crew runs as a service (the installed Linux service, or a systemd user
unit), it does not inherit `DISPLAY` or `XAUTHORITY` from your desktop login. The
built-in driver then looks for your desktop itself: the display your login
exported to your systemd user manager, or else an X server running as your own
user, such as Xorg, XWayland, Xvfb, a VNC server or a DCV session. It never uses
another user's X server, and with several of your own it picks `:1`, then `:0`.
It takes the X cookie from `XAUTHORITY`, a DCV session's cookie file,
`~/.Xauthority` or the file your X server was started with, and it never changes
Kiro Crew's own environment. A display found this way is treated like one Kiro
Crew was started with, so on XWayland it only observes. On a Wayland desktop it
also takes the Wayland display your login exported, and an app it launches gets
your runtime folder (`/run/user/<uid>`) with it, so the app opens on that desktop.
To use another display, start Kiro Crew with `DISPLAY` set. On a very busy
computer the search of your processes can stop before it finishes; Setup then
says so instead of saying `DISPLAY` is not set, so try again later. The same
holds for the search for the X cookie: when the X server refuses Kiro Crew and
that search did not finish, the message says so, and on a Wayland desktop with
no X display found Setup notes that X apps without accessibility may be
missing from the app list.

The built-in driver finds the accessibility bus the same way when Kiro Crew was
started over SSH or as a service and its environment names none. It asks the
session bus in your runtime folder (`/run/user/<uid>/bus`), then the bus address
your own desktop programs were started with, then the address the accessibility
bus publishes on your X display. From your programs it keeps only that address,
and only from programs running as your own user. It never changes Kiro Crew's
own environment and never logs what it read. If that search stops before it
reads all your programs and no bus was found, the message and Setup both say
the search did not finish rather than that the bus is not running.

On an X11 desktop:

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

#### The desktop check

With the built-in Linux driver, setup says Ready only after a desktop check
passed on this desktop. Choose **Run check** in the setup dialog. Kiro Crew
lists your windows and picks the first one it may use, so Kiro Crew's own window
and any app you blocked for Computer Use are skipped. If that window publishes no
controls (some apps, such as Tk, Java or Wine programs, publish none), it tries
the next one, up to four windows; if all four fail and more windows are open,
the result says so. It reads the window's
controls and takes one picture of it, which it only measures: the picture must
have a size and show more than one colour, and it is never saved or shown. On an
X11 desktop it picks the window nearest the front, and takes no picture of one
that another window covers, the one showing Kiro Crew included, or one that
shows a password field, so the check fails: move the window into view, or close
the password dialog, then check again. On a Wayland desktop no picture is taken,
and the check passes on the controls alone. The check never clicks, types or
moves your pointer.

Kiro Crew remembers the result in `computer-use/desktop-check.json` in its data
folder, for this desktop and this version of Kiro Crew. The desktop is the kind
of session, the X server, the display, your user, the Wayland socket, the
program that runs your Wayland desktop (such as `gnome-shell` or `sway`; on KDE
Plasma it is `kwin_wayland_wr`, the start of `kwin_wayland_wrapper`, which holds
the desktop's socket) and the desktop's name (`XDG_CURRENT_DESKTOP`, such as
`GNOME`). Logging out and back in to the same desktop keeps the result. The agent
cannot change that file, so it cannot make the check pass. When you change
display, session or desktop, or update Kiro Crew, setup asks for the check again.
On a Wayland desktop where Kiro Crew cannot read which program runs it, no result
could be kept for that desktop, so setup shows that as its problem, never says
Ready and offers no **Run check**; **Check again** reads the desktop again.
Computer use still works there. If the check fails, the dialog names why, for
example that no window it may use is open or that a window's controls could not
be read. Fix that, then choose **Run check**.

### A Linux computer with no desktop session

A Linux computer with no desktop session, such as a Remote Crew, can run a private
desktop: a hidden screen that Kiro Crew starts for Computer Use, where the agent
opens apps. The apps on it run outside the agent's sandbox, so it starts only when
all of these hold:

- Kiro Crew runs as a regular user, not root, on Linux 5.3 or later.
- The agent sandbox is in effect: `agent.sandbox` is a sandbox level,
  `agent.sandbox_allow_unsandboxed_exec` is off, and Linux user namespaces work.
  If an agent session started while the sandbox was off, restart Kiro Crew after
  you turn the sandbox on: setup offers that restart when it waits on it.
- These packages are installed from your system's packages, not copied in by
  hand: `xorg-x11-server-Xvfb`, `dbus-daemon`, `at-spi2-core` and
  `gsettings-desktop-schemas` (on Debian or Ubuntu: `xvfb`, `dbus-daemon`,
  `at-spi2-core` and `gsettings-desktop-schemas`). `at-spi2-atk` and
  `dejavu-sans-fonts` (`libatk-adaptor` and `fonts-dejavu-core`) are recommended.
  Setup shows the install command for your system and lists what is missing.
- The accessibility bus configuration is the one the `at-spi2-core` package
  installs, with no extra includes, and its launcher puts the bus under
  `XDG_RUNTIME_DIR`, as current releases do. An older launcher, such as Amazon
  Linux 2's, cannot run the private desktop: the first Start says so, and Settings
  then shows that this Linux version is too old for a private desktop.
- Kiro Crew's data folder path is short enough for the desktop's sockets. A very
  long `KIROCREW_HOME` is refused with the length it needs.

Only you turn it on, in Settings > Computer Use on the computer that runs it: Start
turns the private desktop on, and Stop turns it
off again, even where your organization's policy turns Computer Use off. While a
change made outside Kiro Crew to `computer_use.json` waits for review in Settings >
Security, Start and Stop change nothing until you apply or discard it. Start does
nothing when a desktop session is found on the computer, since Computer Use then
works on that desktop, or while the list above is not met: Settings says which item
is missing, and with programs missing it shows the command that installs them, so
you can install them and check again. To finish setup, ask the agent to open an app
on the private desktop, then run the desktop check; Settings shows it ready once the
check passes, and an empty desktop fails the check with a note saying so.
Start private desktop is in the setup dialog, and the Settings card shows the
setting's own switch, Private desktop, wherever it can run, on or off. Only your
computer account can reach the private desktop. Its apps run outside the agent's
sandbox and no one watches its screen, and your allowed and denied apps apply there
as on any desktop. While the switch is on, its line says what the desktop does:
Running., Starting., Starts on the agent's next Computer Use action. while it
waits, or On, but not running. (with the cause under it). Turning Computer Use off
leaves the switch on, reading Starts once Computer Use is on., and you can still
switch it off there. Switching it
on opens the setup dialog, where Start is, and the switch reads on once Start goes
through; switching it off turns it off, closing every app on it, or cancelling a
start that is still running, and the switch stays on the card, off.
Searching Settings for Private desktop opens the Computer Use tab.
While it starts, neither the card nor the setup dialog offers Run check or Start.

Apps on the private desktop get a home folder of their own, which starts empty
every time the private desktop starts. They keep no settings between starts, and
they never read the settings, add-ons or files of your own home folder on their own.
An app the agent drives can still open any file your account can open. Two Kiro Crew
gateways that share one data folder each run their own private desktop, and neither
removes the other's files while it runs.

Once it is on, the private desktop starts with the next Computer Use call that needs
it, which waits up to 10 seconds for it and otherwise asks the agent to call again.
It stops, and every app on it closes, when you turn it off, when the computer no
longer meets the list above, and when Kiro Crew stops or restarts. After a stop, the
agent's next call is told that it stopped and that its apps closed, and the call
after that starts it again. It runs up to 12
apps at once, placed in the four quarters of its screen. If it stops three times in
ten minutes without you starting it, it does not start again by itself until you
start it in Settings > Computer Use. If one of its programs does not stop, restart
Kiro Crew before you start it again: the setup dialog offers that restart.

While it is off on such a computer, the agent's Computer Use calls answer that no
screen is attached and that you can start a private desktop in
Settings > Computer Use (or that it needs programs installed first). The agent tells
you so once rather than retrying, and never starts a display of its own.
While it is on, Computer Use uses only the private desktop, never another display of
your account. It does not open Flatpak or Snap apps; open an app installed from your
system's own packages. A desktop check you passed on it stays valid when it starts
again, until its X server is replaced by an update, so Settings shows it ready while
it waits for the next call.

The private desktop belongs to the running Kiro Crew, so `kirocrew computer call`
and `kirocrew computer apps` in a terminal are refused while it is on.
`kirocrew computer doctor` shows whether it is on and which programs it still
needs, with the command that installs them; its state is shown in Settings >
Computer Use.

### What an app it starts reads from your home folder

On your own Linux desktop session, an app the agent starts runs outside the
agent's sandbox and starts in your home folder. From Kiro Crew's environment it
gets only the desktop basics, such as the display, the session bus, the locale,
`HOME`, `TMPDIR` and `XDG_DATA_DIRS`, with the system's own program path. No
variable that points a program at extra code to load reaches it, such as
`LD_PRELOAD`, `GTK_MODULES` or `PYTHONPATH`, and the program it runs comes from a
system app entry, never from `~/.local/share/applications`.

The app then reads your home folder as it does when you start it yourself. For
example, a GTK 3 app loads the modules that `~/.config/gtk-3.0/settings.ini`
names, the program that opens a file or a link comes from
`~/.local/share/applications`, `~/.config/mimeapps.list` and any folder inside
your home that `XDG_DATA_DIRS` lists, and a Python app imports packages from your
user site folder under `~/.local/lib`. The agent can write those files, so what
such an app loads can follow a file the agent wrote. Turning Computer Use on
allows that. To keep the agent's commands from changing such folders, list the
ones that exist in `agent.sandbox_readonly_paths` (see
[Read-only paths](configuration.md#read-only-paths)); writes there, such as
`pip install --user`, then fail.

While the private desktop is on, its apps get a home folder of their own instead
(see [A Linux computer with no desktop session](#a-linux-computer-with-no-desktop-session)).

## Watch the window it drives

While the agent works, a **desktop card** in the chat, under the agent's Computer Use
steps, shows the window it drives, as the browser card does for the agent's browser. By
default it shows the screenshots the agent's own reads took, so it changes only when the
agent looks again. The card's top row names the window's app, or says **Agent's window**
when the picture names none. While the agent works, that row (the app and **Expand**)
stays in view at the top of the chat when you scroll past the card. **Expand** shows the
picture full screen; close it or press Escape to bring it back. When the turn ends, the
card keeps the last picture, says **Ended**, and **View full screen** shows it full
screen again. A past turn with no picture, such as one in a chat you reopened, shows no
card. The chat page, a crewmate's chat and each pane of a split view or of the session
grid show their own card, so several chats that use Computer Use at once each show
theirs. The side chat, a chat inside an app and the crew chat window show no card.

When a sub-agent drives a window, its card shows in the chat that started it, under the
step that started it. The card's top row says which sub-agent it is, such as
**Sub-agent: Budget**, before the window's app. Two sub-agents have two cards. A
sub-agent that another sub-agent started shows in the same chat, beside it. The card runs as long as
the sub-agent does, also after the chat's own turn ends. Only the chat that lists the
sub-agent shows its window, and only to the people who may watch that chat's own card.

When you send a message while the agent works, the card above your message stays live.
The agent's next Computer Use step after it starts a new card below your message. A
crewmate's chat keeps one card for the whole turn, above your message. When you edit and
resend a message, or regenerate a reply, the cards of the sub-agents that the removed part
started go with it.

While a scheduled job runs, its chat shows no steps, so it shows no card for the window
the job or its sub-agents drive.

For a live picture, turn on **Live view of the agent's window** in
Settings > Computer Use > **More**. It is off by default. On Linux, first check your
screen locker: one that tells nobody that the screen is locked, such as i3lock, slock or
xsecurelock started without xss-lock, pauses the live view only while its own window
covers the agent's window. While the card is on screen
(or expanded) in a tab you can see and the agent works, Kiro Crew captures that window
itself, up to the **Max frame rate** you pick (1, 2 or 5 frames a second). Capturing
takes at most a quarter of the time, so a large window updates more slowly. Up to three
windows stream at once, sub-agents' windows included, and they share that quarter, so
each one updates more slowly than one alone. Each frame passes the same checks as the agent's own screenshot, and the
window is read again right after each capture, so a password field that appears during
one holds that frame too. Frames are never saved or shown to the agent.

- While the live view runs, the card's top row says **Live**. The line under the picture
  always speaks of the live view, never of the agent's work, which goes on. A line that
  says **paused**, **waits** or **starts** ends by itself; **Live view stopped** and **Live
  view is off** need you. Where a switch brings it back, a link beside the line opens
  Settings at that switch: **Turn on in Settings**, **Turn on Computer Use in Settings**
  or, in the Mac app, **Allow screenshots in Settings**. On a Mac without Screen Recording
  the line itself is the link, **Allow Screen Recording in Settings**: the card it opens says
  whether to turn it on or, when it is on already, to quit and reopen Kiro Crew.
- It pauses for a password field on screen, an app that is off limits, a locked screen, a
  minimized window and so on, and the line names the reason. **Live view paused: agent
  idle** ends when the agent acts again, and **Live view paused: capture too slow** with
  the agent's next screenshot. On Windows a minimized window says **window minimized**; on
  a Mac a minimized or hidden window says **window unavailable**.
- It stops when the live view or Computer Use is turned off, and **Computer Use not allowed
  here** says that your organization's policy or this edition keeps it off, whatever the
  switch says. The line stays until that is
  undone; from then on, until the agent acts again, the card says only which picture it
  shows and when that was taken. A card that stayed on screen notices within ten seconds.
- It stops, or never starts, when the desktop agent may not see screenshots, and with **can't reach a
  desktop** when Kiro Crew was started over SSH or as a service, when nobody is signed in,
  or when the private desktop cannot start again by itself: start Kiro Crew from inside
  your desktop, or see what Settings > Computer Use says about the private desktop. A
  private desktop that is starting, or that starts with the agent's next action, does not
  give this line. The card says so from the agent's first Computer Use action
  on, also before any picture, for as long as the turn runs. Once it is undone, the live
  view starts with the agent's next action; until then the card says **agent idle**.
- When three other windows are already streaming, the card says **Live view starts when
  another one ends.** When another window is slow to answer, the card says **Live view paused: another window is busy. Resumes by itself.**,
  until its own next picture, a few seconds after that window answers. On Linux the agents
  and the live view share one connection to the desktop's accessibility service, so a card
  also says so while another agent uses it, and with many agents driving at once it may say
  so most of the time.
- The line also names a picture that is not live, with its time. **Last live
  picture** is the last one the live view showed, kept until a newer screenshot of the
  agent arrives. **Agent's screenshot** is what the agent itself last looked at. When you
  scroll the card far away or open another chat and come back, the last live picture is
  gone: the card first shows the agent's newest screenshot of this turn, until the next
  live picture.
- Before the first picture the card says **No picture yet.**, and
  its info icon says that windows with a password field are never shown. With the live
  view off (the
  default), the line says **Live view is off**, and **Turn on in Settings** opens
  Settings at that switch for you to turn on; the chat never turns it on itself.
  **Live view stopped: turned off in Settings** means it ran and then stopped because the
  setting was turned off, and has the same link.
- The stream stops once no tab shows the card (you scroll it away or hide the tab), ten
  seconds after the agent's last action, and at the end of its turn, or of the sub-agent's
  run.
- Every dashboard signed in as this computer's owner gets the frames, including one you
  reach through an app that relays your own dashboard, such as Crew Tunnel. A Shared Crew
  teammate never does, and a request made with an app's own token is refused. An app's
  backend can still sign in as you through this computer's local secret, as Crew Tunnel
  does, and then it gets the frames too.
- The stream runs on a Mac, on a Windows PC, and on Linux in an X11 session or on the
  private desktop. In a Wayland session the card says it is not available here and
  the agent's screenshots stay. On a Mac it starts only after one of the agent's own
  screenshots in this run came back. Until then the card says it is
  waiting for the agent's first screenshot. Neither is taken while macOS says that Kiro
  Crew has no Screen Recording permission, so no request of the agent makes macOS ask for
  it: only your own click in Settings does. From macOS 15, macOS can by itself ask again
  later whether the app may go on capturing; Kiro Crew cannot prevent that.
- On Windows the stream pauses while the PC is locked or its remote session is
  disconnected, even though Windows would still let it capture the window, and while
  the window is not responding. A window that stops responding while a frame is being
  read stops the stream instead, until the agent's next screenshot of that window.
- On Linux the stream pauses while the screen is locked, and while another window
  covers the agent's window. Before each frame it asks everyone who may know: the GNOME,
  MATE, Cinnamon and Xfce screen savers and any that answers as the freedesktop one,
  xscreensaver, and the login manager, which xss-lock tells. One of them saying locked is
  enough, and when it cannot get an answer it pauses as if the screen were locked. So a
  Kiro Crew that may not open the system's message bus
  (`/run/dbus/system_bus_socket`), as under AppArmor or in a rootless container, stays
  paused as **screen locked** all the time, since a lock recorded there cannot be ruled
  out: let it open that socket, or run it outside the confinement. With
  two desktops of yours on one computer, a lock on either pauses both, unless only
  xscreensaver knows of it: that one speaks for its own display. A message
  bus of another user, which a gateway started with that user's environment can hold, is
  passed over, as long as your own session's bus answers. An xscreensaver that was killed
  while the screen was locked leaves its lock behind: start it again. An xss-lock that was
  killed then does too: start it again, then lock the screen and unlock it once. A screen
  locker that
  tells none of them is not seen, so the stream then pauses only while its lock covers the
  agent's window. The private desktop has no lock screen, so it never pauses for one.
- On a computer whose driver cannot stream, the card says so and keeps showing the
  agent's screenshots.
- To watch from another computer, forward the dashboard's port over SSH
  (`ssh -NL 5476:localhost:5476 <host>`, with `-C` on a slow link). Do not open the
  port to the network.

## Keep the screen awake while it drives

Turn on **Keep the screen awake while Computer Use runs** in Settings > Computer Use >
**More**,
and while the agent drives your desktop Kiro Crew keeps the computer and its display
awake, since most of the agent's actions do not count as you being at the computer.
It is off by default, and it does not depend on **Prevent sleep while running**.
Only you can turn it on; an agent cannot. A hold that is already running when you
turn it off ends within five minutes. Things go back to normal
five minutes after the agent's last action, sooner if the agent releases the screen
early (it is not asked to at the end of a task), or when Kiro Crew stops. On a Mac or a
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

## The desktop agent (Mac)

Ask Kiro Crew is a feature preview, off by default and for macOS only. Turn it on in
Settings > Developer > Feature Previews > **Ask Kiro Crew**. While it is off,
Settings shows no setup or shortcut for it, the menu bar has no **Ask Kiro Crew** and
your shortcut does nothing. What you set up is kept for when you turn it on again, and
a request that is running when you turn it off keeps its **Stop** until it ends.
Computer Use in your chats does not depend on it. The switch can be turned on only in the
Kiro Crew desktop app on a Mac. While your config file cannot be read, Ask Kiro Crew is
off; it comes back when the file is repaired.

With the preview on, you can ask Kiro Crew to act on the app in front of you from a small panel
over that app, without switching to the dashboard. Computer Use must be on, and the
panel comes with the Kiro Crew desktop app when it runs its own gateway: set it up in
Settings, then press your shortcut or choose **Ask Kiro Crew** from the menu bar icon.
Kiro Crew installs no second app for it: a release candidate of 0.17.0 also held a small
**Ask Kiro Crew** app, and an update takes it away.

- **The panel.** It is one round icon with the Kiro ghost, at the top
  of the screen under the middle of the menu bar, and shows nothing else until you
  point at it, click it or press your shortcut. Then the field and the ways to type and speak come beside
  it, and go again as you leave. You can type at once: if you press Return before the field shows, your words go
  as soon as it does. The icon stays where it is.
  To make it larger or smaller, point at it and drag the small grip at its lower right edge; double-click the grip for the usual size.
  With the keyboard, press Tab after the icon and use the arrow keys, Home or End. While a request runs, one line
  beside it says what it does, such as **Working in Notes**, or that it needs your answer, which stays until you give it.
  It also says what the live voice left for you to press. Clicks beside the icon and the line go to the app behind.
  The icon tells you what goes on:

  | You see | It means |
  |---|---|
  | The ghost floats and blinks | Nothing runs |
  | A ring that turns | Your request runs |
  | A bell | It waits for your answer |
  | A microphone, or a speaker | It listens, or reads a reply aloud |
  | Two bars | The run is paused, until you press **Resume** |
  | An hourglass | The run waits while you use its app, and goes on by itself |
  | A check, a square or a red triangle | The run is done, stopped or not done |
  | An amber triangle | Something is wrong: point at it to read what |
  | A dot | The field keeps words you did not send |

  To close it, point at the icon and click the small **x** at the end of the row (while a request runs, **Hide**: the request goes on), or choose
  **Hide Ask Kiro Crew** from the menu bar icon. The **x** shows only while the pointer is on the panel, or when
  you reach it with Tab. While it listens, the **x** ends the listening too. Rest the pointer on the
  **x** to read what it does and how to open the panel again. When you come from another
  app, the first click on the panel only brings you to it, except on the **x** or **Hide**, which
  closes it at once, on the icon, which opens it, and in the field, where you can type at once. It
  also counts on a request for your OK or a question that was there, unchanged, for more than a second, if
  you moved the pointer onto it once it was open. While a request runs, the panel hands
  the keyboard back to the app you were in after each message you send and each card you answer with a click, so what you type goes there. If you did nothing
  elsewhere since, your next click on the panel counts at once. Escape closes the panel too while it has the
  keyboard and nothing runs. What you typed is kept. Your shortcut or the menu bar icon brings the
  panel back; it does not come back by itself.
  You can hide it while a request or a routine runs, when your shortcut or the menu bar icon is on. The work goes on. Your
  shortcut still stops it, and so does **Stop** in the menu bar icon's menu; when it needs you, the menu bar icon shows a bell, and **Ask Kiro Crew** there brings the panel back.
  You can stop a run without the panel: press your shortcut (twice while only its
  sub-agents work, since the first press opens the field), or choose **Stop** from the
  menu bar icon. With neither turned on, point at the icon and click **Stop**.
  1. Ask, and the field goes. A ring on the icon turns while it
     works, and the line beside it says where.
  2. Point at the panel, or move the keyboard focus to it with Tab, to see **Stop**, **Pause** (not while the run waits for you) and the field, where you can type to
     guide the run while it works. Click the icon to keep them there while the panel has the keyboard; Escape lets them go.
  3. The panel does not list the steps of a run. They are in the chat on the dashboard.
  4. When it needs a permission or asks a question, the icon shows a bell until you
     answer, with **Needs your OK** or **Has a question** beside it while the run goes on, and the menu bar icon shows a bell too. Point at the icon or click it to open the card, with
     Stop in it. A long request scrolls, with **Allow** at its end and
     **Deny** always in view; words beside Deny say so until you are there. A long question scrolls in its own box, and Dismiss and
     Submit stay in view under it. A choice that says more shows it under its name.
     Dismiss lets the agent go on without your answers. A step in the browser has no Dismiss: pick **Allow** or
     **Deny**, then **Submit**.
     A cloud command that cannot be undone says so in red over the buttons, with the reason,
     and its button reads **Allow once** and is not filled in.
     A card with more to read fades at the edge where the rest is; scroll to see it.
     **Allow**, **Allow once**, **Allow for this session**, **Submit** and **Next** take
     no click for half a second after they show, move or scroll, and never the second
     click of a double-click, so a click meant for something else does nothing; a click
     they turn away leaves the button as it was, so click it again. **Stop**, **Deny**,
     **Dismiss** and **Choose how to allow** always take a click. If an answer does not go
     through, two lines under the card say why; point at them to read all of it.
  5. When the run is done, the icon shows a check. Point at it to read the whole reply; a long one scrolls. A run
     that did not get done shows a red triangle; point at it to read what failed, with the
     error under it when there is one. Either mark stays until you looked, and then the icon rests.
     A square says that you stopped it, for a few seconds.

  Click elsewhere, and the panel is the icon again. Words you did not send stay in
  the field, and a dot on the icon says so. When a permission is still off the icon shows an amber
  triangle, and its Permissions card comes as you point at it.
  With the keyboard, the focus stays in the panel when a button you press goes
  away: Pause passes it to Resume, and a card's buttons pass it to
  the icon once the card goes, never to Allow or Submit.
  If you use only the keyboard, answer the first card after a message in the chat in the Kiro Crew window: the panel has given the keyboard back by then.
  With reduced motion on, it changes at once and nothing on the icon moves; its ring,
  its pose and its mark still say the state.
  When the panel closes, the app you came from is in front again and has the keyboard, also
  after you clicked in the panel, and the Kiro Crew window stays behind it. Finder is the one
  app it does not bring back.
- **Asking.** The panel names the app in front, other than Kiro Crew. What you type
  goes to the desktop agent's own chat, which you also find in the dashboard and in
  History, so you can read it there, follow up, or approve a tool call. What you
  type while it works goes into the run it is doing. When the agent asks you a
  question or needs a permission, you answer it in the panel, as in the chat.
  Reading a window or the list of apps never asks you. A card that asks names the button or field as the app
  does (**Click "Send" in Messages**), and an Allow is for that one only: when the window was read again meanwhile, nothing is
  pressed and the agent looks again. **button or field not named** means that Kiro Crew cannot tell which one is meant. In the Normal approval mode a
  click or a keystroke does.
  A new chat starts with Claude Sonnet 5.6, low effort and the approval mode
  **Approve for me**: the engine judges each step, such as a click, a command or a file change.
  What it finds safe runs without a card. What it is unsure of or finds unsafe, such as a
  message to somebody else, asks you first, and the card of a flagged step says why.
  A click on a button such as **Send**, **Delete** or **Pay now**, and Return in a message field,
  ask you in any case. Kiro Crew goes by the button's name, so an unusual name, or a button with
  none, can run without asking. Of several clicks or keys in a row, each is looked at again in the
  window as it is by then: one whose button has become **Delete** meanwhile does not run, and the
  agent looks again. That also holds for what you say in hands-free voice, and for what
  somebody else says near the microphone. To be asked before the agent clicks, types or changes
  a file, and before a command that does more than look something up, open the chat in the
  dashboard and pick **Normal** under the message box; the model and the effort are there too.
  What you allowed for good still runs. That does not reach the fast short tasks below,
  which show no permission card in any mode: they are off until you turn them on, and turning
  off their switch ends them.
  Your pick stays with that chat, and a chat you already have keeps what it had.
  When you quit the app and open it again, a panel chat on **Approve for me** goes on in it, also
  when you picked it yourself. One on another mode starts again on Normal, as other chats do.
  To start every new panel chat on Normal or Reads, choose it under **Approval mode for new
  chats** in Settings > Computer Use > **Ask Kiro Crew**.
  To start every new panel chat on another model, run
  `kirocrew config set agent.role_models.ask_panel <model>`, or with `auto` for your default
  one, and `kirocrew config set agent.role_efforts.ask_panel <level>` for the effort. With a
  model of your own and no effort, your default effort applies. Where your
  account does not offer the model, the chat starts on your default one; if the account lost it
  a moment ago, the engine picks one, or the first request says so. Where Approve for me
  is not available, such as with another engine or when a policy forbids it, the chat starts on
  Normal. It also does when **Apply to open chats** put all chats on Normal, and it starts on
  Reads, unless you chose Normal here, when that is your Default Approval Mode.
  Opening the panel wakes the agent of the chat in use when it was idle, so its first step
  comes sooner. **New** starts the next chat's agent at once, for the same reason. If you do
  not use that chat for ten minutes, it goes again, and no list shows it before you use it.
  Nothing is sent until you send it. When a request opens a new chat, the
  chat you leave frees its memory sooner: its idle timeout is the shorter of
  `session.timeout_secs` and five minutes, and with that setting at 0 it never times out.
  It stays in the list, and a message wakes it. If
  voice input cannot record, the panel shows **Set up voice input in Settings**,
  which opens Settings > Voice in the dashboard.
- **Drawing on the screen.** Ask it to write, draw or point ("circle the Export button"),
  and it draws over your apps. Clicks go through the drawing. It stays until you say
  "clear it", while you click, type and scroll and while the agent works on. You can also ask
  for a time, as long as you like, and the agent can give a short pointer one and tells
  you so. It ends too when you press **Stop** while a
  run goes on, close that chat, unplug the display it is on, or turn off Computer Use or Ask Kiro Crew. The agent may
  also take it away when it no longer helps, such as after you did the step, but not one that
  you gave a time or asked it to keep. A mark on
  an app's window moves with the window and is hidden while the window is away or
  covered; it does not follow what you scroll. While a password field has the keyboard
  or macOS asks for a permission, every drawing is hidden, and it comes back afterwards.
  It can also be hidden for a moment while Kiro Crew is very busy.
- **"This".** Select some text or have a document open, and say "rewrite this" or "what
  is in this file?". A small chip under the field says what goes along: **Selected
  text**, or the name of the file, folder or web site. Click its **x** to leave it out.
  From then on nothing new is added to that request until you send it, clear the field or press
  **New**. Words that come back after a reload come back without chips.
  Both go along only once you saw them: when you just speak, with the pointer elsewhere, the
  agent looks at the window instead. Point at the icon first to send them with what you say.
  Kiro Crew reads them only as you open the panel, come back to it or ask, sends them with that one
  request, and forgets them, also a few seconds after you leave the panel without a word. A selected password is never read, and a web address goes
  without the part after the question mark. A file is read as it was last saved. Not
  every app says both. TextEdit, Preview and Chrome do, but a single word selected on a
  web page stays out, since it can be a password. VS Code names the file and
  mostly not the selection. Kiro Crew does not see what stands beside a
  text you select on a web page, so do not send a password or passphrase of several words that way: take
  its chip away. Word and Excel name the
  file but not what you selected in it, so say which part you mean. Safari names the page
  but not the selected text, and only while the page, not the address field, has the
  keyboard. Finder names neither the folder nor the files: say their names. With no chip,
  the agent looks at the window itself.
- **The shortest way.** The agent uses a connector when you have one for the job, then
  files or a command, then the browser, and clicks in the app only when nothing shorter
  does it. It leaves a message as a draft unless you said to send it, and moves files
  to the Trash. These are instructions to the agent, not locks: your approval mode
  decides what asks you first. **Pause** holds what it does in your apps, not a file change or a
  command; **Stop** ends those too.
- **Hands-free voice.** With voice chosen, **Show words while I speak** on in Settings > Voice and
  Computer Use on, the microphone or your shortcut starts listening, and the panel keeps listening across requests,
  also while it reads a reply aloud. The microphone stays on until listening ends.
  Talk over a reply to stop it. Everything you say while it listens is for the agent and goes to it
  at each short pause, so it starts at once and no name is needed. Keep talking: what you say next joins the same
  request, before the work starts and while it runs. The pause is **End-of-phrase silence** in Settings > Voice (0.7 seconds unless you change it);
  a Live conversation service has its own. The agent cannot tell who you talk to: what you
  or somebody else says to another person in the room reaches it too. Your approval mode still decides
  what the agent may do, and **Stop listening** ends it. When you start with its
  name ("Kiro, open my mail" or "Hey Kiro, open my mail"), the name is taken
  out, so "Kiro, what is Kiro Crew?" asks "what is Kiro Crew?".
  Only speech that repeats what it
  just said is not sent, since it may be its own voice: the ghost pulses once, and you can say it again.
  The local speech-to-text (the default) can hear a reply read aloud so softly that it writes up to a minute of
  it at once. The sentences it just read are then taken off the start, and what you said after them is sent. When
  it misheard the first of them, or wrote no full stops (Chinese), that text can still be sent. A Live conversation
  was not measured for this.
  A reply does not begin while you speak. If
  the panel keeps hearing its own voice on your speakers, talking over a reply
  stops working for that session; the shortcut still stops it. What you say while
  the agent works guides it, as typed words do. While it asks for an approval, what you say does not
  answer the request: the panel says **Sending…** and sends it once you chose, or the request ran out. If listening ends before a request
  has gone to the agent, nothing is sent and your words come back into the
  field. While it listens, the ring follows your voice and the panel shows the words it hears as you point at it. Until then the icon shows a microphone, and so does
  the menu bar icon.
  During a run the ring turns and the panel says what it does; a pause and a
  Stop say Paused and Stopping. As you point at it, the run's **Stop** (a
  red square and its word) is at its start and **Stop listening** beside the field under it. Under an approval or a question, **Stop listening**
  has a row of its own below. While it reads a reply
  aloud, it says Reading aloud.
  Listening ends with Stop or **Stop listening** (a small button with a stop sign
  in a circle and its name; while it reads a reply aloud it is
  **Stop reading**, which stops only the reply and keeps listening), Escape twice (also with the panel open), the **x** (which also closes the panel),
  your shortcut (which sends what you are saying, after any text you can see in the field; text a card or a reply covers stays there), switching to typing, typing in
  the field, Computer Use or **Show words while I speak** turned off, the panel going away
  (turning the agent off, as Clear shortcut does, or anything else that hides
  it, which also stops a reply it reads aloud), locking the screen on a Mac or Windows PC (which does the same, and nothing starts listening until you unlock it), or 5 minutes without speech. With **Talk and hand out work** (below) it keeps listening while a task works,
  for an hour at most. Typing in the field keeps what the field
  holds and sends nothing, and so does a microphone or connection error; every other end but the
  shortcut takes what you were saying out of the field. When typing ends listening,
  the recognizer's last correction of your words still replaces them, next to what
  you typed. If the 5 minutes run out
  while you are speaking, it waits a few seconds for you to finish, and what you
  were still saying then stays in the field. If listening cannot start again, the panel says **Listening stopped**,
  or shows the microphone's error instead, and a run that already answered still reads Done.
  If voice fails while the field is empty, the panel says **Voice failed** with
  **Retry**, which listens again, and **Type instead** beside it, and the error on the
  line under it. When no speech model is downloaded yet, **Open settings** takes the
  place of **Retry** and opens the page that downloads it. You can also just type.
  With Computer Use or **Show words while I speak** off, the microphone records one request at a
  time.
- **Live conversation.** A voice that listens and speaks in turns: see
  [Live conversation](#live-conversation).
- **Your sessions.** Ask the panel about your Kiro Crew sessions, such as "report on
  all my sessions", or to take you to one, such as "take me to the session that was
  fixing the login page". The agent reads the sessions your sidebar lists, with the
  titles the sidebar shows (a session with no title yet stays untitled), and answers
  in its usual reply, which it reads aloud when replies are read aloud. It finds a
  session from words of its title, its summary, its folder or tags, or what was said
  in it, and then brings the Kiro Crew window forward on it, as a click in the sidebar
  does. A page there with unsaved work asks you before it leaves. It can also open a page of Kiro Crew, such as a Settings page. It only reads
  and opens: it sends nothing to a session and changes no setting. In the Normal
  approval mode each of these asks you first; in Reads only the opening does. While you have the
  run paused or stopped, it can still read but not open. A report says what each session
  is doing with the states of the sidebar's board lanes (running, waiting for you, idle)
  and names one cut off as interrupted; one that waits for you to pick a choice is
  waiting for you. It
  leaves out app sessions, incognito or temporary chats and a crew member's private
  sessions, and reads a saved summary only while `session_summary.enabled` is on. It says how many it
  left out, never their titles. A closed
  chat is not in the report; the agent looks for it in your chat history, as in any
  chat, and cannot open it for you. With
  `session.semantic_search` on, it also finds a session by what it was about. The
  panel itself looks the same: no list is added to it.
- **Short tasks, fast.** A short task in one app, such as "pause the music in Music" or
  "open Notes and write hello", can be done in seconds, without waiting for the agent. Turn
  on **Do short desktop tasks without asking at each step** for **Desktop: short tasks done fast**, on the
  Decisions card under Settings > Developer > Feature Previews. You need a decision model that answers within half a second;
  Kiro Crew comes with none set up. The model then gets your request, the app's name and the
  text of the window. To have it work in an app that is not in front, write the app's name as
  the app does, such as "in Notes". No permission card shows. Stop ends it. Pause ends it too: the agent takes over and
  waits until you resume. It types only words from your request. If you ask to send, buy,
  delete or sign in, the agent does it as usual. If such a step comes up on the way, or the
  window asks for a password, it stops there, leaves the step to you, and reads Needs you. It never changes
  System Settings. A request it is not sure about goes to the agent as usual, about a second
  later at most. If it gets stuck, the agent goes on from there. It looks at the
  window once more right before each step: when that shows something else by then, such as the next song or another
  chat, it does not act and decides anew.
- **Its steps.** Each step it took is listed with a check once it did what it asked.
  A step outside an app says only its kind, such as **Read a file**, **Search the web**
  or **Use Jira**; what it read or ran is in the chat.
  A step whose approval was denied, that Kiro Crew refused, or that failed has a cross
  instead, read out as Not done. When you pause or stop the run, its last step says
  Paused or Stopped, so you can tell where it halted. The list keeps the newest step
  in view; scroll up and it stays where you put it until you scroll back down. A
  finished reply opens at its first line.
- **What it sees.** The agent reads the app's on-screen text through the accessibility
  layer, and it can take pictures of the windows it works in. Those pictures go to the AI
  model, as in any other chat, and show in the live view. A window with a password field is
  never pictured. Kiro Crew takes the first one only after **Run check** passed once in
  **Settings → Computer Use**, or after you turned the switch below on yourself: macOS can ask
  a question then, and it should come from your own click. To send none, turn off
  **Screenshots in Ask Kiro Crew** in the setup card; then it sends none even while
  **Automatic screenshots in chats** on the same page is on. If you
  turned it off before, it stays off. Only you can change it; an agent cannot.
- **Permissions.** The setup card's Permissions card has a row for Accessibility and
  one for Screen Recording, each with **Allow** or reading Allowed; the info icon
  beside each name says what it lets the app do. The panel shows a smaller copy
  under its field, from when you open it until both are on. A change you make in System Settings shows
  when you open the panel or come back to the app. If the app could not check them,
  the card says so, with **Retry**. **Allow** has macOS show its own request for
  the app, opens that permission's pane in System Settings, and shows a small window
  under System Settings' window that names the permission, with an arrow pointing up
  at the list, and shows the app's icon on a card with a grip that reads Turn on
  its switch above. Not listed? Drag this in. The app is usually already in that
  permission's list, switched off: turn its switch on. If the list does not show
  it, drag that card into the list, then turn its switch on. If the small
  window cannot show the icon, it says so, with **Retry** and **Ask the agent**,
  which opens the chat in the main window with the error ready to send. If the page
  you are on there has unsaved changes, the chat opens once you discard them, however
  long you take to answer; if you keep them, the small window stays as it was.
  Clicking **Ask the agent** again while that question is up does nothing: answer
  it first. The small
  window follows System Settings, and closes
  once the permission is on, when System Settings closes, from its close button, or
  after ten minutes. To follow it, Kiro Crew reads only where System Settings' window
  is, and only while Computer Use is on; otherwise the small window sits at the
  bottom of the screen. Kiro Crew never clicks, types or turns anything on in System
  Settings for you. After you turn Screen Recording on, the row reads Allowed and
  offers **Restart Kiro Crew**, which quits and reopens the app, because macOS applies Screen Recording only
  to an app started after the change; your open chats restart and your messages stay,
  and words you typed in the panel and did not send are back in its field.
  If the app cannot restart itself, the row says so: quit it and open it again. The card shows
  only in the desktop app when it started Kiro Crew itself; otherwise the Computer
  Use card's own steps stay.
- **You stay in charge.** **Pause** and **Stop** take effect on the agent's next
  action; Stop also ends its turn and every sub-agent it started, and the panel says
  Stopping until it has. What you ask in the panel until then waits its turn and starts by
  itself; the panel says how many wait, and another Stop ends those too. After a Pause none of them
  starts until you press **Resume**. A
  message you send from the chat page waits as well. When
  the chat cannot take a request for another reason, the panel says why and your words are back in the
  field. Words you send to guide a request that finishes before it reads them become an
  ordinary message of the chat, which cannot use the desktop once the request is over. Stop does not end a workflow, a monitoring loop or a scheduled
  job that the request started: those go on until you stop them where they are listed. Your
  shortcut during a run and the menu bar's Stop stop it too. While only its sub-agents
  still work, the first press opens the panel, where you can ask for something else, and
  the next one stops. Once you stop the
  run, no permission or question it was waiting on is left in the panel, and a
  permission also goes once the run ends. A request lasts
  until the sub-agents it started are done: you can ask for something else meanwhile,
  and it joins the same run. Once the
  request has ended, the agent changes nothing more on the Mac until you ask again from
  the panel; a chat page or channel message to
  the desktop agent's chat cannot drive the Mac then either. Click or type in the
  app it is about to act in and it waits until you have been still for two seconds, then goes
  on by itself; the panel says so meanwhile. Scrolling holds nothing up, nor does working in
  another app. If Kiro Crew cannot tell whether work still goes on, it
  ends the request and says so. While you use the mouse or keyboard, the agent does not
  move the pointer; it presses controls through the accessibility layer instead, or
  waits. In an app behind the one in front, it has to try a click that leaves your
  pointer and your windows alone before it may single-click or double-click with your
  left mouse button. Right clicks and drags are not held back like that. Reading the
  screen goes on while it is paused. If the panel closes or crashes during a run, Kiro
  Crew stops the run, and the menu bar's Stop stays until it has.
- **Routines.** Ask for work at a time, such as "Every weekday at 9, open the dashboards and
  write my summary in Notes." The agent makes it as it makes any scheduled job, with no extra
  card, and tells you its name, its time and the app it works in. Only your own request in the
  panel can make one, as often as you like, such as every hour. When it is due it runs in a chat of its own in the panel, the same one each time,
  with the same Stop and pause as a request of yours, and says which routine it is. It works in the app itself. Every
  click and keystroke asks you first, and waits ten minutes for you. With no answer that run ends, and the Schedule page
  says so. A question about a command or a file edit stays open instead, and the routine goes on when you press **Allow**.
  The Schedule page shows that run as failed while it waits for you, and how it went once it is over. One that is done after
  all counts as done: a routine for one time is over then, and one that was paused after failures runs again at its times.
  With Claude Code as the harness, one about a command waits ten minutes too. An open question holds back only the same routine:
  others run when they are due, and the panel then shows the question again. A routine that is paused at its question holds the others back until you press **Resume** or **Stop**. After you stop such a routine, answer the question on the chat page.
  If you press **Allow** while another routine works, the command runs, but clicks and typing have to wait until that one is over.
  To let it work alone, open it on the Schedule page and set its **Approval** to
  **Trust**. That covers everything it does while it runs, commands and connectors too, not only the
  one app. For the run that is going it also ends as soon as
  you write in its chat, also from a chat app, or to one of its helpers. On a shared Crew only you can set Trust on it, start it or resume it. While a request of yours or another routine is going, or the Mac is
  locked or asleep, it waits, and runs once when that is over. It waits up to four hours; after that, and while Kiro Crew is
  closed, that run is left out. One with an interval, such as every two days, runs as soon as the Mac is awake, however late. The panel comes up by itself
  when the routine starts, also when it was hidden or you started it yourself, and stays there. The Schedule page lists it, says why it did not run, and is where you pause or
  remove it; Stop, in the panel or on the chat page, ends one run and not the schedule, and a routine that waits starts a minute later at the earliest. You can change its words and its times there; new times leave out a run that waits. If an
  agent, an import or somebody else changes them,
  it is paused: ask for it again in the panel. Resumed, it is an ordinary job, which works in apps
  with nothing on screen to stop it.
- **The menu bar icon.** It shows what you should not miss: a small bell when the panel
  waits for your answer, a small microphone while it listens, and how a run ended that you did
  not look at yet, a small check for done or a small triangle for not done. Each badge has its own
  shape, and the icon's tooltip says the same in words. While a run goes, the panel
  stays on screen and shows it. The check and the triangle stay until you look at the panel or ask again.
  When voice fails, the icon shows no badge: the panel shows the failure.
- **Only you.** The panel answers only this computer's owner on this computer. A
  Shared Crew teammate, an app and the agent's own tools are refused, and on Windows
  and Linux the panel is not offered.
- **Preferences.** `computer_use.desktop_agent.speak_replies` in `config.json` sets
  whether the panel reads replies aloud. It reads each sentence as the reply
  arrives; when Kiro Crew cannot make the speech, the panel's built-in speech reads
  it instead. Stop, the shortcut, the switch to voice and talking over it end the
  reading.

### Live conversation

One service both listens and speaks in the hands-free session. Kiro Crew comes with **Amazon Nova
Sonic**, and your edition may add others. Turn on **Live conversation** on the Computer Use page; it
is off until you do. The line under the switch says who bills you and about how much. With more
than one service, the **Service** menu under the switch picks one.

- **What it hears.** From the moment you start a voice conversation with Ask Kiro Crew until you
  press **Stop listening** or listening ends in another way above, also during replies, and other
  people near the microphone too. No sentence needs a name. It speaks the replies. The service
  reads plain sentences; one with an amount, a time, a path or brackets, for example, is read by
  the voice in Settings > Voice. With **Dictate to the agent** (below) and **Speak replies** off,
  it only listens, and you read the replies. **Talk and hand out work** always speaks its answers.
- **When it stops.** If the service fails or stops, the listening ends and the panel says so. With
  **Dictate to the agent** your words stay in the field; start listening again, and the
  speech-to-text in Settings > Voice listens until you change the choice or load the page again.
  With **Talk and hand out work** your words are under **Transcript**, and **Retry** calls the
  same service again. With Computer Use or voice input
  turned off, the listening ends too. Turning the switch off ends it at once, also in a session. A
  change that a policy or an edited file makes ends it within about 2 seconds, or up to about 7
  while your disk does not answer. A service that is gone hears nothing; the line under the switch
  says that it turns back on if it returns, and turning the switch off takes it away.
- **Amazon Nova Sonic.** It runs in your own AWS account. You need an AWS profile on this Mac, the
  AWS CLI, and the voice libraries, which the desktop app has already (otherwise the row shows how
  to install them). The profile needs the permission `bedrock:InvokeModel` for the model
  `amazon.nova-2-sonic-v1:0`; [here is how to get one](#an-aws-profile-for-amazon-nova-sonic). If
  the profile gets its keys from a program (`credential_process`), give the program's full path
  there. A conversation runs it as it starts, and again only when its keys may run out soon: the
  panel says **Connecting** until it answers, and one that takes more than about 50 seconds stops
  the start.
  1. Turn on **Live conversation**, type the name of the profile and pick a region. The model is
     in us-east-1, us-west-2, eu-north-1 and ap-northeast-1.
  2. The row says that your voice and the replies go to Amazon Bedrock in your AWS account, and
     shows which account that is. If your sign-in ran out, sign in again and press **Retry**.
  3. Press **Confirm and enable**. That confirms the account and turns it on. It is asked once:
     after that the row says **AWS account Ready**, and shows the account again only when
     something is to be repaired, such as a sign-in that ran out.

  AWS bills your account for it: about 1 to 2 US cents a minute while someone talks, and next to
  nothing in silence (prices of December 30, 2026, in us-east-1). What AWS does with the sound:
  [data protection in Amazon Bedrock](https://docs.aws.amazon.com/bedrock/latest/userguide/data-protection.html).
  Kiro Crew keeps no sound. Amazon lists English, French, German, Hindi, Italian, Portuguese and
  Spanish. Chinese worked in our tests, but Amazon does not promise it. When you change from Chinese to English before a reply came, it can miss that sentence: say it
  again. If it does not understand your language, turn the switch off: the speech-to-text and the
  voice in Settings > Voice take over again. Turning it off also ends an open conversation, and
  turning it on again asks nothing. To have Kiro Crew forget the AWS account too, press
  **Forget the confirmed AWS account** while it is off; the last four digits beside it say which account. If it could not start, the panel says why,
  with **Open settings** when a step is missing, and your next conversation tries it again. A profile that gets its keys
  from a program of its own may ask you to sign in there: finish that first.
- **Three ways.** Once Amazon Nova Sonic is on, three names stand under the switch. **Dictate to the
  agent** is the one it starts with: Kiro Crew's agent answers you, and the voice takes down what
  you say and reads the replies. **Talk and hand out work** answers you itself and hands work to
  Kiro Crew's agents: it starts tasks in chats of their own, tells you how they go and stops them.
  Each chat keeps its own rules and approval cards. When a task needs your OK the card is on the
  panel. The voice reads an ordinary one out to you: the tests, a build, or a change of one text or
  program file. Say "go ahead" or "no" within 15 seconds; a yes counts in English and Chinese only.
  Anyone near the microphone can answer it, since the voice does not know who speaks. What
  installs, deletes, sends, pays or pushes, what changes a file that Kiro Crew itself follows (its
  memory, steering, prompts, skills or scheduled jobs), or what the safety check flagged, waits for
  your click.
  **Talk and use my apps** does that too, and also does short things in your apps itself.
  - **In your apps.** With **Talk and use my apps**, right after you said it, the voice opens an app,
    presses a button, types, picks from a list, turns a switch, scrolls, goes back, or
    tells you what is there. It asks for no permission for those, whatever approval mode your chats
    have. The panel shows "Working in" and the app, with Pause and Stop, and "stop" said aloud ends
    it at once. What sends, deletes, pays, signs in or grants something is left to you, and so is what
    tells everybody, ends a contract or a booking, or hands over an account: it gets that
    ready and tells you which button to press: "Press Send in Mail yourself. It was not pressed." stays in the panel
    until you ask for the next thing. It saves when you ask for that, and tells you when nothing in
    the window shows that the file was saved.
    While you type or click in that app yourself it waits, and goes on when your hands are still for
    two seconds. After 30 seconds it leaves the step and tells you why. When you press **Pause**,
    **Paused in TextEdit, not finished. Say "go on" to finish.** stays in the panel.
    It works in the app you have in front when you speak, your browser too, or in one that you name.
    With neither it asks which one. What you dictate goes beside what stands there. A word, a line or
    all of it is replaced when you ask for that, at once, and it tells you what it replaced:
    "Changed Monday to Tuesday." Say
    "change it back" and the old words return, and once more for the change before that. It asks first,
    aloud, only when it could not put back what you wrote there: more than 10,000 characters, a picture,
    several lines in a chat field, or a place that the app does not tell. When what came back is not
    the same letter by letter, or the app does not show it, it says so and keeps the old words, and
    **Command-Z** in the app can still have them. After
    it typed something it says what it wrote, so you hear it when it misheard a word. Until you say
    so, the new text stands there. Kiro Crew keeps the old words in memory while the conversation
    lasts, never on disk, and without their formatting. When that place was changed since, it leaves
    it alone and tells you what was there.
    "Change Monday to Tuesday" changes that one word, also in a long text, and "replace the last line
    with buy bread" that line. When the words stand there more than once it changes nothing and asks
    which one; you can also select the place and say "change this to Tuesday". In a window that is too
    large to read whole it leaves Return to you and writes several lines as one.
    It knows a button that sends or pays by its name and by what the
    voice model makes of it, so one with an unusual name can slip through: in our tests 6 of 59 did,
    such as "Boot from workspace". It does not open or read apps for passwords, purchases, installs
    or commands. What it can not do itself, such as a long text, it hands to an agent.
  - **What it is sent.** All of it goes to Amazon Bedrock in your AWS account, at the same price as
    above. For the second and third way the profile also needs `bedrock:InvokeModel` for
    `amazon.nova-2-5-sonic`.

    | When | What goes |
    |---|---|
    | **Dictate to the agent** | your speech and, with **Speak replies** on, the text of the replies it reads |
    | The other two ways | your speech, what was said, the names and states of your sessions and the ends of their replies |
    | **Talk and use my apps**, as you begin to speak | the app in front, how many buttons and fields it shows, and the names of up to 80 apps. No word of a window |
    | The same, when it looks or does something | the app and window by name, buttons, lists, texts and what the fields hold, at most 5,000 characters at a time, and its last 12 steps |
    | Every few minutes, when the connection is renewed | the last 40 things that were said and done, once more |
    | You speak Chinese | what it answers, also over a second connection to the same account, which reads it aloud |

    - **It decides by what it heard whether to look**, and it can mishear: in our tests it looked at
      the window in 4 of 123 sentences that were only talk.
    - **Never sent:** pictures, password fields, and apps for passwords, purchases, installs or
      commands. System Settings is read like any app.
    - **Taken out first:** what looks like a key or a password. Names, addresses, amounts and
      messages stay, and so does a password in an ordinary field that does not look like one.
    - **Two others can get some of it.** A decision model, if you turned one on for app windows
      (**Settings > Developer**, the Decisions card), gets your sentence and the names and texts of
      the window. An agent that the voice hands work to gets your words and its last 12 steps.
    - After **Stop** or **Pause** an answer that was on its way still arrives. After that it is told only what it
      had typed itself.
  - **Talking.** Start and end it as before: your shortcut, or the microphone. Typing in the field
    ends it too, and keeps what you type; so does the X, which also hides the panel. It keeps listening while a task works, and it ends
    by itself after an hour. Speak over the voice to stop it, or press **Stop
    talking**; the work goes on. "Stop everything" or "cancel all"
    pauses all of it and ends nothing: say "go on" to continue.
  - **Reading.** Point at the icon: the tasks are there, a click opens one, and **Transcript**
    shows what was said. Kiro Crew keeps that in memory for 10 minutes after the conversation,
    never on disk, and the next one goes on from it. Turning this voice off forgets it at once.
  - **Chinese.** This voice has no sound for Chinese, so a second connection reads it. A sentence
    that one does not read as written is read by your computer's own voice.
  - **If it stops**, the panel says so in a few words, with **Retry**. A lost connection does not
    stop your tasks.

### An AWS profile for Amazon Nova Sonic

A profile is the name under which the AWS CLI keeps an AWS sign-in on your Mac. You need an AWS account.

1. If you have no profile yet, run one of these in Terminal and answer its questions:
   `aws configure sso` if you sign in to AWS through your company, or `aws configure` if you
   have an access key. The second one makes a profile with the name `default`.
2. Its user or role needs the permission `bedrock:InvokeModel`. Add this policy to it in the IAM
   console, or send it to the person who manages your AWS account. The second model is for **Talk
   and hand out work**; leave its line out if you only dictate:

   ```json
   {
     "Version": "2012-10-17",
     "Statement": [{
       "Effect": "Allow",
       "Action": "bedrock:InvokeModel",
       "Resource": [
         "arn:aws:bedrock:*::foundation-model/amazon.nova-2-sonic-v1:0",
         "arn:aws:bedrock:*::foundation-model/amazon.nova-2-5-sonic"
       ]
     }]
   }
   ```
3. Turn on **Live conversation** and type the name of the profile into **AWS profile**.

## Troubleshooting

**I turned the permission on, but the Mac card still says it is missing.**
macOS applies a new permission only to a freshly started process: quit and
reopen the app the card names (the one that started Kiro Crew). Make sure the
switch you turned on is for that app.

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

**The desktop session reads Background service (Session 0).** Kiro Crew is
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
or sign in, then choose **Check again**. The setup dialog says which of these
it found, in your language. `kirocrew computer setup` reads the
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
neither. The built-in Linux driver then looks for a desktop you are logged in to,
or an X server running as your own user, and for the accessibility bus your
desktop's programs use; when it finds none, log in to your desktop first, then
choose **Check again**. On a computer with no desktop at all, such as a Remote Crew,
start a private desktop instead (see
[A Linux computer with no desktop session](#a-linux-computer-with-no-desktop-session)).

**The built-in Linux driver says this is a Wayland desktop.** It does not send
keystrokes or clicks at a point or capture a window on a Wayland desktop. It still
reads windows and acts on their controls. On a session with no `DISPLAY`, log in
with an X11 session for keystrokes, clicks at a point and window capture. With
`DISPLAY` set, or on XWayland, log in with an X11 session too.
If the display it names is an X server of its own, such as Xvfb, start Kiro Crew
without `WAYLAND_DISPLAY` and `XDG_SESSION_TYPE=wayland`.

**The built-in Linux driver says it sends no raw input on this Wayland desktop.**
On a Wayland desktop, XWayland apps included, only controls the agent addresses
by their element are acted on. Ask it to click the button or type into the field
itself, rather than at a point or with a key press.

**The built-in Linux driver says an XWayland app publishes no accessibility
tree.** Tk, Java without its accessibility bridge and Wine apps publish none, and
on a Wayland desktop the built-in driver reaches a window only through its tree.
Log in with an X11 session, where Kiro Crew can click such a window at a point.

**The built-in Linux driver says an app was started with `NO_AT_BRIDGE` set.**
That environment variable, set to `1`, turns off the accessibility bridge of
apps that read it, such as GTK 3 apps, so their controls cannot be read. A shell,
a script or a launcher may have set it. The driver names it when the app
publishes no tree and its environment holds it; it cannot prove that it is the
cause. Close the app, then start it again without the variable, or ask the agent
to launch it. An app Kiro Crew launches never gets the variable, even when Kiro
Crew itself was started with it, so its controls can be read.

**Setup keeps failing.** Press **Run check** again after you fix what the dialog
names. Where setup offers **Reset setup**, it forgets the desktop check's result and
starts the walk over. It does not remove any permission you granted.

**Setup no longer offers Install driver or Restart driver.** Kiro Crew no longer
runs the downloaded driver, so there is nothing to install or restart (see
[If you used the downloaded driver](#if-you-used-the-downloaded-driver)).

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
  with administrator rights or as 32-bit Python on 64-bit Windows are refused with
  a reason that says what to do: install the app for all users, fix the
  permissions of the folder the reason names, restore the default permissions of
  the system program that shows a window such as Settings, start the app from its
  install folder rather than through a link, run the gateway as a standard user on
  64-bit Python, or empty `allowed_apps` and block apps with `extra_denied_apps`
  instead. When the built-in driver cannot load, the refusal says so. On a
  32-bit gateway on 64-bit Windows, windows of packaged apps such as Settings are
  listed under their host's name rather than their title, whatever the list holds.
  On macOS and Linux an entry still matches the app's name for now.
- **On macOS, `extra_denied_apps` can name a helper program by its bundle's id.** A
  program that ships in a `.bundle` folder with no `.app` above it, such as the one
  that draws the administrator sign-in (`com.apple.SecurityAgent`), is listed by its
  process name and has no bundle id in the app list. An `extra_denied_apps` entry
  matches that bundle's id as well as the name. `allowed_apps` and the `app` argument
  of a tool call do not read the id: they match such a program by its name only.
- **The private desktop's files are hidden from agents.** On a Linux computer
  with no desktop session, the private desktop keeps its display cookie, its bus
  sockets and the home folder its apps use in the `computer-use-desktop` folder
  of Kiro Crew's data folder. Commands an agent runs in its sandbox see that folder
  empty, and the agent's file tools cannot open it.

## How it drives a window

The agent reads the window first and prefers to address a control by its position
in that outline rather than by pixel coordinates. That is what makes the
protections above enforceable: a password field is refused by its identity in the
tree, which pixels cannot express. Coordinates remain available for canvases,
sliders, and custom-drawn interfaces that expose no usable control.

On macOS and Windows, a click or drag at coordinates is aimed from the agent's
last read of that window. If you move or resize the window after that read, or
the agent never read it, the gesture is refused with nothing sent, and the agent
reads the window again before it tries the new position. The window is checked
again right before the gesture is sent, so a move made while it waited for
another chat's gesture is refused the same way.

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
key when it means Enter. On macOS and Linux, a field that takes one line, such as a search
field, gets none: one at the start or end of the text is left out and one inside becomes a space,
and the agent is told so. On Windows, where a field does not say how
many lines it takes, one at the start or end is left out too, and one inside goes out as a
character. A terminal runs what stands there, so on macOS one at the start or end is left out
there too, and in any field that does not say its text can be written, as a terminal panel inside
an editor does not. One inside the text still goes in and can run the line before it. A web page on macOS drops a typed line break, so there Kiro Crew writes the
whole field once with the text in it. The page's undo does not take that back.

The outline lists each control under the one that contains it, on Windows as on
macOS, so a toolbar's buttons come right after the toolbar, one level in. A plain
container with no name is left out and costs no level of the depth limit, so the
buttons a web page nests under many plain containers are still listed. On macOS a
long list or sidebar early in a window does not use up the whole outline: the items
after it in the same container, such as the window's own buttons and a status line,
keep a place, though a group of controls after it may show only its first few.

On Windows a check box or toggle switch shows whether it is on in the outline, as `1`
or `0`, as it does on macOS, so the agent reads the state before it changes it. A
check box that is neither on nor off shows nothing.

On macOS a form field with no name of its own, such as a text field after a `Name:`
label, shows that label's text as its name, so the agent can tell the fields of a form
apart without a screenshot. A password field reads no label.

When a window shows the agent nothing but its own frame, as a canvas, a game, a WebGL
page or a remote screen does, the outline says so on macOS and Windows and tells the
agent to read once more and then click by position from the screenshot, so it does not
keep reading a window that will not show more.

On macOS and Windows a screenshot is made a little smaller than the configured size
when that size would hold more pixels than a vision model reads, as it would for a 4:3
or a square window, so the model reads it without shrinking it. The model then pays
only for what it reads, and a position it takes from the screenshot lands where it
means.

A call that leaves out an argument the tool needs is refused with the argument's name
and a sentence that tells the agent to send the call again with it, so it does not
send the same call twice.

A call that sends arguments the tool does not take is refused once, with every one of
them named next to the arguments it does take.

An agent whose runtime sends a yes or no or a number as text, such as `"false"` for
`screenshot` or `"2"` for `pages`, has it read as the value it spells instead of refused.

On macOS the outline leaves out two actions that nearly every control on a web page
offers, opening its context menu and scrolling it into view, which makes a page's
outline about a third shorter. The agent can still ask for either by name.

A very long window, such as a mail program or a web page with thousands of controls,
is shown up to the size one answer can carry. The agent then gets the focused and
selected items, what is in view and the first rows of each list, and the outline
counts what it left out and where. The agent cannot act on a control that was left out
until it scrolls it into view or reads the window again with shorter texts.

When the outline stops early, it says why on macOS and Windows: the agent asked for
fewer controls than the window has, the app was too slow to answer the whole read, or
one list was longer than a single read takes. The agent asks for a longer outline only
in the first case; an app too slow to answer is read again once it is idle.

Apple Notes can be slow to list the notes that are scrolled out of view. The agent then reads the
notes in view and the open one, and is told how many are not shown. It scrolls the list when it
needs another one.

On macOS, an app that stops answering costs one read of about two seconds: the outline
stops at the first control that did not answer, without a picture of the window, and
the agent does not wait on the rest of the window. An action into an app that stops
answering while computer use finds its control is refused the same way as on Windows:
the agent is told the app is not responding and that nothing was sent, and its last
outline of the window stays usable. On macOS and Windows the same goes for an app so
slow that finding the control runs out of time before it gets there.

Before it acts on a control, computer use checks that the control at that place in the
outline is still the one the agent was shown, and refuses if the window changed. On
macOS and Windows this check is made while it finds the control, so each action reads
the window once less. A refusal because the window changed, or because the agent's
last outline of it is more than 90 seconds old, comes with the window's outline as it
is now, so the agent can act on its next call without reading the window again. An
agent that stops without ending its turn does not keep its outlines and screenshots
in memory: half a minute or so after they are 90 seconds old they are let go, and the
age of each outline is kept for 15 minutes more so a late action still gets the
window read again. When the agent asks to open an app that already has a window, no
second copy starts, and the reply carries that window's outline the same way. On
Windows this holds too when the app's window is minimized or on another virtual
desktop: no second copy starts, and the reply asks the agent to have you bring the
window forward, since it cannot read a window you cannot see.

On macOS and Windows, the reply to an action also says when the action closed the
window it acted on, such as Cancel in a dialog, instead of showing an outline of a
window that is gone. When the action opened another window of the same app, such as a
save dialog, the reply names it and says whether it is in front. The agent then reads
the app again to see it. A window your `allowed_apps` or `extra_denied_apps` lists keep
the agent away from is not named.

On Windows, reading a window shows that window only, never a dialog it has open. While a
dialog such as Save As or a message box is open, Windows refuses clicks on the window
behind it, so the reply names the dialog, says a click is refused until it closes, and
the agent reads the dialog by its title. A dialog your lists keep the agent away from is
neither shown nor named.

With `computer_use.refresh_diff` set to `true` in `config.json` (off by default),
an action's reply on macOS and Windows can list only the controls that changed, were
added or are gone, when every other control kept its place in the outline. Anything
else, such as a control that moved, a longer change, a cut outline or a sixth short
reply in a row, sends the whole outline, which then starts by saying it replaces every
earlier outline of that window, so the agent does not act on a position from an older
one. The short reply shows nothing the whole outline would not, and after Kiro Crew
compacts a conversation the next reply is the whole outline again. With the setting
off, and on Linux, an action's reply carries the whole outline and nothing ahead of it.

## Related docs

- [Configuration](configuration.md): the config file and what is deliberately not in it
- [Blocked commands](blocked-commands.md): the other refusals and how to read them
- [Dashboard](dashboard.md): Settings and where the tabs live
