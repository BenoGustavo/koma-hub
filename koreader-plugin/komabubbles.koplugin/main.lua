local Dispatcher = require("dispatcher")
local Event = require("ui/event")
local InfoMessage = require("ui/widget/infomessage")
local UIManager = require("ui/uimanager")
local WidgetContainer = require("ui/widget/container/widgetcontainer")
local _ = require("gettext")

local BubbleLayout = require("bubble_layout")
local BubbleLoader = require("bubble_loader")
local BubbleOverlay = require("bubble_overlay")

local KomaBubbles = WidgetContainer:extend{
    name = "komabubbles",
}

function KomaBubbles:onDispatcherRegisterActions()
    Dispatcher:registerAction("komabubbles_toggle", {
        category = "none",
        event = "KomaBubblesToggle",
        title = _("KomaBubbles: Ativar/Desativar foco em balões"),
        paging = true,
    })
    Dispatcher:registerAction("komabubbles_toggle_numbers", {
        category = "none",
        event = "KomaBubblesToggleNumbers",
        title = _("KomaBubbles: Mostrar/Ocultar números nos balões"),
        paging = true,
    })
    Dispatcher:registerAction("komabubbles_toggle_popup", {
        category = "none",
        event = "KomaBubblesTogglePopup",
        title = _("KomaBubbles: Mostrar/Ocultar pop-up ampliado"),
        paging = true,
    })
end

function KomaBubbles:init()
    self:onDispatcherRegisterActions()

    if not self.ui
        or not self.ui.paging
        or not self.ui.document
        or not self.ui.document.info
        or not self.ui.document.info.configurable then
        return
    end

    self.enabled = G_reader_settings:isTrue("komabubbles_enabled")
    self.show_numbers = G_reader_settings:isTrue("komabubbles_show_numbers")
    self.popup_size = G_reader_settings:readSetting("komabubbles_popup_size") or "medium"

    self.loaded = nil
    self.current_page = nil
    self.current_bubbles = {}
    self.bubble_idx = 0
    self.popup_hidden = false
    self._saved_view = nil
    self._pending_nav_dir = nil
    self._orig_onGotoViewRel = nil

    self.overlay = BubbleOverlay:new{
        plugin = self,
        view = self.ui.view,
    }
    self.ui.view:registerViewModule("komabubbles", self.overlay)
    self.ui.menu:registerToMainMenu(self)
end

function KomaBubbles:_currentPage()
    if self.ui and self.ui.paging and self.ui.paging.current_page then
        return self.ui.paging.current_page
    end
    if self.ui and self.ui.view and self.ui.view.state and self.ui.view.state.page then
        return self.ui.view.state.page
    end
    return 1
end

function KomaBubbles:_requestUiRefresh(prev_dirty)
    UIManager:setDirty(self.ui, function()
        local cur = self.overlay and self.overlay.last_dirty_rect
        local reg = (prev_dirty and cur) and prev_dirty:combine(cur) or prev_dirty or cur
        return "ui", reg
    end)
end

function KomaBubbles:_refreshPageState(pageno, preserve_state)
    local page = pageno or self:_currentPage()
    self.current_page = page
    self.current_bubbles = self.loaded and BubbleLoader.getPageBubbles(self.loaded, page) or {}
    local keep = (preserve_state == true)
    if not keep then
        self.popup_hidden = false
    end
    if self.overlay then
        self.overlay:clearCache()
    end
    local count = #self.current_bubbles
    if count == 0 then
        self.bubble_idx = 0
    elseif keep and self.bubble_idx and self.bubble_idx >= 1 then
        if self.bubble_idx > count then
            self.bubble_idx = count
        end
    elseif self._pending_nav_dir == -1 then
        self.bubble_idx = count
    else
        self.bubble_idx = 1
    end
end

function KomaBubbles:_syncPageBoundary(new_page, prev_page, direction, fallback_idx)
    self.current_page = new_page
    self.current_bubbles = self.loaded and BubbleLoader.getPageBubbles(self.loaded, new_page) or {}
    local count = #self.current_bubbles
    local next_idx = BubbleLayout.resolvePageBoundary(direction, prev_page, new_page, count, fallback_idx)
    self.bubble_idx = next_idx
    if prev_page ~= new_page then
        self.popup_hidden = false
        if self.overlay then
            self.overlay:clearCache()
        end
    end
end

function KomaBubbles:_enterFocusViewMode()
    if self._saved_view then
        return
    end
    local doc = self.ui and self.ui.document
    if not doc or not doc.configurable then
        return
    end
    local sv = {
        zoom_mode = (self.ui.zooming and self.ui.zooming.zoom_mode) or (self.ui.view and self.ui.view.zoom_mode),
        normal_zoom_mode = self.ui.koptlistener and self.ui.koptlistener.normal_zoom_mode,
        kopt_zoom_mode_genus = doc.configurable.zoom_mode_genus,
        kopt_zoom_mode_type = doc.configurable.zoom_mode_type,
        kopt_page_scroll = (self.ui.view and self.ui.view.page_scroll) and 1 or 0,
        kopt_text_wrap = doc.configurable.text_wrap or 0,
    }
    self._saved_view = sv

    doc.configurable.text_wrap = 0
    if sv.kopt_text_wrap == 1 then
        self.ui:handleEvent(Event:new("ReZoom"))
    end
    self.ui:handleEvent(Event:new("SetZoomMode", "page", "koptlistener"))
    self.ui:handleEvent(Event:new("SetScrollMode", false))
end

function KomaBubbles:_restoreFocusViewMode()
    local sv = self._saved_view
    if not sv then
        return
    end
    local doc = self.ui and self.ui.document
    if doc and doc.configurable then
        doc.configurable.text_wrap = sv.kopt_text_wrap
        doc.configurable.zoom_mode_genus = sv.kopt_zoom_mode_genus
        doc.configurable.zoom_mode_type = sv.kopt_zoom_mode_type
    end
    if self.ui and self.ui.koptlistener then
        self.ui.koptlistener.normal_zoom_mode = sv.normal_zoom_mode
    end
    if self.ui then
        if sv.zoom_mode ~= nil then
            self.ui:handleEvent(Event:new("SetZoomMode", sv.zoom_mode, "koptlistener"))
        end
        if doc and doc.configurable then
            doc.configurable.page_scroll = sv.kopt_page_scroll
        end
        self.ui:handleEvent(Event:new("SetScrollMode", sv.kopt_page_scroll == 1))
        if sv.kopt_text_wrap == 1 then
            self.ui:handleEvent(Event:new("ReZoom"))
        end
    end
    self._saved_view = nil
end

function KomaBubbles:_buildSizeSubmenu()
    local presets = {
        { id = "compact", label = _("Compacto") },
        { id = "medium", label = _("Médio") },
        { id = "large", label = _("Grande") },
    }
    local items = {}
    for _, preset in ipairs(presets) do
        local pid = preset.id
        items[#items + 1] = {
            text = preset.label,
            checked_func = function()
                return (self.popup_size or "medium") == pid
            end,
            callback = function()
                self.popup_size = pid
                G_reader_settings:saveSetting("komabubbles_popup_size", pid)
                if self.overlay then
                    self.overlay:clearCache()
                end
                UIManager:setDirty(self.ui, "ui")
            end,
        }
    end
    return items
end

function KomaBubbles:addToMainMenu(menu_items)
    menu_items.komabubbles = {
        text_func = function()
            if not self.loaded then
                return _("KomaBubbles (sem mapa)")
            end
            if self.enabled then
                return string.format(_("KomaBubbles (%d balões)"), self.loaded.total_bubbles or 0)
            end
            return _("KomaBubbles (desativado)")
        end,
        sorting_hint = "typeset",
        sub_item_table = {
            {
                text = _("Ativar foco em balões"),
                checked_func = function()
                    return self.enabled == true
                end,
                callback = function()
                    self:onKomaBubblesToggle()
                end,
            },
            {
                text = _("Mostrar números nos balões"),
                checked_func = function()
                    return self.show_numbers == true
                end,
                callback = function()
                    self:onKomaBubblesToggleNumbers()
                end,
            },
            {
                text = _("Mostrar pop-up ampliado"),
                enabled_func = function()
                    return self.enabled == true and self.loaded ~= nil
                end,
                checked_func = function()
                    return not self.popup_hidden
                end,
                callback = function()
                    self:onKomaBubblesTogglePopup()
                end,
            },
            {
                text = _("Tamanho do pop-up"),
                sub_item_table = self:_buildSizeSubmenu(),
            },
            {
                text_func = function()
                    if not self.loaded then
                        return _("Status: nenhum mapa encontrado")
                    end
                    return string.format(
                        _("Status: %s (%d balões em %d págs.)"),
                        tostring(self.loaded.source or "mapa"),
                        self.loaded.total_bubbles or 0,
                        self.loaded.total_pages_with_bubbles or 0
                    )
                end,
                enabled = false,
            },
        },
    }
end

function KomaBubbles:onKomaBubblesToggle()
    if not self.overlay then
        return
    end
    self.enabled = not self.enabled
    G_reader_settings:saveSetting("komabubbles_enabled", self.enabled)
    if self.enabled then
        if self.loaded then
            self:_enterFocusViewMode()
            self:_refreshPageState(self:_currentPage())
        else
            UIManager:show(InfoMessage:new{
                text = _("Nenhum mapa de balões encontrado para este arquivo."),
                timeout = 2,
            })
        end
    else
        self:_restoreFocusViewMode()
        self.overlay:clearCache()
    end
    UIManager:setDirty(self.ui, "ui")
end

function KomaBubbles:onKomaBubblesToggleNumbers()
    if not self.overlay then
        return
    end
    self.show_numbers = not self.show_numbers
    G_reader_settings:saveSetting("komabubbles_show_numbers", self.show_numbers)
    UIManager:setDirty(self.ui, "ui")
end

function KomaBubbles:onKomaBubblesTogglePopup()
    if not self.overlay then
        return
    end
    if not (self.enabled and self.loaded) then
        return
    end
    local prev_dirty = self.overlay.last_dirty_rect
    self.popup_hidden = not self.popup_hidden
    self:_requestUiRefresh(prev_dirty)
end

function KomaBubbles:onReaderReady()
    if not self.overlay then
        return
    end
    local doc = self.ui.document
    self.loaded = BubbleLoader.loadForFile(doc.file, doc:getPageCount())

    if self.ui.paging and not self._orig_onGotoViewRel then
        local plugin = self
        self._orig_onGotoViewRel = self.ui.paging.onGotoViewRel
        self.ui.paging.onGotoViewRel = function(paging, diff, no_page_turn)
            if no_page_turn or (diff ~= 1 and diff ~= -1) then
                return plugin._orig_onGotoViewRel(paging, diff, no_page_turn)
            end
            if not (plugin.enabled and plugin.loaded) then
                return plugin._orig_onGotoViewRel(paging, diff, no_page_turn)
            end
            local count = plugin.current_bubbles and #plugin.current_bubbles or 0
            local step
            if diff > 0 then
                step = BubbleLayout.stepForward(plugin.bubble_idx, count)
            else
                step = BubbleLayout.stepBackward(plugin.bubble_idx, count)
            end
            if step.action == "bubble" then
                local prev_dirty = plugin.overlay and plugin.overlay.last_dirty_rect
                plugin.bubble_idx = step.next_idx
                plugin.popup_hidden = false
                plugin:_requestUiRefresh(prev_dirty)
                return true
            end
            local dir = diff > 0 and 1 or -1
            local prev_page = paging.current_page
            local fallback_idx = plugin.bubble_idx
            plugin._pending_nav_dir = dir
            local ok, res = pcall(plugin._orig_onGotoViewRel, paging, diff, no_page_turn)
            plugin._pending_nav_dir = nil
            if not ok then
                error(res)
            end
            local new_page = paging.current_page
            plugin:_syncPageBoundary(new_page, prev_page, dir, fallback_idx)
            return res
        end
    end

    self.ui:registerTouchZones({
        {
            id = "komabubbles_popup_tap",
            ges = "tap",
            screen_zone = {
                ratio_x = 0,
                ratio_y = 0,
                ratio_w = 1,
                ratio_h = 1,
            },
            overrides = {
                "tap_forward",
                "tap_backward",
            },
            handler = function(ges)
                if self.enabled
                    and self.loaded
                    and not self.popup_hidden
                    and self.overlay
                    and self.overlay.last_popup_rect
                    and ges
                    and ges.pos
                    and self.overlay.last_popup_rect:contains(ges.pos) then
                    local prev_dirty = self.overlay.last_dirty_rect
                    self.popup_hidden = true
                    self:_requestUiRefresh(prev_dirty)
                    return true
                end
                return false
            end,
        },
    })

    if self.enabled and self.loaded then
        self:_enterFocusViewMode()
        self:_refreshPageState(self:_currentPage())
    end
end

function KomaBubbles:onPageUpdate(pageno)
    if not self.overlay then
        return
    end
    local page = pageno or self:_currentPage()
    local preserve = (page == self.current_page and self._pending_nav_dir == nil)
    self:_refreshPageState(page, preserve)
end

function KomaBubbles:onSetDimensions()
    if not self.overlay then
        return
    end
    self.overlay:clearCache()
    self:_refreshPageState(self:_currentPage(), true)
end

function KomaBubbles:onSaveSettings()
    if self._saved_view and self.ui and self.ui.doc_settings then
        local sv = self._saved_view
        local ds = self.ui.doc_settings
        ds:saveSetting("zoom_mode", sv.zoom_mode)
        ds:saveSetting("normal_zoom_mode", sv.normal_zoom_mode)
        ds:saveSetting("kopt_zoom_mode_genus", sv.kopt_zoom_mode_genus)
        ds:saveSetting("kopt_zoom_mode_type", sv.kopt_zoom_mode_type)
        ds:saveSetting("kopt_page_scroll", (sv.kopt_page_scroll == 1) and 1 or 0)
        ds:saveSetting("kopt_text_wrap", (sv.kopt_text_wrap == 1) and 1 or 0)
    end
end

function KomaBubbles:onCloseDocument()
    if not self.overlay then
        return
    end
    if self.ui and self.ui.paging and self._orig_onGotoViewRel then
        self.ui.paging.onGotoViewRel = self._orig_onGotoViewRel
        self._orig_onGotoViewRel = nil
    end
    self.overlay:clearCache()
end

function KomaBubbles:onCloseWidget()
    if not self.overlay then
        return
    end
    self._saved_view = nil
end

return KomaBubbles
