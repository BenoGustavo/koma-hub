from __future__ import annotations

import argparse
import json
from pathlib import Path

import uvicorn

from komahub import __version__
from komahub.config import Settings
from komahub.services.opds_server import detect_lan_ip


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="KomaHub - Biblioteca, Estúdio E-Ink, OPDS & KOReader Sync")
    parser.add_argument("--host", default=None, help="Endereço de bind (padrão: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=None, help="Porta HTTP (padrão: 8765)")
    parser.add_argument("--reload", action="store_true", help="Ativa auto-reload para desenvolvimento")

    subparsers = parser.add_subparsers(dest="command")
    bubbles_parser = subparsers.add_parser("bubbles", help="Comandos de detecção de balões (KomaBubbles)")
    bubbles_sub = bubbles_parser.add_subparsers(dest="bubbles_command", required=True)

    bubbles_sub.add_parser("status", help="Exibe disponibilidade de GPU, pacotes e modelos locais")
    bubbles_sub.add_parser("download-models", help="Baixa os modelos RT-DETR-v2 e YOLO de quadros")

    scan_parser = bubbles_sub.add_parser("scan", help="Escaneia um arquivo CBZ ou pasta de CBZs")
    scan_parser.add_argument("path", help="Caminho de um arquivo .cbz ou pasta contendo .cbz")
    scan_parser.add_argument("--direction", choices=("rtl", "ltr"), default="rtl", help="Ordem de leitura")
    scan_parser.add_argument("--conf", type=float, default=0.35, help="Limiar de confiança da detecção")
    scan_parser.add_argument(
        "--include-free-text",
        action="store_true",
        help="Inclui caixas de texto fora de balão (text_free)",
    )
    scan_parser.add_argument(
        "--mode",
        choices=("missing_only", "rescan_unedited", "force"),
        default=None,
        help="Modo de re-scan (padrão: missing_only para pastas, rescan_unedited para arquivo único)",
    )

    install_parser = bubbles_sub.add_parser(
        "install-plugin",
        help="Instala o plugin komabubbles.koplugin na pasta de plugins do KOReader",
    )
    install_parser.add_argument("target_dir", help="Pasta de destino (ex.: F:\\koreader\\plugins)")
    return parser


def _run_bubbles_cli(args: argparse.Namespace, cfg: Settings) -> None:
    from komahub.services.bubbles import (  # noqa: PLC0415
        download_bubble_models,
        get_bubble_ai_status,
        get_default_backend,
        scan_cbz_path,
    )

    cmd = args.bubbles_command
    if cmd == "status":
        print(json.dumps(get_bubble_ai_status(cfg), indent=2, ensure_ascii=False))
        return

    if cmd == "download-models":
        res = download_bubble_models(cfg, progress_cb=lambda cur, tot, msg: print(f"[{cur}/{tot}] {msg}"))
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return

    if cmd == "scan":
        backend = get_default_backend(cfg)
        res = scan_cbz_path(
            Path(args.path),
            backend=backend,
            direction=args.direction,
            conf_threshold=args.conf,
            include_free_text=args.include_free_text,
            scan_mode=args.mode,
            progress_cb=lambda cur, tot, msg: print(f"[{cur}/{tot}] {msg}"),
        )
        summary = {k: v for k, v in res.items() if k != "results"}
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return

    if cmd == "install-plugin":
        from komahub.api.routes_bubbles import (  # noqa: PLC0415
            _is_unc,
            install_koreader_plugin,
            resolve_plugin_source_dir,
        )

        raw = (args.target_dir or "").strip()
        if not raw or _is_unc(args.target_dir):
            raise SystemExit("Caminho de destino inválido ou UNC não permitido.")
        dest = Path(raw).expanduser().resolve()
        has_plugins_basename = dest.name.lower() == "plugins"
        has_koreader_part = any(part.lower() == "koreader" for part in dest.parts)
        if not (has_plugins_basename or has_koreader_part):
            raise SystemExit("O destino deve ser uma pasta 'plugins' ou estar dentro de uma pasta 'koreader'.")
        src_dir = resolve_plugin_source_dir(cfg)
        print(json.dumps(install_koreader_plugin(src_dir, dest), indent=2, ensure_ascii=False))
        return

    raise SystemExit(f"Subcomando desconhecido: {cmd}")


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    cfg = Settings()

    if args.command == "bubbles":
        _run_bubbles_cli(args, cfg)
        return

    host = args.host or cfg.host
    port = args.port or cfg.port
    lan_ip = detect_lan_ip()

    print("=" * 64)
    print(f"  KomaHub v{__version__} iniciado!")
    print(f"  Interface Web (Local):    http://127.0.0.1:{port}")
    print(f"  Interface Web (Rede):     http://{lan_ip}:{port}")
    print(f"  Catálogo OPDS KOReader:   http://{lan_ip}:{port}/opds")
    print(f"  Sync KOReader (kosync):   http://{lan_ip}:{port}/kosync")
    print(f"  Watch Folder (Auto-imp.): {cfg.watch_dir}")
    print(f"  Pasta de Plugins:         {cfg.plugins_dir}")
    print("=" * 64)

    uvicorn.run(
        "komahub.main:app",
        host=host,
        port=port,
        reload=args.reload,
    )


if __name__ == "__main__":
    main()
