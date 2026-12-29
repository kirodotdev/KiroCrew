"""Probe a Low-labelled, owner-only named pipe on a real Windows host.

Open point 2 of docs/request-for-change/rfc-codex-bedrock-builder-creds.md
plans a pipe that only the owner can open and that carries a Low mandatory
label, so that a Low-integrity child of the owner can connect. This script
checks that on the host it runs on:

A. A Low-integrity process of the same user opens the labelled pipe and reads
   one message from the server.
B. A process of another local user cannot open the labelled pipe.
C. A Low-integrity process cannot open the same pipe without the Low label.
D. The server reads the client's process id and its integrity level.
E, F. Informational: WRITE_DAC by a Low client, and the descriptor of
   rfc-windows-agent-channel.md 5.2 (OWNER RIGHTS ACE, NWNR label).

The checks run once with the server at the job's own integrity level and once
more with the server lowered to Medium, as the dashboard runs. The script
prints only check names, PASS/FAIL/INFO, Win32 error codes and integrity
levels. It exits non-zero if A, B or C fails. Python ctypes only.

Usage: python -I -B scripts/win_pipe_probe.py
"""

from __future__ import annotations

import ctypes
import os
import secrets
import shutil
import string
import subprocess
import sys
import threading
from ctypes import wintypes as wt

if os.name != "nt":
    print("this probe runs on Windows only")
    sys.exit(2)

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
adv = ctypes.WinDLL("advapi32", use_last_error=True)


def _fn(dll, name, res, *args):
    f = getattr(dll, name)
    f.restype = res
    f.argtypes = list(args)
    return f


LPVOID = ctypes.c_void_p
PDWORD = ctypes.POINTER(wt.DWORD)
PHANDLE = ctypes.POINTER(wt.HANDLE)
PLPVOID = ctypes.POINTER(LPVOID)
PLPWSTR = ctypes.POINTER(wt.LPWSTR)


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", wt.DWORD), ("lpSecurityDescriptor", LPVOID), ("bInheritHandle", wt.BOOL)]


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD), ("lpReserved", wt.LPWSTR), ("lpDesktop", wt.LPWSTR), ("lpTitle", wt.LPWSTR),
        ("dwX", wt.DWORD), ("dwY", wt.DWORD), ("dwXSize", wt.DWORD), ("dwYSize", wt.DWORD),
        ("dwXCountChars", wt.DWORD), ("dwYCountChars", wt.DWORD), ("dwFillAttribute", wt.DWORD),
        ("dwFlags", wt.DWORD), ("wShowWindow", wt.WORD), ("cbReserved2", wt.WORD),
        ("lpReserved2", LPVOID), ("hStdInput", wt.HANDLE), ("hStdOutput", wt.HANDLE), ("hStdError", wt.HANDLE),
    ]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wt.HANDLE), ("hThread", wt.HANDLE), ("dwProcessId", wt.DWORD), ("dwThreadId", wt.DWORD)]


class SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", LPVOID), ("Attributes", wt.DWORD)]


class TOKEN_MANDATORY_LABEL(ctypes.Structure):
    _fields_ = [("Label", SID_AND_ATTRIBUTES)]


CreateNamedPipeW = _fn(k32, "CreateNamedPipeW", wt.HANDLE, wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, LPVOID)
ConnectNamedPipe = _fn(k32, "ConnectNamedPipe", wt.BOOL, wt.HANDLE, LPVOID)
DisconnectNamedPipe = _fn(k32, "DisconnectNamedPipe", wt.BOOL, wt.HANDLE)
WaitNamedPipeW = _fn(k32, "WaitNamedPipeW", wt.BOOL, wt.LPCWSTR, wt.DWORD)
GetNamedPipeClientProcessId = _fn(k32, "GetNamedPipeClientProcessId", wt.BOOL, wt.HANDLE, ctypes.POINTER(wt.ULONG))
CreateFileW = _fn(k32, "CreateFileW", wt.HANDLE, wt.LPCWSTR, wt.DWORD, wt.DWORD, LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE)
ReadFile = _fn(k32, "ReadFile", wt.BOOL, wt.HANDLE, LPVOID, wt.DWORD, PDWORD, LPVOID)
WriteFile = _fn(k32, "WriteFile", wt.BOOL, wt.HANDLE, LPVOID, wt.DWORD, PDWORD, LPVOID)
CloseHandle = _fn(k32, "CloseHandle", wt.BOOL, wt.HANDLE)
LocalFree = _fn(k32, "LocalFree", LPVOID, LPVOID)
GetCurrentProcess = _fn(k32, "GetCurrentProcess", wt.HANDLE)
OpenProcess = _fn(k32, "OpenProcess", wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
WaitForSingleObject = _fn(k32, "WaitForSingleObject", wt.DWORD, wt.HANDLE, wt.DWORD)
GetExitCodeProcess = _fn(k32, "GetExitCodeProcess", wt.BOOL, wt.HANDLE, PDWORD)
TerminateProcess = _fn(k32, "TerminateProcess", wt.BOOL, wt.HANDLE, wt.UINT)

OpenProcessToken = _fn(adv, "OpenProcessToken", wt.BOOL, wt.HANDLE, wt.DWORD, PHANDLE)
DuplicateTokenEx = _fn(adv, "DuplicateTokenEx", wt.BOOL, wt.HANDLE, wt.DWORD, LPVOID, ctypes.c_int, ctypes.c_int, PHANDLE)
GetTokenInformation = _fn(adv, "GetTokenInformation", wt.BOOL, wt.HANDLE, ctypes.c_int, LPVOID, wt.DWORD, PDWORD)
SetTokenInformation = _fn(adv, "SetTokenInformation", wt.BOOL, wt.HANDLE, ctypes.c_int, LPVOID, wt.DWORD)
GetLengthSid = _fn(adv, "GetLengthSid", wt.DWORD, LPVOID)
ConvertStringSidToSidW = _fn(adv, "ConvertStringSidToSidW", wt.BOOL, wt.LPCWSTR, PLPVOID)
ConvertSidToStringSidW = _fn(adv, "ConvertSidToStringSidW", wt.BOOL, LPVOID, PLPWSTR)
ConvertStringSecurityDescriptorToSecurityDescriptorW = _fn(
    adv, "ConvertStringSecurityDescriptorToSecurityDescriptorW", wt.BOOL, wt.LPCWSTR, wt.DWORD, PLPVOID, ctypes.POINTER(wt.ULONG))
ConvertSecurityDescriptorToStringSecurityDescriptorW = _fn(
    adv, "ConvertSecurityDescriptorToStringSecurityDescriptorW", wt.BOOL, LPVOID, wt.DWORD, wt.DWORD, PLPWSTR, ctypes.POINTER(wt.ULONG))
GetSecurityInfo = _fn(adv, "GetSecurityInfo", wt.DWORD, wt.HANDLE, ctypes.c_int, wt.DWORD, PLPVOID, PLPVOID, PLPVOID, PLPVOID, PLPVOID)
CreateProcessAsUserW = _fn(
    adv, "CreateProcessAsUserW", wt.BOOL, wt.HANDLE, wt.LPCWSTR, wt.LPWSTR, LPVOID, LPVOID, wt.BOOL, wt.DWORD,
    LPVOID, wt.LPCWSTR, ctypes.POINTER(STARTUPINFOW), ctypes.POINTER(PROCESS_INFORMATION))
CreateProcessWithTokenW = _fn(
    adv, "CreateProcessWithTokenW", wt.BOOL, wt.HANDLE, wt.DWORD, wt.LPCWSTR, wt.LPWSTR, wt.DWORD, LPVOID,
    wt.LPCWSTR, ctypes.POINTER(STARTUPINFOW), ctypes.POINTER(PROCESS_INFORMATION))
CreateProcessWithLogonW = _fn(
    adv, "CreateProcessWithLogonW", wt.BOOL, wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, wt.LPCWSTR, wt.LPWSTR,
    wt.DWORD, LPVOID, wt.LPCWSTR, ctypes.POINTER(STARTUPINFOW), ctypes.POINTER(PROCESS_INFORMATION))

INVALID_HANDLE = ctypes.c_void_p(-1).value
GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
READ_CONTROL, WRITE_DAC = 0x00020000, 0x00040000
OPEN_EXISTING = 3
PIPE_ACCESS_DUPLEX, FILE_FLAG_FIRST_PIPE_INSTANCE = 0x3, 0x00080000
PIPE_TYPE_MESSAGE, PIPE_READMODE_MESSAGE, PIPE_REJECT_REMOTE_CLIENTS = 0x4, 0x2, 0x8
ERROR_PIPE_CONNECTED, ERROR_PIPE_BUSY = 535, 231
TOKEN_ASSIGN_PRIMARY, TOKEN_DUPLICATE, TOKEN_QUERY, TOKEN_ADJUST_DEFAULT = 0x1, 0x2, 0x8, 0x80
MAXIMUM_ALLOWED = 0x02000000
TokenUser, TokenIntegrityLevel = 1, 25
SecurityImpersonation, TokenPrimary = 2, 1
SE_GROUP_INTEGRITY = 0x20
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
CREATE_NO_WINDOW = 0x08000000
LOGON_WITH_PROFILE = 0x1
SE_KERNEL_OBJECT = 6
OWNER_SECURITY_INFORMATION, LABEL_SECURITY_INFORMATION = 0x1, 0x10

LOW_SID, MEDIUM_SID = "S-1-16-4096", "S-1-16-8192"
LEVELS = {0x0: "Untrusted", 0x1000: "Low", 0x2000: "Medium", 0x2100: "MediumPlus", 0x3000: "High", 0x4000: "System"}
MESSAGE = b"kcprobe-hello"
WORKDIR = r"C:\kcprobe"
OTHER_USER = "kcprobeuser"
CHILD_TIMEOUT_MS = 30000


def level_name(rid):
    if rid is None:
        return "unknown"
    return LEVELS.get(rid, hex(rid))


def _sid_str(psid):
    out = wt.LPWSTR()
    if not ConvertSidToStringSidW(psid, ctypes.byref(out)):
        return None
    try:
        return out.value
    finally:
        LocalFree(out)


def _token_info(htok, cls):
    n = wt.DWORD()
    GetTokenInformation(htok, cls, None, 0, ctypes.byref(n))
    buf = ctypes.create_string_buffer(n.value)
    if not GetTokenInformation(htok, cls, buf, n, ctypes.byref(n)):
        raise ctypes.WinError(ctypes.get_last_error())
    return buf


def token_user_sid(htok):
    buf = _token_info(htok, TokenUser)
    return _sid_str(ctypes.cast(buf, ctypes.POINTER(SID_AND_ATTRIBUTES)).contents.Sid)


def token_rid(htok):
    buf = _token_info(htok, TokenIntegrityLevel)
    sid = _sid_str(ctypes.cast(buf, ctypes.POINTER(TOKEN_MANDATORY_LABEL)).contents.Label.Sid)
    return int(sid.rsplit("-", 1)[1]) if sid else None


def own_token(access=TOKEN_QUERY):
    h = wt.HANDLE()
    if not OpenProcessToken(GetCurrentProcess(), access, ctypes.byref(h)):
        raise ctypes.WinError(ctypes.get_last_error())
    return h


def process_rid(pid):
    hp = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not hp:
        return None, ctypes.get_last_error()
    try:
        ht = wt.HANDLE()
        if not OpenProcessToken(hp, TOKEN_QUERY, ctypes.byref(ht)):
            return None, ctypes.get_last_error()
        try:
            return token_rid(ht), 0
        finally:
            CloseHandle(ht)
    finally:
        CloseHandle(hp)


def lowered_token(level_sid):
    """A primary copy of this process's token with its integrity set to level_sid."""
    src = own_token(TOKEN_DUPLICATE | TOKEN_QUERY | TOKEN_ASSIGN_PRIMARY | TOKEN_ADJUST_DEFAULT)
    dup = wt.HANDLE()
    ok = DuplicateTokenEx(src, MAXIMUM_ALLOWED, None, SecurityImpersonation, TokenPrimary, ctypes.byref(dup))
    CloseHandle(src)
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())
    psid = LPVOID()
    if not ConvertStringSidToSidW(level_sid, ctypes.byref(psid)):
        raise ctypes.WinError(ctypes.get_last_error())
    tml = TOKEN_MANDATORY_LABEL()
    tml.Label.Sid = psid
    tml.Label.Attributes = SE_GROUP_INTEGRITY
    ok = SetTokenInformation(dup, TokenIntegrityLevel, ctypes.byref(tml), ctypes.sizeof(tml) + GetLengthSid(psid))
    err = ctypes.get_last_error()
    LocalFree(psid)
    if not ok:
        raise ctypes.WinError(err)
    return dup


def _wait(pi):
    rc = WaitForSingleObject(pi.hProcess, CHILD_TIMEOUT_MS)
    if rc != 0:
        TerminateProcess(pi.hProcess, 0xDEAD)
        WaitForSingleObject(pi.hProcess, 5000)
    code = wt.DWORD()
    GetExitCodeProcess(pi.hProcess, ctypes.byref(code))
    CloseHandle(pi.hThread)
    CloseHandle(pi.hProcess)
    return code.value if rc == 0 else "timeout"


def spawn_with_token(tok, cmdline, cwd=None):
    """Start cmdline under tok. Returns (pid, waiter) or raises."""
    si = STARTUPINFOW()
    si.cb = ctypes.sizeof(si)
    pi = PROCESS_INFORMATION()
    cmd = ctypes.create_unicode_buffer(cmdline)
    if not CreateProcessAsUserW(tok, None, cmd, None, None, False, CREATE_NO_WINDOW, None, cwd,
                                ctypes.byref(si), ctypes.byref(pi)):
        err1 = ctypes.get_last_error()
        cmd = ctypes.create_unicode_buffer(cmdline)
        if not CreateProcessWithTokenW(tok, 0, None, cmd, CREATE_NO_WINDOW, None, cwd,
                                       ctypes.byref(si), ctypes.byref(pi)):
            raise OSError(f"spawn failed err={err1}/{ctypes.get_last_error()}")
    return pi.dwProcessId, (lambda: _wait(pi))


def spawn_as_user(user, password, cmdline, cwd):
    si = STARTUPINFOW()
    si.cb = ctypes.sizeof(si)
    pi = PROCESS_INFORMATION()
    cmd = ctypes.create_unicode_buffer(cmdline)
    if not CreateProcessWithLogonW(user, ".", password, LOGON_WITH_PROFILE, None, cmd, CREATE_NO_WINDOW,
                                   None, cwd, ctypes.byref(si), ctypes.byref(pi)):
        raise OSError(f"logon spawn failed err={ctypes.get_last_error()}")
    return pi.dwProcessId, (lambda: _wait(pi))


# ---------------------------------------------------------------- client side

ACCESS = {
    "rw": GENERIC_READ | GENERIC_WRITE,
    "ro": GENERIC_READ,
    "wdac": READ_CONTROL | WRITE_DAC,
}


def client(pipe, mode):
    """Exit code: 0 = opened (and, for rw/ro, read the message); else the Win32 error."""
    h = None
    for _ in range(40):
        h = CreateFileW(pipe, ACCESS[mode], 0, None, OPEN_EXISTING, 0, None)
        if h not in (None, INVALID_HANDLE):
            break
        err = ctypes.get_last_error()
        if err != ERROR_PIPE_BUSY:
            return err
        WaitNamedPipeW(pipe, 500)
    else:
        return ERROR_PIPE_BUSY
    try:
        if mode == "wdac":
            return 0
        buf = ctypes.create_string_buffer(256)
        n = wt.DWORD()
        if not ReadFile(h, buf, 256, ctypes.byref(n), None):
            return 900 + (ctypes.get_last_error() % 100)
        if buf.raw[: n.value] != MESSAGE:
            return 899
        if mode == "rw":
            ack = b"ack"
            WriteFile(h, ack, len(ack), ctypes.byref(n), None)
        return 0
    finally:
        CloseHandle(h)


# ---------------------------------------------------------------- server side

class PipeServer:
    """One pipe instance. Read label/owner before start(): a query on a synchronous
    handle waits behind a ConnectNamedPipe blocked on that handle."""

    def __init__(self, sddl, start=True):
        self.name = r"\\.\pipe\kcprobe-" + secrets.token_hex(8)
        psd = LPVOID()
        if not ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(psd), None):
            raise OSError(f"bad SDDL err={ctypes.get_last_error()}")
        sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), psd, False)
        self.h = CreateNamedPipeW(
            self.name, PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE,
            PIPE_TYPE_MESSAGE | PIPE_READMODE_MESSAGE | PIPE_REJECT_REMOTE_CLIENTS,
            1, 4096, 4096, 0, ctypes.byref(sa))
        err = ctypes.get_last_error()
        LocalFree(psd)
        if self.h in (None, INVALID_HANDLE):
            raise OSError(f"CreateNamedPipeW err={err}")
        self.seen = {}
        self.thread = threading.Thread(target=self._serve, daemon=True)
        if start:
            self.thread.start()

    def label(self):
        psd = LPVOID()
        if GetSecurityInfo(self.h, SE_KERNEL_OBJECT, LABEL_SECURITY_INFORMATION, None, None, None, None, ctypes.byref(psd)):
            return "unreadable"
        out = wt.LPWSTR()
        ok = ConvertSecurityDescriptorToStringSecurityDescriptorW(psd, 1, LABEL_SECURITY_INFORMATION, ctypes.byref(out), None)
        LocalFree(psd)
        if not ok:
            return "unreadable"
        s = out.value
        LocalFree(out)
        return s or "(none)"

    def owner_kind(self, me):
        psd, owner = LPVOID(), LPVOID()
        if GetSecurityInfo(self.h, SE_KERNEL_OBJECT, OWNER_SECURITY_INFORMATION, ctypes.byref(owner), None, None, None, ctypes.byref(psd)):
            return "unreadable"
        s = _sid_str(owner)
        LocalFree(psd)
        if s == me:
            return "user"
        return {"S-1-5-32-544": "BUILTIN-Administrators", "S-1-5-18": "SYSTEM"}.get(s, "other")

    def _serve(self):
        ok = ConnectNamedPipe(self.h, None)
        if not ok and ctypes.get_last_error() != ERROR_PIPE_CONNECTED:
            self.seen["connect_err"] = ctypes.get_last_error()
            return
        pid = wt.ULONG()
        if GetNamedPipeClientProcessId(self.h, ctypes.byref(pid)):
            self.seen["pid"] = pid.value
        if self.seen.get("pid") == os.getpid():
            self.seen["self"] = True
            return
        self.seen["rid"], self.seen["rid_err"] = process_rid(self.seen.get("pid", 0))
        n = wt.DWORD()
        self.seen["sent"] = bool(WriteFile(self.h, MESSAGE, len(MESSAGE), ctypes.byref(n), None))
        buf = ctypes.create_string_buffer(64)
        if ReadFile(self.h, buf, 64, ctypes.byref(n), None):
            self.seen["ack"] = buf.raw[: n.value] == b"ack"
        DisconnectNamedPipe(self.h)

    def close(self):
        if not self.thread.ident:
            CloseHandle(self.h)
            return
        if self.thread.is_alive():
            # Nobody connected: connect once ourselves so ConnectNamedPipe returns.
            h = CreateFileW(self.name, GENERIC_READ | GENERIC_WRITE, 0, None, OPEN_EXISTING, 0, None)
            if h not in (None, INVALID_HANDLE):
                CloseHandle(h)
            self.thread.join(5)
        CloseHandle(self.h)


def client_cmd(script, pipe, mode):
    return f'"{sys.executable}" -I -B "{script}" client {pipe} {mode}'


def run_low(script, sddl, mode, low_tok):
    srv = PipeServer(sddl)
    try:
        pid, wait = spawn_with_token(low_tok, client_cmd(script, srv.name, mode), WORKDIR)
        code = wait()
        srv.thread.join(3)
        return code, pid, dict(srv.seen)
    finally:
        srv.close()


def run_other_user(script, sddl, mode, password):
    srv = PipeServer(sddl)
    try:
        _pid, wait = spawn_as_user(OTHER_USER, password, client_cmd(script, srv.name, mode), WORKDIR)
        code = wait()
        return code
    except OSError as exc:
        return str(exc)
    finally:
        srv.close()


def fmt(code):
    if isinstance(code, int) and code > 0xFFFF:
        return hex(code)
    return str(code)


def checks(password, out):
    """Run A-F with this process as the server. Returns True if A, B and C pass."""
    me_tok = own_token()
    me, my_rid = token_user_sid(me_tok), token_rid(me_tok)
    CloseHandle(me_tok)
    script = os.path.join(WORKDIR, "win_pipe_probe.py")

    sddl_l = f"D:P(A;;GA;;;{me})(A;;GA;;;SY)S:(ML;;NW;;;LW)"
    sddl_u = f"D:P(A;;GA;;;{me})(A;;GA;;;SY)"
    sddl_ctrl = "D:P(A;;GA;;;WD)S:(ML;;NW;;;LW)"
    sddl_rfc = f"O:{me}D:P(A;;0x0012019f;;;{me})(A;;0x0012019f;;;OW)(A;;GA;;;SY)S:(ML;;NWNR;;;LW)"

    def say(line):
        out.append(line)

    say(f"server_integrity={level_name(my_rid)}")
    probe = PipeServer(sddl_l, start=False)
    say(f"labelled_pipe label={probe.label()} owner={probe.owner_kind(me)}")
    probe.close()
    probe = PipeServer(sddl_u, start=False)
    say(f"unlabelled_pipe label={probe.label()} owner={probe.owner_kind(me)}")
    probe.close()

    low_tok = lowered_token(LOW_SID)
    gate = True

    # A and D
    code, pid, seen = run_low(script, sddl_l, "rw", low_tok)
    a_ok = code == 0 and seen.get("sent") and seen.get("ack")
    gate &= bool(a_ok)
    say(f"A {'PASS' if a_ok else 'FAIL'} client_exit={fmt(code)} sent={seen.get('sent')} ack={seen.get('ack')}")
    d_ok = seen.get("pid") == pid and seen.get("rid") == 0x1000
    say(f"D {'PASS' if d_ok else 'FAIL'} pid_match={seen.get('pid') == pid} "
        f"client_integrity={level_name(seen.get('rid'))} query_err={seen.get('rid_err')}")

    # C
    code, _pid, seen = run_low(script, sddl_u, "rw", low_tok)
    c_ok = code == 5 and not seen.get("sent")
    gate &= c_ok
    say(f"C {'PASS' if c_ok else 'FAIL'} client_exit={fmt(code)} (want 5)")
    code, _pid, _seen = run_low(script, sddl_u, "ro", low_tok)
    say(f"C-readonly INFO client_exit={fmt(code)} (Low opening the unlabelled pipe for read only)")

    # B, with a control pipe that admits everyone to show the other user's process runs at all
    ctrl = run_other_user(script, sddl_ctrl, "rw", password)
    code = run_other_user(script, sddl_l, "rw", password)
    b_ok = ctrl == 0 and code == 5
    gate &= b_ok
    say(f"B {'PASS' if b_ok else 'FAIL'} client_exit={fmt(code)} (want 5) control_exit={fmt(ctrl)} (want 0)")

    # E, F: informational
    code, _pid, _seen = run_low(script, sddl_l, "wdac", low_tok)
    say(f"E INFO low_open_write_dac_on_labelled exit={fmt(code)} (0 means a Low child can rewrite the DACL)")
    code, _pid, seen = run_low(script, sddl_rfc, "rw", low_tok)
    say(f"F1 INFO agent_channel_descriptor low_rw exit={fmt(code)} ack={seen.get('ack')}")
    code, _pid, _seen = run_low(script, sddl_rfc, "wdac", low_tok)
    say(f"F2 INFO agent_channel_descriptor low_write_dac exit={fmt(code)} (want 5)")
    CloseHandle(low_tok)
    return gate


class _Echo(list):
    def append(self, line):
        print(line, flush=True)


def make_password():
    alphabet = string.ascii_letters + string.digits
    # net user prompts (Y/N) for a password longer than 14 characters; keep it at 14.
    core = "".join(secrets.choice(alphabet) for _ in range(10))
    return core + "aZ9!"


def _watchdog():
    print("RESULT FAIL watchdog: probe still running after 480 s", flush=True)
    os._exit(3)


def orchestrate():
    dog = threading.Timer(480, _watchdog)
    dog.daemon = True
    dog.start()
    os.makedirs(WORKDIR, exist_ok=True)
    shutil.copyfile(os.path.abspath(__file__), os.path.join(WORKDIR, "win_pipe_probe.py"))
    subprocess.run(["icacls", WORKDIR, "/grant", "*S-1-5-32-545:(OI)(CI)RX"], capture_output=True, check=False)
    password = make_password()
    r = subprocess.run(["net", "user", OTHER_USER, password, "/add"], capture_output=True, check=False,
                       stdin=subprocess.DEVNULL)
    print(f"setup create_local_user rc={r.returncode}", flush=True)
    gate = True
    try:
        print("== server at the job's own integrity level", flush=True)
        gate &= checks(password, _Echo())

        tok = own_token()
        rid = token_rid(tok)
        CloseHandle(tok)
        if rid is not None and rid > 0x2000:
            outfile = os.path.join(WORKDIR, "medium.txt")
            os.environ["KCPROBE_PW"] = password
            med = lowered_token(MEDIUM_SID)
            cmd = f'"{sys.executable}" -I -B "{os.path.join(WORKDIR, "win_pipe_probe.py")}" serve "{outfile}"'
            try:
                _pid, wait = spawn_with_token(med, cmd, WORKDIR)
                code = wait()
            except OSError as exc:
                code = str(exc)
            finally:
                os.environ.pop("KCPROBE_PW", None)
                CloseHandle(med)
            print("== server lowered to Medium", flush=True)
            if os.path.exists(outfile):
                with open(outfile, encoding="utf-8") as f:
                    print(f.read().rstrip())
            print(f"medium_server exit={fmt(code)}")
            gate &= code == 0
    finally:
        r = subprocess.run(["net", "user", OTHER_USER, "/delete"], capture_output=True, check=False)
        print(f"teardown delete_local_user rc={r.returncode}")
    print("RESULT", "PASS" if gate else "FAIL")
    return 0 if gate else 1


def serve(outfile):
    password = os.environ.pop("KCPROBE_PW", "")
    lines = []
    try:
        ok = checks(password, lines)
    except Exception as exc:  # report the failure in the file the parent prints
        lines.append(f"serve ERROR {type(exc).__name__} {getattr(exc, 'winerror', '')}")
        ok = False
    with open(outfile, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return 0 if ok else 1


def main(argv):
    if len(argv) >= 3 and argv[0] == "client":
        return client(argv[1], argv[2])
    if len(argv) >= 2 and argv[0] == "serve":
        return serve(argv[1])
    return orchestrate()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
