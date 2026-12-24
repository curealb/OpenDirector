"""Windows implementation for private application directories."""
from pathlib import Path


def create_private(path: Path) -> None:
    import ctypes as c
    from ctypes import wintypes as w

    class SecurityAttributes(c.Structure):
        _fields_ = [('size', w.DWORD), ('descriptor', c.c_void_p), ('inherit', w.BOOL)]

    kernel = c.WinDLL('kernel32', use_last_error=True)
    api = c.WinDLL('advapi32', use_last_error=True)
    kernel.LocalFree.argtypes = [c.c_void_p]
    kernel.LocalFree.restype = c.c_void_p
    kernel.CreateDirectoryW.argtypes = [w.LPCWSTR, c.POINTER(SecurityAttributes)]
    api.GetTokenInformation.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.POINTER(w.DWORD)]
    api.ConvertSidToStringSidW.argtypes = [c.c_void_p, c.POINTER(w.LPWSTR)]
    api.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        w.LPCWSTR, w.DWORD, c.POINTER(c.c_void_p), c.POINTER(w.DWORD)]
    effective_thread_token = w.HANDLE(-6)
    token_user = 1
    size = w.DWORD()
    api.GetTokenInformation(effective_thread_token, token_user, None, 0, c.byref(size))
    if not size.value:
        raise c.WinError(c.get_last_error())
    data = c.create_string_buffer(size.value)
    if not api.GetTokenInformation(effective_thread_token, token_user, data, len(data), c.byref(size)):
        raise c.WinError(c.get_last_error())
    sid = w.LPWSTR()
    if not api.ConvertSidToStringSidW(c.c_void_p.from_buffer(data), c.byref(sid)):
        raise c.WinError(c.get_last_error())
    try:
        sddl = f'D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;{sid.value})'
    finally:
        kernel.LocalFree(sid)
    descriptor = c.c_void_p()
    if not api.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, c.byref(descriptor), None):
        raise c.WinError(c.get_last_error())
    try:
        attributes = SecurityAttributes(c.sizeof(SecurityAttributes), descriptor, False)
        if not kernel.CreateDirectoryW(str(path), c.byref(attributes)):
            error = c.get_last_error()
            already_exists = 183
            if error != already_exists or not path.is_dir():
                raise OSError(None, c.FormatError(error), str(path), error)
    finally:
        kernel.LocalFree(descriptor)
