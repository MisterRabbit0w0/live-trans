# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, copy_metadata

root = Path(SPECPATH).parent
generated = root / "build" / "release-metadata"
datas = collect_data_files("livetrans")
datas += [(str(root / "LICENSE"), "."), (str(root / "THIRD_PARTY_NOTICES.md"), ".")]
datas += [(str(generated / "licenses"), "licenses")]
datas += [(str(generated / "build-info.json"), ".")]
# Plain worker sources let an external Python runtime run the standalone STT worker.
datas += [(str(root / "livetrans" / "__init__.py"), "runtime-src/livetrans")]
datas += [(str(root / "livetrans" / "worker" / name), "runtime-src/livetrans/worker")
          for name in ("__init__.py", "__main__.py", "accel.py", "protocol.py", "server.py",
                       "engine.py", "sensevoice.py", "streaming_onnx.py",
                       "zipformer.py", "parakeet.py", "models.py")]
stt_src = root / "packages" / "livetrans-stt" / "src" / "livetrans_stt"
datas += [
    (str(path), str(Path("runtime-src/livetrans_stt") / path.relative_to(stt_src).parent))
    for path in sorted(stt_src.rglob("*.py"))
]
for distribution in ("faster-whisper", "ctranslate2", "huggingface-hub", "tokenizers"):
    datas += copy_metadata(distribution)

analysis = Analysis(
    [str(root / "packaging" / "entrypoint.py")],
    pathex=[
        str(root),
        str(root / "packages" / "livetrans-stt" / "src"),
        str(root / "packages" / "livetrans-mt" / "src"),
    ],
    binaries=collect_dynamic_libs("ctranslate2"),
    datas=datas,
    hiddenimports=[
        "livetrans_stt",
        "livetrans_stt.accel",
        "livetrans_stt.models",
        "livetrans_stt.engines",
        "livetrans_stt.engines.sensevoice",
        "livetrans_stt.engines.streaming_onnx",
        "livetrans_stt.engines.zipformer",
        "livetrans_stt.engines.parakeet",
        "livetrans_stt.engines.cloud",
        "livetrans_stt.worker.server",
        "livetrans_mt",
        "livetrans_mt.local_ct2",
        "livetrans_mt.openai_compat",
        "livetrans_mt.models",
        "livetrans_mt.draft",
        "livetrans.worker.accel",
        "livetrans.worker.server",
        "livetrans.worker.engine",
        "livetrans.worker.sensevoice",
        "livetrans.worker.streaming_onnx",
        "livetrans.worker.zipformer",
        "livetrans.worker.parakeet",
        "livetrans.translate.local_ct2",
        "livetrans.audio.windows.loopback",
        "livetrans.audio.windows.process_loopback",
    ],
    hookspath=[],
    # CPU distribution without legacy UI frameworks.
    excludes=["torch", "tensorflow", "matplotlib", "IPython", "PyQt5", "PyQt6",
              "PySide2", "PySide6", "nvidia", "livetrans.audio.linux", "livetrans.audio.macos"],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(analysis.pure)
options = dict(
    debug=False,
    strip=False,
    upx=False,
    # 控制台子系统保留：壳与 worker 启动时用 CREATE_NO_WINDOW 隐藏窗口，
    # 而 windowed 冻结程序可能让 stdin/stdout 成为空流导致协议立即 EOF。
    console=True,
    icon=str(generated / "livetrans.ico"),
    version=str(generated / "version.txt"),
    contents_directory="_internal",
)
core = EXE(pyz, analysis.scripts, [], exclude_binaries=True, name="livetrans-core",
           **options)
COLLECT(core, analysis.binaries, analysis.datas, strip=False, upx=False,
        name="livetrans-core")
