from __future__ import annotations

import argparse

import uvicorn

from komahub import __version__
from komahub.config import Settings
from komahub.services.opds_server import detect_lan_ip


def main() -> None:
    parser = argparse.ArgumentParser(description="KomaHub - Biblioteca, Estúdio E-Ink, OPDS & KOReader Sync")
    parser.add_argument("--host", default=None, help="Endereço de bind (padrão: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=None, help="Porta HTTP (padrão: 8765)")
    parser.add_argument("--reload", action="store_true", help="Ativa auto-reload para desenvolvimento")
    args = parser.parse_args()

    cfg = Settings()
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
