local DocSettings = require("docsettings")
local lfs = require("libs/libkoreader-lfs")
local rapidjson = require("rapidjson")
local util = require("util")

local BubbleLoader = {}

local function stripExtension(filepath)
    local dir, base = filepath:match("^(.*[/\\])([^/\\]+)$")
    if not base then
        dir = ""
        base = filepath
    end
    local stem = base:match("^(.+)%.[^%.]+$")
    if stem then
        return dir .. stem
    end
    return filepath
end

local function isCbzFile(filepath)
    return filepath:lower():match("%.cbz$") ~= nil
end

local function isFiniteNumber(v)
    return type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge
end

local function clampUnit(v)
    if v < 0 then
        return 0
    elseif v > 1 then
        return 1
    end
    return v
end

local function clampBubble(raw)
    if type(raw) ~= "table" then
        return nil
    end
    local x, y, w, h = raw.x, raw.y, raw.w, raw.h
    if not (isFiniteNumber(x) and isFiniteNumber(y) and isFiniteNumber(w) and isFiniteNumber(h)) then
        return nil
    end
    local x0 = clampUnit(x)
    local y0 = clampUnit(y)
    local x1 = clampUnit(x + w)
    local y1 = clampUnit(y + h)
    local nw = x1 - x0
    local nh = y1 - y0
    if nw <= 0 or nh <= 0 then
        return nil
    end
    local cleaned = {}
    for k, v in pairs(raw) do
        cleaned[k] = v
    end
    cleaned.x = x0
    cleaned.y = y0
    cleaned.w = nw
    cleaned.h = nh
    return cleaned
end

local function parseAndValidate(raw, doc_pages, source)
    if type(raw) ~= "string" or raw == "" then
        return nil
    end
    raw = raw:gsub("^\239\187\191", "")
    local ok, data = pcall(rapidjson.decode, raw)
    if not ok or type(data) ~= "table" then
        return nil
    end
    if data.schema_version ~= 1 then
        return nil
    end
    if type(data.pages) ~= "table" then
        return nil
    end
    if doc_pages ~= nil and data.source_pages ~= nil and data.source_pages ~= rapidjson.null and data.source_pages ~= doc_pages then
        return nil
    end

    local clean_pages = {}
    local total_pages_with_bubbles = 0
    local total_bubbles = 0

    for page_key, page_val in pairs(data.pages) do
        if type(page_val) == "table" then
            local clamped_bubbles = {}
            if type(page_val.bubbles) == "table" then
                for _, raw_bubble in ipairs(page_val.bubbles) do
                    local cleaned = clampBubble(raw_bubble)
                    if cleaned then
                        clamped_bubbles[#clamped_bubbles + 1] = cleaned
                    end
                end
            end
            local page_copy = {}
            for k, v in pairs(page_val) do
                page_copy[k] = v
            end
            page_copy.bubbles = clamped_bubbles
            clean_pages[tostring(page_key)] = page_copy
            if #clamped_bubbles > 0 then
                total_pages_with_bubbles = total_pages_with_bubbles + 1
                total_bubbles = total_bubbles + #clamped_bubbles
            end
        end
    end

    local clean_map = {}
    for k, v in pairs(data) do
        clean_map[k] = v
    end
    clean_map.pages = clean_pages

    return {
        map = clean_map,
        source = source,
        total_pages_with_bubbles = total_pages_with_bubbles,
        total_bubbles = total_bubbles,
    }
end

local function readFileIfExists(path)
    if type(path) ~= "string" or path == "" then
        return nil
    end
    if lfs.attributes(path, "mode") ~= "file" then
        return nil
    end
    local fh = io.open(path, "rb")
    if not fh then
        return nil
    end
    local raw = fh:read("*a")
    fh:close()
    return raw
end

local function runCommand(cmd)
    local handle = io.popen(cmd, "r")
    if not handle then
        return nil
    end
    local raw = handle:read("*a")
    handle:close()
    return raw
end

function BubbleLoader.loadForFile(filepath, doc_pages)
    if type(filepath) ~= "string" or filepath == "" then
        return nil
    end

    local stem = stripExtension(filepath)

    -- Tier 1: adjacent <stem>.bubbles.json sidecar
    local sidecar_raw = readFileIfExists(stem .. ".bubbles.json")
    if sidecar_raw then
        local loaded = parseAndValidate(sidecar_raw, doc_pages, "sidecar")
        if loaded then
            return loaded
        end
    end

    -- Tier 2: KOReader DocSettings sidecar dir, then <stem>.sdr/bubbles.json
    local ok_sdr, sidecar_dir = pcall(function()
        return DocSettings:getSidecarDir(filepath)
    end)
    local sdr_primary
    if ok_sdr and type(sidecar_dir) == "string" and sidecar_dir ~= "" then
        sdr_primary = sidecar_dir:gsub("[/\\]+$", "") .. "/bubbles.json"
        local sdr_raw = readFileIfExists(sdr_primary)
        if sdr_raw then
            local loaded = parseAndValidate(sdr_raw, doc_pages, "sdr")
            if loaded then
                return loaded
            end
        end
    end

    local sdr_fallback = stem .. ".sdr/bubbles.json"
    if sdr_fallback ~= sdr_primary then
        local fallback_raw = readFileIfExists(sdr_fallback)
        if fallback_raw then
            local loaded = parseAndValidate(fallback_raw, doc_pages, "sdr")
            if loaded then
                return loaded
            end
        end
    end

    -- Tier 3: embedded KomaBubbles.json inside .cbz archive
    if isCbzFile(filepath) then
        local cmd = util.shell_escape({ "unzip", "-qqp", filepath, "KomaBubbles.json" }) .. " 2>/dev/null"
        local raw = runCommand(cmd)
        if not raw or not raw:match("%S") then
            local list_cmd = util.shell_escape({ "unzip", "-Z1", filepath }) .. " 2>/dev/null"
            local listing = runCommand(list_cmd)
            if listing and listing:match("%S") then
                local matched_entry = nil
                for line in listing:gmatch("[^\r\n]+") do
                    local norm = line:gsub("\\", "/")
                    if not norm:lower():find("__macosx/", 1, true) then
                        local base = norm:match("([^/]+)$") or norm
                        if base:lower() == "komabubbles.json" then
                            matched_entry = line
                            break
                        end
                    end
                end
                if matched_entry then
                    local escaped_entry = matched_entry:gsub("([%*%?%[%]\\])", "\\%1")
                    local entry_cmd = util.shell_escape({ "unzip", "-qqp", filepath, escaped_entry }) .. " 2>/dev/null"
                    raw = runCommand(entry_cmd)
                end
            end
        end
        if raw and raw:match("%S") then
            return parseAndValidate(raw, doc_pages, "embedded")
        end
    end

    return nil
end

function BubbleLoader.getPageBubbles(loaded, pageno)
    if type(loaded) ~= "table" or pageno == nil then
        return {}
    end
    local map = loaded.map
    if type(map) ~= "table" or type(map.pages) ~= "table" then
        return {}
    end
    local page = map.pages[tostring(pageno)]
    if page == nil then
        page = map.pages[pageno]
    end
    if type(page) ~= "table" or type(page.bubbles) ~= "table" then
        return {}
    end
    return page.bubbles
end

return BubbleLoader
