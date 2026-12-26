from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image

from komahub.db import Database
from komahub.services.bubbles_core import (
    path_lock,
    sync_chapter_bubbles_on_delete,
    sync_chapter_bubbles_on_reorder,
    sync_chapter_bubbles_on_rotate,
)
from komahub.services.imaging import (
    is_blank_page,
    is_color_page,
    list_sorted_images,
    normalize_image_mode,
)


def inspect_chapter_pages(db: Database, chapter_id: int) -> dict[str, Any]:
    """Return detailed per-page metadata (dimensions, blank/color/spread/webtoon flags) for the visual page editor."""
    chap = db.get_chapter(chapter_id)
    if not chap:
        raise ValueError(f"Capítulo {chapter_id} não encontrado.")

    folder = Path(chap["folder_path"])
    images = list_sorted_images(folder)
    pages: list[dict[str, Any]] = []

    for idx, img_path in enumerate(images):
        info: dict[str, Any] = {
            "index": idx,
            "name": img_path.name,
            "url": f"/api/chapters/{chapter_id}/pages/{idx}",
            "size_bytes": img_path.stat().st_size if img_path.exists() else 0,
            "width": 0,
            "height": 0,
            "is_blank": False,
            "is_color": False,
            "is_spread": False,
            "is_webtoon": False,
            "corrupt": False,
        }
        try:
            with Image.open(img_path) as raw:
                img = normalize_image_mode(raw)
                w, h = img.size
                info["width"] = w
                info["height"] = h
                info["is_spread"] = w > h * 1.15
                info["is_webtoon"] = h > w * 2.4
                info["is_blank"] = is_blank_page(img)
                info["is_color"] = is_color_page(img)
        except Exception:
            info["corrupt"] = True
        pages.append(info)

    return {
        "chapter_id": chapter_id,
        "series_id": int(chap["series_id"]),
        "number": chap["number"],
        "count": len(pages),
        "blank_count": sum(1 for p in pages if p["is_blank"]),
        "corrupt_count": sum(1 for p in pages if p["corrupt"]),
        "pages": pages,
    }


def _renumber_images(folder: Path, ordered_paths: list[Path]) -> tuple[int, int]:
    """Safely renumber a chapter's image files sequentially (0001.ext, 0002.ext, ...) via temp names."""
    temp_paths: list[tuple[Path, str]] = []
    for idx, src in enumerate(ordered_paths, start=1):
        ext = src.suffix.lower() or ".png"
        tmp = folder / f"__komahub_tmp_{idx:04d}{ext}"
        src.rename(tmp)
        temp_paths.append((tmp, ext))

    total_size = 0
    for idx, (tmp, ext) in enumerate(temp_paths, start=1):
        final = folder / f"{idx:04d}{ext}"
        tmp.rename(final)
        total_size += final.stat().st_size

    return len(temp_paths), total_size


def reorder_chapter_pages(db: Database, chapter_id: int, new_order: list[int]) -> dict[str, Any]:
    chap = db.get_chapter(chapter_id)
    if not chap:
        raise ValueError(f"Capítulo {chapter_id} não encontrado.")

    folder = Path(chap["folder_path"])
    with path_lock(folder / "bubbles.json"):
        images = list_sorted_images(folder)
        if len(new_order) != len(images) or sorted(new_order) != list(range(len(images))):
            raise ValueError(f"Ordem inválida: esperado permutação de 0..{len(images) - 1}.")

        ordered = [images[i] for i in new_order]
        page_count, size_bytes = _renumber_images(folder, ordered)
        sync_chapter_bubbles_on_reorder(folder, new_order)
    updated = db.update_chapter_stats(chapter_id, page_count, size_bytes)
    return {"chapter": updated, "page_count": page_count}


def delete_chapter_pages(db: Database, chapter_id: int, indices: list[int]) -> dict[str, Any]:
    chap = db.get_chapter(chapter_id)
    if not chap:
        raise ValueError(f"Capítulo {chapter_id} não encontrado.")

    folder = Path(chap["folder_path"])
    with path_lock(folder / "bubbles.json"):
        images = list_sorted_images(folder)
        to_remove = {i for i in indices if 0 <= i < len(images)}
        if not to_remove:
            raise ValueError("Nenhum índice de página válido selecionado para exclusão.")

        remaining = [p for i, p in enumerate(images) if i not in to_remove]
        if not remaining:
            raise ValueError("Não é possível excluir todas as páginas do capítulo (remova o capítulo inteiro em vez disso).")

        for i in to_remove:
            images[i].unlink(missing_ok=True)

        page_count, size_bytes = _renumber_images(folder, remaining)
        sync_chapter_bubbles_on_delete(folder, to_remove)
    updated = db.update_chapter_stats(chapter_id, page_count, size_bytes)
    return {"chapter": updated, "deleted_count": len(to_remove), "page_count": page_count}


def rotate_chapter_page(db: Database, chapter_id: int, page_index: int, degrees: int = 90) -> dict[str, Any]:
    chap = db.get_chapter(chapter_id)
    if not chap:
        raise ValueError(f"Capítulo {chapter_id} não encontrado.")

    folder = Path(chap["folder_path"])
    with path_lock(folder / "bubbles.json"):
        images = list_sorted_images(folder)
        if page_index < 0 or page_index >= len(images):
            raise ValueError("Índice de página fora do intervalo.")

        target = images[page_index]
        with Image.open(target) as raw:
            img = normalize_image_mode(raw)
            # Positive degrees = clockwise for intuitive UI behavior
            rotated = img.rotate(-degrees, expand=True)
            fmt = "PNG" if target.suffix.lower() == ".png" else ("WEBP" if target.suffix.lower() == ".webp" else "JPEG")
            save_kwargs = {"optimize": True} if fmt in ("PNG", "JPEG") else {"quality": 92}
            rotated.save(target, format=fmt, **save_kwargs)

        sync_chapter_bubbles_on_rotate(folder, page_index, degrees)
        size_bytes = sum(p.stat().st_size for p in images)
        total_pages = len(images)
    db.update_chapter_stats(chapter_id, total_pages, size_bytes)
    return {"rotated": True, "page_index": page_index, "width": rotated.width, "height": rotated.height}
