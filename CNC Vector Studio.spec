# -*- mode: python ; coding: utf-8 -*-

import sys
from PyInstaller.utils.hooks import collect_dynamic_libs

a = Analysis(
    ['src/cnc_vector_studio/app.py'],
    pathex=['src'],
    binaries=collect_dynamic_libs('onnxruntime'),
    datas=[
        ('THIRD_PARTY_NOTICES.md', '.'),
        ('src/cnc_vector_studio/assets/clipart_library', 'cnc_vector_studio/assets/clipart_library'),
    ],
    hiddenimports=[
        'onnxruntime',
        'cnc_vector_studio.relief',
        'cnc_vector_studio.relief.models',
        'cnc_vector_studio.relief.engine',
        'cnc_vector_studio.relief.stl_mesher',
        'cnc_vector_studio.relief.mesh_audit',
        'cnc_vector_studio.relief.setup_sheet',
        'cnc_vector_studio.relief.review_tools',
        'cnc_vector_studio.relief.import_relief',
        'cnc_vector_studio.relief.photo_to_depth',
        'cnc_vector_studio.relief.pro_depth_studio',
        'cnc_vector_studio.relief.guided_parts',
        'cnc_vector_studio.relief.semantic_relief',
        'cnc_vector_studio.cam.relief_cam',
        'cnc_vector_studio.cam.pipeline_state',
        'cnc_vector_studio.geometry.auto_cleanup',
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
    [],
    exclude_binaries=True,
    name='CNC Vector Studio',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='CNC Vector Studio',
)
if sys.platform == 'darwin':
    app = BUNDLE(
        coll,
        name='CNC Vector Studio.app',
        icon=None,
        bundle_identifier='com.cncvectorstudio.app',
        info_plist={
            'CFBundleName': 'CNC Vector Studio',
            'CFBundleDisplayName': 'CNC Vector Studio',
            'CFBundleIdentifier': 'com.cncvectorstudio.app',
            'CFBundleVersion': '1.9.0',
            'CFBundleShortVersionString': '1.9.0',
            'NSHighResolutionCapable': True,
        },
    )
