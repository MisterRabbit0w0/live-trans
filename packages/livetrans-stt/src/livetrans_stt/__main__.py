"""Standalone CLI for ``livetrans-stt``."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import load_engine, models, transcribe_wav


def _cmd_models(args: argparse.Namespace) -> int:
    info = models.listing(
        cuda=not args.cpu,
        language=None if args.lang == "auto" else args.lang,
        device="cpu" if args.cpu else args.device,
    )
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    print(f"Models dir : {info['dir']}")
    print(f"Device     : {info['device']}")
    print(f"Recommended: {info['recommended']}")
    print(f"Auto pick  : {info['auto'] or '(none installed)'}")
    print("Installed  :")
    for item in info["installed"]:
        size_mb = item["size"] / (1024 * 1024)
        print(f"  - {item['name']:26s} {size_mb:6.1f} MB")
    return 0


def _cmd_download(args: argparse.Namespace) -> int:
    last_pct = -1

    def on_progress(done: int, total: int) -> None:
        nonlocal last_pct
        if total > 0:
            pct = int(done * 100 / total)
            if pct >= last_pct + 10 or pct == 100:
                last_pct = pct
                print(
                    f"  {pct:3d}% ({done / (1024 * 1024):.1f} / {total / (1024 * 1024):.1f} MB)",
                    file=sys.stderr,
                )

    path = models.download(args.model, progress=on_progress)
    print(str(path))
    return 0


def _cmd_delete(args: argparse.Namespace) -> int:
    models.delete(args.model)
    print(f"Deleted {args.model}")
    return 0


def _cmd_transcribe(args: argparse.Namespace) -> int:
    wav_path = Path(args.wav)
    if not wav_path.is_file():
        print(f"File not found: {wav_path}", file=sys.stderr)
        return 2
    lang = None if args.lang == "auto" else args.lang
    engine = load_engine(
        model=args.model,
        device="cpu" if args.cpu else args.device,
        cuda=not args.cpu,
        language=lang,
        hotwords=args.hotwords,
    )
    result = transcribe_wav(engine, wav_path, language=lang)
    if args.json:
        print(
            json.dumps(
                {
                    "model": engine.model_name,
                    "device": engine.device,
                    "language": result.language,
                    "text": result.text,
                },
                ensure_ascii=False,
            )
        )
    else:
        print(result.text)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="livetrans-stt",
        description="Standalone LiveTrans speech-to-text CLI.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_models = sub.add_parser("models", help="List installed and recommended STT models.")
    p_models.add_argument(
        "--lang", default="auto", help="Source language (auto, zh, en, ja, ko...)"
    )
    p_models.add_argument("--device", default="auto", help="Target device (auto, cpu, cuda, mps)")
    p_models.add_argument("--cpu", action="store_true", help="Force CPU mode without GPU probe")
    p_models.add_argument("--json", action="store_true", help="Emit JSON output")
    p_models.set_defaults(func=_cmd_models)

    p_dl = sub.add_parser("download", help="Download a model into the local runtime directory.")
    p_dl.add_argument("model", help="Model name (e.g. parakeet-ja-dialogue, sensevoice-small)")
    p_dl.set_defaults(func=_cmd_download)

    p_del = sub.add_parser("delete", help="Delete an installed STT model.")
    p_del.add_argument("model", help="Installed model name")
    p_del.set_defaults(func=_cmd_delete)

    p_tr = sub.add_parser("transcribe", help="Transcribe a WAV file.")
    p_tr.add_argument("wav", help="Path to WAV audio file")
    p_tr.add_argument("--model", default="auto", help="Model name or directory path")
    p_tr.add_argument("--lang", default="auto", help="Language code or auto")
    p_tr.add_argument("--device", default="auto", help="Device (auto, cpu, cuda, mps)")
    p_tr.add_argument("--cpu", action="store_true", help="Force CPU execution")
    p_tr.add_argument("--hotwords", default="", help="Comma-separated hotwords / replacement rules")
    p_tr.add_argument("--json", action="store_true", help="Emit JSON result")
    p_tr.set_defaults(func=_cmd_transcribe)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
