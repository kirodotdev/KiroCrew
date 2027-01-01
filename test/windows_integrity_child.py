import contextlib
import ctypes
import functools
import itertools
import json
import msvcrt
import os
import re
import struct
import subprocess
import sys
import threading
from ctypes import wintypes as W
from pathlib import Path

from windows_integrity_probe import (
    _ProcessInformation,
    _SidAndAttributes,
    _StartupInfoEx,
)

from kiro_crew import sandbox_windows_launcher as launcher

KINDS = ("caller", "low", "untrusted", "appcontainer", "restricted")

UNTRUSTED_RID = 0x0000
LOW_RID = launcher.LOW_RID
MEDIUM_RID = launcher.MEDIUM_RID

PROBE_SOURCE = (Path(__file__).with_name("windows_integrity_probe.py")).read_text(encoding="utf-8")

_WORLD = b"\x00\x00\x00\x00\x00\x01"
_NT = b"\x00\x00\x00\x00\x00\x05"
_EVERYONE = struct.pack("<BB6sI", 1, 1, _WORLD, 0)
_AUTHENTICATED_USERS = struct.pack("<BB6sI", 1, 1, _NT, 11)
_RESTRICTED_CODE = struct.pack("<BB6sI", 1, 1, _NT, 12)
_BUILTIN_USERS = struct.pack("<BB6sII", 1, 2, _NT, 32, 545)

_CREATE_SUSPENDED = 0x00000004
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_CREATE_NO_WINDOW = 0x08000000
_STARTF_USESTDHANDLES = 0x00000100
_HANDLE_FLAG_INHERIT = 0x00000001
_PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
_PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
_PROC_THREAD_ATTRIBUTE_JOB_LIST = 0x0002000D
_TOKEN_ALL_ACCESS = 0xF01FF
_HRESULT_ALREADY_EXISTS = 0x800700B7
_PROFILE_NAME_ATTEMPTS = 16
_MAX_COMMAND_LINE = 32767
_DACL_SECURITY_INFORMATION = 0x00000004
_SDDL_REVISION_1 = 1
_STATUS_DLL_NOT_FOUND = 0xC0000135
_APP_PACKAGE_TRUSTEES = ("AC", "S-1-15-2-", "S-1-15-3-")
_DENY_TYPES = ("D", "OD", "XD")

_names = itertools.count()


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [
        ("nLength", W.DWORD),
        ("lpSecurityDescriptor", ctypes.c_void_p),
        ("bInheritHandle", W.BOOL),
    ]


class _SecurityCapabilities(ctypes.Structure):
    _fields_ = [
        ("AppContainerSid", ctypes.c_void_p),
        ("Capabilities", ctypes.c_void_p),
        ("CapabilityCount", W.DWORD),
        ("Reserved", W.DWORD),
    ]


def _win():
    advapi32, kernel32 = launcher._win()
    userenv = ctypes.WinDLL("userenv", use_last_error=True)
    vp = ctypes.c_void_p
    P = ctypes.POINTER

    def proto(func, restype, *argtypes):
        func.restype = restype
        func.argtypes = list(argtypes)

    proto(kernel32.CreatePipe, W.BOOL, P(W.HANDLE), P(W.HANDLE), vp, W.DWORD)
    proto(
        kernel32.InitializeProcThreadAttributeList, W.BOOL, vp, W.DWORD, W.DWORD, P(ctypes.c_size_t)
    )
    proto(
        kernel32.UpdateProcThreadAttribute,
        W.BOOL,
        vp,
        W.DWORD,
        ctypes.c_size_t,
        vp,
        ctypes.c_size_t,
        vp,
        vp,
    )
    proto(kernel32.DeleteProcThreadAttributeList, None, vp)
    proto(
        kernel32.CreateProcessW,
        W.BOOL,
        W.LPCWSTR,
        W.LPWSTR,
        vp,
        vp,
        W.BOOL,
        W.DWORD,
        vp,
        W.LPCWSTR,
        vp,
        vp,
    )
    proto(advapi32.FreeSid, vp, vp)
    proto(
        userenv.CreateAppContainerProfile,
        ctypes.c_long,
        W.LPCWSTR,
        W.LPCWSTR,
        W.LPCWSTR,
        vp,
        W.DWORD,
        P(vp),
    )
    proto(userenv.DeriveAppContainerSidFromAppContainerName, ctypes.c_long, W.LPCWSTR, P(vp))
    proto(userenv.DeleteAppContainerProfile, ctypes.c_long, W.LPCWSTR)
    return advapi32, kernel32, userenv


def _fail(what):
    raise OSError(ctypes.get_last_error(), f"{what} failed")


def interpreter():
    return getattr(sys, "_base_executable", None) or sys.executable


def _restricted_token(advapi32, kernel32, user):
    own = W.HANDLE()
    if not advapi32.OpenProcessToken(
        kernel32.GetCurrentProcess(), _TOKEN_ALL_ACCESS, ctypes.byref(own)
    ):
        _fail("OpenProcessToken")
    sids = [user, _EVERYONE, _BUILTIN_USERS, _AUTHENTICATED_USERS, _RESTRICTED_CODE]
    buffers = [ctypes.create_string_buffer(sid) for sid in sids]
    restricting = (_SidAndAttributes * len(sids))(
        *[_SidAndAttributes(ctypes.cast(b, ctypes.c_void_p), 0) for b in buffers]
    )
    token = W.HANDLE()
    try:
        if not advapi32.CreateRestrictedToken(
            own, launcher._LUA_TOKEN, 0, None, 0, None, len(sids), restricting, ctypes.byref(token)
        ):
            _fail("CreateRestrictedToken")
    finally:
        kernel32.CloseHandle(own)
    try:
        launcher._set_low_integrity(advapi32, token)
        launcher._open_token_to_user(advapi32, token, user)
    except BaseException:
        kernel32.CloseHandle(token)
        raise
    return token


def _token_for(advapi32, kernel32, kind):
    token, user = launcher.build_token(advapi32, kernel32)
    if kind in ("low", "untrusted"):
        return token
    kernel32.CloseHandle(token)
    return _restricted_token(advapi32, kernel32, user)


@contextlib.contextmanager
def _app_container(advapi32, userenv):
    sid = ctypes.c_void_p()
    for _ in range(_PROFILE_NAME_ATTEMPTS):
        name = f"kirocrew.test.{os.getpid()}.{next(_names)}"
        status = userenv.CreateAppContainerProfile(name, name, name, None, 0, ctypes.byref(sid))
        if status & 0xFFFFFFFF != _HRESULT_ALREADY_EXISTS:
            break
    if status:
        raise OSError(status & 0xFFFFFFFF, "CreateAppContainerProfile failed")
    in_flight = None
    try:
        yield sid
    except BaseException as error:
        in_flight = error
        raise
    finally:
        advapi32.FreeSid(sid)
        deleted = userenv.DeleteAppContainerProfile(name) & 0xFFFFFFFF
        if deleted:
            failure = OSError(deleted, f"DeleteAppContainerProfile({name}) failed")
            if in_flight is None:
                raise failure
            in_flight.add_note(str(failure))


class Child:
    def __init__(self, kernel32, process, thread, pid, job, reader):
        self._kernel32 = kernel32
        self.process = process
        self.pid = pid
        self._thread = thread
        self._job = job
        self._lines = []
        self._got_line = threading.Condition()
        self._eof = False
        self._pump = threading.Thread(target=self._read, args=(reader,), daemon=True)
        self._pump.start()

    def _read(self, reader):
        with reader:
            for raw in reader:
                with self._got_line:
                    self._lines.append(raw.decode("utf-8", "replace").rstrip("\r\n"))
                    self._got_line.notify_all()
        with self._got_line:
            self._eof = True
            self._got_line.notify_all()

    def line(self, timeout):
        with self._got_line:
            if not self._got_line.wait_for(lambda: self._lines or self._eof, timeout):
                raise TimeoutError(f"no output from child {self.pid} in {timeout}s")
            if not self._lines:
                raise RuntimeError(f"child {self.pid} exited with no output: {self.exit_code()}")
            return self._lines.pop(0)

    def output(self, timeout):
        self.wait(timeout)
        self._pump.join(timeout)
        with self._got_line:
            return list(self._lines)

    def wait(self, timeout):
        if self._kernel32.WaitForSingleObject(self.process, int(timeout * 1000)) != 0:
            raise TimeoutError(f"child {self.pid} still running after {timeout}s")
        return self.exit_code()

    def exit_code(self):
        code = W.DWORD()
        if not self._kernel32.GetExitCodeProcess(self.process, ctypes.byref(code)):
            return None
        return int(code.value)

    def close(self):
        self._kernel32.TerminateJobObject(self._job, 1)
        self._kernel32.WaitForSingleObject(self.process, 5000)
        self._kernel32.CloseHandle(self._job)
        self._kernel32.CloseHandle(self._thread)
        self._kernel32.CloseHandle(self.process)


def _kill_on_close_job(kernel32):
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        _fail("CreateJobObjectW")
    limits = launcher._job_limits()
    if not kernel32.SetInformationJobObject(
        job, launcher._JOB_EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits)
    ):
        error = ctypes.get_last_error()
        kernel32.CloseHandle(job)
        raise OSError(error, "SetInformationJobObject failed")
    return job


def start(kind, argv):
    if kind not in KINDS:
        raise ValueError(kind)
    line = subprocess.list2cmdline([interpreter(), *argv])
    units = len(line.encode("utf-16-le", "surrogatepass")) // 2
    if units >= _MAX_COMMAND_LINE:
        raise ValueError(f"a {units} UTF-16 unit command line is over CreateProcessW's limit")
    advapi32, kernel32, userenv = _win()
    read_end, write_end = W.HANDLE(), W.HANDLE()
    inheritable = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), None, True)
    if not kernel32.CreatePipe(
        ctypes.byref(read_end), ctypes.byref(write_end), ctypes.byref(inheritable), 0
    ):
        _fail("CreatePipe")
    try:
        if not kernel32.SetHandleInformation(read_end, _HANDLE_FLAG_INHERIT, 0):
            _fail("SetHandleInformation")
        reader = os.fdopen(msvcrt.open_osfhandle(read_end.value, os.O_RDONLY), "rb")
    except BaseException:
        kernel32.CloseHandle(read_end)
        kernel32.CloseHandle(write_end)
        raise
    try:
        job = _kill_on_close_job(kernel32)
    except BaseException:
        kernel32.CloseHandle(write_end)
        reader.close()
        raise
    info = _ProcessInformation()
    try:
        with contextlib.ExitStack() as stack:
            count = 3 if kind == "appcontainer" else 2
            size = ctypes.c_size_t(0)
            kernel32.InitializeProcThreadAttributeList(None, count, 0, ctypes.byref(size))
            attribute_list = ctypes.create_string_buffer(size.value)
            if not kernel32.InitializeProcThreadAttributeList(
                attribute_list, count, 0, ctypes.byref(size)
            ):
                _fail("InitializeProcThreadAttributeList")
            stack.callback(kernel32.DeleteProcThreadAttributeList, attribute_list)
            inherited = (W.HANDLE * 1)(write_end.value)
            if not kernel32.UpdateProcThreadAttribute(
                attribute_list,
                0,
                _PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                inherited,
                ctypes.sizeof(inherited),
                None,
                None,
            ):
                _fail("UpdateProcThreadAttribute")
            jobs = (W.HANDLE * 1)(job)
            if not kernel32.UpdateProcThreadAttribute(
                attribute_list,
                0,
                _PROC_THREAD_ATTRIBUTE_JOB_LIST,
                jobs,
                ctypes.sizeof(jobs),
                None,
                None,
            ):
                _fail("UpdateProcThreadAttribute")
            if kind == "appcontainer":
                container = stack.enter_context(_app_container(advapi32, userenv))
                capabilities = _SecurityCapabilities(container, None, 0, 0)
                if not kernel32.UpdateProcThreadAttribute(
                    attribute_list,
                    0,
                    _PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
                    ctypes.byref(capabilities),
                    ctypes.sizeof(capabilities),
                    None,
                    None,
                ):
                    _fail("UpdateProcThreadAttribute")
            startup = _StartupInfoEx()
            startup.StartupInfo.cb = ctypes.sizeof(startup)
            startup.StartupInfo.dwFlags = _STARTF_USESTDHANDLES
            startup.StartupInfo.hStdInput = None
            startup.StartupInfo.hStdOutput = write_end
            startup.StartupInfo.hStdError = write_end
            startup.lpAttributeList = ctypes.cast(attribute_list, ctypes.c_void_p)
            command = ctypes.create_unicode_buffer(line)
            flags = (
                _CREATE_SUSPENDED
                | _CREATE_UNICODE_ENVIRONMENT
                | _EXTENDED_STARTUPINFO_PRESENT
                | _CREATE_NO_WINDOW
            )
            if kind in ("caller", "appcontainer"):
                created = kernel32.CreateProcessW(
                    None,
                    command,
                    None,
                    None,
                    True,
                    flags,
                    None,
                    None,
                    ctypes.byref(startup),
                    ctypes.byref(info),
                )
                error = ctypes.get_last_error()
            else:
                token = _token_for(advapi32, kernel32, kind)
                try:
                    created = advapi32.CreateProcessAsUserW(
                        token,
                        None,
                        command,
                        None,
                        None,
                        True,
                        flags,
                        None,
                        None,
                        ctypes.byref(startup),
                        ctypes.byref(info),
                    )
                    error = ctypes.get_last_error()
                finally:
                    kernel32.CloseHandle(token)
            if not created:
                raise OSError(error, f"starting the {kind} child failed ({interpreter()})")
    except BaseException:
        if info.hProcess:
            kernel32.TerminateProcess(info.hProcess, 1)
            kernel32.WaitForSingleObject(info.hProcess, 5000)
            kernel32.CloseHandle(info.hThread)
            kernel32.CloseHandle(info.hProcess)
        kernel32.CloseHandle(job)
        kernel32.CloseHandle(write_end)
        reader.close()
        raise
    kernel32.CloseHandle(write_end)
    try:
        child = Child(kernel32, info.hProcess, info.hThread, info.dwProcessId, job, reader)
    except BaseException:
        kernel32.TerminateJobObject(job, 1)
        kernel32.WaitForSingleObject(info.hProcess, 5000)
        for handle in (job, info.hThread, info.hProcess):
            kernel32.CloseHandle(handle)
        reader.close()
        raise
    if kernel32.ResumeThread(info.hThread) == 0xFFFFFFFF:
        error = ctypes.get_last_error()
        child.close()
        raise OSError(error, f"resuming the {kind} child failed")
    return child


def _dacl_sddl(path):
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get = advapi32.GetFileSecurityW
    get.restype = W.BOOL
    get.argtypes = [W.LPCWSTR, W.DWORD, ctypes.c_void_p, W.DWORD, ctypes.POINTER(W.DWORD)]
    convert = advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW
    convert.restype = W.BOOL
    convert.argtypes = [
        ctypes.c_void_p,
        W.DWORD,
        W.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
    ]
    kernel32.LocalFree.restype = ctypes.c_void_p
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    needed = W.DWORD()
    get(str(path), _DACL_SECURITY_INFORMATION, None, 0, ctypes.byref(needed))
    descriptor = ctypes.create_string_buffer(max(needed.value, 1))
    if not get(str(path), _DACL_SECURITY_INFORMATION, descriptor, needed, ctypes.byref(needed)):
        _fail(f"GetFileSecurityW({path})")
    text = ctypes.c_void_p()
    if not convert(
        descriptor, _SDDL_REVISION_1, _DACL_SECURITY_INFORMATION, ctypes.byref(text), None
    ):
        _fail("ConvertSecurityDescriptorToStringSecurityDescriptorW")
    try:
        return ctypes.wstring_at(text.value)
    finally:
        kernel32.LocalFree(text)


def grants_app_packages(sddl):
    header = re.match(r"D:[A-Z]*", sddl)
    if not header or "NO_ACCESS_CONTROL" in sddl:
        return True
    aces = re.findall(r"\(([^()]*)\)", sddl)
    if sddl[header.end() :] != "".join(f"({ace})" for ace in aces):
        return True
    for ace in aces:
        fields = ace.split(";")
        if len(fields) != 6:
            return True
        if not fields[5].startswith(_APP_PACKAGE_TRUSTEES) or fields[0] in _DENY_TYPES:
            continue
        if "IO" not in [fields[1][i : i + 2] for i in range(0, len(fields[1]), 2)]:
            return True
    return False


def interpreter_dll():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    file_name = kernel32.GetModuleFileNameW
    file_name.restype = W.DWORD
    file_name.argtypes = [W.HMODULE, W.LPWSTR, W.DWORD]
    buffer = ctypes.create_unicode_buffer(_MAX_COMMAND_LINE)
    if not file_name(sys.dllhandle, buffer, len(buffer)):
        _fail("GetModuleFileNameW")
    return Path(buffer.value)


def appcontainer_verdict(code, lines, dll, sddl):
    if code == 0:
        return None
    status = code and hex(code)
    for line in lines:
        if "DLL load failed while importing _ctypes" in line:
            return f"an AppContainer child cannot import _ctypes (exit {status}): {line}"
    if code == _STATUS_DLL_NOT_FOUND and not lines and sddl and not grants_app_packages(sddl):
        return f"no ACE on {dll} can grant an AppContainer access (exit {status}): {sddl}"
    raise RuntimeError(f"the AppContainer check failed (exit {status}): {lines} {dll}: {sddl}")


@functools.cache
def appcontainer_blocked():
    child = start("appcontainer", ["-I", "-S", "-B", "-c", "import _ctypes"])
    try:
        lines = child.output(60.0)
        code = child.exit_code()
    finally:
        child.close()
    dll = interpreter_dll()
    sddl = _dacl_sddl(dll) if code == _STATUS_DLL_NOT_FOUND and dll.is_file() else None
    return appcontainer_verdict(code, lines, dll, sddl)


def _probe_argv(kind, command):
    command = {**command, "untrusted": kind == "untrusted"}
    return ["-I", "-S", "-B", "-c", PROBE_SOURCE, json.dumps(command)]


def probe(kind, steps, *, timeout=60.0):
    child = start(kind, _probe_argv(kind, {"steps": steps}))
    try:
        lines = child.output(timeout)
        code = child.exit_code()
    finally:
        child.close()
    if not lines or code != 0:
        raise RuntimeError(f"{kind} probe failed (exit 0x{code or 0:08x}): {lines}")
    try:
        return json.loads(lines[-1])
    except ValueError:
        raise RuntimeError(f"{kind} probe failed: {lines}") from None


@contextlib.contextmanager
def serving(kind, *, harden=False, threads=0, spawn_child=False, timeout=60.0):
    options = {"harden": harden, "threads": threads, "spawn_child": spawn_child}
    child = start(kind, _probe_argv(kind, {"serve": options}))
    try:
        first = child.line(timeout)
        try:
            reply = json.loads(first)
        except ValueError:
            rest = child.output(timeout)
            raise RuntimeError(
                f"{kind} server failed (exit {child.exit_code()}): {[first, *rest]}"
            ) from None
        yield reply
    finally:
        child.close()
