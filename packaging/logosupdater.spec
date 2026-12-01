# PyInstaller spec: one-file LogosUpdater executable.
#   pip install pyinstaller && pyinstaller --noconfirm --clean packaging/logosupdater.spec
# Result: dist/LogosUpdater(.exe). User data (config.yaml, work/, inputs/, ...) is created
# next to the executable (config.app_dir()); web/ and lang/ are read from the bundle.
import os
import re
import sys

ROOT = os.path.abspath(os.path.join(SPECPATH, '..'))

a = Analysis(
    [os.path.join(ROOT, 'view_stations.py')],
    pathex=[ROOT],
    datas=[(os.path.join(ROOT, 'web'), 'web'), (os.path.join(ROOT, 'lang'), 'lang'),
           (os.path.join(ROOT, 'LICENSE'), '.')]
          # written by packaging/third_party_notices.py (release.yml) before the build
          + ([(os.path.join(ROOT, 'THIRD_PARTY_NOTICES.txt'), '.')]
             if os.path.isfile(os.path.join(ROOT, 'THIRD_PARTY_NOTICES.txt')) else []),
    # data-source plugins are discovered at runtime (pkgutil), so list them explicitly
    # (collect_submodules would import from an isolated process without ROOT on sys.path)
    hiddenimports=['sources.' + f[:-3] for f in sorted(os.listdir(os.path.join(ROOT, 'sources')))
                   if f.endswith('.py') and f != '__init__.py'],
    excludes=['tkinter', 'easyocr', 'torch', 'numpy'],
)
pyz = PYZ(a.pure)


def _windows_version_file():
    """Windows file properties (Details tab): product name, description and the version from
    version.py, instead of an empty resource. Written into the build dir; None elsewhere."""
    if sys.platform != 'win32':
        return None
    from PyInstaller.utils.win32 import versioninfo as vi
    ver = {}
    with open(os.path.join(ROOT, 'version.py'), encoding='utf-8') as f:
        exec(f.read(), ver)
    nums = tuple((int(x) for x in re.findall(r'\d+', ver['VERSION'])[:4]))
    nums = nums + (0,) * (4 - len(nums))
    strings = [vi.StringStruct(k, v) for k, v in (
        ('ProductName', 'LogosUpdater'),
        ('FileDescription', 'LogosUpdater - station logos for Ford SYNC 3'),
        ('FileVersion', ver['VERSION']), ('ProductVersion', ver['VERSION']),
        ('OriginalFilename', 'LogosUpdater.exe'), ('InternalName', 'LogosUpdater'),
        ('LegalCopyright', 'MIT licence, see LICENSE'),
        ('Comments', 'https://github.com/trololooolooolo/logosUpdater'))]
    info = vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=nums, prodvers=nums),
        kids=[vi.StringFileInfo([vi.StringTable('040904B0', strings)]),
              vi.VarFileInfo([vi.VarStruct('Translation', [0x0409, 1200])])])
    path = os.path.join(workpath, 'version_info.txt')
    os.makedirs(workpath, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(str(info))
    return path


exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name='LogosUpdater',
    console=True,          # the console window shows the URL and the log; closing it stops the app
    upx=False,
    version=_windows_version_file(),
)
