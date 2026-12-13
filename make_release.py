"""Build the public ZIP and signed manifest, without local user settings."""
import argparse
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


class Blob(ctypes.Structure):
    _fields_ = [('length', wintypes.DWORD), ('ptr', ctypes.c_void_p)]


def protect(data, encrypt):
    """Windows DPAPI, bound to the current Windows user and machine."""
    buf = ctypes.create_string_buffer(data)
    src = Blob(len(data), ctypes.addressof(buf))
    dest = Blob()
    api = ctypes.windll.crypt32
    fn = api.CryptProtectData if encrypt else api.CryptUnprotectData
    if not fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dest)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(dest.ptr, dest.length)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(dest.ptr))


def signing_key(create=False):
    path = Path(os.environ['LOCALAPPDATA']) / 'BatchOverlayTool' / 'publisher' / 'ed25519.dpapi'
    if create and not path.exists():
        path.parent.mkdir(exist_ok=True, parents=True)
        key = Ed25519PrivateKey.generate()
        with path.open('xb') as stream:
            stream.write(protect(key.private_bytes_raw(), True))
    return Ed25519PrivateKey.from_private_bytes(protect(path.read_bytes(), False))


def package(folder, notes):
    import updater
    key = signing_key()
    if key.public_key().public_bytes_raw().hex() != updater.PUBLIC_KEY_HEX:
        raise ValueError('Publisher key does not match updater.py')
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / 'report.json'
        subprocess.run([folder / 'BatchOverlayTool.exe', '--self-test', report],
                       cwd=folder, check=True, timeout=45)
        info = json.loads(report.read_text('utf-8'))
        if not info['ok'] or info.get('version') != updater.CURRENT_VERSION or not info['python_bundled']:
            raise RuntimeError('Unexpected build version or failed self-test')
    dest = Path('release') / ('v' + updater.CURRENT_VERSION)
    dest.mkdir(parents=True, exist_ok=True)
    archive = dest / updater.ASSET
    paths = [folder / 'BatchOverlayTool.exe', folder / 'HUONG_DAN.txt']
    for name in ('_internal', 'ffmpeg', 'licenses'):
        paths.extend(sorted(p for p in (folder / name).rglob('*') if p.is_file()))
    with zipfile.ZipFile(archive, 'x', zipfile.ZIP_DEFLATED, compresslevel=5) as z:
        for path in paths:
            if not path.resolve().is_relative_to(folder) or path.is_symlink():
                raise ValueError(path)
            z.write(path, 'BatchOverlayTool/' + path.relative_to(folder).as_posix())
    with zipfile.ZipFile(archive) as z:
        updater.validate_entries(z)
        if z.testzip():
            raise ValueError('ZIP integrity check failed')
    payload = dict(version=updater.CURRENT_VERSION, notes=notes,
                   sha256=updater.file_digest(archive), size=archive.stat().st_size)
    payload['signature'] = key.sign(updater.signed_bytes(payload)).hex()
    data = json.dumps(payload, ensure_ascii=False, indent=2).encode('utf-8')
    updater.parse_manifest(data)
    with (dest / 'update.json').open('xb') as stream:
        stream.write(data)
    print(archive, payload['size'], payload['sha256'])


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--init-key', action='store_true', help='Print the public key for a new publisher')
    cli.add_argument('--folder', type=Path)
    cli.add_argument('--notes')
    args = cli.parse_args()
    if args.init_key:
        print(signing_key(create=True).public_key().public_bytes_raw().hex())
    elif args.folder and args.notes:
        package(args.folder.resolve(), args.notes)
    else:
        cli.error('Supply --folder and --notes or use --init-key')
