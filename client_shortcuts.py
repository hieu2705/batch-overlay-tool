"""Migrate only this Windows user's shortcuts to older Batch Overlay Tool builds."""
import os
from pathlib import Path
import re
import tempfile
import uuid

import updater
import windows_links as links


EXE = 'BatchOverlayTool.exe'
_VERSION = r'([0-9]{1,5}\.[0-9]{1,5}(?:\.[0-9]{1,5})?)'
_INSTALL = re.compile(r'BatchOverlayTool_v' + _VERSION + r'(?:_[a-z0-9_-]+)?', re.I)
_GUIDE = re.compile(r'BATCH OVERLAY TOOL v' + _VERSION + r' CHO WINDOWS 64 BIT', re.I)

# Older portable releases have no Windows version resource. These hashes come
# from our signed public archives, and allow identification even after a move.
_PUBLISHED = {
    'ceb2eec2f1d418cb1c9a49e618fd9d832d16acd54bda59346ff2b016a4add4d2': '5.16',
    '6ce41de85e08b1eb2ca963686881e70439ea574ffe02d590874d127adb753552': '5.17',
    '24657926858d3124416435662bd62fd84809e40914178b50dee4f90382d57f08': '5.23',
    '17d3eb0b5df8c8dd1b4e1bbc48917724323c90edea42d0359f9f5e072e374afc': '5.24',
    '94b2fb1ee8bf8ffd4d299533f8d3f5bf3c46a859982e54d8ba27a8f7a4067fc5': '5.25',
    'ba6079731e1250130a9ffbb2c60cbb2628199da38a468dc6ecdd8d7d2b54560c': '5.27',
}


def _bundle(exe):
    return (exe.name.casefold() == EXE.casefold() and exe.is_file()
            and not exe.is_symlink() and (exe.parent / '_internal').is_dir()
            and all((exe.parent / 'ffmpeg' / 'bin' / name).is_file()
                    for name in ('ffmpeg.exe', 'ffprobe.exe')))


def _installed_version(exe, programs, *, linked=True):
    """Inspect only local application files. Never invoke an earlier executable."""
    if not _bundle(exe) or exe.stat().st_size > 128 * 1024 * 1024:
        return None
    folder = exe.parent
    managed = None
    if folder.parent.parent == programs and folder.name.casefold() == 'batchoverlaytool':
        match = _INSTALL.fullmatch(folder.parent.name)
        if match:
            managed = match[1]
    guide = folder / 'HUONG_DAN.txt'
    version = None
    if guide.is_file():
        with guide.open('r', encoding='utf-8-sig') as source:
            match = _GUIDE.fullmatch(source.readline(160).strip())
            if match:
                version = match[1]
    # A mismatched guide may belong to another copy. Never infer a version
    # from the shortcut name, or the name of a portable folder alone.
    if managed and version and managed != version:
        return None
    # Only read every byte of an EXE if a shortcut actually points there
    # or we have no other version evidence (e.g. the v5.17 guide).
    if linked or not version:
        published = _PUBLISHED.get(updater.file_digest(exe))
        if published:
            if any(v and v != published for v in (version, managed)):
                return None
            return published
    return version if managed else None


def _shortcuts(desktop, start_menu, startup):
    """Only the Desktop itself and Start Menu folders, excluding auto-start entries."""
    pending = [(desktop, Path('Desktop'), False), (start_menu, Path('StartMenu'), True)]
    while pending:
        directory, relative, descend = pending.pop()
        if directory == startup:
            continue
        try:
            for entry in directory.iterdir():
                if entry.is_symlink() or entry.is_junction():
                    continue
                if descend and entry.is_dir() and entry.name.lower() != 'startup':
                    pending.append((entry, relative / entry.name, True))
                elif (entry.suffix.lower() == '.lnk' and entry.name.lower() != 'previous-version.lnk'
                      and entry.is_file()):
                    yield entry, relative / entry.name
        except OSError:
            continue


def _local_target(path, *, fixed=False):
    if (not path or path.name.casefold() != EXE.casefold() or not path.is_absolute()
            or len(path.drive) != 2):
        return False
    if os.name == 'nt':
        import ctypes
        drive = ctypes.windll.kernel32.GetDriveTypeW(path.anchor)
        return drive == 3 or (drive == 2 and not fixed)
    return False


def migrate_shortcuts(new_exe, version, *, programs=None, desktop=None, start_menu=None):
    """Scan per-user installations and linked portable copies, without a drive-wide search."""
    new_exe = Path(new_exe).absolute()
    current = updater._version(version)
    if programs is None and (
            not _local_target(new_exe, fixed=True)
            or new_exe.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())):
        raise ValueError('Hãy giải nén tool vào thư mục cố định trên máy rồi mở lại.')
    if not _bundle(new_exe):
        raise ValueError('Bản đang mở chưa đủ tệp để chuyển lối tắt.')
    programs = Path(programs) if programs else Path(os.environ['LOCALAPPDATA']) / 'Programs'
    desktop = Path(desktop) if desktop else links.special_folder(16)
    if start_menu:
        start_menu = Path(start_menu)
        startup = start_menu / 'Programs' / 'Startup'
    else:
        start_menu = links.special_folder(11)
        startup = links.special_folder(7)
    plan = {}
    for link, relative in _shortcuts(desktop, start_menu, startup):
        try:
            target = links.read_target(link)
            if _local_target(target) and target != new_exe:
                plan[link] = target, relative
        except OSError:
            continue

    linked = {target for target, _ in plan.values()}
    candidates = set(linked)
    for folder in programs.glob('BatchOverlayTool_v*'):
        if _INSTALL.fullmatch(folder.name) and not folder.is_symlink() and not folder.is_junction():
            candidates.add(folder / 'BatchOverlayTool' / EXE)
    older = set()
    for path in candidates:
        try:
            if (path == new_exe or not path.is_file() or path.samefile(new_exe)
                    or path.resolve() != path.absolute()):
                continue
            detected = _installed_version(path, programs, linked=path in linked)
            if detected and updater._version(detected) < current:
                older.add(path)
        except (OSError, ValueError):
            continue
    backup = programs.parent / 'BatchOverlayTool' / 'shortcut-backups' / ('v' + version) / uuid.uuid4().hex
    updated = failed = 0
    for link, (target, relative) in plan.items():
        if target not in older:
            continue
        try:
            if links.redirect(link, target, new_exe, backup / relative):
                updated += 1
        except OSError:
            failed += 1
    return dict(found=len(older), updated=updated, failed=failed, backup=str(backup) if updated else None)
