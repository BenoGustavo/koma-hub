from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Literal

_PICKER_LOCK = threading.Lock()

DEFAULT_MANGA_FILETYPES: list[tuple[str, str]] = [
    ("Mangás e Quadrinhos", "*.cbz *.cb7 *.cbr *.zip *.epub *.pdf"),
    ("Arquivos CBZ", "*.cbz"),
    ("Todos os arquivos", "*.*"),
]


class PickerBusyError(RuntimeError):
    """Raised when a native OS file/folder dialog is already open."""


class PickerUnavailableError(RuntimeError):
    """Raised when the host environment cannot open a GUI file/folder dialog."""


_HELPER_SCRIPT = r"""
import json, os, sys
cfg = json.loads(sys.argv[1])

if sys.platform == "win32":
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

try:
    import tkinter as tk
    from tkinter import filedialog
except Exception as exc:
    sys.stderr.write(f"tkinter unavailable: {exc}\n")
    sys.exit(2)

try:
    root = tk.Tk()
except Exception as exc:
    sys.stderr.write(f"display unavailable: {exc}\n")
    sys.exit(2)

try:
    root.withdraw()
    root.attributes("-topmost", True)
    root.update_idletasks()
    try:
        root.lift()
        root.focus_force()
    except Exception:
        pass

    kwargs = {"parent": root}
    if cfg.get("title"):
        kwargs["title"] = cfg["title"]
    if cfg.get("initialdir"):
        kwargs["initialdir"] = cfg["initialdir"]

    if cfg.get("mode") == "file":
        if cfg.get("filetypes"):
            kwargs["filetypes"] = [tuple(ft) for ft in cfg["filetypes"]]
        selected = filedialog.askopenfilename(**kwargs)
    else:
        kwargs["mustexist"] = True
        selected = filedialog.askdirectory(**kwargs)
finally:
    try:
        root.destroy()
    except Exception:
        pass

if selected:
    selected = os.path.normpath(selected)
else:
    selected = ""

sys.stdout.write(json.dumps({"path": selected}, ensure_ascii=False))
sys.stdout.flush()
"""


def _resolve_initial_dir(raw: str | None) -> str | None:
    if not raw or not raw.strip():
        return None
    try:
        p = Path(raw.strip()).expanduser()
        if p.is_dir():
            return str(p)
        if p.parent.is_dir():
            return str(p.parent)
    except OSError:
        return None
    return None


def pick_native_path(
    mode: Literal["directory", "file"] = "directory",
    *,
    title: str = "",
    initial_dir: str | None = None,
    file_types: list[tuple[str, str]] | None = None,
    timeout: int = 300,
) -> str | None:
    """
    Open the host OS native folder/file picker (Windows Explorer / macOS Finder / Linux portal)
    in an isolated short-lived Python subprocess so tkinter never conflicts with Uvicorn threads.
    Returns the selected normalized path string, or None if the user cancelled.
    """
    if not _PICKER_LOCK.acquire(blocking=False):
        raise PickerBusyError("Já existe uma janela de seleção aberta no computador.")

    try:
        payload = {
            "mode": mode,
            "title": title or ("Selecionar arquivo" if mode == "file" else "Selecionar pasta"),
            "initialdir": _resolve_initial_dir(initial_dir),
            "filetypes": file_types if file_types is not None else (DEFAULT_MANGA_FILETYPES if mode == "file" else None),
        }
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        try:
            proc = subprocess.run(
                [sys.executable, "-c", _HELPER_SCRIPT, json.dumps(payload, ensure_ascii=False)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                timeout=timeout,
                creationflags=creationflags,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return None
        except OSError as exc:
            raise PickerUnavailableError(f"Não foi possível abrir o seletor do sistema: {exc}") from exc

        if proc.returncode == 2:
            err = (proc.stderr or "").strip() or "Ambiente gráfico indisponível."
            raise PickerUnavailableError(err)
        if proc.returncode != 0:
            err = (proc.stderr or "").strip() or f"Seletor encerrado com código {proc.returncode}."
            raise PickerUnavailableError(err)

        raw_out = (proc.stdout or "").strip()
        if not raw_out:
            return None
        try:
            parsed = json.loads(raw_out)
        except json.JSONDecodeError as exc:
            raise PickerUnavailableError("Resposta inválida do seletor nativo.") from exc

        selected = str(parsed.get("path") or "").strip()
        return selected or None
    finally:
        _PICKER_LOCK.release()
