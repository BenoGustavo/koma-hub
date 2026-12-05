from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from PIL import Image

from komahub.db import Database
from komahub.models import HealthIssue, SeriesHealthOut
from komahub.services.imaging import list_sorted_images


def _canonical_chapter_num(num: str) -> str:
    raw = str(num).strip()
    try:
        fval = float(raw)
        if fval.is_integer():
            return str(int(fval))
        return f"{fval:g}"
    except ValueError:
        return raw.lower()


def inspect_series_health(db: Database, series_id: int) -> SeriesHealthOut:
    """Audit a series for missing chapters, duplicates, corrupt pages, low-res scans, spreads, and webtoon strips."""
    series = db.get_series(series_id)
    if not series:
        raise ValueError(f"Série {series_id} não encontrada.")

    chapters = db.list_chapters(series_id)
    issues: list[HealthIssue] = []

    # 1. Analyze chapter numbering sequence & duplicates (normalizing "04" == "4")
    raw_numbers = [_canonical_chapter_num(c["number"]) for c in chapters]
    counts = Counter(raw_numbers)
    duplicates = sorted([num for num, cnt in counts.items() if cnt > 1])

    int_numbers: set[int] = set()
    for num in raw_numbers:
        try:
            fval = float(num)
            if fval.is_integer() and fval >= 1:
                int_numbers.add(int(fval))
        except ValueError:
            continue

    missing_chapters: list[int] = []
    if len(int_numbers) >= 2:
        start = min(int_numbers)
        end = max(int_numbers)
        # Guard against absurd gaps (e.g., someone numbered a bonus chapter 999)
        if end - start <= 1500:
            missing_chapters = [n for n in range(start, end + 1) if n not in int_numbers]

    # 2. Audit image integrity, resolution, spreads, and tall webtoons
    corrupt_pages: list[dict[str, Any]] = []
    low_res_pages: list[dict[str, Any]] = []
    webtoon_pages = 0
    spread_pages = 0
    total_pages = 0
    total_size = 0

    for ch in chapters:
        folder = Path(ch["folder_path"])
        images = list_sorted_images(folder)
        if not images:
            issues.append(
                HealthIssue(
                    severity="error",
                    code="empty_chapter",
                    message=f"Cap. {ch['number']} não possui imagens na pasta.",
                    details={"chapter_id": ch["id"], "number": ch["number"]},
                )
            )
            continue

        for img_path in images:
            total_pages += 1
            try:
                fsize = img_path.stat().st_size
                total_size += fsize
                if fsize == 0:
                    raise ValueError("Arquivo vazio (0 bytes)")
                with Image.open(img_path) as img:
                    w, h = img.size
                    img.verify()
                if w < 450 or h < 450:
                    low_res_pages.append(
                        {
                            "chapter_id": ch["id"],
                            "chapter": ch["number"],
                            "file": img_path.name,
                            "width": w,
                            "height": h,
                        }
                    )
                if h > w * 2.4:
                    webtoon_pages += 1
                elif w > h * 1.15:
                    spread_pages += 1
            except Exception as exc:
                corrupt_pages.append(
                    {
                        "chapter_id": ch["id"],
                        "chapter": ch["number"],
                        "file": img_path.name,
                        "error": str(exc),
                    }
                )

    # 3. Synthesize actionable issues & health score
    score = 100

    if not chapters:
        score = 0
        issues.append(
            HealthIssue(
                severity="warning",
                code="no_chapters",
                message="Nenhum capítulo importado nesta série ainda.",
            )
        )

    if missing_chapters:
        penalty = min(35, len(missing_chapters) * 6)
        score -= penalty
        preview = ", ".join(str(n) for n in missing_chapters[:12])
        suffix = f" (+{len(missing_chapters) - 12})" if len(missing_chapters) > 12 else ""
        issues.append(
            HealthIssue(
                severity="warning",
                code="missing_chapters",
                message=f"Faltam {len(missing_chapters)} capítulo(s) na sequência: {preview}{suffix}.",
                details={"missing": missing_chapters},
            )
        )

    if duplicates:
        score -= min(20, len(duplicates) * 8)
        issues.append(
            HealthIssue(
                severity="warning",
                code="duplicate_chapters",
                message=f"Capítulos duplicados detectados: {', '.join(duplicates)}.",
                details={"duplicates": duplicates},
            )
        )

    if corrupt_pages:
        score -= min(40, len(corrupt_pages) * 15)
        issues.append(
            HealthIssue(
                severity="error",
                code="corrupt_pages",
                message=f"{len(corrupt_pages)} página(s) corrompida(s) ou ilegível(is) encontrada(s).",
                details={"pages": corrupt_pages[:20]},
            )
        )

    if low_res_pages:
        score -= min(15, 5 + len(low_res_pages))
        issues.append(
            HealthIssue(
                severity="info",
                code="low_res_pages",
                message=f"{len(low_res_pages)} página(s) com baixa resolução (< 450px).",
                details={"count": len(low_res_pages)},
            )
        )

    if webtoon_pages > 0:
        issues.append(
            HealthIssue(
                severity="info",
                code="webtoon_detected",
                message=f"{webtoon_pages} tira(s) vertical(is) longa(s) detectada(s) — ative o Fatiador Inteligente de Webtoon para leitura confortável no E-Ink.",
                details={"count": webtoon_pages},
            )
        )

    if spread_pages > 0:
        issues.append(
            HealthIssue(
                severity="info",
                code="spreads_detected",
                message=f"{spread_pages} página(s) dupla(s) (spread) encontrada(s) — use 'Dividir RTL' para Kindle/celular ou 'Manter' para tablet.",
                details={"count": spread_pages},
            )
        )

    if not issues:
        issues.append(
            HealthIssue(
                severity="info",
                code="healthy",
                message="Coleção íntegra! Sequência completa e todas as páginas estão legíveis.",
            )
        )

    return SeriesHealthOut(
        series_id=series_id,
        series_title=series["title"],
        score=max(0, min(100, score)),
        total_chapters=len(chapters),
        total_pages=total_pages,
        total_size_bytes=total_size,
        missing_chapters=missing_chapters,
        duplicate_chapters=duplicates,
        corrupt_pages=corrupt_pages,
        low_res_pages=low_res_pages,
        webtoon_pages_detected=webtoon_pages,
        spread_pages_detected=spread_pages,
        issues=issues,
    )
