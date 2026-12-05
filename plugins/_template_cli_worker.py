"""
Worker de exemplo para o protocolo CLI / JSON-RPC do KomaHub (`*.plugin.json`).

Este mesmo contrato JSON via stdin -> stdout pode ser implementado em qualquer linguagem
(Node.js, Go, Rust, Python, Shell, etc.):
  Entrada (stdin):  {"action": "search" | "list_chapters" | "fetch_chapter", "config": {...}, ...}
  Saída   (stdout): {"items": [...]} | {"chapters": [...]} | {"pages": [...]} | {"archive_url": "..."}
"""

from __future__ import annotations

import json
import sys


def main() -> None:
    req = json.loads(sys.stdin.read() or "{}")
    action = req.get("action")

    if action == "search":
        resp = {
            "items": [
                {
                    "work_id": "demo-work",
                    "title": f"Exemplo CLI ({req.get('query') or 'todos'})",
                    "author": "CLI Worker",
                    "description": "Retornado via processo isolado JSON-RPC.",
                }
            ]
        }
    elif action == "list_chapters":
        resp = {
            "chapters": [
                {"chapter_id": "ch-1", "number": "1", "title": "Capítulo Exemplo", "format_hint": "PNG"}
            ]
        }
    elif action == "fetch_chapter":
        resp = {"pages": []}
    else:
        resp = {"error": f"Ação desconhecida: {action}"}

    sys.stdout.write(json.dumps(resp, ensure_ascii=False))


if __name__ == "__main__":
    main()
