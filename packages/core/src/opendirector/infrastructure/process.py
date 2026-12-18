"""Read-only process liveness checks for local discovery files."""
import os


def pid_alive(pid):
    if type(pid) is not int or not 0 < pid <= 2**31 - 1:
        return False
    if os.name == 'nt':
        from ctypes import WinDLL, get_last_error, wintypes
        kernel = WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = wintypes.DWORD, wintypes.BOOL, wintypes.DWORD
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = wintypes.HANDLE, wintypes.DWORD
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        process = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not process:
            return get_last_error() != 87  # ERROR_INVALID_PARAMETER (no such PID)
        try:
            return kernel.WaitForSingleObject(process, 0) != 0
        finally:
            kernel.CloseHandle(process)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True
