"""Build the macOS release: Core Audio Tap Swift helper, PyInstaller core, Tauri .app/.dmg.

Mirrors ``scripts/build_windows.py`` for macOS Apple Silicon (arm64) and Intel (x86_64):
1. Compiles ``packaging/macos/livetrans-audio-tap.swift`` via ``swiftc`` (macOS 14.2+
   Core Audio Process Tap helper; skipped cleanly if ``swiftc`` is unavailable).
2. Freezes ``livetrans-core`` via ``packaging/livetrans-macos.spec`` and validates the
   payload statically with ``scripts/check_macos_package.py``.
3. Stages ``livetrans-core`` under ``desktop/src-tauri/resources/`` and runs
   ``tauri build`` to produce the ``.app`` bundle and optional ``.dmg`` installer.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata as metadata
import json
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

import tomllib

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "desktop"
SRC_TAURI = DESKTOP / "src-tauri"
RESOURCE_STAGE = SRC_TAURI / "resources"
TAURI_CLI = DESKTOP / "node_modules" / "@tauri-apps" / "cli" / "tauri.js"
SWIFT_TAP_SRC = ROOT / "packaging" / "macos" / "livetrans-audio-tap.swift"
SWIFT_TAP_BIN = ROOT / "packaging" / "macos" / "bin" / "livetrans-audio-tap"


def run(*args, cwd=ROOT):
    subprocess.run([str(arg) for arg in args], cwd=cwd, check=True)


def app_version() -> str:
    version = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise SystemExit("macOS releases require a numeric X.Y.Z project version")
    return version


def mac_arch() -> str:
    machine = platform.machine().lower()
    if machine in ("arm64", "aarch64"):
        return "arm64"
    return "x64"


def build_audio_tap_helper() -> Path | None:
    """Compile the macOS 14.2+ Core Audio Process Tap helper when ``swiftc`` is available."""
    swiftc = shutil.which("swiftc")
    if not swiftc or not SWIFT_TAP_SRC.is_file():
        print("swiftc 不可用，跳过 livetrans-audio-tap 原生编译（运行时自动回退 ScreenCaptureKit）")
        return None
    SWIFT_TAP_BIN.parent.mkdir(parents=True, exist_ok=True)
    run(
        swiftc,
        "-O",
        "-parse-as-library",
        SWIFT_TAP_SRC,
        "-framework",
        "CoreAudio",
        "-framework",
        "AudioToolbox",
        "-framework",
        "Foundation",
        "-framework",
        "AppKit",
        "-o",
        SWIFT_TAP_BIN,
    )
    print(f"已编译 Core Audio Tap 辅助程序: {SWIFT_TAP_BIN}")
    return SWIFT_TAP_BIN


def prepare_metadata(version: str) -> Path:
    generated = ROOT / "build" / "release-metadata"
    if generated.exists():
        shutil.rmtree(generated)
    generated.mkdir(parents=True, exist_ok=True)
    versions = {}
    licenses = generated / "licenses"
    shutil.copytree(ROOT / "packaging" / "licenses", licenses / "upstream", dirs_exist_ok=True)
    shutil.copyfile(ROOT / "THIRD_PARTY_NOTICES.md", licenses / "THIRD_PARTY_NOTICES.md")
    for dist in metadata.distributions():
        name = dist.metadata["Name"]
        versions[name] = dist.version
        for file in dist.files or ():
            if (
                any(
                    part.lower().startswith(("license", "copying", "notice"))
                    for part in file.parts
                )
                and Path(dist.locate_file(file)).is_file()
            ):
                target = licenses / name / str(file).replace("../", "")
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(dist.locate_file(file), target)
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT).decode().strip()
    profile = f"macos-{mac_arch()}"
    (generated / "build-info.json").write_text(
        json.dumps(
            {
                "version": version,
                "commit": revision,
                "profile": profile,
                "dirty": bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT)),
                "python": platform.python_version(),
                "packages": dict(sorted(versions.items())),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return generated


def freeze_core() -> Path:
    run(
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--distpath",
        ROOT / "build" / "frozen",
        "--workpath",
        ROOT / "build" / "pyinstaller",
        ROOT / "packaging" / "livetrans-macos.spec",
    )
    frozen = ROOT / "build" / "frozen"
    run(sys.executable, ROOT / "scripts" / "check_macos_package.py", frozen)
    return frozen / "livetrans-core"


def stage_core_resource(core_dir: Path) -> Path:
    target = RESOURCE_STAGE / "livetrans-core"
    target.mkdir(parents=True, exist_ok=True)
    for child in target.iterdir():
        if child.name == ".gitkeep":
            continue
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
    shutil.copytree(core_dir, target, dirs_exist_ok=True)
    return target


def build_shell(skip_dmg: bool) -> list[Path]:
    if not TAURI_CLI.is_file():
        raise SystemExit("desktop/node_modules 缺失，先在 desktop/ 运行 npm ci")
    node = shutil.which("node")
    if not node:
        raise SystemExit("找不到 node，请先安装 Node.js")
    bundles = ["--bundles", "app"] if skip_dmg else ["--bundles", "app,dmg"]
    run(node, TAURI_CLI, "build", *bundles, cwd=DESKTOP)
    bundle_root = SRC_TAURI / "target" / "release" / "bundle"
    outputs: list[Path] = []
    for folder, pat in (("dmg", "*.dmg"), ("macos", "*.app")):
        d = bundle_root / folder
        if d.is_dir():
            outputs.extend(sorted(d.glob(pat)))
    if not outputs:
        raise SystemExit(f"Tauri 未产出 macOS .app / .dmg：{bundle_root}")
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--core-only", action="store_true", help="仅构建并校验冻结 Python 核心")
    parser.add_argument("--skip-dmg", action="store_true", help="仅产出 .app，跳过 .dmg 打包")
    args = parser.parse_args()
    if sys.platform != "darwin":
        raise SystemExit("Run this build on macOS")
    version = app_version()
    generated = prepare_metadata(version)
    build_audio_tap_helper()
    core_dir = freeze_core()
    if args.core_only:
        print(f"macOS frozen core ready: {core_dir}")
        return

    artifacts = ROOT / "dist" / "macos"
    if artifacts.exists() and any(artifacts.iterdir()):
        raise SystemExit("dist/macos is not empty; move the previous release before rebuilding")
    artifacts.mkdir(parents=True, exist_ok=True)

    stage_core_resource(core_dir)
    bundle_outputs = build_shell(args.skip_dmg)
    stem = f"LiveTrans-{version}-macos-{mac_arch()}"
    for item in bundle_outputs:
        if item.suffix == ".dmg":
            shutil.copyfile(item, artifacts / f"{stem}.dmg")
        elif item.suffix == ".app" and item.is_dir():
            shutil.make_archive(str(artifacts / f"{stem}-app"), "zip", item.parent, item.name)
    shutil.copyfile(generated / "build-info.json", artifacts / "build-info.json")
    shutil.make_archive(str(artifacts / "third-party-licenses"), "zip", generated, "licenses")
    checksums = []
    for file in sorted(artifacts.iterdir()):
        with file.open("rb") as stream:
            checksums.append(f"{hashlib.file_digest(stream, 'sha256').hexdigest()}  {file.name}")
    (artifacts / "SHA256SUMS.txt").write_text("\n".join(checksums) + "\n", encoding="utf-8")
    print(f"macOS release artifacts: {artifacts}")


if __name__ == "__main__":
    main()
