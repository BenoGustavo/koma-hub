local Blitbuffer = require("ffi/blitbuffer")
local Device = require("device")
local Document = require("document/document")
local Font = require("ui/font")
local Geom = require("ui/geometry")
local RenderText = require("ui/rendertext")

local BubbleLayout = require("bubble_layout")

local Screen = Device.screen

local BubbleOverlay = {}

local BADGE_FONT_SIZE = 16
local BADGE_HEIGHT = 24
local BADGE_PAD_X = 6
local CARD_PAD = 8
local CARD_SHADOW = 3
local ACTIVE_OUTER_BORDER = 3

local function clampRectToScreen(rect, screen_w, screen_h)
    local x0 = math.max(0, rect.x)
    local y0 = math.max(0, rect.y)
    local x1 = math.min(screen_w, rect.x + rect.w)
    local y1 = math.min(screen_h, rect.y + rect.h)
    if x1 <= x0 or y1 <= y0 then
        return nil
    end
    return Geom:new{
        x = x0,
        y = y0,
        w = x1 - x0,
        h = y1 - y0,
    }
end

local function bubbleToNativeRect(bubble, page_dim)
    local pw = page_dim.w
    local ph = page_dim.h
    if not pw or not ph or pw <= 0 or ph <= 0 then
        return nil
    end
    local nx = math.max(0, math.min(pw - 1, math.floor(bubble.x * pw)))
    local ny = math.max(0, math.min(ph - 1, math.floor(bubble.y * ph)))
    local nw = math.max(1, math.ceil(bubble.w * pw))
    local nh = math.max(1, math.ceil(bubble.h * ph))
    if nx + nw > pw then
        nw = math.max(1, pw - nx)
    end
    if ny + nh > ph then
        nh = math.max(1, ph - ny)
    end
    return Geom:new{
        x = nx,
        y = ny,
        w = nw,
        h = nh,
    }
end

local function drawPillLabel(bb, label, pill_x, pill_y, pill_h, pad_x, face, bg_color, fg_color, border_color)
    local sz = RenderText:sizeUtf8Text(0, false, face, label)
    local text_w = sz and sz.x or 0
    local y_top = sz and sz.y_top or 0
    local y_bottom = sz and sz.y_bottom or 0
    local pill_w = text_w + pad_x * 2
    local baseline = pill_y + math.floor((pill_h - (y_top + y_bottom)) / 2) + y_top
    bb:paintRect(pill_x, pill_y, pill_w, pill_h, bg_color)
    if border_color then
        bb:paintBorder(pill_x, pill_y, pill_w, pill_h, 1, border_color)
    end
    RenderText:renderUtf8Text(bb, pill_x + pad_x, baseline, face, label, true, false, fg_color)
    return pill_w
end

function BubbleOverlay:new(o)
    o = o or {}
    setmetatable(o, self)
    self.__index = self
    o.cached_bb = nil
    o.cached_key = nil
    o.last_popup_rect = nil
    o.last_dirty_rect = nil
    return o
end

function BubbleOverlay:clearCache()
    if self.cached_bb then
        self.cached_bb:free()
        self.cached_bb = nil
    end
    self.cached_key = nil
    self.last_popup_rect = nil
    self.last_dirty_rect = nil
end

function BubbleOverlay:_ensureCropBitmap(document, pageno, active_idx, active_native_rect, zoom, screen_w, screen_h, popup_size)
    local rot = self.view.state.rotation or 0
    local gamma = self.view.state.gamma or 1.0
    local cache_key = string.format(
        "%d:%d:%d:%d:%.2f:%dx%d:%s:%.4f",
        pageno,
        active_idx,
        Screen:getRotationMode(),
        rot,
        gamma,
        screen_w,
        screen_h,
        tostring(popup_size or "medium"),
        zoom
    )
    if self.cached_key == cache_key then
        return self.cached_bb
    end

    if self.cached_bb then
        self.cached_bb:free()
        self.cached_bb = nil
    end

    local rect = Geom:new{
        x = active_native_rect.x,
        y = active_native_rect.y,
        w = active_native_rect.w,
        h = active_native_rect.h,
    }
    local ok_tr, scaled = pcall(function()
        return document:transformRect(rect, zoom, rot)
    end)
    if ok_tr and scaled then
        scaled.w = math.max(1, math.floor((scaled.w or 1) + 0.5))
        scaled.h = math.max(1, math.floor((scaled.h or 1) + 0.5))
        rect.scaled_rect = scaled
    else
        rect.scaled_rect = Geom:new{
            x = math.floor(rect.x * zoom),
            y = math.floor(rect.y * zoom),
            w = math.max(1, math.ceil(rect.w * zoom)),
            h = math.max(1, math.ceil(rect.h * zoom)),
        }
    end

    local ok_rp, tile = pcall(function()
        return Document.renderPage(
            document,
            pageno,
            rect,
            zoom,
            rot,
            gamma,
            true
        )
    end)
    self.cached_bb = (ok_rp and tile and tile.bb) and tile.bb:copy() or nil
    if self.cached_bb ~= nil then
        self.cached_key = cache_key
    else
        self.cached_key = nil
    end
    return self.cached_bb
end

function BubbleOverlay:paintTo(bb, x, y)
    local plugin = self.plugin
    local view = self.view
    if not (
        plugin
        and plugin.enabled
        and plugin.loaded
        and plugin.current_bubbles
        and #plugin.current_bubbles > 0
        and view
        and view.document
        and view.state
        and view.state.offset
    ) then
        self.last_popup_rect = nil
        self.last_dirty_rect = nil
        return
    end

    local document = view.document
    local pageno = view.state.page
    if not pageno or pageno < 1 then
        self.last_popup_rect = nil
        self.last_dirty_rect = nil
        return
    end

    local page_dim = document:getNativePageDimensions(pageno)
    if not page_dim or not page_dim.w or not page_dim.h or page_dim.w <= 0 or page_dim.h <= 0 then
        self.last_popup_rect = nil
        self.last_dirty_rect = nil
        return
    end

    local screen_w = Screen:getWidth()
    local screen_h = Screen:getHeight()
    local page_screen_rect = view:getScreenPageArea(pageno)
    if not page_screen_rect then
        page_screen_rect = Geom:new{ x = 0, y = 0, w = screen_w, h = screen_h }
    end

    local bubbles = plugin.current_bubbles
    local total = #bubbles
    local active_idx = plugin.bubble_idx or 0
    if active_idx < 1 or active_idx > total then
        active_idx = 1
    end

    local native_rects = {}
    local screen_rects = {}
    for i = 1, total do
        local nrect = bubbleToNativeRect(bubbles[i], page_dim)
        native_rects[i] = nrect
        if nrect then
            screen_rects[i] = view:pageToScreenTransform(pageno, nrect)
        end
    end

    local dirty_rects = {}
    local active_native_rect = native_rects[active_idx]
    local active_screen_rect = screen_rects[active_idx]

    -- Double-contrast active bubble highlight border
    if active_screen_rect then
        local bx = active_screen_rect.x
        local by = active_screen_rect.y
        local bw = active_screen_rect.w
        local bh = active_screen_rect.h
        local pad = ACTIVE_OUTER_BORDER
        bb:paintBorder(bx - pad, by - pad, bw + pad * 2, bh + pad * 2, pad, Blitbuffer.COLOR_BLACK)
        bb:paintBorder(bx, by, bw, bh, 1, Blitbuffer.COLOR_WHITE)
        local border_dirty = clampRectToScreen(
            Geom:new{ x = bx - pad, y = by - pad, w = bw + pad * 2, h = bh + pad * 2 },
            screen_w,
            screen_h
        )
        if border_dirty then
            dirty_rects[#dirty_rects + 1] = border_dirty
        end
    end

    local face = Font:getFace("smallinfofont", BADGE_FONT_SIZE)

    -- Optional number badges (strictly OFF by default)
    if plugin.show_numbers == true then
        for i = 1, total do
            local srect = screen_rects[i]
            if srect then
                local label = tostring(i)
                local sz = RenderText:sizeUtf8Text(0, false, face, label)
                local pill_w = (sz and sz.x or 0) + BADGE_PAD_X * 2
                local pill_x = math.max(0, math.min(screen_w - pill_w, srect.x - 4))
                local pill_y = math.max(0, math.min(screen_h - BADGE_HEIGHT, srect.y - BADGE_HEIGHT + 6))
                local is_active = (i == active_idx)
                local bg = is_active and Blitbuffer.COLOR_BLACK or Blitbuffer.COLOR_WHITE
                local fg = is_active and Blitbuffer.COLOR_WHITE or Blitbuffer.COLOR_BLACK
                local border = is_active and Blitbuffer.COLOR_WHITE or Blitbuffer.COLOR_BLACK
                drawPillLabel(bb, label, pill_x, pill_y, BADGE_HEIGHT, BADGE_PAD_X, face, bg, fg, border)
                if is_active then
                    local badge_dirty = clampRectToScreen(
                        Geom:new{ x = pill_x, y = pill_y, w = pill_w, h = BADGE_HEIGHT },
                        screen_w,
                        screen_h
                    )
                    if badge_dirty then
                        dirty_rects[#dirty_rects + 1] = badge_dirty
                    end
                end
            end
        end
    end

    -- Floating opposite-side pop-up card
    if plugin.popup_hidden or not active_screen_rect or not active_native_rect then
        self.last_popup_rect = nil
    else
        local card = BubbleLayout.computePopupPlacement(
            active_screen_rect,
            page_screen_rect,
            screen_w,
            screen_h,
            plugin.popup_size
        )
        self.last_popup_rect = Geom:new{
            x = card.x,
            y = card.y,
            w = card.w,
            h = card.h,
        }
        local card_dirty = clampRectToScreen(
            Geom:new{
                x = card.x,
                y = card.y,
                w = card.w + CARD_SHADOW,
                h = card.h + CARD_SHADOW,
            },
            screen_w,
            screen_h
        )
        if card_dirty then
            dirty_rects[#dirty_rects + 1] = card_dirty
        end

        local inner_x = card.x + CARD_PAD
        local inner_y = card.y + CARD_PAD
        local card_inner_w = math.max(1, card.w - CARD_PAD * 2)
        local card_inner_h = math.max(1, card.h - CARD_PAD * 2)

        local zoom = BubbleLayout.computeCropZoom(
            active_native_rect.w,
            active_native_rect.h,
            card_inner_w,
            card_inner_h,
            view.state.zoom or 1.0
        )
        local crop_bb = self:_ensureCropBitmap(
            document,
            pageno,
            active_idx,
            active_native_rect,
            zoom,
            screen_w,
            screen_h,
            plugin.popup_size
        )

        -- Subtle 3px shadow, crisp white card, 2px black border
        bb:paintRect(card.x + CARD_SHADOW, card.y + CARD_SHADOW, card.w, card.h, Blitbuffer.COLOR_DARK_GRAY)
        bb:paintRect(card.x, card.y, card.w, card.h, Blitbuffer.COLOR_WHITE)
        bb:paintBorder(card.x, card.y, card.w, card.h, 2, Blitbuffer.COLOR_BLACK)

        if crop_bb then
            local bb_w = crop_bb:getWidth()
            local bb_h = crop_bb:getHeight()
            local blit_w = math.min(bb_w, card_inner_w)
            local blit_h = math.min(bb_h, card_inner_h)
            local src_x = math.floor((bb_w - blit_w) / 2)
            local src_y = math.floor((bb_h - blit_h) / 2)
            local dst_x = inner_x + math.floor((card_inner_w - blit_w) / 2)
            local dst_y = inner_y + math.floor((card_inner_h - blit_h) / 2)
            if document.sw_dithering then
                bb:ditherblitFrom(crop_bb, dst_x, dst_y, src_x, src_y, blit_w, blit_h)
            else
                bb:blitFrom(crop_bb, dst_x, dst_y, src_x, src_y, blit_w, blit_h)
            end
        end

        -- Counter pill (idx/total) anchored at bottom-right inside card
        local counter = string.format("%d/%d", active_idx, total)
        local csz = RenderText:sizeUtf8Text(0, false, face, counter)
        local counter_w = (csz and csz.x or 0) + BADGE_PAD_X * 2
        local counter_x = math.max(card.x + 4, card.x + card.w - counter_w - 6)
        local counter_y = math.max(card.y + 4, card.y + card.h - BADGE_HEIGHT - 6)
        drawPillLabel(
            bb,
            counter,
            counter_x,
            counter_y,
            BADGE_HEIGHT,
            BADGE_PAD_X,
            face,
            Blitbuffer.COLOR_WHITE,
            Blitbuffer.COLOR_BLACK,
            Blitbuffer.COLOR_BLACK
        )
    end

    self.last_dirty_rect = #dirty_rects > 0 and Geom.boundingBox(dirty_rects) or nil
end

return BubbleOverlay
