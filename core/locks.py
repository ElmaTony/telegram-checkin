"""OS-held locks: automatically released on exit, shared by GUI and CLI."""
import os
import time
from pathlib import Path

if os.name == "nt":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _LOCKFILE_FAIL_IMMEDIATELY = 0x00000001
    _LOCKFILE_EXCLUSIVE_LOCK = 0x00000002

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_void_p),
            ("InternalHigh", ctypes.c_void_p),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _LockFileEx = _kernel32.LockFileEx
    _LockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_OVERLAPPED)]
    _LockFileEx.restype = wintypes.BOOL
    _UnlockFileEx = _kernel32.UnlockFileEx
    _UnlockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(_OVERLAPPED)]
    _UnlockFileEx.restype = wintypes.BOOL
    _GetStdHandle = _kernel32.GetStdHandle
    _GetStdHandle.argtypes = [wintypes.DWORD]
    _GetStdHandle.restype = wintypes.HANDLE
    _GetConsoleMode = _kernel32.GetConsoleMode
    _GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _GetConsoleMode.restype = wintypes.BOOL
    _SetConsoleMode = _kernel32.SetConsoleMode
    _SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _SetConsoleMode.restype = wintypes.BOOL


DEFAULT_BUSY_MESSAGE = "账号或任务正在被其他进程使用，请等待结束"


class LockBusyError(RuntimeError):
    """OS 文件锁被其他进程占用时抛出的专用异常。"""


def disable_windows_quick_edit():
    """Disable Windows CMD QuickEdit click-freeze so stray RDP clicks never stall background schedules."""
    if os.name != "nt" or os.environ.get("CHECKIN_KEEP_QUICKEDIT", "").strip() == "1":
        return False
    try:
        std_in = _GetStdHandle(wintypes.DWORD(-10))  # STD_INPUT_HANDLE
        if not std_in or std_in == wintypes.HANDLE(-1).value:
            return False
        mode = wintypes.DWORD()
        if not _GetConsoleMode(std_in, ctypes.byref(mode)):
            return False
        # Clear ENABLE_QUICK_EDIT_MODE (0x0040), set ENABLE_EXTENDED_FLAGS (0x0080)
        new_mode = (mode.value & ~0x0040) | 0x0080
        return bool(_SetConsoleMode(std_in, wintypes.DWORD(new_mode)))
    except Exception:
        return False


class FileLock:
    def __init__(self, path, *, busy_message=DEFAULT_BUSY_MESSAGE):
        self.path = Path(path)
        self.busy_message = str(busy_message or DEFAULT_BUSY_MESSAGE)
        self.stream = None

    def acquire(self, timeout=0.0, poll_interval=0.05):
        if self.stream is not None:
            return self
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = (time.monotonic() + float(timeout)) if timeout and float(timeout) > 0 else None
        while True:
            stream = None
            locking_stage = False
            try:
                stream = self.path.open("a+b")
                locking_stage = True
                if os.name == "nt":
                    handle = msvcrt.get_osfhandle(stream.fileno())
                    ov = _OVERLAPPED()
                    if not _LockFileEx(handle, _LOCKFILE_EXCLUSIVE_LOCK | _LOCKFILE_FAIL_IMMEDIATELY, 0, 1, 0, ctypes.byref(ov)):
                        win_err = ctypes.get_last_error()
                        err = OSError(win_err, "lock busy")
                        err.winerror = win_err
                        raise err
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
                is_busy = False
                if not locking_stage:
                    if os.name == "nt":
                        win_code = getattr(error, "winerror", None)
                        if win_code is None and error.errno in (33, 32):
                            win_code = error.errno
                        is_busy = win_code in (33, 32)  # 打开句柄瞬时共享冲突同样视为锁忙
                else:
                    if os.name == "nt":
                        win_code = getattr(error, "winerror", None)
                        if win_code is None and error.errno in (33, 32):
                            win_code = error.errno
                        is_busy = win_code in (33, 32)  # ERROR_LOCK_VIOLATION / ERROR_SHARING_VIOLATION
                    else:
                        import errno as _errno
                        is_busy = error.errno in (_errno.EAGAIN, _errno.EWOULDBLOCK, _errno.EACCES)
                if not is_busy:
                    raise
                if deadline is not None and time.monotonic() < deadline:
                    time.sleep(min(float(poll_interval), max(0.01, deadline - time.monotonic())))
                    continue
                raise LockBusyError(self.busy_message) from error
            self.stream = stream
            return self

    def __del__(self):
        if getattr(self, "stream", None) is not None:
            try:
                self.release()
            except Exception:
                pass

    def try_acquire(self):
        try:
            self.acquire()
            return True
        except RuntimeError:
            return False

    def release(self):
        if self.stream:
            stream, self.stream = self.stream, None
            try:
                if os.name == "nt":
                    handle = msvcrt.get_osfhandle(stream.fileno())
                    ov = _OVERLAPPED()
                    _UnlockFileEx(handle, 0, 1, 0, ctypes.byref(ov))
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
            finally:
                stream.close()

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *_):
        self.release()
