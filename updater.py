"""Signed, opt-in GitHub Releases updates for the Windows desktop app."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import build_opener, HTTPRedirectHandler, Request
import zipfile

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

CURRENT_VERSION = '5.25'
REPOSITORY = 'hieu2705/batch-overlay-tool'
RELEASES = f'https://github.com/{REPOSITORY}/releases'
ASSET = 'BatchOverlayTool-Windows-x64.zip'
PUBLIC_KEY_HEX = 'a4770082ba06b6941ce4ba4b79835a0824e4bd74ee259b2a13d9ddce3243a05d'
MAX_ARCHIVE = 1024 ** 3
CHUNK = 256 * 1024
NOWIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


class UpdateCancelled(Exception):
    pass


def _check(event):
    if event is not None and event.is_set():
        raise UpdateCancelled()


def _version(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,5}\.[0-9]{1,5}(?:\.[0-9]{1,5})?', value):
        raise ValueError('Số phiên bản không hợp lệ.')
    parts = tuple(map(int, value.split('.')))
    return parts + (0,) * (3 - len(parts))


@dataclass(frozen=True)
class Release:
    version: str
    size: int
    sha256: str
    notes: str

    @property
    def is_newer(self):
        return _version(self.version) > _version(CURRENT_VERSION)


def signed_bytes(payload):
    data = json.dumps(payload, ensure_ascii=False, separators=(',', ':'), sort_keys=True)
    return b'BatchOverlayTool-Windows-x64-v1\n' + data.encode('utf-8')


def parse_manifest(data):
    try:
        payload = json.loads(data.decode('utf-8'))
        signature = bytes.fromhex(payload.pop('signature'))
        public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(PUBLIC_KEY_HEX))
        public.verify(signature, signed_bytes(payload))
        release = Release(**payload)
        _version(release.version)
        if (type(release.size) is not int or not 0 < release.size <= MAX_ARCHIVE or
                not re.fullmatch('[0-9a-f]{64}', release.sha256) or
                not isinstance(release.notes, str) or len(release.notes) > 8000):
            raise ValueError()
        return release
    except (KeyError, TypeError, ValueError, AttributeError, InvalidSignature, RecursionError) as exc:
        raise ValueError('Thông tin cập nhật hoặc chữ ký không hợp lệ. Đã chặn cập nhật.') from exc


class _GitHubRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlparse(newurl)
        if url.scheme != 'https' or url.netloc.lower() not in (
                'github.com', 'release-assets.githubusercontent.com', 'objects.githubusercontent.com',
                'github-releases.githubusercontent.com'):
            raise ValueError('Địa chỉ tải nằm ngoài GitHub. Đã chặn cập nhật.')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url):
    request = Request(url, headers={'User-Agent': f'BatchOverlayTool/{CURRENT_VERSION}',
                                    'Cache-Control': 'no-cache', 'Accept-Encoding': 'identity'})
    try:
        return build_opener(_GitHubRedirects()).open(request, timeout=12)
    except HTTPError as exc:
        if exc.code == 404:
            raise RuntimeError('Chưa tìm thấy gói phát hành trên GitHub. Hãy thử kiểm tra lại sau.') from exc
        raise RuntimeError(f'GitHub báo lỗi HTTP {exc.code}. Hãy thử lại sau.') from exc
    except (URLError, OSError) as exc:
        raise RuntimeError('Không thể kết nối GitHub. Kiểm tra mạng rồi thử lại.') from exc


def check_release(cancel_event):
    _check(cancel_event)
    with _open(f'{RELEASES}/latest/download/update.json') as response:
        data = response.read(65537)
    _check(cancel_event)
    if len(data) > 65536:
        raise ValueError('Thông tin cập nhật vượt giới hạn.')
    return parse_manifest(data)


def _digest(stream, cancel_event):
    h = hashlib.sha256()
    while True:
        _check(cancel_event)
        chunk = stream.read(CHUNK)
        if not chunk:
            return h.hexdigest()
        h.update(chunk)


def file_digest(path, cancel_event=None):
    with open(path, 'rb') as stream:
        return _digest(stream, cancel_event)


def download_release(release, cancel_event, progress):
    _check(cancel_event)
    if not release.is_newer:
        raise ValueError('Không thể tải phiên bản cũ hoặc trùng phiên bản hiện tại.')
    cache = Path(os.environ['LOCALAPPDATA']) / 'BatchOverlayTool' / 'updates'
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / (release.sha256 + '.zip')
    if target.is_file() and target.stat().st_size == release.size and file_digest(target, cancel_event) == release.sha256:
        progress(release.size, release.size)
        return target
    if shutil.disk_usage(cache).free < release.size:
        raise OSError('Không đủ dung lượng trống để tải bản cập nhật.')
    # Bind the download to the exact tag, even if "latest" changes during the transfer.
    url = f'{RELEASES}/download/v{release.version}/{ASSET}'
    h, done = hashlib.sha256(), 0
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        partial = Path(tmp) / 'download.part'
        with _open(url) as response, partial.open('xb') as out:
            while True:
                _check(cancel_event)
                block = response.read(CHUNK)
                if not block:
                    break
                done += len(block)
                if done > release.size:
                    raise ValueError('Gói tải vượt kích thước đã công bố.')
                out.write(block)
                h.update(block)
                progress(done, release.size)
        _check(cancel_event)
        if done != release.size or h.hexdigest() != release.sha256:
            raise ValueError('Tệp tải thiếu hoặc sai mã SHA-256. Hãy tải lại.')
        os.replace(partial, target)
    return target


def validate_entries(z):
    entries = z.infolist()
    total = sum(info.file_size for info in entries)
    if not 0 < total <= 2 * MAX_ARCHIVE or len(entries) > 15000:
        raise ValueError('Kích thước giải nén không hợp lệ.')
    required = {'BatchOverlayTool.exe', 'ffmpeg/bin/ffmpeg.exe', 'ffmpeg/bin/ffprobe.exe',
                'ffmpeg/bin/ffmpeg-gpu.exe'}
    seen = set()
    for info in entries:
        parts = info.filename.split('/')
        rel = '/'.join(parts[1:])
        if (parts[0] != 'BatchOverlayTool' or
                (rel not in required and rel != 'HUONG_DAN.txt' and not rel.startswith(('_internal/', 'licenses/'))) or
                any(not part or part.endswith(('.', ' ')) or re.search(r'[\\:*?"<>|\x00-\x1f]', part)
                    or re.fullmatch(r'(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?', part, re.I)
                    for part in parts) or stat.S_ISLNK(info.external_attr >> 16) or rel.casefold() in seen):
            raise ValueError('Gói cập nhật chứa đường dẫn hoặc tệp không hợp lệ.')
        seen.add(rel.casefold())
    if not all(name.casefold() in seen for name in required) or not any(s.startswith('_internal/') for s in seen):
        raise ValueError('Gói cập nhật thiếu thành phần bắt buộc.')
    return total


def _self_test(exe, version, report):
    try:
        subprocess.run([exe, '--self-test', report], cwd=exe.parent, creationflags=NOWIN, timeout=45, check=True)
        result = json.loads(report.read_text('utf-8'))
        if not result['ok'] or not result['python_bundled'] or result['version'] != version:
            raise ValueError()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        raise RuntimeError('Bản mới không qua kiểm tra khởi động. Vẫn dùng bản hiện tại.') from exc


def stage_release(release, zip_path, cancel_event, progress):
    _check(cancel_event)
    if not release.is_newer:
        raise ValueError('Chỉ được cài phiên bản mới hơn.')
    programs = Path(os.environ['LOCALAPPDATA']) / 'Programs'
    programs.mkdir(exist_ok=True, parents=True)
    # Hash and extract via the same handle. No user file or existing app is overwritten.
    with open(zip_path, 'rb') as src:
        if os.fstat(src.fileno()).st_size != release.size or _digest(src, cancel_event) != release.sha256:
            raise ValueError('Gói cập nhật đã thay đổi. Kiểm tra và tải lại.')
        with zipfile.ZipFile(src) as z, tempfile.TemporaryDirectory(dir=programs) as tmp:
            total = validate_entries(z)
            if shutil.disk_usage(programs).free < total + 64 * 1024 ** 2:
                raise OSError('Không đủ dung lượng trống để cài cập nhật.')
            done = 0
            root = Path(tmp)
            for info in z.infolist():
                _check(cancel_event)
                path = root / info.filename
                path.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as stream, path.open('xb') as out:
                    while True:
                        _check(cancel_event)
                        chunk = stream.read(CHUNK)
                        if not chunk:
                            break
                        out.write(chunk)
                        done += len(chunk)
                        progress(done, total)
            _check(cancel_event)
            app = root / 'BatchOverlayTool'
            _self_test(app / 'BatchOverlayTool.exe', release.version, root / 'test.json')
            _check(cancel_event)
            target = programs / ('BatchOverlayTool_v' + release.version)
            if target.exists():
                target = Path(tempfile.mkdtemp(prefix=target.name + '_', dir=programs))
            else:
                target.mkdir()
            app.rename(target / app.name)
            return target / app.name / 'BatchOverlayTool.exe'


# Use the Windows shell's Desktop location (also works with redirected Desktops).
# The script is constant. All paths are passed as data, never as PowerShell code.
_SHORTCUT = r"""
$ErrorActionPreference = 'Stop'
$ws = New-Object -ComObject WScript.Shell
$desktop = $ws.SpecialFolders.Item('Desktop')
if ($env:BOT_TEST_DESKTOP) { $desktop = $env:BOT_TEST_DESKTOP }
$parent = Split-Path -LiteralPath $env:BOT_NEW_EXE
$defaultLink = Join-Path $desktop 'Batch Overlay Tool.lnk'
$link = $null
foreach ($leaf in @('Batch Overlay Tool.lnk', 'Batch Overlay Tool v5.6.lnk')) {
    $candidate = Join-Path $desktop $leaf
    if ((Test-Path -LiteralPath $candidate -PathType Leaf) -and
        ($ws.CreateShortcut($candidate).TargetPath -eq $env:BOT_OLD_EXE)) {
        $link = $candidate
        break
    }
}
if (!$link) {
    $link = $defaultLink
    if (Test-Path -LiteralPath $link) { $link = Join-Path $desktop 'Batch Overlay Tool (updated).lnk' }
    if ((Test-Path -LiteralPath $link) -and $ws.CreateShortcut($link).TargetPath -ne $env:BOT_OLD_EXE) {
        throw 'Name already in use'
    }
}
$tmp = Join-Path $desktop ([guid]::NewGuid().ToString()+'.lnk')
try {
    $s = $ws.CreateShortcut($tmp)
    $s.TargetPath = $env:BOT_NEW_EXE
    $s.WorkingDirectory = $parent
    $s.IconLocation = $env:BOT_NEW_EXE + ',0'
    $s.Description = 'Batch Overlay Tool'
    $s.Save()
    if ($ws.CreateShortcut($tmp).TargetPath -ne $env:BOT_NEW_EXE) { throw 'Shortcut mismatch' }
    if (Test-Path -LiteralPath $link) {
        Copy-Item -LiteralPath $link -Destination (Join-Path $parent 'previous-version.lnk')
    }
    Move-Item -LiteralPath $tmp -Destination $link -Force
} finally {
    if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp }
}
"""


def switch_shortcut(old_exe, new_exe, *, desktop=None):
    ps = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    env = dict(os.environ, BOT_NEW_EXE=str(new_exe), BOT_OLD_EXE=str(old_exe),
               BOT_TEST_DESKTOP=str(desktop) if desktop else '')
    subprocess.run([ps, '-NoProfile', '-NonInteractive', '-Command', _SHORTCUT],
                   env=env, creationflags=NOWIN, timeout=20, check=True, capture_output=True)


def activate(old_dir, new_exe):
    for name in ('batch_overlay_tool_config.json', 'batch_overlay_tool_presets.json',
                 'batch_overlay_story.json', 'batch_overlay_story_recovered.json',
                 'batch_overlay_story_queue.json', 'batch_overlay_story_queue_recovered.json'):
        src = Path(old_dir) / name
        if src.is_file():
            with src.open('rb') as source, (new_exe.parent / name).open('xb') as dest:
                shutil.copyfileobj(source, dest)
    try:
        switch_shortcut(Path(old_dir) / 'BatchOverlayTool.exe', new_exe)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f'Không tạo được lối tắt Desktop. Bản mới nằm ở {new_exe}') from exc
    subprocess.Popen([new_exe], cwd=new_exe.parent)
