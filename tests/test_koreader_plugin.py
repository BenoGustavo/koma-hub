from __future__ import annotations

import io
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from komahub.config import Settings
from komahub.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_DIR = REPO_ROOT / "koreader-plugin" / "komabubbles.koplugin"
TASK7_FILES = ("_meta.lua", "bubble_loader.lua", "bubble_layout.lua")
ALL_PLUGIN_FILES = (
    "_meta.lua",
    "bubble_loader.lua",
    "bubble_layout.lua",
    "bubble_overlay.lua",
    "main.lua",
)

_BLOCK_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_LUA_HEX_ESCAPE_RE = re.compile(r"(?<!\\)(?:\\\\)*\\x[0-9a-fA-F]{2}")


def _lex_lua(src: str) -> tuple[str, list[str]]:
    """Strip Lua comments and strings, returning (code_only, quoted_strings)."""
    code: list[str] = []
    strings: list[str] = []
    i = 0
    n = len(src)

    def _match_long_bracket(pos: int) -> int | None:
        if pos >= n or src[pos] != "[":
            return None
        j = pos + 1
        while j < n and src[j] == "=":
            j += 1
        if j < n and src[j] == "[":
            return j - pos - 1
        return None

    while i < n:
        ch = src[i]
        # Comments: --[[ ... ]] or -- ...
        if ch == "-" and i + 1 < n and src[i + 1] == "-":
            lvl = _match_long_bracket(i + 2)
            if lvl is not None:
                close_seq = "]" + ("=" * lvl) + "]"
                end = src.find(close_seq, i + 4 + lvl)
                i = n if end == -1 else end + len(close_seq)
                code.append(" ")
            else:
                end = src.find("\n", i + 2)
                i = n if end == -1 else end
                code.append(" ")
            continue

        # Long bracket string: [=[ ... ]=]
        lvl = _match_long_bracket(i)
        if lvl is not None:
            close_seq = "]" + ("=" * lvl) + "]"
            start = i + 2 + lvl
            end = src.find(close_seq, start)
            assert end != -1, f"Unterminated long bracket string at offset {i}"
            strings.append(src[start:end])
            i = end + len(close_seq)
            code.append('""')
            continue

        # Quoted string: "..." or '...'
        if ch in ('"', "'"):
            quote = ch
            j = i + 1
            while j < n:
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == quote:
                    break
                j += 1
            assert j < n and src[j] == quote, f"Unterminated string literal at offset {i}"
            strings.append(src[i + 1 : j])
            i = j + 1
            code.append('""')
            continue

        code.append(ch)
        i += 1

    return ("".join(code), strings)


def _assert_lua51_hygiene(path: Path) -> tuple[str, list[str]]:
    raw = path.read_text(encoding="utf-8")
    code, strings = _lex_lua(raw)

    # Balanced delimiters (), {}, []
    pairs = {")": "(", "}": "{", "]": "["}
    delim_stack: list[str] = []
    for ch in code:
        if ch in ("(", "{", "["):
            delim_stack.append(ch)
        elif ch in pairs:
            assert delim_stack and delim_stack[-1] == pairs[ch], (
                f"{path.name}: unbalanced delimiter {ch!r}"
            )
            delim_stack.pop()
    assert not delim_stack, f"{path.name}: unclosed delimiters {delim_stack!r}"

    # Balanced Lua block keywords (ignoring field/method names after '.' or ':')
    block_stack: list[str] = []
    for m in _BLOCK_WORD_RE.finditer(code):
        word = m.group(0)
        prev_idx = m.start() - 1
        while prev_idx >= 0 and code[prev_idx].isspace():
            prev_idx -= 1
        if (
            prev_idx >= 0
            and code[prev_idx] in (".", ":")
            and not (code[prev_idx] == "." and prev_idx >= 1 and code[prev_idx - 1] == ".")
        ):
            continue

        if word in ("function", "if"):
            block_stack.append(word)
        elif word in ("for", "while"):
            block_stack.append(f"{word}_hdr")
        elif word == "do":
            if block_stack and block_stack[-1].endswith("_hdr"):
                block_stack[-1] = block_stack[-1].removesuffix("_hdr")
            else:
                block_stack.append("do")
        elif word == "repeat":
            block_stack.append("repeat")
        elif word == "end":
            assert block_stack and block_stack[-1] in ("function", "if", "for", "while", "do"), (
                f"{path.name}: unexpected 'end' with stack {block_stack!r}"
            )
            block_stack.pop()
        elif word == "until":
            assert block_stack and block_stack[-1] == "repeat", (
                f"{path.name}: unexpected 'until' with stack {block_stack!r}"
            )
            block_stack.pop()
        elif word == "goto":
            raise AssertionError(f"{path.name}: Lua 5.2+ 'goto' is forbidden for Lua 5.1/LuaJIT")

    assert not block_stack, f"{path.name}: unclosed Lua blocks {block_stack!r}"

    # Forbidden Lua 5.2+/5.3+ operators and APIs
    assert "//" not in code, f"{path.name}: integer division '//' is Lua 5.3+ only"
    assert "::" not in code, f"{path.name}: label syntax '::' is Lua 5.2+ only"
    assert "<<" not in code and ">>" not in code, f"{path.name}: bitwise shifts are Lua 5.3+ only"
    assert "&" not in code and "|" not in code, f"{path.name}: bitwise '&'/'|' are Lua 5.3+ only"
    assert not re.search(r"~(?!=)", code), f"{path.name}: bitwise '~' is Lua 5.3+ only"
    assert not re.search(r"\bbit32\b", code), f"{path.name}: bit32 is Lua 5.2+ only"
    if "table.unpack" in code:
        assert re.search(r"\bunpack\b", code), (
            f"{path.name}: table.unpack must have Lua 5.1 unpack fallback"
        )
    for lit in strings:
        assert not _LUA_HEX_ESCAPE_RE.search(lit), (
            f"{path.name}: Lua 5.2+ hex escape found in string literal {lit!r}"
        )

    return (code, strings)


def _find_lua_binary() -> str | None:
    for candidate in ("luajit", "lua5.1", "lua51", "lua"):
        found = shutil.which(candidate)
        if found:
            return found
    return None


@pytest.mark.parametrize("filename", ALL_PLUGIN_FILES)
def test_all_plugin_lua_files_exist_and_are_lua51_compatible(filename: str):
    target = PLUGIN_DIR / filename
    assert target.is_file(), f"Missing plugin file: {target}"
    _assert_lua51_hygiene(target)


def test_koreader_zip_packages_all_plugin_files(tmp_path: Path):
    cfg = Settings(
        project_root=REPO_ROOT,
        data_dir=tmp_path / "data",
        plugins_dir=tmp_path / "plugins",
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        resp = client.get("/api/koreader/komabubbles.zip")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(resp.content), "r") as zf:
        names = set(zf.namelist())
    for filename in ALL_PLUGIN_FILES:
        assert f"komabubbles.koplugin/{filename}" in names


def test_koreader_install_plugin_copies_all_five_files(tmp_path: Path):
    cfg = Settings(
        project_root=REPO_ROOT,
        data_dir=tmp_path / "data",
        plugins_dir=tmp_path / "plugins",
    )
    dest_dir = tmp_path / "koreader" / "plugins"
    app = create_app(cfg)
    with TestClient(app) as client:
        resp = client.post(
            "/api/koreader/install-plugin",
            json={"target_dir": str(dest_dir)},
        )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["installed"] is True
    installed_dir = dest_dir / "komabubbles.koplugin"
    for filename in ALL_PLUGIN_FILES:
        assert (installed_dir / filename).is_file(), f"Missing installed file: {filename}"


def test_meta_lua_contract():
    meta_path = PLUGIN_DIR / "_meta.lua"
    raw = meta_path.read_text(encoding="utf-8")
    assert 'name = "komabubbles"' in raw
    assert 'fullname = _("KomaBubbles")' in raw
    assert (
        'description = _("Foco sequencial em balões de fala com pop-up ampliado e números opcionais.")'
        in raw
    )


def test_bubble_loader_contracts_and_precedence():
    loader_path = PLUGIN_DIR / "bubble_loader.lua"
    raw = loader_path.read_text(encoding="utf-8")

    # Public API
    assert "function BubbleLoader.loadForFile(filepath, doc_pages)" in raw
    assert "function BubbleLoader.getPageBubbles(loaded, pageno)" in raw

    # Tier 1 -> Tier 2 -> Tier 3 order inside loadForFile
    fn_start = raw.index("function BubbleLoader.loadForFile(")
    fn_body = raw[fn_start:]
    idx_sidecar = fn_body.index('"sidecar"')
    idx_sdr = fn_body.index('"sdr"')
    idx_embedded = fn_body.index('"embedded"')
    assert idx_sidecar < idx_sdr < idx_embedded

    # Exact Tier 1 / Tier 2 / Tier 3 mechanisms
    assert '.bubbles.json"' in raw
    assert "DocSettings:getSidecarDir(filepath)" in raw
    assert '/bubbles.json"' in raw
    assert '.sdr/bubbles.json"' in raw
    assert 'util.shell_escape({ "unzip", "-qqp", filepath, "KomaBubbles.json" }) .. " 2>/dev/null"' in raw
    assert 'util.shell_escape({ "unzip", "-Z1", filepath }) .. " 2>/dev/null"' in raw
    assert 'matched_entry:gsub("([%*%?%[%]\\\\])", "\\\\%1")' in raw
    assert 'util.shell_escape({ "unzip", "-qqp", filepath, escaped_entry }) .. " 2>/dev/null"' in raw
    assert "__macosx/" in raw.lower()
    assert "*/KomaBubbles.json" not in raw
    assert 'io.popen(cmd, "r")' in raw
    assert '.cbz' in raw.lower()

    # BOM stripping, safe JSON decode, schema/source_pages validation, clamping
    assert 'raw:gsub("^\\239\\187\\191", "")' in raw
    assert "pcall(rapidjson.decode, raw)" in raw
    assert 'type(data) ~= "table"' in raw or 'type(data) == "table"' in raw
    assert "data.schema_version ~= 1" in raw or "data.schema_version == 1" in raw
    assert 'type(data.pages) ~= "table"' in raw or 'type(data.pages) == "table"' in raw
    assert "data.source_pages ~= doc_pages" in raw or "data.source_pages == doc_pages" in raw
    assert "total_pages_with_bubbles" in raw
    assert "total_bubbles" in raw
    assert "nw <= 0 or nh <= 0" in raw
    assert "tostring(pageno)" in raw


def test_bubble_layout_is_pure_lua_and_matches_contracts():
    layout_path = PLUGIN_DIR / "bubble_layout.lua"
    code, _strings = _assert_lua51_hygiene(layout_path)
    raw = layout_path.read_text(encoding="utf-8")

    # Zero KOReader C-FFI / require imports
    assert not re.search(r"\brequire\s*[\(\"'\[{]", code), "bubble_layout.lua must be 100% pure Lua"

    # Public API
    for sig in (
        "function BubbleLayout.computePopupPlacement(active_screen_rect, page_screen_rect, screen_w, screen_h, size_preset)",
        "function BubbleLayout.computeCropZoom(native_w, native_h, card_inner_w, card_inner_h, base_zoom)",
        "function BubbleLayout.stepForward(current_idx, count)",
        "function BubbleLayout.stepBackward(current_idx, count)",
        "function BubbleLayout.resolvePageBoundary(direction, prev_page, new_page, new_page_count, fallback_idx)",
    ):
        assert sig in raw, f"Missing signature: {sig}"

    # Size presets & safe inset constants
    assert "compact = 0.28" in raw
    assert "medium = 0.36" in raw
    assert "large = 0.42" in raw
    assert "0.13" in raw
    assert "0.87" in raw
    assert "0.26" in raw
    assert "0.92" in raw
    assert "0.42" in raw
    assert "0.65" in raw
    assert "3.5" in raw
    assert "0.05" in raw

    # Portrait safe insets and landscape docking formulas
    assert "math.ceil(screen_h * 0.13)" in raw or "math.ceil(screen_h * MENU_INSET)" in raw
    assert "math.floor(screen_h * 0.87)" in raw or "math.floor(screen_h * SAFE_BOTTOM_RATIO)" in raw
    assert "screen_w > screen_h" in raw
    assert "math.max(left_free, right_free) >= screen_w * 0.26" in raw or (
        "math.max(left_free, right_free) >= screen_w * LANDSCAPE_FREE_MARGIN_RATIO" in raw
    )
    assert '"left"' in raw and '"right"' in raw
    assert '"top"' in raw and '"bottom"' in raw
    assert "math.max(0.05, math.min(fit, max_zoom))" in raw
    assert "prev_page == new_page" in raw
    assert '"next_page"' in raw and '"prev_page"' in raw and '"bubble"' in raw


def test_lua_runtime_behavior_when_lua_available():
    lua_bin = _find_lua_binary()
    if not lua_bin:
        pytest.skip("No lua/luajit binary installed on host PATH")

    plugin_dir_lua = str(PLUGIN_DIR).replace("\\", "/")
    script = f"""
package.path = "{plugin_dir_lua}/?.lua;" .. package.path

local Layout = require("bubble_layout")

-- Portrait placement respects safe insets [ceil(0.13*h), floor(0.87*h)]
local p_top_bubble = Layout.computePopupPlacement({{ x = 100, y = 120, w = 200, h = 100 }}, {{ x = 0, y = 0, w = 1080, h = 1440 }}, 1080, 1440, "medium")
assert(p_top_bubble.dock == "bottom")
assert(p_top_bubble.w == math.floor(1080 * 0.92))
assert(p_top_bubble.h == math.floor(1440 * 0.36))
assert(p_top_bubble.y >= math.ceil(1440 * 0.13))
assert(p_top_bubble.y + p_top_bubble.h <= math.floor(1440 * 0.87))

local p_bot_bubble = Layout.computePopupPlacement({{ x = 100, y = 1000, w = 200, h = 120 }}, {{ x = 0, y = 0, w = 1080, h = 1440 }}, 1080, 1440, "large")
assert(p_bot_bubble.dock == "top")
assert(p_bot_bubble.y == math.ceil(1440 * 0.13))
assert(p_bot_bubble.h == math.floor(1440 * 0.42))
assert(p_bot_bubble.y + p_bot_bubble.h <= math.floor(1440 * 0.87))

local p_compact = Layout.computePopupPlacement({{ x = 100, y = 100, w = 100, h = 100 }}, {{ x = 0, y = 0, w = 1080, h = 1440 }}, 1080, 1440, "compact")
assert(p_compact.h == math.floor(1440 * 0.28))

-- Landscape side-docking when free margin >= 0.26 * screen_w
local l_right = Layout.computePopupPlacement({{ x = 420, y = 400, w = 100, h = 80 }}, {{ x = 390, y = 0, w = 660, h = 1080 }}, 1440, 1080, "medium")
assert(l_right.dock == "right")
assert(l_right.w == math.floor(1440 * 0.42))
assert(l_right.h == math.floor(1080 * 0.65))
assert(l_right.y >= math.ceil(1080 * 0.13))
assert(l_right.y + l_right.h <= math.floor(1080 * 0.87))

local l_left = Layout.computePopupPlacement({{ x = 800, y = 400, w = 120, h = 80 }}, {{ x = 390, y = 0, w = 660, h = 1080 }}, 1440, 1080, "medium")
assert(l_left.dock == "left")

-- Wide landscape spread (free margin < 0.26 * screen_w) falls back to top/bottom
local l_wide = Layout.computePopupPlacement({{ x = 400, y = 100, w = 100, h = 100 }}, {{ x = 100, y = 0, w = 1240, h = 1080 }}, 1440, 1080, "medium")
assert(l_wide.dock == "bottom")

-- DPI-independent computeCropZoom
local z300 = Layout.computeCropZoom(60, 40, 900, 450, 3.12)
assert(z300 > 3.2 and math.abs(z300 - (3.12 * 3.5)) < 1e-6)
local z72 = Layout.computeCropZoom(500, 500, 380, 380, 0.8)
assert(math.abs(z72 - 0.76) < 1e-6)
local z_zero = Layout.computeCropZoom(0, 0, 10, 10, 1.0)
assert(z_zero >= 0.05)

-- Step state machine & no-wrap boundary guard
local s1 = Layout.stepForward(1, 3)
assert(s1.action == "bubble" and s1.next_idx == 2)
local s2 = Layout.stepForward(3, 3)
assert(s2.action == "next_page")
local b1 = Layout.stepBackward(2, 3)
assert(b1.action == "bubble" and b1.next_idx == 1)
local b2 = Layout.stepBackward(1, 3)
assert(b2.action == "prev_page")
assert(Layout.resolvePageBoundary(-1, 1, 1, 3, 1) == 1)
assert(Layout.resolvePageBoundary(1, 10, 10, 4, 4) == 4)
assert(Layout.resolvePageBoundary(1, 1, 2, 5, 3) == 1)
assert(Layout.resolvePageBoundary(-1, 2, 1, 5, 1) == 5)
assert(Layout.resolvePageBoundary(1, 2, 3, 0, 1) == 0)

-- Mocked BubbleLoader tests
local fake_files = {{}}
local fake_unzip = {{}}
local last_cmds = {{}}

package.preload["libs/libkoreader-lfs"] = function()
    return {{
        attributes = function(p, attr)
            if fake_files[p] ~= nil then
                return attr == "mode" and "file" or {{ mode = "file" }}
            end
            return nil
        end
    }}
end
package.preload["docsettings"] = function()
    return {{
        getSidecarDir = function(_, fp) return "/sidecar/" .. fp:match("([^/]+)%.[^%.]+$") .. ".sdr" end
    }}
end
package.preload["util"] = function()
    return {{
        shell_escape = function(args)
            local out = {{}}
            for _, a in ipairs(args) do table.insert(out, "'" .. a .. "'") end
            return table.concat(out, " ")
        end
    }}
end
package.preload["rapidjson"] = function()
    return {{
        decode = function(s)
            if s == "CORRUPT" then error("bad json") end
            if s == "BAD_VER" then return {{ schema_version = 2, source_pages = 2, pages = {{}} }} end
            if s == "WRONG_PAGES" then return {{ schema_version = 1, source_pages = 99, pages = {{}} }} end
            if s == "VALID_CLAMP" then
                return {{
                    schema_version = 1,
                    source_pages = 2,
                    pages = {{
                        ["1"] = {{
                            bubbles = {{
                                {{ x = -0.1, y = 0.2, w = 0.5, h = 1.2 }},
                                {{ x = 1.2, y = 0.2, w = 0.3, h = 0.2 }},
                            }}
                        }}
                    }}
                }}
            end
            return {{ schema_version = 1, source_pages = 2, pages = {{ ["2"] = {{ bubbles = {{ {{ x = 0.1, y = 0.1, w = 0.2, h = 0.2 }} }} }} }} }}
        end
    }}
end

local orig_open = io.open
io.open = function(p, mode)
    if fake_files[p] ~= nil then
        local content = fake_files[p]
        return {{ read = function() return content end, close = function() end }}
    end
    return orig_open(p, mode)
end

local orig_popen = io.popen
io.popen = function(cmd, mode)
    table.insert(last_cmds, cmd)
    local out = fake_unzip[cmd] or ""
    return {{ read = function() return out end, close = function() end }}
end

local Loader = require("bubble_loader")
local bom = string.char(239, 187, 191)

-- Tier 1 wins with BOM stripped and bubbles clamped
fake_files["/books/vol1.bubbles.json"] = bom .. "VALID_CLAMP"
local loaded = Loader.loadForFile("/books/vol1.cbz", 2)
assert(loaded and loaded.source == "sidecar" and loaded.total_pages_with_bubbles == 1 and loaded.total_bubbles == 1)
local pb = Loader.getPageBubbles(loaded, 1)
assert(#pb == 1 and pb[1].x == 0 and pb[1].w == 0.4 and pb[1].y == 0.2 and pb[1].h == 0.8)
assert(#Loader.getPageBubbles(loaded, 99) == 0)

-- Corrupt / bad schema / wrong source_pages return nil cleanly
fake_files["/books/vol1.bubbles.json"] = "CORRUPT"
assert(Loader.loadForFile("/books/vol1.cbz", 2) == nil)
fake_files["/books/vol1.bubbles.json"] = "BAD_VER"
assert(Loader.loadForFile("/books/vol1.cbz", 2) == nil)
fake_files["/books/vol1.bubbles.json"] = "WRONG_PAGES"
assert(Loader.loadForFile("/books/vol1.cbz", 2) == nil)

-- Tier 2 (sdr) fallback when Tier 1 absent
fake_files["/books/vol1.bubbles.json"] = nil
fake_files["/sidecar/vol1.sdr/bubbles.json"] = "OK_SDR"
loaded = Loader.loadForFile("/books/vol1.cbz", 2)
assert(loaded and loaded.source == "sdr" and loaded.total_bubbles == 1)

-- Tier 3 (.cbz embedded) subfolder fallback selects first non-__MACOSX entry without concatenating
fake_files["/sidecar/vol1.sdr/bubbles.json"] = nil
fake_unzip["'unzip' '-Z1' '/books/vol1.cbz' 2>/dev/null"] = "__MACOSX/KomaBubbles.json\\nsub/KomaBubbles.json\\nsub2/KomaBubbles.json\\n"
fake_unzip["'unzip' '-qqp' '/books/vol1.cbz' 'sub/KomaBubbles.json' 2>/dev/null"] = "OK_EMB"
loaded = Loader.loadForFile("/books/vol1.cbz", 2)
assert(loaded and loaded.source == "embedded" and loaded.total_bubbles == 1)

-- Tier 3 glob escaping for subfolder names containing [, ], *, ?, and backslash
fake_unzip["'unzip' '-Z1' '/books/vol1.cbz' 2>/dev/null"] = "vol [1]*?\\\\a/KomaBubbles.json\\n"
fake_unzip["'unzip' '-qqp' '/books/vol1.cbz' 'vol \\\\[1\\\\]\\\\*\\\\?\\\\\\\\a/KomaBubbles.json' 2>/dev/null"] = "OK_ESC"
loaded = Loader.loadForFile("/books/vol1.cbz", 2)
assert(loaded and loaded.source == "embedded" and loaded.total_bubbles == 1)
io.open = orig_open
io.popen = orig_popen
"""
    res = subprocess.run([lua_bin, "-e", script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Lua test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"


def test_bubble_overlay_safety_invariants():
    overlay_path = PLUGIN_DIR / "bubble_overlay.lua"
    code, _strings = _assert_lua51_hygiene(overlay_path)
    raw = overlay_path.read_text(encoding="utf-8")

    # MuPDF renderPage safe contract & DocCache ownership
    assert "document:transformRect(" in raw
    assert "scaled_rect" in raw
    assert "math.max(1," in raw
    assert "Document.renderPage(" in raw
    assert "self.view.state.rotation or 0" in raw or "view.state.rotation or 0" in raw
    assert "tile.bb:copy()" in raw
    assert not re.search(r"tile\.bb\s*:\s*free\s*\(", code), (
        "NEVER call :free() on DocCache-owned tile.bb"
    )
    assert "self.cached_bb:free()" in code
    assert "function BubbleOverlay:clearCache()" in raw
    # bubbleToNativeRect returns Geom:new{ ... }
    native_m = re.search(r"local function bubbleToNativeRect\([^)]*\)(.*?)\nend", raw, re.DOTALL)
    assert native_m is not None
    assert "return Geom:new{" in native_m.group(1)
    # cache_key includes rot, formatted gamma, and formatted zoom; cached_key is only set when cached_bb ~= nil
    assert 'string.format(\n        "%d:%d:%d:%d:%.2f:%dx%d:%s:%.4f",' in raw
    assert "pcall(function()\n        return document:transformRect(" in raw
    assert "pcall(function()\n        return Document.renderPage(" in raw
    assert "if self.cached_bb ~= nil then" in raw
    assert "self.cached_key = nil" in raw

    # Geometry, dirty tracking, DPI-independent zoom & clamped dither blit
    assert "self.last_popup_rect = Geom:new" in raw
    assert "Geom.boundingBox(" in raw
    assert "self.last_dirty_rect" in raw
    assert re.search(
        r"BubbleLayout\.computeCropZoom\([^)]*view\.state\.zoom",
        raw,
    ), "computeCropZoom must receive view.state.zoom"
    assert "math.min(bb_w, card_inner_w)" in raw
    assert "math.min(bb_h, card_inner_h)" in raw
    assert "ditherblitFrom(" in raw
    assert "document.sw_dithering" in raw
    assert "blitFrom(" in raw

    # Font baseline centering via RenderText:sizeUtf8Text
    assert "RenderText:sizeUtf8Text(0, false, face," in raw
    assert "sz.y_top" in raw and "sz.y_bottom" in raw
    assert "RenderText:renderUtf8Text(" in raw

    # Number badges gated behind show_numbers and nil guards
    assert "plugin.show_numbers" in raw
    assert "view.state.offset" in raw
    assert "view:pageToScreenTransform(" in raw
    assert "view:getScreenPageArea(" in raw
    assert "self.last_popup_rect = nil" in raw
    assert "self.last_dirty_rect = nil" in raw


def test_main_lua_lifecycle_and_safety_invariants():
    main_path = PLUGIN_DIR / "main.lua"
    code, _strings = _assert_lua51_hygiene(main_path)
    raw = main_path.read_text(encoding="utf-8")

    # FileManager loading: do NOT set is_doc_only = true
    assert not re.search(r"is_doc_only\s*=\s*true", code), (
        "main.lua must NOT set is_doc_only = true so Gesture Manager registers actions in FileManager"
    )

    # Dispatcher actions registered BEFORE document guard
    init_start = raw.index("function KomaBubbles:init()")
    init_body = raw[init_start:]
    idx_disp_call = init_body.index("self:onDispatcherRegisterActions()")
    idx_doc_guard = init_body.index("self.ui.document.info.configurable")
    assert idx_disp_call < idx_doc_guard, (
        "onDispatcherRegisterActions() must run BEFORE the document guard in init()"
    )
    for action_id, event_name, handler_name in (
        ("komabubbles_toggle", "KomaBubblesToggle", "onKomaBubblesToggle"),
        ("komabubbles_toggle_numbers", "KomaBubblesToggleNumbers", "onKomaBubblesToggleNumbers"),
        ("komabubbles_toggle_popup", "KomaBubblesTogglePopup", "onKomaBubblesTogglePopup"),
    ):
        assert f'"{action_id}"' in raw
        assert f'"{event_name}"' in raw
        assert f"function KomaBubbles:{handler_name}(" in raw
    assert raw.count("paging = true") >= 3

    # self.overlay guards in all lifecycle & gesture handlers
    for handler in (
        "onReaderReady",
        "onSetDimensions",
        "onPageUpdate",
        "onCloseDocument",
        "onCloseWidget",
        "onKomaBubblesToggle",
        "onKomaBubblesToggleNumbers",
        "onKomaBubblesTogglePopup",
    ):
        m = re.search(rf"function KomaBubbles:{handler}\([^)]*\)(.*?)\nend", raw, re.DOTALL)
        assert m is not None, f"Missing handler {handler}"
        assert "if not self.overlay then" in m.group(1), (
            f"{handler} must guard 'if not self.overlay then return end'"
        )

    # Defaults OFF + menu sorting_hint
    assert 'G_reader_settings:isTrue("komabubbles_enabled")' in raw
    assert 'G_reader_settings:isTrue("komabubbles_show_numbers")' in raw
    assert 'sorting_hint = "typeset"' in raw
    assert "text_func" in raw

    # _enterFocusViewMode: capture unprefixed doc.configurable keys, disable text_wrap + ReZoom BEFORE SetZoomMode("page")
    enter_m = re.search(r"function KomaBubbles:_enterFocusViewMode\(\)(.*?)\nend", raw, re.DOTALL)
    assert enter_m is not None
    enter_body = enter_m.group(1)
    assert "doc.configurable.zoom_mode_genus" in enter_body
    assert "doc.configurable.zoom_mode_type" in enter_body
    assert "doc.configurable.text_wrap" in enter_body
    idx_wrap_off = enter_body.index("doc.configurable.text_wrap = 0")
    idx_rezoom = enter_body.index('Event:new("ReZoom")')
    idx_set_page = enter_body.index('Event:new("SetZoomMode", "page", "koptlistener")')
    assert idx_wrap_off < idx_rezoom < idx_set_page
    assert "sv.kopt_text_wrap == 1" in enter_body
    assert 'Event:new("SetScrollMode", false)' in enter_body

    # onSaveSettings: writes all 6 keys as ints for page_scroll/text_wrap, NO SetZoomMode, NO self.ui.document, NO return true
    save_m = re.search(r"function KomaBubbles:onSaveSettings\(\)(.*?)\nend", raw, re.DOTALL)
    assert save_m is not None
    save_body = save_m.group(1)
    for key in (
        "zoom_mode",
        "normal_zoom_mode",
        "kopt_zoom_mode_genus",
        "kopt_zoom_mode_type",
        "kopt_page_scroll",
        "kopt_text_wrap",
    ):
        assert f'"{key}"' in save_body, f"onSaveSettings missing key {key}"
    assert "SetZoomMode" not in save_body
    assert "self.ui.document" not in save_body
    assert not re.search(r"\breturn\s+true\b", save_body)
    assert "kopt_page_scroll" in save_body and "and 1 or 0" in save_body
    assert "kopt_text_wrap" in save_body and "and 1 or 0" in save_body

    # onCloseDocument must NOT clear _saved_view; onCloseWidget MUST clear _saved_view
    close_doc_m = re.search(r"function KomaBubbles:onCloseDocument\(\)(.*?)\nend", raw, re.DOTALL)
    assert close_doc_m is not None
    assert "_saved_view = nil" not in close_doc_m.group(1)
    assert "self.overlay:clearCache()" in close_doc_m.group(1)
    assert "self.ui.paging.onGotoViewRel = self._orig_onGotoViewRel" in close_doc_m.group(1)

    close_widget_m = re.search(r"function KomaBubbles:onCloseWidget\(\)(.*?)\nend", raw, re.DOTALL)
    assert close_widget_m is not None
    assert "self._saved_view = nil" in close_widget_m.group(1)

    # _restoreFocusViewMode: SetZoomMode BEFORE SetScrollMode
    restore_m = re.search(r"function KomaBubbles:_restoreFocusViewMode\(\)(.*?)\nend", raw, re.DOTALL)
    assert restore_m is not None
    restore_body = restore_m.group(1)
    assert restore_body.index('Event:new("SetZoomMode"') < restore_body.index(
        'Event:new("SetScrollMode"'
    )
    assert "self._saved_view = nil" in restore_body

    # Navigation wrapper: pass no_page_turn and multi-page jumps straight through, pcall orig & clear _pending_nav_dir
    reader_ready_body = raw[raw.index("function KomaBubbles:onReaderReady()") :]
    assert "onGotoViewRel = function(paging, diff, no_page_turn)" in reader_ready_body
    assert "no_page_turn or (diff ~= 1 and diff ~= -1)" in reader_ready_body
    assert "return plugin._orig_onGotoViewRel(paging, diff, no_page_turn)" in reader_ready_body
    idx_pending_set = reader_ready_body.index("plugin._pending_nav_dir = dir")
    idx_orig_call = reader_ready_body.index(
        "local ok, res = pcall(plugin._orig_onGotoViewRel, paging, diff, no_page_turn)", idx_pending_set
    )
    after_orig = reader_ready_body[idx_orig_call : idx_orig_call + 180]
    assert "plugin._pending_nav_dir = nil" in after_orig
    assert "if not ok then" in after_orig
    assert "error(res)" in after_orig
    assert "BubbleLayout.resolvePageBoundary(" in raw

    # Same-page onPageUpdate and onSetDimensions preserve bubble_idx and popup_hidden
    page_upd_m = re.search(r"function KomaBubbles:onPageUpdate\([^)]*\)(.*?)\nend", raw, re.DOTALL)
    assert page_upd_m is not None
    assert "page == self.current_page and self._pending_nav_dir == nil" in page_upd_m.group(1)
    set_dim_m = re.search(r"function KomaBubbles:onSetDimensions\([^)]*\)(.*?)\nend", raw, re.DOTALL)
    assert set_dim_m is not None
    assert "self:_refreshPageState(self:_currentPage(), true)" in set_dim_m.group(1)

    # Post-paint UI refresh (NEVER "partial")
    assert 'return "ui",' in raw
    assert '"partial"' not in code

    # Touch zone overrides ONLY tap_forward and tap_backward
    assert 'id = "komabubbles_popup_tap"' in raw
    tz_m = re.search(r"overrides\s*=\s*\{([^}]*)\}", raw, re.DOTALL)
    assert tz_m is not None
    override_names = re.findall(r'"([^"]+)"', tz_m.group(1))
    assert set(override_names) == {"tap_forward", "tap_backward"}
