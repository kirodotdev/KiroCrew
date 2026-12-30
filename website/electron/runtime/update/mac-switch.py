"""Put a macOS update that lies ready beside the app in the app's place, once the app has ended.

mac-prepare.js gives this file to the app's own Python. `apart PROGRAM ...` becomes that program,
which can do nothing (apart()), and `stamp NEW` prints what stamp() says of NEW. Else it puts
NEW in. It imports all it uses first: after the exchange its own library folder belongs to the
new version.

    PID       the app that is quitting
    NEW       the unpacked new version, in a folder of its own on the same disk
    CHECKED   the stamp of NEW from just before its signature was checked
    APP       the installed app
    FRONT     "1" to open the app in front again, else behind what the person does by then
    AGAIN     "1" to open the app also when NEW did not go in
    REFUSED   file that gets the new version's name when it did not go in
    VERSION   that name
"""

import ctypes
import fcntl
import hashlib
import os
import select
import shutil
import subprocess
import sys
import time

RENAME_SWAP = 2
POSIX_SPAWN_SETEXEC = 0x40
# What the first run of an update may do: read itself and the system, and end. The system
# includes Rosetta's runtime and its translations, which an Intel app on Apple silicon needs.
FIRST_RUN = """(version 1) (deny default)
(allow process-exec*) (allow sysctl-read) (allow file-read-metadata)
(allow file-read* (subpath (param "APP")) (subpath "/System") (subpath "/usr/lib")
  (subpath "/usr/share") (literal "/") (literal "/dev/null") (literal "/dev/urandom")
  (subpath "/usr/libexec/rosetta") (subpath "/Library/Apple/usr/libexec/oah")
  (subpath "/private/var/db/oah"))"""
# The app ends itself within 5 s of its quit (forceExitFailsafe in feed-lane.js). One that
# still runs after this was kept open, and is not replaced.
QUIT_LIMIT_S = 60
# The replaced version is deleted when the new one's start is over.
DELETE_AFTER_S = 30


def apart(program: str, *words: str) -> None:
    """Become `program`, in a sandbox and as an app of its own to macOS.

    An unpacked update can be changed after its check, by an agent in a sandbox too. What runs
    here must not do for it what it may not do itself. And macOS counts any other program that
    the app starts as the app, with the person's leave for the microphone and the screen.
    Raises when macOS cannot do this, and then nothing has run.
    """
    # By its real place, as the sandbox sees it. Only the folder's: a link in the app's place leads out.
    folder, name = os.path.split(os.path.normpath(os.path.join(program, "..", "..", "..")))
    allowed = "APP=" + os.path.join(os.path.realpath(folder), name)
    command = ["/usr/bin/sandbox-exec", "-D", allowed, "-p", FIRST_RUN, program, *words]
    libc = ctypes.CDLL(None)
    how = ctypes.c_void_p()
    libc.posix_spawnattr_init(ctypes.byref(how))
    libc.posix_spawnattr_setflags(ctypes.byref(how), ctypes.c_short(POSIX_SPAWN_SETEXEC))
    if libc.responsibility_spawnattrs_setdisclaim(ctypes.byref(how), 1):
        raise OSError("macOS does not start it as an app of its own")
    arguments = [os.fsencode(argument) for argument in command]
    names = [b"%s=%s" % pair for pair in os.environb.items()]
    failed = libc.posix_spawn(
        None,
        arguments[0],
        None,
        ctypes.byref(how),
        (ctypes.c_char_p * (len(arguments) + 1))(*arguments),
        (ctypes.c_char_p * (len(names) + 1))(*names),
    )
    raise OSError(failed, os.strerror(failed), command[0])


def wait_for_end(pid: int) -> bool:
    queue = select.kqueue()
    try:
        exits = select.kevent(pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD, select.KQ_NOTE_EXIT)
        return bool(queue.control([exits], 1, QUIT_LIMIT_S))
    except ProcessLookupError:
        return True
    finally:
        queue.close()


def people_in(app: str) -> set[int]:
    """The user numbers of all who have this app open. Its files stay under a running app.

    By the file that macOS runs. The command in the list of processes can name it in any way.
    """
    everybody = ["/bin/ps", "-ax", "-o", "pid=", "-o", "uid="]
    listed = subprocess.run(everybody, stdout=subprocess.PIPE, encoding="utf-8")
    programs = os.open(os.path.join(app, "Contents", "MacOS"), os.O_RDONLY)
    # Both paths come from the system, so they are spelled in one way.
    here = fcntl.fcntl(programs, fcntl.F_GETPATH, bytes(1024)).rstrip(b"\0")
    os.close(programs)
    libc = ctypes.CDLL(None)
    runs = ctypes.create_string_buffer(4096)
    people = set()
    for pid, who in (line.split() for line in listed.stdout.splitlines()):
        # 0 for one that has ended since.
        if libc.proc_pidpath(int(pid), runs, len(runs)) > 0 and os.path.dirname(runs.value) == here:
            people.add(int(who))
    return people


def stamp(app: str) -> str:
    """A text that is another one after any change to what is in `app`.

    Of everything in there it holds the name, the file id and the change time. Each write and
    each new permission sets the change time to now, and no program can set it back. `app`
    itself is left out, because the exchange changes its times.
    Raises OSError for what could be changed from elsewhere after the look: a link in the
    place of the app, a file with a second name, another disk that is mounted in it.
    """
    if os.path.islink(app):
        raise OSError(f"{app} is a link")
    disk = os.lstat(app).st_dev
    seen = hashlib.sha256()

    def look(folder: bytes) -> None:
        for entry in sorted(os.scandir(folder), key=lambda entry: entry.name):
            its = entry.stat(follow_symlinks=False)
            seen.update(b"%r %d %d\n" % (entry.name, its.st_ino, its.st_ctime_ns))
            is_folder = entry.is_dir(follow_symlinks=False)
            if its.st_dev != disk or (its.st_nlink > 1 and not is_folder):
                raise OSError(f"{entry.path!r} is in more than one place")
            if is_folder:
                look(entry.path)

    look(os.fsencode(app))
    return seen.hexdigest()


def exchange(new: str, app: str) -> None:
    """One rename for both, so there is an app at every moment, whatever ends this program."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renamex_np(os.fsencode(new), os.fsencode(app), RENAME_SWAP):
        raise OSError(ctypes.get_errno(), "the exchange was refused")


def put_in(new: str, checked: str, app: str) -> bool:
    """Exchange the two, and back again unless what is installed then is what was checked.

    Not before the exchange: only after it does nothing lie between the look and the use.
    When macOS refuses the way back, this program ends here and opens nothing.
    """
    try:
        exchange(new, app)
    except OSError as err:
        print(err, flush=True)
        return False
    try:
        same = stamp(app) == checked
    except OSError:
        same = False
    if not same:
        print("the update was changed after its check", flush=True)
        exchange(new, app)
    return same


def note(refused: str, version: str) -> None:
    """Leave this version to Squirrel from now on. The app opens without this note too.

    Made anew: somebody can have put a link there, which would lead the writing elsewhere.
    """
    try:
        if os.path.lexists(refused):
            os.unlink(refused)
        with open(refused, "x", encoding="utf-8") as file:
            file.write(version)
    except OSError as err:
        print(err, flush=True)


def open_again(app: str, front: bool, came_in: bool) -> None:
    # -n: LaunchServices can still take the app that has just ended for a running one.
    # -g leaves the app behind, and the variable tells it to leave its window there (opened-behind.js).
    word = "with-update" if came_in else "without-update"
    options, says = ([], {}) if front else (["-g"], {"KIROCREW_OPENED_BEHIND": word})
    # What the app has given this program, and nothing that macOS or Python has added.
    chosen = {name: text for name, text in os.environ.items() if name.startswith("KIROCREW_")}
    subprocess.run(["/usr/bin/open", "-n", *options, app], env=chosen | says)


def main(
    pid: str, new: str, checked: str, app: str, front: str, again: str, refused: str, version: str
) -> None:
    if not wait_for_end(int(pid)):
        return
    people = people_in(app)
    if os.getuid() in people:  # opened again since
        return
    if people:  # in another login of this Mac: the update waits for a quit without them
        print("another person has the app open", flush=True)
        if again == "1":
            open_again(app, front == "1", came_in=False)
        return
    came_in = put_in(new, checked, app)
    if not came_in:
        note(refused, version)
    if came_in or again == "1":
        open_again(app, front == "1", came_in)
    # What lies at `new` now is the replaced version, or the one that was refused.
    time.sleep(DELETE_AFTER_S)
    os.setpriority(os.PRIO_DARWIN_PROCESS, 0, os.PRIO_DARWIN_BG)
    shutil.rmtree(new, ignore_errors=True)


if __name__ == "__main__":
    if sys.argv[1] == "apart":
        apart(*sys.argv[2:])
    elif sys.argv[1] == "stamp":
        print(stamp(sys.argv[2]))
    else:
        main(*sys.argv[1:])
