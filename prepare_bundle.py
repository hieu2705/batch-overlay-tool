"""Add redistributable dependencies to a fresh PyInstaller Windows folder.

Run with the same Python environment used for the build. Use a trusted support
folder only, since each of its three FFmpeg programs is queried for its notices.
"""
import argparse
from importlib import metadata
from pathlib import Path
import shutil
import subprocess
import tempfile


BINARIES = ('ffmpeg.exe', 'ffmpeg-gpu.exe', 'ffprobe.exe')
NOTICES = ('ffmpeg-gpu-7.1.1-license.txt', 'Python-LICENSE.txt')
REQUIRED_PACKAGES = ('Pillow', 'PyInstaller', 'cryptography')
OPTIONAL_PACKAGES = ('numpy', 'psutil', 'cffi', 'pycparser', 'charset-normalizer')


def package_notices(destination):
    """Keep one short filename per package, including its vendored notices."""
    for name in REQUIRED_PACKAGES + OPTIONAL_PACKAGES:
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            if name in REQUIRED_PACKAGES:
                raise
            continue
        entries = []
        for item in sorted(dist.files or (), key=str):
            if not item.parts[0].endswith('.dist-info') or '..' in item.parts:
                continue
            if not item.name.upper().startswith(('LICENSE', 'COPYING', 'NOTICE')) and (
                    'licenses' not in item.parts[1:-1]):
                continue
            label = '/'.join(item.parts[1:])
            entries.append(f'--- {label} ---\n'.encode() + dist.locate_file(item).read_bytes())
        if not entries:
            raise RuntimeError(f'No license files in {name} {dist.version} metadata')
        header = f'{name} {dist.version}\n\n'.encode()
        (destination / f'{name}.txt').write_bytes(header + b'\n\n'.join(entries))


def ffmpeg_notice(binary):
    """Query the actual build, including the executable renamed ffmpeg-gpu."""
    def query(*args):
        result = subprocess.run(
            [str(binary), *args], cwd=binary.parent, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20, check=True,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        return result.stdout.strip()

    license_text = query('-hide_banner', '-L')
    version = query('-version')
    if b'license' not in license_text.lower() or b' version ' not in version:
        raise RuntimeError(f'Unexpected license or version information from {binary.name}')
    return license_text + b'\n\n' + version + b'\n'


def prepare_bundle(bundle, support):
    bundle, support = bundle.resolve(), support.resolve()
    inputs = [support / 'ffmpeg' / 'bin' / name for name in BINARIES]
    notices = [support / 'licenses' / name for name in NOTICES]
    for path in [bundle / 'BatchOverlayTool.exe', *inputs, *notices]:
        if not path.is_file() or not path.stat().st_size:
            raise FileNotFoundError(f'Missing or empty file: {path}')
    if not (bundle / '_internal').is_dir():
        raise FileNotFoundError('Missing PyInstaller _internal directory')
    for folder in ('ffmpeg', 'licenses'):
        if (bundle / folder).exists():
            raise FileExistsError(f'Use a fresh build folder without {folder}/')

    # Stage only named inputs. Existing installations also contain user settings.
    with tempfile.TemporaryDirectory(dir=bundle) as work:
        root = Path(work)
        binaries, licenses = root / 'ffmpeg' / 'bin', root / 'licenses'
        binaries.mkdir(parents=True)
        licenses.mkdir()
        for path in notices:
            shutil.copyfile(path, licenses / path.name)
        package_notices(licenses)
        for path in inputs:
            binary = binaries / path.name
            shutil.copyfile(path, binary)
            (licenses / f'{path.name}-license.txt').write_bytes(ffmpeg_notice(binary))
        (root / 'ffmpeg').rename(bundle / 'ffmpeg')
        licenses.rename(bundle / 'licenses')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path, help='Fresh PyInstaller BatchOverlayTool folder')
    parser.add_argument('support', type=Path, help='Trusted folder with ffmpeg/bin and licenses')
    args = parser.parse_args()
    prepare_bundle(args.bundle, args.support)
