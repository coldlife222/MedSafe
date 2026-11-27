# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[('data', 'data'), ('web', 'web')],
    hiddenimports=[
        'ui.app',
        'core.data_loader', 'core.engine', 'core.models', 'core.report',
        'core.schema',                       # 字段校验与规范化
        'store',                             # 知识库写穿（JSON + SQLite + 热重载）
        'db',                                # 曾被遗漏：冻结后 /api/stats 会静默降级为「数据库不可用」
        'web.serve', 'web.api',              # REST 层由 serve 动态 import，必须显式声明
        'tkinter', '_tkinter',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='MedSafe',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
