"""Standalone CLI for ``livetrans-mt``."""
from __future__ import annotations

import argparse
import json
import sys

from . import LocalCT2Translator, OpenAICompatTranslator, models


def _cmd_models(args: argparse.Namespace) -> int:
    root = models.translate_models_dir()
    items = models.installed_models(root)
    rec = models.recommended_model()
    payload = {
        "dir": str(root),
        "recommended": rec,
        "installed": [
            {"name": item["name"], "size_mb": round(item["size"] / (1024 * 1024), 1)}
            for item in items
        ],
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    print(f"Models dir : {payload['dir']}")
    print(f"Recommended: {payload['recommended']}")
    print("Installed  :")
    for item in payload["installed"]:
        print(f"  - {item['name']:36s} {item['size_mb']:6.1f} MB")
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

    path = models.download_local_model(args.model, progress=on_progress)
    print(str(path))
    return 0


def _cmd_delete(args: argparse.Namespace) -> int:
    models.delete_local_model(args.model)
    print(f"Deleted {args.model}")
    return 0


def _cmd_translate(args: argparse.Namespace) -> int:
    text = args.text
    if text == "-":
        text = sys.stdin.read().strip()
    if not text:
        print("Empty input text", file=sys.stderr)
        return 2
    if args.backend == "openai":
        tr = OpenAICompatTranslator(
            args.base_url,
            args.api_key,
            args.model,
            args.to,
            style=args.style,
            glossary=args.glossary,
        )
    else:
        tr = LocalCT2Translator(
            model=args.model,
            target_language=args.to,
            device=args.device,
            style=args.style,
            glossary=args.glossary,
        )
    try:
        out = tr.translate(text, source_language=args.src)
    finally:
        tr.close()
    if args.json:
        print(
            json.dumps(
                {
                    "backend": args.backend,
                    "source": text,
                    "source_language": args.src,
                    "target_language": args.to,
                    "translation": out,
                },
                ensure_ascii=False,
            )
        )
    else:
        print(out)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="livetrans-mt",
        description="Standalone LiveTrans spoken machine translation CLI.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_models = sub.add_parser("models", help="List installed and recommended local MT models.")
    p_models.add_argument("--json", action="store_true", help="Emit JSON output")
    p_models.set_defaults(func=_cmd_models)

    p_dl = sub.add_parser("download", help="Download a local CTranslate2 translation model.")
    p_dl.add_argument("model", help="Catalog model name or Hugging Face repo")
    p_dl.set_defaults(func=_cmd_download)

    p_del = sub.add_parser("delete", help="Delete an installed local translation model.")
    p_del.add_argument("model", help="Installed model name")
    p_del.set_defaults(func=_cmd_delete)

    p_tr = sub.add_parser(
        "translate", help="Translate text via local CT2 or OpenAI-compatible API."
    )
    p_tr.add_argument("text", help="Source text (pass '-' to read from stdin)")
    p_tr.add_argument("--to", default="中文", help="Target language (default: 中文)")
    p_tr.add_argument("--from", dest="src", default="", help="Source language ISO code")
    p_tr.add_argument("--backend", choices=("local", "openai"), default="local")
    p_tr.add_argument("--model", default="auto", help="Model name or directory path")
    p_tr.add_argument("--device", default="auto", help="Device for local CT2 (auto, cpu, cuda)")
    p_tr.add_argument("--style", choices=("live", "meeting", "literal"), default="live")
    p_tr.add_argument("--glossary", default="", help="Newline-separated glossary entries")
    p_tr.add_argument("--base-url", default="http://127.0.0.1:11434/v1")
    p_tr.add_argument("--api-key", default="")
    p_tr.add_argument("--json", action="store_true", help="Emit JSON output")
    p_tr.set_defaults(func=_cmd_translate)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
