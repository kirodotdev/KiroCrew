import ctypes
import json
import sys
import threading
from ctypes import wintypes as W

ERROR_ACCESS_DENIED = 5
_ERROR_INVALID_PARAMETER = 87

PROCESS_TERMINATE = 0x0001
PROCESS_CREATE_THREAD = 0x0002
PROCESS_VM_OPERATION = 0x0008
PROCESS_VM_READ = 0x0010
PROCESS_VM_WRITE = 0x0020
PROCESS_DUP_HANDLE = 0x0040
PROCESS_CREATE_PROCESS = 0x0080
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SYNCHRONIZE = 0x00100000
WRITE_DAC = 0x00040000
WRITE_OWNER = 0x00080000
THREAD_TERMINATE = 0x0001
THREAD_SUSPEND_RESUME = 0x0002
THREAD_SET_CONTEXT = 0x0010
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000

HARDENED_ACCESS = SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION

_TOKEN_QUERY = 0x0008
_TOKEN_ADJUST_DEFAULT = 0x0080
_TOKEN_USER = 1
_TOKEN_DEFAULT_DACL = 6
_TOKEN_INTEGRITY_LEVEL = 25
_TOKEN_IS_APP_CONTAINER = 29
_SE_KERNEL_OBJECT = 6
_DACL_SECURITY_INFORMATION = 0x00000004
_PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
_OPEN_EXISTING = 3
_TH32CS_SNAPTHREAD = 0x00000004
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_DETACHED_PROCESS = 0x00000008
_PROC_THREAD_ATTRIBUTE_PARENT_PROCESS = 0x00020000
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_SE_GROUP_INTEGRITY = 0x00000020
_UNTRUSTED_SID = b"\x01\x01\x00\x00\x00\x00\x00\x10\x00\x00\x00\x00"

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)


def _proto(dll, name, restype, *argtypes):
    func = getattr(dll, name)
    func.restype = restype
    func.argtypes = list(argtypes)
    return func


_OpenProcess = _proto(kernel32, "OpenProcess", W.HANDLE, W.DWORD, W.BOOL, W.DWORD)
_OpenThread = _proto(kernel32, "OpenThread", W.HANDLE, W.DWORD, W.BOOL, W.DWORD)
_CloseHandle = _proto(kernel32, "CloseHandle", W.BOOL, W.HANDLE)
_GetCurrentProcess = _proto(kernel32, "GetCurrentProcess", W.HANDLE)
_GetCurrentProcessId = _proto(kernel32, "GetCurrentProcessId", W.DWORD)
_GetCurrentThreadId = _proto(kernel32, "GetCurrentThreadId", W.DWORD)
_WaitForSingleObject = _proto(kernel32, "WaitForSingleObject", W.DWORD, W.HANDLE, W.DWORD)
_TerminateProcess = _proto(kernel32, "TerminateProcess", W.BOOL, W.HANDLE, W.UINT)
_GetExitCodeProcess = _proto(
    kernel32, "GetExitCodeProcess", W.BOOL, W.HANDLE, ctypes.POINTER(W.DWORD)
)
_CreateFileW = _proto(
    kernel32,
    "CreateFileW",
    W.HANDLE,
    W.LPCWSTR,
    W.DWORD,
    W.DWORD,
    ctypes.c_void_p,
    W.DWORD,
    W.DWORD,
    W.HANDLE,
)
_LocalFree = _proto(kernel32, "LocalFree", ctypes.c_void_p, ctypes.c_void_p)
_CreateToolhelp32Snapshot = _proto(kernel32, "CreateToolhelp32Snapshot", W.HANDLE, W.DWORD, W.DWORD)
_OpenProcessToken = _proto(
    advapi32, "OpenProcessToken", W.BOOL, W.HANDLE, W.DWORD, ctypes.POINTER(W.HANDLE)
)
_GetTokenInformation = _proto(
    advapi32,
    "GetTokenInformation",
    W.BOOL,
    W.HANDLE,
    ctypes.c_int,
    ctypes.c_void_p,
    W.DWORD,
    ctypes.POINTER(W.DWORD),
)
_SetTokenInformation = _proto(
    advapi32, "SetTokenInformation", W.BOOL, W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD
)
_IsTokenRestricted = _proto(advapi32, "IsTokenRestricted", W.BOOL, W.HANDLE)
_ConvertSidToStringSidW = _proto(
    advapi32, "ConvertSidToStringSidW", W.BOOL, ctypes.c_void_p, ctypes.POINTER(W.LPWSTR)
)
_ConvertStringSecurityDescriptorToSecurityDescriptorW = _proto(
    advapi32,
    "ConvertStringSecurityDescriptorToSecurityDescriptorW",
    W.BOOL,
    W.LPCWSTR,
    W.DWORD,
    ctypes.POINTER(ctypes.c_void_p),
    ctypes.POINTER(W.ULONG),
)
_GetSecurityDescriptorDacl = _proto(
    advapi32,
    "GetSecurityDescriptorDacl",
    W.BOOL,
    ctypes.c_void_p,
    ctypes.POINTER(W.BOOL),
    ctypes.POINTER(ctypes.c_void_p),
    ctypes.POINTER(W.BOOL),
)
_SetSecurityInfo = _proto(
    advapi32,
    "SetSecurityInfo",
    W.DWORD,
    W.HANDLE,
    ctypes.c_int,
    W.DWORD,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
)


class _SidAndAttributes(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", W.DWORD)]


class _ThreadEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", W.DWORD),
        ("cntUsage", W.DWORD),
        ("th32ThreadID", W.DWORD),
        ("th32OwnerProcessID", W.DWORD),
        ("tpBasePri", W.LONG),
        ("tpDeltaPri", W.LONG),
        ("dwFlags", W.DWORD),
    ]


_Thread32First = _proto(kernel32, "Thread32First", W.BOOL, W.HANDLE, ctypes.POINTER(_ThreadEntry))
_Thread32Next = _proto(kernel32, "Thread32Next", W.BOOL, W.HANDLE, ctypes.POINTER(_ThreadEntry))


def _error():
    return ctypes.get_last_error()


def _sid_string(sid):
    text = W.LPWSTR()
    if not _ConvertSidToStringSidW(sid, ctypes.byref(text)):
        return None
    try:
        return text.value
    finally:
        _LocalFree(text)


def _token_info(token, info_class):
    needed = W.DWORD(0)
    _GetTokenInformation(token, info_class, None, 0, ctypes.byref(needed))
    buffer = ctypes.create_string_buffer(max(needed.value, 4))
    if not _GetTokenInformation(token, info_class, buffer, len(buffer), ctypes.byref(needed)):
        return None
    return buffer


def _first_sid_string(buffer):
    pair = ctypes.cast(buffer, ctypes.POINTER(_SidAndAttributes)).contents
    return _sid_string(pair.Sid)


def _rid(sid_string):
    return int(sid_string.rsplit("-", 1)[1])


def _own_token(access):
    token = W.HANDLE()
    if not _OpenProcessToken(_GetCurrentProcess(), access, ctypes.byref(token)):
        return None
    return token


def user_sid():
    token = _own_token(_TOKEN_QUERY)
    if token is None:
        raise OSError(_error(), "token")
    try:
        return _first_sid_string(_token_info(token, _TOKEN_USER))
    finally:
        _CloseHandle(token)


def _descriptor(sddl):
    descriptor = ctypes.c_void_p()
    if not _ConvertStringSecurityDescriptorToSecurityDescriptorW(
        sddl, 1, ctypes.byref(descriptor), None
    ):
        raise OSError(_error(), "descriptor")
    return descriptor


def _dacl_of(descriptor):
    present = W.BOOL()
    defaulted = W.BOOL()
    dacl = ctypes.c_void_p()
    if not _GetSecurityDescriptorDacl(
        descriptor, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)
    ):
        raise OSError(_error(), "dacl")
    return dacl


def hardened_sddl(sid):
    mask = f"0x{HARDENED_ACCESS:08x}"
    return f"D:P(A;;GA;;;SY)(A;;{mask};;;{sid})(A;;{mask};;;OW)"


def own_thread_ids():
    snapshot = _CreateToolhelp32Snapshot(_TH32CS_SNAPTHREAD, 0)
    if not snapshot or snapshot == _INVALID_HANDLE:
        raise OSError(_error(), "snapshot")
    pid = _GetCurrentProcessId()
    found = []
    try:
        entry = _ThreadEntry()
        entry.dwSize = ctypes.sizeof(entry)
        more = _Thread32First(snapshot, ctypes.byref(entry))
        if not more:
            raise OSError(_error(), "Thread32First")
        while more:
            if entry.th32OwnerProcessID == pid:
                found.append(int(entry.th32ThreadID))
            more = _Thread32Next(snapshot, ctypes.byref(entry))
    finally:
        _CloseHandle(snapshot)
    return found


def _apply(handle, dacl):
    information = _DACL_SECURITY_INFORMATION | _PROTECTED_DACL_SECURITY_INFORMATION
    status = _SetSecurityInfo(handle, _SE_KERNEL_OBJECT, information, None, None, dacl, None)
    if status:
        raise OSError(status, "SetSecurityInfo")


def _set_default_dacl(dacl):
    token = _own_token(_TOKEN_ADJUST_DEFAULT | _TOKEN_QUERY)
    if token is None:
        raise OSError(_error(), "token")
    try:
        pointer = ctypes.c_void_p(dacl.value)
        if not _SetTokenInformation(
            token, _TOKEN_DEFAULT_DACL, ctypes.byref(pointer), ctypes.sizeof(pointer)
        ):
            raise OSError(_error(), "default dacl")
    finally:
        _CloseHandle(token)


def harden_self(tids):
    descriptor = _descriptor(hardened_sddl(user_sid()))
    try:
        dacl = _dacl_of(descriptor)
        _apply(_GetCurrentProcess(), dacl)
        for tid in tids:
            handle = _OpenThread(WRITE_DAC, False, tid)
            if not handle:
                if _error() == _ERROR_INVALID_PARAMETER:
                    continue
                raise OSError(_error(), f"thread {tid}")
            try:
                _apply(handle, dacl)
            finally:
                _CloseHandle(handle)
        _set_default_dacl(dacl)
    finally:
        _LocalFree(descriptor)


def whoami():
    token = _own_token(_TOKEN_QUERY)
    if token is None:
        return {"error": _error()}
    try:
        level = _token_info(token, _TOKEN_INTEGRITY_LEVEL)
        container = _token_info(token, _TOKEN_IS_APP_CONTAINER)
        facts = {
            "rid": _rid(_first_sid_string(level)) if level else None,
            "app_container": (
                bool(ctypes.cast(container, ctypes.POINTER(W.DWORD)).contents.value)
                if container
                else None
            ),
            "restricted": bool(_IsTokenRestricted(token)),
            "user": _first_sid_string(_token_info(token, _TOKEN_USER)),
        }
    finally:
        _CloseHandle(token)
    return facts


def open_pipe(name, access):
    handle = _CreateFileW(name, access, 0, None, _OPEN_EXISTING, 0, None)
    if not handle or handle == _INVALID_HANDLE:
        return _error()
    _CloseHandle(handle)
    return 0


def open_process(pid, access):
    handle = _OpenProcess(access, False, pid)
    if not handle:
        return _error()
    _CloseHandle(handle)
    return 0


def open_thread(tid, access):
    handle = _OpenThread(access, False, tid)
    if not handle:
        return _error()
    _CloseHandle(handle)
    return 0


def token_of(pid):
    process = _OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        return {"stage": "process", "error": _error()}
    try:
        token = W.HANDLE()
        if not _OpenProcessToken(process, _TOKEN_QUERY, ctypes.byref(token)):
            return {"stage": "token", "error": _error()}
        try:
            user = _token_info(token, _TOKEN_USER)
            level = _token_info(token, _TOKEN_INTEGRITY_LEVEL)
            if user is None or level is None:
                return {"stage": "read", "error": _error()}
            return {
                "error": 0,
                "user": _first_sid_string(user),
                "rid": _rid(_first_sid_string(level)),
            }
        finally:
            _CloseHandle(token)
    finally:
        _CloseHandle(process)


class _StartupInfo(ctypes.Structure):
    _fields_ = [
        ("cb", W.DWORD),
        ("lpReserved", W.LPWSTR),
        ("lpDesktop", W.LPWSTR),
        ("lpTitle", W.LPWSTR),
        ("dwX", W.DWORD),
        ("dwY", W.DWORD),
        ("dwXSize", W.DWORD),
        ("dwYSize", W.DWORD),
        ("dwXCountChars", W.DWORD),
        ("dwYCountChars", W.DWORD),
        ("dwFillAttribute", W.DWORD),
        ("dwFlags", W.DWORD),
        ("wShowWindow", W.WORD),
        ("cbReserved2", W.WORD),
        ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", W.HANDLE),
        ("hStdOutput", W.HANDLE),
        ("hStdError", W.HANDLE),
    ]


class _StartupInfoEx(ctypes.Structure):
    _fields_ = [("StartupInfo", _StartupInfo), ("lpAttributeList", ctypes.c_void_p)]


class _ProcessInformation(ctypes.Structure):
    _fields_ = [
        ("hProcess", W.HANDLE),
        ("hThread", W.HANDLE),
        ("dwProcessId", W.DWORD),
        ("dwThreadId", W.DWORD),
    ]


_InitializeProcThreadAttributeList = _proto(
    kernel32,
    "InitializeProcThreadAttributeList",
    W.BOOL,
    ctypes.c_void_p,
    W.DWORD,
    W.DWORD,
    ctypes.POINTER(ctypes.c_size_t),
)
_UpdateProcThreadAttribute = _proto(
    kernel32,
    "UpdateProcThreadAttribute",
    W.BOOL,
    ctypes.c_void_p,
    W.DWORD,
    ctypes.c_size_t,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.c_void_p,
    ctypes.c_void_p,
)
_DeleteProcThreadAttributeList = _proto(
    kernel32, "DeleteProcThreadAttributeList", None, ctypes.c_void_p
)
_CreateProcessW = _proto(
    kernel32,
    "CreateProcessW",
    W.BOOL,
    W.LPCWSTR,
    W.LPWSTR,
    ctypes.c_void_p,
    ctypes.c_void_p,
    W.BOOL,
    W.DWORD,
    ctypes.c_void_p,
    W.LPCWSTR,
    ctypes.c_void_p,
    ctypes.POINTER(_ProcessInformation),
)


def _run_python(code, startup, flags):
    info = _ProcessInformation()
    command = ctypes.create_unicode_buffer(f'"{sys.executable}" -I -S -B -c "{code}"')
    if not _CreateProcessW(
        None,
        command,
        None,
        None,
        False,
        flags,
        None,
        None,
        ctypes.byref(startup),
        ctypes.byref(info),
    ):
        return {"error": _error()}
    try:
        if _WaitForSingleObject(info.hProcess, 30000) != 0:
            _TerminateProcess(info.hProcess, 1)
            _WaitForSingleObject(info.hProcess, 5000)
            return {"error": "timeout"}
        code_out = W.DWORD()
        _GetExitCodeProcess(info.hProcess, ctypes.byref(code_out))
        return {"error": 0, "exit": int(code_out.value)}
    finally:
        _CloseHandle(info.hThread)
        _CloseHandle(info.hProcess)


CHILD_CONSOLES = {"inherit": 0, "none": _DETACHED_PROCESS}


def spawn_child(console="inherit"):
    startup = _StartupInfo()
    startup.cb = ctypes.sizeof(startup)
    return _run_python("import sys; sys.exit(7)", startup, CHILD_CONSOLES[console])


def spawn_under(pid):
    parent = _OpenProcess(PROCESS_CREATE_PROCESS, False, pid)
    if not parent:
        return {"stage": "open", "error": _error()}
    try:
        size = ctypes.c_size_t(0)
        _InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        attributes = ctypes.create_string_buffer(size.value)
        if not _InitializeProcThreadAttributeList(attributes, 1, 0, ctypes.byref(size)):
            return {"stage": "attributes", "error": _error()}
        try:
            value = W.HANDLE(parent)
            if not _UpdateProcThreadAttribute(
                attributes,
                0,
                _PROC_THREAD_ATTRIBUTE_PARENT_PROCESS,
                ctypes.byref(value),
                ctypes.sizeof(value),
                None,
                None,
            ):
                return {"stage": "attributes", "error": _error()}
            startup = _StartupInfoEx()
            startup.StartupInfo.cb = ctypes.sizeof(startup)
            startup.lpAttributeList = ctypes.cast(attributes, ctypes.c_void_p)
            result = _run_python(
                "import sys; sys.exit(7)",
                startup,
                _EXTENDED_STARTUPINFO_PRESENT | _DETACHED_PROCESS,
            )
            return {"stage": "create", **result}
        finally:
            _DeleteProcThreadAttributeList(attributes)
    finally:
        _CloseHandle(parent)


def _check(step):
    kind = step["op"]
    if kind == "whoami":
        return whoami()
    if kind == "open_pipe":
        return open_pipe(step["name"], step["access"])
    if kind == "open_process":
        return open_process(step["pid"], step["access"])
    if kind == "open_thread":
        return open_thread(step["tid"], step["access"])
    if kind == "token_of":
        return token_of(step["pid"])
    if kind == "spawn_under":
        return spawn_under(step["pid"])
    raise ValueError(kind)


def _emit(payload):
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


def _serve(options):
    tids = own_thread_ids()
    if options.get("harden"):
        harden_self(tids)
    parked = threading.Event()
    extra = []
    for _ in range(int(options.get("threads", 0))):
        ready = threading.Event()

        def run(ready=ready):
            extra.append(_GetCurrentThreadId())
            ready.set()
            parked.wait()

        threading.Thread(target=run, daemon=True).start()
        ready.wait()
    reply = {
        "pid": _GetCurrentProcessId(),
        "main_tid": _GetCurrentThreadId(),
        "tids": tids + extra,
        "extra_tids": extra,
    }
    if options.get("spawn_child"):
        reply["spawn_child"] = {console: spawn_child(console) for console in CHILD_CONSOLES}
    _emit(reply)
    parked.wait()


def lower_self_to_untrusted():
    token = _own_token(_TOKEN_ADJUST_DEFAULT | _TOKEN_QUERY)
    if token is None:
        raise OSError(_error(), "token")
    try:
        level = ctypes.create_string_buffer(_UNTRUSTED_SID)
        label = _SidAndAttributes(ctypes.cast(level, ctypes.c_void_p), _SE_GROUP_INTEGRITY)
        if not _SetTokenInformation(
            token, _TOKEN_INTEGRITY_LEVEL, ctypes.byref(label), ctypes.sizeof(label)
        ):
            raise OSError(_error(), "integrity")
    finally:
        _CloseHandle(token)


def main(argv):
    command = json.loads(argv[0])
    if command.get("untrusted"):
        lower_self_to_untrusted()
    if command.get("serve") is not None:
        _serve(command["serve"])
        return 0
    _emit([_check(step) for step in command["steps"]])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
