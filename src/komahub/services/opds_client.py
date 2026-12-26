from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urljoin
from xml.etree import ElementTree as ET

import httpx

from komahub.config import Settings
from komahub.db import Database
from komahub.models import OpdsBrowseOut, OpdsEntryOut, OpdsImportRequest, OpdsLink
from komahub.services.importer import import_archive_file

SUPPORTED_ACQUISITION_HINTS = (
    "comicbook",
    "cbz",
    "epub",
    "zip",
    "octet-stream",
)


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _resolve(base: str, href: str) -> str:
    return urljoin(base, href)


def parse_opds_atom(xml_bytes: bytes, feed_url: str) -> OpdsBrowseOut:
    root = ET.fromstring(xml_bytes)
    title = ""
    next_url: str | None = None
    search_url: str | None = None
    entries: list[OpdsEntryOut] = []

    for child in root:
        tag = _strip_ns(child.tag)
        if tag == "title" and child.text:
            title = child.text.strip()
        elif tag == "link":
            rel = (child.attrib.get("rel") or "").lower()
            href = child.attrib.get("href") or ""
            if not href:
                continue
            full_href = _resolve(feed_url, href)
            if rel == "next":
                next_url = full_href
            elif rel == "search":
                search_url = full_href
        elif tag == "entry":
            entries.append(_parse_atom_entry(child, feed_url))

    return OpdsBrowseOut(
        title=title or feed_url,
        feed_url=feed_url,
        version="1.2",
        next_url=next_url,
        search_url=search_url,
        entries=entries,
    )


def _parse_atom_entry(entry_el: ET.Element, feed_url: str) -> OpdsEntryOut:
    eid = ""
    title = "Sem título"
    summary = ""
    author = ""
    cover_url: str | None = None
    nav_links: list[OpdsLink] = []
    acq_links: list[OpdsLink] = []

    for child in entry_el:
        tag = _strip_ns(child.tag)
        if tag == "id" and child.text:
            eid = child.text.strip()
        elif tag == "title" and child.text:
            title = child.text.strip()
        elif tag in ("summary", "content") and child.text and not summary:
            summary = child.text.strip()
        elif tag == "author":
            for sub in child:
                if _strip_ns(sub.tag) == "name" and sub.text:
                    author = sub.text.strip()
                    break
        elif tag == "link":
            href = child.attrib.get("href") or ""
            if not href:
                continue
            rel = (child.attrib.get("rel") or "").lower()
            ltype = (child.attrib.get("type") or "").lower()
            ltitle = child.attrib.get("title") or ""
            full_href = _resolve(feed_url, href)

            if "image/thumbnail" in rel or ("image" in rel and not cover_url):
                cover_url = full_href
            elif "acquisition" in rel:
                acq_links.append(OpdsLink(href=full_href, rel=rel, type=ltype, title=ltitle))
            elif "opds-catalog" in ltype or rel in ("subsection", "http://opds-spec.org/sort/new", "http://opds-spec.org/sort/popular"):
                nav_links.append(OpdsLink(href=full_href, rel=rel, type=ltype, title=ltitle))

    return OpdsEntryOut(
        id=eid,
        title=title,
        summary=summary,
        author=author,
        cover_url=cover_url,
        navigation_links=nav_links,
        acquisition_links=acq_links,
    )


def parse_opds2_json(payload: dict[str, Any], feed_url: str) -> OpdsBrowseOut:
    metadata = payload.get("metadata") or {}
    title = str(metadata.get("title") or feed_url)
    next_url: str | None = None
    search_url: str | None = None

    for link in payload.get("links") or []:
        rel = link.get("rel")
        rels = [rel] if isinstance(rel, str) else list(rel or [])
        href = link.get("href")
        if not href:
            continue
        if "next" in rels:
            next_url = _resolve(feed_url, href)
        if "search" in rels:
            search_url = _resolve(feed_url, href)

    entries: list[OpdsEntryOut] = []

    for nav in payload.get("navigation") or []:
        href = nav.get("href")
        if not href:
            continue
        entries.append(
            OpdsEntryOut(
                id=href,
                title=str(nav.get("title") or href),
                navigation_links=[OpdsLink(href=_resolve(feed_url, href), rel="subsection", type=str(nav.get("type") or ""))],
            )
        )

    for pub in payload.get("publications") or []:
        pmeta = pub.get("metadata") or {}
        authors = pmeta.get("author") or []
        if isinstance(authors, dict):
            author_name = str(authors.get("name") or "")
        elif isinstance(authors, list) and authors:
            first = authors[0]
            author_name = str(first.get("name") if isinstance(first, dict) else first)
        else:
            author_name = ""

        cover_url = None
        for img in pub.get("images") or []:
            if img.get("href"):
                cover_url = _resolve(feed_url, img["href"])
                break

        acq_links = [
            OpdsLink(
                href=_resolve(feed_url, lk["href"]),
                rel="http://opds-spec.org/acquisition",
                type=str(lk.get("type") or ""),
                title=str(lk.get("title") or ""),
            )
            for lk in (pub.get("links") or [])
            if lk.get("href")
        ]
        entries.append(
            OpdsEntryOut(
                id=str(pmeta.get("identifier") or ""),
                title=str(pmeta.get("title") or "Sem título"),
                summary=str(pmeta.get("description") or ""),
                author=author_name,
                cover_url=cover_url,
                acquisition_links=acq_links,
            )
        )

    return OpdsBrowseOut(
        title=title,
        feed_url=feed_url,
        version="2.0",
        next_url=next_url,
        search_url=search_url,
        entries=entries,
    )


async def browse_opds_url(
    url: str,
    username: str = "",
    password: str = "",
) -> OpdsBrowseOut:
    auth = httpx.BasicAuth(username, password) if username else None
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True, auth=auth) as client:
        resp = await client.get(url, headers={"Accept": "application/opds+json, application/atom+xml, application/xml, */*"})
        resp.raise_for_status()
        ctype = (resp.headers.get("content-type") or "").lower()
        body = resp.content

    if "json" in ctype or body.lstrip().startswith(b"{"):
        return parse_opds2_json(resp.json(), str(resp.url))
    return parse_opds_atom(body, str(resp.url))


async def import_from_opds(
    settings: Settings,
    db: Database,
    req: OpdsImportRequest,
) -> dict[str, Any]:
    username = ""
    password = ""
    source_label = "opds"
    if req.feed_id is not None:
        feed = db.get_opds_feed(req.feed_id)
        if feed:
            username = feed.get("username") or ""
            password = feed.get("password") or ""
            source_label = f"opds:{feed['name']}"

    auth = httpx.BasicAuth(username, password) if username else None
    async with httpx.AsyncClient(timeout=120.0, follow_redirects=True, auth=auth) as client:
        resp = await client.get(req.download_url)
        resp.raise_for_status()
        content = resp.content
        ctype = (resp.headers.get("content-type") or "").lower()

    ext = ".cbz"
    if "pdf" in ctype or req.download_url.lower().endswith(".pdf"):
        ext = ".pdf"
    elif "epub" in ctype or req.download_url.lower().endswith(".epub"):
        ext = ".epub"
    elif "zip" in ctype or req.download_url.lower().endswith(".zip"):
        ext = ".zip"

    tmp_file: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=settings.tmp_dir,
            prefix="opds_import_",
            suffix=ext,
            delete=False,
        ) as tf:
            tmp_file = Path(tf.name)
            tf.write(content)
        series, chapter = import_archive_file(
            settings,
            db,
            tmp_file,
            series_id=req.series_id,
            series_title=req.series_title,
            chapter_number=req.chapter_number,
            chapter_title=req.chapter_title,
            volume=req.volume,
            source_name=source_label,
        )
        if req.author and not series.get("author"):
            series = db.update_series(int(series["id"]), author=req.author) or series
        if req.summary and not series.get("description"):
            series = db.update_series(int(series["id"]), description=req.summary) or series
        return {"series": series, "chapter": chapter}
    finally:
        if tmp_file is not None:
            tmp_file.unlink(missing_ok=True)
