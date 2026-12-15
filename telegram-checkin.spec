from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files

root = Path(SPECPATH)
a = Analysis(
    [str(root/'app.py')], pathex=[str(root)],
    datas=[(str(root/'gui.html'), '.'), (str(root/'mobile.html'), '.'), (str(root/'VERSION'), '.'), (str(root/'static'), 'static'), (str(root/'auth'/'revocation.json'), 'auth'), *collect_data_files('certifi')],
    hiddenimports=['playwright.__main__', 'tzdata', 'certifi'],
    excludes=['tests', 'tkinter'], noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='telegram-checkin',
          console=True, debug=False, strip=False, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='telegram-checkin')
