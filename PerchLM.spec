# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

# 报告/PPT 文件生成：python-docx / python-pptx 的默认模板是包内数据文件，
# 没有内置 PyInstaller hook，必须显式收集，否则打包后的 exe 生成文件时会报找不到模板。
hiddenimports = (
    collect_submodules('perchlm')
    + collect_submodules('extensions')
    + collect_submodules('pypdf')
    + collect_submodules('docx')
    + collect_submodules('pptx')
    + collect_submodules('lxml')
    + ['mcp_server']
)
doc_datas = collect_data_files('docx') + collect_data_files('pptx')

a = Analysis(
    ['run.py'],
    pathex=['.'],
    binaries=[],
datas=[('vendor', 'vendor'), ('plugins_examples', 'plugins_examples'), ('docs', 'docs'), ('licenses', 'licenses'), ('assets', 'assets'), ('PerchLM.ico', '.')] + doc_datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'PySide6.QtWebEngineWidgets',
        'PySide6.QtWebEngineCore',
        'PySide6.QtWebEngineQuick',
        'PySide6.QtQuick',
        'PySide6.QtQuick3D',
        'PySide6.QtQml',
        'PySide6.Qt3DCore',
        'PySide6.Qt3DRender',
        'PySide6.QtMultimedia',
        'PySide6.QtMultimediaWidgets',
        'PySide6.QtCharts',
        'PySide6.QtDataVisualization',
        'PySide6.QtPdf',
        'PySide6.QtPdfWidgets',
    ],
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
    name='PerchLM',
    icon='PerchLM.ico',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    # 窗口子系统：双击启动桌面界面时完全不创建控制台窗口，避免黑框闪现。
    # MCP 客户端通过 stdin/stdout 管道启动时，窗口 EXE 仍能拿到管道流，
    # 因此同一个 exe 的 `--mcp-server` 模式仍可正常提供 stdio MCP 服务。
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
