local BubbleLayout = {}

local MENU_INSET = 0.13
local SAFE_BOTTOM_RATIO = 0.87
local LANDSCAPE_FREE_MARGIN_RATIO = 0.26
local PORTRAIT_WIDTH_RATIO = 0.92
local LANDSCAPE_WIDTH_RATIO = 0.42
local LANDSCAPE_HEIGHT_RATIO = 0.65

BubbleLayout.MENU_INSET = MENU_INSET
BubbleLayout.SIZE_PRESETS = {
    compact = 0.28,
    medium = 0.36,
    large = 0.42,
}

function BubbleLayout.computePopupPlacement(active_screen_rect, page_screen_rect, screen_w, screen_h, size_preset)
    local safe_top = math.ceil(screen_h * MENU_INSET)
    local safe_bottom = math.floor(screen_h * SAFE_BOTTOM_RATIO)
    local safe_h = math.max(1, safe_bottom - safe_top)

    local active = active_screen_rect or { x = 0, y = 0, w = screen_w, h = screen_h }
    local page = page_screen_rect or { x = 0, y = 0, w = screen_w, h = screen_h }

    local cx = (active.x or 0) + (active.w or 0) / 2
    local cy = (active.y or 0) + (active.h or 0) / 2

    if screen_w > screen_h then
        local page_left = page.x or 0
        local page_right = page_left + (page.w or screen_w)
        local left_free = math.max(0, page_left)
        local right_free = math.max(0, screen_w - page_right)

        if math.max(left_free, right_free) >= screen_w * LANDSCAPE_FREE_MARGIN_RATIO then
            local w = math.floor(screen_w * LANDSCAPE_WIDTH_RATIO)
            local h = math.min(safe_h, math.floor(screen_h * LANDSCAPE_HEIGHT_RATIO))
            local margin = math.max(0, math.floor(screen_w * 0.02))
            local dock, x
            if cx >= screen_w / 2 then
                dock = "left"
                x = margin
            else
                dock = "right"
                x = screen_w - w - margin
            end
            local y = math.floor(cy - h / 2)
            if y < safe_top then
                y = safe_top
            end
            if y + h > safe_bottom then
                y = safe_bottom - h
            end
            return { x = x, y = y, w = w, h = h, dock = dock }
        end
    end

    local preset_ratio = BubbleLayout.SIZE_PRESETS[size_preset] or BubbleLayout.SIZE_PRESETS.medium
    local w = math.floor(screen_w * PORTRAIT_WIDTH_RATIO)
    local h = math.min(safe_h, math.floor(screen_h * preset_ratio))
    local x = math.floor((screen_w - w) / 2)
    local dock, y
    if cy < screen_h / 2 then
        dock = "bottom"
        y = safe_bottom - h
    else
        dock = "top"
        y = safe_top
    end
    return { x = x, y = y, w = w, h = h, dock = dock }
end

function BubbleLayout.computeCropZoom(native_w, native_h, card_inner_w, card_inner_h, base_zoom)
    local fit = math.min(card_inner_w / math.max(1, native_w), card_inner_h / math.max(1, native_h))
    local max_zoom = (base_zoom and base_zoom > 0) and (base_zoom * 3.5) or fit
    return math.max(0.05, math.min(fit, max_zoom))
end

function BubbleLayout.stepForward(current_idx, count)
    local total = count or 0
    local idx = current_idx or 0
    if total > 0 and idx < total then
        return { action = "bubble", next_idx = math.max(1, idx + 1) }
    end
    return { action = "next_page", next_idx = 0 }
end

function BubbleLayout.stepBackward(current_idx, count)
    local total = count or 0
    local idx = current_idx or 0
    if total > 0 and idx > 1 then
        return { action = "bubble", next_idx = math.min(total, idx - 1) }
    end
    return { action = "prev_page", next_idx = 0 }
end

function BubbleLayout.resolvePageBoundary(direction, prev_page, new_page, new_page_count, fallback_idx)
    if prev_page == new_page then
        return fallback_idx or 0
    end
    local count = new_page_count or 0
    if count <= 0 then
        return 0
    end
    if (type(direction) == "number" and direction < 0) or direction == "prev" then
        return count
    end
    return 1
end

return BubbleLayout
