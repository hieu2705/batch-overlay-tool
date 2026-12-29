"""Small Unicode IShellLinkW/IPersistFile wrapper for the per-user Windows shortcuts."""
from contextlib import contextmanager
import ctypes as ct
from ctypes import c_void_p, c_int, c_wchar_p, byref
import os
from pathlib import Path
import tempfile
import uuid


def _guid(value):
    return ct.create_string_buffer(uuid.UUID(value).bytes_le, 16)


_SHELL_LINK = _guid('00021401-0000-0000-C000-000000000046')
_ISHELL_LINK_W = _guid('000214F9-0000-0000-C000-000000000046')
_IPERSIST_FILE = _guid('0000010B-0000-0000-C000-000000000046')


def special_folder(number):
    # Use the user's Windows shell directories, including redirected Desktops.
    path = ct.create_unicode_buffer(260)
    ct.OleDLL('shell32').SHGetFolderPathW(None, number, None, 0, path)
    if not path.value:
        raise OSError('Không tìm thấy thư mục Windows.')
    return Path(path.value)


def _method(obj, slot, *argtypes):
    table = ct.cast(obj, ct.POINTER(ct.POINTER(c_void_p))).contents
    result = ct.c_ulong if slot == 2 else ct.HRESULT
    return ct.WINFUNCTYPE(result, c_void_p, *argtypes)(table[slot])


class _Link:
    def __init__(self):
        self.shell, self.file = c_void_p(), c_void_p()

    def target(self):
        # IShellLinkW::GetPath with SLGP_RAWPATH. Do not resolve or launch the target.
        path = ct.create_unicode_buffer(32768)
        _method(self.shell, 3, c_wchar_p, c_int, c_void_p, c_int)(
            self.shell, path, len(path), None, 4)
        return Path(os.path.expandvars(path.value)) if path.value else None

    def point_to(self, exe):
        old = self.target()
        icon = ct.create_unicode_buffer(32768)
        index = c_int()
        _method(self.shell, 16, c_wchar_p, c_int, c_void_p)(self.shell, icon, len(icon), byref(index))
        _method(self.shell, 20, c_wchar_p)(self.shell, str(exe))  # SetPath
        _method(self.shell, 9, c_wchar_p)(self.shell, str(exe.parent))  # SetWorkingDirectory
        if not icon.value or Path(os.path.expandvars(icon.value)) == old:
            _method(self.shell, 17, c_wchar_p, c_int)(self.shell, str(exe), 0)

    def save(self, path):
        _method(self.file, 6, c_wchar_p, c_int)(self.file, str(path), 1)


@contextmanager
def _open(path=None):
    ole = ct.OleDLL('ole32')
    obj = _Link()
    ole.CoInitializeEx(None, 2)
    try:
        ole.CoCreateInstance(byref(_SHELL_LINK), None, 1, byref(_ISHELL_LINK_W), byref(obj.shell))
        _method(obj.shell, 0, c_void_p, c_void_p)(obj.shell, byref(_IPERSIST_FILE), byref(obj.file))
        if path is not None:
            _method(obj.file, 5, c_wchar_p, c_int)(obj.file, str(path), 0)
        yield obj
    finally:
        for obj_ptr in (obj.file, obj.shell):
            if obj_ptr.value:
                _method(obj_ptr, 2)(obj_ptr)
        ct.windll.ole32.CoUninitialize()


def read_target(path):
    with _open(path) as link:
        return link.target()


def redirect(path, expected, new_exe, backup):
    """Write and reread a sibling link before atomically changing an existing one."""
    if path.is_symlink():
        return False
    original = path.read_bytes() if expected else None
    with tempfile.TemporaryDirectory(dir=path.parent, prefix='.overlay-') as tmp:
        staged = Path(tmp) / 'Batch Overlay Tool.lnk'
        with _open(path if expected else None) as link:
            if expected and link.target() != expected:
                return False
            link.point_to(new_exe)
            link.save(staged)
        if read_target(staged) != new_exe:
            raise OSError('Đường dẫn lối tắt không khớp.')
        if expected:
            if path.read_bytes() != original or path.is_symlink():
                return False
            backup.parent.mkdir(parents=True, exist_ok=True)
            with backup.open('xb') as out:
                out.write(original)
            os.replace(staged, path)
        else:
            # On Windows rename fails if somebody else created this name.
            staged.rename(path)
    return True
