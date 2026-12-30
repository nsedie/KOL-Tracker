# -*- mode: python ; coding: utf-8 -*-
import os
from pathlib import Path
from importlib.util import find_spec

project_root = os.path.dirname(os.path.abspath(SPEC))
root = Path(project_root)
driver = Path(find_spec('patchright').origin).parent / 'driver'
ctk = Path(find_spec('customtkinter').origin).parent
for required in (driver / 'node.exe', driver / 'package' / 'cli.js', ctk / 'assets' / 'themes' / 'blue.json'):
    if not required.is_file():
        raise FileNotFoundError(required)

a = Analysis(
    [os.path.join(project_root, 'app.py')],
    pathex=[project_root],
    binaries=[],
    datas=[
        # Allowlist only. Never ship the developer's settings or browser profile.
        (str(root / 'installer' / 'team-defaults.json'), 'installer'),
        (str(root / 'assets' / 'icon.ico'), 'assets'),
        (str(root / 'assets' / 'locobuzz_icon.png'), 'assets'),
        (str(ctk / 'assets'), 'customtkinter/assets'),
        (str(driver / 'node.exe'), 'patchright/driver'),
        (str(driver / 'LICENSE'), 'patchright/driver'),
        (str(driver / 'package'), 'patchright/driver/package'),
    ],
    hiddenimports=[
        'customtkinter',
        'CTkTable',
        'PIL',
        'ui_theme',
        'ui_dialogs',
        'brand_rules',
        'brand_manager',
        'keyword_file',
        'reporting',
        'scan_report',
        'instagram_api',
        'facebook_scraper',
        'social_urls',
        'requests',
        'pandas',
        'openpyxl',
        'xlrd',
        'patchright',
        'patchright.sync_api',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='KOL Tracker',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,  # windowed mode
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(project_root, 'assets', 'icon.ico'),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='KOL Tracker',
)
