const DEFAULT_PREFS = {
  theme: localStorage.getItem("komahub_theme") || "sumi",
  accent: localStorage.getItem("komahub_accent") || "vermilion",
  grid_density: localStorage.getItem("komahub_density") || "comfortable",
  show_dashboard_stats: true,
  default_reading_direction: "rtl",
  reader_default_mode: "rtl",
  reader_default_fit: "fit-height",
  reader_default_filter: "none",
  reader_auto_next_chapter: true,
  converter_default_preset: "koreader",
  converter_default_format: "cbz",
  converter_default_quality: 88,
  converter_default_max_mb: null,
  default_language: "pt-BR",
  server_display_name: "KomaHub",
  generate_bubbles_on_export: false,
  bubble_default_confidence: 0.35,
  bubble_include_free_text: false,
};

const state = {
  prefs: { ...DEFAULT_PREFS },
  filtersOpen: false,
  selectMode: false,
  selectedSeriesIds: new Set(),
  activeVolumesData: null,
  activeVolCoverTarget: null,
  editingChapterId: null,
  bookmarks: [],
  series: [],
  libraries: [],
  categories: [],
  readingLists: [],
  profiles: [],
  activeProfileId: Number(localStorage.getItem("komahub_profile_id") || "1") || 1,
  filters: {
    query: "",
    libraryId: null,
    categoryId: null,
    readStatus: "all",
    favoriteOnly: false,
    status: "",
    sort: "updated_desc",
  },
  presets: [],
  exports: [],
  feeds: [],
  connectors: [],
  targets: [],
  jobs: [],
  watches: [],
  watchGenerateBubbles: null,
  watchGenerateBubblesDirty: false,
  watchBubbleConfidence: null,
  watchIncludeFreeText: null,
  pluginRepos: [],
  activePluginSettings: null,
  activeSeries: null,
  activeProgressMap: {},
  selectedPresetId: "koreader",
  convMode: "single",
  opdsHistory: [],
  activeOpdsFeedId: null,
  activeConnector: null,
  activeWork: null,
  activeWorkChapters: [],
  editor: {
    chapterId: null,
    pages: [],
    order: [],
  },
  reader: {
    seriesId: null,
    seriesTitle: "",
    chapters: [],
    chapterId: null,
    pages: [],
    index: 0,
    mode: "rtl",
    fit: "fit-height",
    filter: "none",
    panelsCache: {},
    panelIdx: 0,
  },
  jobPoller: null,
  localImportPreview: null,
  activeLocalImportJobId: null,
  lastHandledJobId: null,
  activeSidebarJobId: null,
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatBytes(bytes) {
  if (!bytes) return "0 KB";
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  if (bytes >= 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function formatNumber(n) {
  return Number(n || 0).toLocaleString("pt-BR");
}

function toast(msg, kind = "ok") {
  const root = $("#toast-root");
  if (!root) return;
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  if (kind === "error") el.setAttribute("role", "alert");
  const text = document.createElement("span");
  text.className = "toast-msg";
  text.textContent = msg;
  const closeBtn = document.createElement("button");
  closeBtn.type = "button";
  closeBtn.className = "toast-close";
  closeBtn.setAttribute("aria-label", "Fechar aviso");
  closeBtn.innerHTML = "&times;";
  const dismiss = () => el.remove();
  closeBtn.onclick = dismiss;
  el.append(text, closeBtn);
  root.appendChild(el);
  if (kind !== "error") {
    let timer = setTimeout(dismiss, 4200);
    el.addEventListener("mouseenter", () => clearTimeout(timer));
    el.addEventListener("mouseleave", () => { timer = setTimeout(dismiss, 2200); });
  }
}

function renderInlineProgress(el, message, opts = {}) {
  if (!el) return;
  if (opts.clear) {
    el.innerHTML = "";
    return;
  }
  const hasPct = typeof opts.pct === "number" && Number.isFinite(opts.pct);
  const clamped = hasPct ? Math.max(0, Math.min(100, Math.round(opts.pct))) : 0;
  const indeterminate = opts.indeterminate ?? !hasPct;
  const pctLabel = hasPct ? `<span class="tabular accent-text"><strong>${clamped}%</strong></span>` : "";
  const cancelHtml =
    typeof opts.onCancel === "function" && !opts.error
      ? `<button type="button" class="btn btn-danger btn-xs" data-inline-cancel="1">Cancelar</button>`
      : "";
  const cls = opts.error ? "inline-progress error" : "inline-progress";
  const barHtml = opts.error
    ? ""
    : `<div class="progress-track"><div class="progress-fill${indeterminate ? " indeterminate" : ""}" style="width:${indeterminate ? 38 : clamped}%"></div></div>`;
  const rightMeta = pctLabel || cancelHtml ? `<div class="btn-group" style="gap:8px;flex-shrink:0;">${pctLabel}${cancelHtml}</div>` : "";
  el.innerHTML = `<div class="${cls}"><div class="inline-progress-head"><span class="truncate">${esc(message)}</span>${rightMeta}</div>${barHtml}</div>`;
  if (typeof opts.onCancel === "function" && !opts.error) {
    const cancelBtn = el.querySelector("[data-inline-cancel]");
    if (cancelBtn) {
      cancelBtn.onclick = async () => {
        cancelBtn.disabled = true;
        cancelBtn.textContent = "Cancelando...";
        try {
          await opts.onCancel();
        } catch (err) {
          toast(err.message || "Não foi possível cancelar.", "error");
        }
      };
    }
  }
}

async function pollJobUntilDone(jobId, onTick) {
  while (true) {
    const job = await api(`/api/jobs/${encodeURIComponent(jobId)}`);
    if (typeof onTick === "function") onTick(job);
    if (job.status === "completed") return job;
    if (job.status === "failed") throw new Error(job.error || job.message || "Falha ao executar tarefa.");
    if (job.status === "cancelled") throw new Error("Operação cancelada.");
    await new Promise((r) => setTimeout(r, 350));
  }
}

function uploadFormWithProgress(url, formData, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url, true);
    xhr.setRequestHeader("X-KomaHub-Profile", String(state.activeProfileId || 1));
    xhr.upload.onprogress = (ev) => {
      if (ev.lengthComputable && typeof onProgress === "function") {
        onProgress(ev.loaded, ev.total);
      }
    };
    xhr.onload = () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch {}
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(data ?? xhr.responseText);
      } else {
        const detail = data && data.detail
          ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail))
          : (xhr.statusText || `Erro HTTP ${xhr.status}`);
        reject(new Error(detail));
      }
    };
    xhr.onerror = () => reject(new Error("Erro de rede ao enviar arquivos."));
    xhr.send(formData);
  });
}

async function api(url, opts = {}) {
  const headers = new Headers(opts.headers || {});
  headers.set("X-KomaHub-Profile", String(state.activeProfileId || 1));
  if (typeof opts.body === "string" && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const res = await fetch(url, { ...opts, headers });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const data = await res.json();
      detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail ?? data);
    } catch {}
    throw new Error(detail);
  }
  const ct = res.headers.get("content-type") || "";
  return ct.includes("application/json") ? res.json() : res.text();
}

// ---- Multi-User Local Profiles ----

async function loadProfiles() {
  state.profiles = await api("/api/profiles");
  if (!state.profiles.some((p) => p.id === state.activeProfileId)) {
    state.activeProfileId = state.profiles[0]?.id || 1;
    localStorage.setItem("komahub_profile_id", String(state.activeProfileId));
  }
  const sel = $("#profile-select");
  sel.innerHTML = state.profiles
    .map((p) => `<option value="${p.id}">${esc(p.name)}</option>`)
    .join("");
  sel.value = String(state.activeProfileId);
  const activeProf = state.profiles.find((p) => p.id === state.activeProfileId);
  const statsLbl = $("#stats-profile-label");
  if (statsLbl && activeProf) statsLbl.textContent = activeProf.name;
  renderSettingsProfiles();
}

function renderSettingsProfiles() {
  const el = $("#settings-profiles-list");
  if (!el) return;
  el.innerHTML = state.profiles
    .map(
      (p) => `
      <div class="list-item">
        <div class="list-item-main">
          <div class="list-item-title">${esc(p.name)} ${p.id === state.activeProfileId ? `<span class="tag tag-accent">Ativo</span>` : ""}</div>
          <div class="list-item-sub">ID #${p.id}${p.id === 1 ? " • Perfil principal" : ""}</div>
        </div>
        <div class="btn-group">
          ${p.id !== state.activeProfileId ? `<button class="btn btn-secondary btn-xs" data-switch-prof="${p.id}">Ativar</button>` : ""}
          ${p.id !== 1 ? `<button type="button" class="btn btn-danger btn-xs" data-del-prof="${p.id}" aria-label="Remover perfil ${esc(p.name)}">&times;</button>` : ""}
        </div>
      </div>`
    )
    .join("");

  $$("[data-switch-prof]").forEach((b) => {
    b.onclick = async () => {
      $("#profile-select").value = b.dataset.switchProf;
      $("#profile-select").dispatchEvent(new Event("change"));
    };
  });
  $$("[data-del-prof]").forEach((b) => {
    b.onclick = async () => {
      const ok = await uiConfirm({
        title: "Remover perfil local",
        message: "Remover este perfil local e todo o progresso de leitura associado a ele?",
        confirmLabel: "Remover perfil",
        danger: true,
      });
      if (!ok) return;
      await api(`/api/profiles/${b.dataset.delProf}`, { method: "DELETE" });
      toast("Perfil removido");
      await loadProfiles();
    };
  });
}

$("#profile-select").addEventListener("change", async (e) => {
  state.activeProfileId = Number(e.target.value) || 1;
  localStorage.setItem("komahub_profile_id", String(state.activeProfileId));
  const activeProf = state.profiles.find((p) => p.id === state.activeProfileId);
  if (activeProf) {
    toast(`Perfil alterado para "${activeProf.name}"`);
    const statsLbl = $("#stats-profile-label");
    if (statsLbl) statsLbl.textContent = activeProf.name;
  }
  await Promise.all([loadDashboard(), loadLibrary()]);
  if (state.activeSeries) await openSeriesDetail(state.activeSeries.id);
  if ($("#view-lists").classList.contains("active")) await loadListsView();
});

async function promptAddProfile() {
  const name = await uiPrompt({
    title: "Novo perfil local",
    message: "Cada perfil mantém progresso, favoritos, marcadores e estatísticas independentes.",
    label: "Nome do perfil",
    placeholder: "Ex: Convidado, Ana, Trabalho",
    confirmLabel: "Criar perfil",
  });
  if (!name || !name.trim()) return;
  try {
    const created = await api("/api/profiles", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: name.trim() }),
    });
    state.activeProfileId = created.id;
    localStorage.setItem("komahub_profile_id", String(created.id));
    await loadProfiles();
    toast(`Perfil "${created.name}" criado e ativado!`);
    await Promise.all([loadDashboard(), loadLibrary()]);
    if (state.activeSeries) await openSeriesDetail(state.activeSeries.id);
  } catch (err) {
    toast(err.message, "error");
  }
}

$("#btn-add-profile").addEventListener("click", promptAddProfile);
$("#btn-settings-add-profile").addEventListener("click", promptAddProfile);

// ---- Mobile Drawer, Navigation, Deep-Linking & Segmented Sub-Tabs ----

function setMobileNavOpen(open) {
  const shell = $("#app-shell");
  const btn = $("#btn-mobile-menu");
  if (!shell) return;
  shell.classList.toggle("nav-open", !!open);
  if (btn) btn.setAttribute("aria-expanded", open ? "true" : "false");
  if (open) {
    setTimeout(() => $("#btn-close-mobile-menu")?.focus(), 20);
  }
}

$("#btn-mobile-menu")?.addEventListener("click", () => {
  setMobileNavOpen(!$("#app-shell")?.classList.contains("nav-open"));
});
$("#btn-close-mobile-menu")?.addEventListener("click", () => {
  setMobileNavOpen(false);
  $("#btn-mobile-menu")?.focus();
});
$("#sidebar-backdrop")?.addEventListener("click", () => setMobileNavOpen(false));
$("#btn-mobile-cmdk")?.addEventListener("click", () => openCmdk());
$("#btn-mobile-theme")?.addEventListener("click", () => $("#btn-quick-theme")?.click());

let _isApplyingHistory = false;
function syncUrlState(view, seriesId = null, replace = false) {
  if (_isApplyingHistory) return;
  const params = new URLSearchParams();
  if (view && view !== "library") params.set("view", view);
  if (view === "library" && seriesId) params.set("series", String(seriesId));
  const qs = params.toString();
  const nextUrl = qs ? `${window.location.pathname}?${qs}` : window.location.pathname;
  const currentUrl = `${window.location.pathname}${window.location.search}`;
  if (nextUrl === currentUrl) return;
  const stateObj = { view: view || "library", seriesId: seriesId || null };
  if (replace) history.replaceState(stateObj, "", nextUrl);
  else history.pushState(stateObj, "", nextUrl);
}

function activateSubtab(group, tabId) {
  const bar = document.querySelector(`[data-subtab-group="${group}"]`);
  if (!bar) return;
  bar.querySelectorAll("[data-subtab]").forEach((b) => {
    const active = b.dataset.subtab === tabId;
    b.classList.toggle("active", active);
    b.setAttribute("aria-selected", active ? "true" : "false");
  });
  const section = bar.closest("section");
  if (!section) return;
  section.querySelectorAll(".subpane").forEach((p) => p.classList.toggle("active", p.id === `pane-${tabId}`));
}

$$("[data-subtab-group]").forEach((bar) => {
  bar.setAttribute("role", "tablist");
  const group = bar.dataset.subtabGroup;
  bar.querySelectorAll("[data-subtab]").forEach((btn) => {
    btn.setAttribute("role", "tab");
    btn.setAttribute("aria-selected", btn.classList.contains("active") ? "true" : "false");
    btn.addEventListener("click", () => {
      activateSubtab(group, btn.dataset.subtab);
      if (btn.dataset.subtab === "lists-bookmarks") loadBookmarks();
      if (btn.dataset.subtab === "explore-opds") loadOpdsFeeds();
      if (btn.dataset.subtab === "explore-monitor") loadWatches();
      if (btn.dataset.subtab === "explore-repos") loadPluginRepos();
      if (btn.dataset.subtab === "cfg-system") { loadSystemInfo(); renderSettingsProfiles(); }
      if (btn.dataset.subtab === "cfg-automation") { loadGlobalSchedule(); loadExportTargets().then(() => loadWatchAutomation()); }
    });
  });
});

function switchView(name, opts = {}) {
  $$(".nav-item").forEach((b) => {
    const active = b.dataset.view === name;
    b.classList.toggle("active", active);
    if (active) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  });
  $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${name}`));
  setMobileNavOpen(false);
  if (name !== "library") {
    syncUrlState(name, null, !!opts.replaceHistory);
  } else if (!opts.keepSeries) {
    state.activeSeries = null;
    $("#series-detail")?.classList.add("hidden");
    $("#library-view-header")?.classList.remove("hidden");
    $("#dashboard-strip")?.classList.remove("hidden");
    $("#quick-shelf-bar")?.classList.remove("hidden");
    $("#library-filters-bar")?.classList.toggle("hidden", !state.filtersOpen);
    $("#library-grid")?.classList.remove("hidden");
    syncUrlState("library", null, !!opts.replaceHistory);
  }
  if (name === "library") { loadDashboard(); loadLibrariesAndCategories(); }
  if (name === "lists") loadListsView();
  if (name === "converter") { refreshConverterView(); window.KomaBubblesUI?.refreshStatus(); }
  if (name === "explore") { loadPlugins(); loadOpdsFeeds(); loadWatches(); loadPluginRepos(); }
  if (name === "koreader") { loadServerInfo(); loadKosyncActivity(); window.KomaBubblesUI?.refreshStatus(); }
  if (name === "settings") {
    populateSettingsForm();
    loadSystemInfo();
    renderSettingsProfiles();
    loadGlobalSchedule();
    loadExportTargets().then(() => loadWatchAutomation());
    window.KomaBubblesUI?.refreshStatus();
  }
}

window.addEventListener("popstate", () => {
  _isApplyingHistory = true;
  try {
    const params = new URLSearchParams(window.location.search);
    const view = params.get("view") || "library";
    const sid = Number(params.get("series") || "");
    if (view === "library" && sid > 0) {
      switchView("library", { keepSeries: true, replaceHistory: true });
      openSeriesDetail(sid, { replaceHistory: true });
    } else if (["library", "converter", "lists", "explore", "koreader", "settings"].includes(view)) {
      switchView(view, { replaceHistory: true });
    }
  } finally {
    _isApplyingHistory = false;
  }
});

$$(".nav-item").forEach((btn) => btn.addEventListener("click", () => switchView(btn.dataset.view)));
$$("[data-jump]").forEach((btn) => {
  const activate = () => switchView(btn.dataset.jump);
  btn.addEventListener("click", activate);
  btn.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); activate(); }
  });
});
$$("[data-jump-setting]").forEach((btn) => {
  btn.addEventListener("click", () => {
    switchView("settings");
    activateSubtab("settings", btn.dataset.jumpSetting);
  });
});

// ---- Accessible Modals, Focus Trap & Reusable Confirm/Prompt Dialog ----

const _modalStack = [];
const _FOCUSABLE_SEL = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

function _getFocusable(container) {
  return Array.from(container.querySelectorAll(_FOCUSABLE_SEL)).filter(
    (el) => el.offsetParent !== null && !el.closest(".hidden")
  );
}

function openModal(id) {
  const bd = $(`#${id}`);
  if (!bd) return;
  const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  bd.classList.remove("hidden");
  const idx = _modalStack.findIndex((m) => m.id === id);
  if (idx >= 0) _modalStack.splice(idx, 1);
  _modalStack.push({ id, opener });
  requestAnimationFrame(() => {
    const dialog = bd.querySelector(".modal") || bd;
    const focusables = _getFocusable(dialog);
    const preferred = dialog.querySelector("input:not([type=hidden]):not([disabled]), textarea:not([disabled]), select:not([disabled])");
    (preferred || focusables[0] || dialog).focus?.();
  });
}

function closeModal(id) {
  const bd = $(`#${id}`);
  if (!bd) return;
  bd.classList.add("hidden");
  const idx = _modalStack.findIndex((m) => m.id === id);
  const popped = idx >= 0 ? _modalStack.splice(idx, 1)[0] : null;
  if (popped?.opener && document.contains(popped.opener)) {
    popped.opener.focus?.();
  }
}

let _dialogResolver = null;
function _finishDialog(val) {
  const res = _dialogResolver;
  _dialogResolver = null;
  closeModal("modal-dialog");
  if (res) res(val);
}

function uiConfirm({ title = "Confirmar ação", message = "", confirmLabel = "Confirmar", cancelLabel = "Cancelar", danger = false } = {}) {
  return new Promise((resolve) => {
    if (_dialogResolver) _finishDialog(false);
    _dialogResolver = resolve;
    $("#dialog-title").textContent = title;
    $("#dialog-message").textContent = message;
    $("#dialog-message").classList.toggle("hidden", !message);
    $("#dialog-input-wrap").classList.add("hidden");
    const okBtn = $("#btn-dialog-confirm");
    const cancelBtn = $("#btn-dialog-cancel");
    okBtn.textContent = confirmLabel;
    okBtn.className = `btn ${danger ? "btn-danger" : "btn-primary"}`;
    cancelBtn.textContent = cancelLabel;
    okBtn.onclick = () => _finishDialog(true);
    cancelBtn.onclick = () => _finishDialog(false);
    $("#btn-dialog-close").onclick = () => _finishDialog(false);
    openModal("modal-dialog");
    requestAnimationFrame(() => (danger ? cancelBtn : okBtn).focus());
  });
}

function uiPrompt({ title = "Informar valor", message = "", label = "Nome", placeholder = "", defaultValue = "", confirmLabel = "Salvar", cancelLabel = "Cancelar" } = {}) {
  return new Promise((resolve) => {
    if (_dialogResolver) _finishDialog(null);
    _dialogResolver = resolve;
    $("#dialog-title").textContent = title;
    $("#dialog-message").textContent = message;
    $("#dialog-message").classList.toggle("hidden", !message);
    $("#dialog-input-wrap").classList.remove("hidden");
    $("#dialog-input-label").textContent = label;
    const input = $("#dialog-input");
    input.placeholder = placeholder;
    input.value = defaultValue;
    const okBtn = $("#btn-dialog-confirm");
    const cancelBtn = $("#btn-dialog-cancel");
    okBtn.textContent = confirmLabel;
    okBtn.className = "btn btn-primary";
    cancelBtn.textContent = cancelLabel;
    const submit = () => _finishDialog(input.value);
    okBtn.onclick = submit;
    cancelBtn.onclick = () => _finishDialog(null);
    $("#btn-dialog-close").onclick = () => _finishDialog(null);
    input.onkeydown = (e) => {
      if (e.key !== "Enter" || e.shiftKey || e.ctrlKey || e.metaKey || e.altKey) return;
      e.preventDefault();
      if (e.isComposing || e.keyCode === 229) return;
      if (!e.repeat) submit();
    };
    openModal("modal-dialog");
    requestAnimationFrame(() => { input.focus(); input.select(); });
  });
}

document.addEventListener("keydown", (e) => {
  const top = _modalStack[_modalStack.length - 1];
  if (e.key === "Tab" && top) {
    const bd = $(`#${top.id}`);
    const dialog = bd?.querySelector(".modal") || bd;
    if (dialog) {
      const items = _getFocusable(dialog);
      if (items.length) {
        const first = items[0];
        const last = items[items.length - 1];
        if (e.shiftKey && (document.activeElement === first || !dialog.contains(document.activeElement))) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && (document.activeElement === last || !dialog.contains(document.activeElement))) {
          e.preventDefault();
          first.focus();
        }
      }
    }
    return;
  }

  if (e.key === "Escape") {
    if (top) {
      e.preventDefault();
      if (top.id === "modal-dialog") {
        _finishDialog($("#dialog-input-wrap").classList.contains("hidden") ? false : null);
      } else if (top.id === "modal-bubble-editor") {
        $("#btn-bubble-close")?.click();
      } else if (top.id === "modal-reader") {
        if (document.fullscreenElement) document.exitFullscreen?.().catch(() => {});
        closeModal("modal-reader");
        if (state.activeSeries) openSeriesDetail(state.activeSeries.id, { replaceHistory: true });
        loadDashboard();
      } else {
        closeModal(top.id);
      }
    } else if ($("#app-shell")?.classList.contains("nav-open")) {
      setMobileNavOpen(false);
      $("#btn-mobile-menu")?.focus();
    } else {
      // Close any open chapter row overflow menus on Escape
      $$("details.row-menu[open]").forEach((d) => { d.open = false; });
    }
  }
});

// Close open chapter row menus when clicking outside
document.addEventListener("click", (e) => {
  $$("details.row-menu[open]").forEach((d) => {
    if (!d.contains(e.target)) d.open = false;
  });
});

// Password show/hide visibility toggle
document.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-toggle-password]");
  if (!btn) return;
  const input = document.getElementById(btn.dataset.togglePassword);
  if (!input) return;
  const reveal = input.type === "password";
  input.type = reveal ? "text" : "password";
  btn.setAttribute("aria-pressed", reveal ? "true" : "false");
  btn.setAttribute("aria-label", reveal ? "Ocultar senha" : "Mostrar senha");
});

const ZOOM_SVG = `<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3M11 8v6M8 11h6"/></svg>`;
const EYE_SVG = `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></svg>`;

function openCoverZoom(src, title = "Capa", subtitle = "") {
  if (!src) return;
  $("#cover-zoom-img").src = src;
  $("#cover-zoom-title").textContent = title || "Capa";
  $("#cover-zoom-sub").textContent = subtitle || "";
  openModal("modal-cover-zoom");
}

// Delegated click handler so any cover/thumb with data-zoom-src opens lightbox cleanly
document.addEventListener("click", (e) => {
  const trigger = e.target.closest("[data-zoom-src]");
  if (!trigger) return;
  e.preventDefault();
  e.stopPropagation();
  openCoverZoom(trigger.dataset.zoomSrc, trigger.dataset.zoomTitle || "Capa", trigger.dataset.zoomSub || "");
});

$$("[data-close-modal]").forEach((btn) => btn.addEventListener("click", () => closeModal(btn.dataset.closeModal)));
$$(".modal-backdrop").forEach((bd) => {
  bd.addEventListener("click", (e) => {
    if (e.target !== bd) return;
    if (bd.id === "modal-dialog") {
      _finishDialog($("#dialog-input-wrap").classList.contains("hidden") ? false : null);
    } else if (bd.id === "modal-bubble-editor") {
      $("#btn-bubble-close")?.click();
    } else {
      closeModal(bd.id);
    }
  });
});

// ---- Dashboard ----

async function loadDashboard() {
  const d = await api("/api/dashboard");
  $("#stat-series").textContent = formatNumber(d.total_series);
  $("#stat-chapters").textContent = formatNumber(d.total_chapters);
  $("#stat-pages").textContent = formatNumber(d.total_pages);
  $("#stat-saved").textContent = d.total_saved_bytes > 0
    ? `${formatBytes(d.total_saved_bytes)} (-${d.average_savings_percent}%)`
    : "0 MB";

  const wrap = $("#continue-reading-wrap");
  if (!d.continue_reading || !d.continue_reading.length) {
    wrap.classList.add("hidden");
    return;
  }
  wrap.classList.remove("hidden");
  $("#continue-reading-list").innerHTML = d.continue_reading
    .map(
      (item, idx) => `
      <div class="continue-card" data-cont-idx="${idx}" role="button" tabindex="0">
        ${item.has_cover ? `<img class="opds-thumb zoomable-thumb" src="/api/series/${item.series_id}/cover" data-zoom-src="/api/series/${item.series_id}/cover" data-zoom-title="${esc(item.series_title)}" data-zoom-sub="${esc(item.label)}" title="Ampliar capa" alt="" />` : ""}
        <div class="list-item-main">
          <div class="list-item-title">${esc(item.series_title)}</div>
          <div class="list-item-sub">${esc(item.label)}</div>
          <div class="row-between small" style="margin-top:6px;">
            <span class="tag ${item.source === "koreader" ? "tag-ok" : "tag-accent"}">${item.source === "koreader" ? "KOReader Sync" : "Leitor Web"}</span>
            <span class="tabular">${Math.round(item.percent)}%</span>
          </div>
          <div class="progress-track" style="margin-top:5px;"><div class="progress-fill" style="width:${item.percent}%"></div></div>
        </div>
      </div>`
    )
    .join("");

  $$("[data-cont-idx]").forEach((el) => {
    const activate = async () => {
      const item = d.continue_reading[Number(el.dataset.contIdx)];
      await openSeriesDetail(item.series_id);
      if (item.source === "web" && item.chapter_id) {
        openWebReader(item.series_id, item.chapter_id, `${item.series_title} — ${item.label}`);
      }
    };
    el.onclick = activate;
    el.onkeydown = (e) => {
      if (e.key === "Enter" || e.key === " ") { e.preventDefault(); activate(); }
    };
  });
}

// ---- Libraries, Categories & Library Filters ----

async function loadLibrariesAndCategories() {
  const [libs, cats] = await Promise.all([api("/api/libraries"), api("/api/categories")]);
  state.libraries = libs;
  state.categories = cats;
  renderFilterPills();
}

function renderFilterPills() {
  const libBox = $("#libraries-pills");
  libBox.innerHTML =
    `<button class="filter-pill ${state.filters.libraryId === null ? "active" : ""}" data-lib-filter="">Todas</button>` +
    state.libraries
      .map(
        (l) => `
        <button class="filter-pill ${state.filters.libraryId === l.id ? "active" : ""}" data-lib-filter="${l.id}">
          <span>${esc(l.name)} (${l.series_count})</span>
          ${l.id !== 1 ? `<span class="pill-del" data-del-lib="${l.id}" title="Excluir biblioteca">&times;</span>` : ""}
        </button>`
      )
      .join("");

  const catBox = $("#categories-pills");
  catBox.innerHTML =
    `<button class="filter-pill ${state.filters.categoryId === null ? "active" : ""}" data-cat-filter="">Todas</button>` +
    state.categories
      .map(
        (c) => `
        <button class="filter-pill ${state.filters.categoryId === c.id ? "active" : ""}" data-cat-filter="${c.id}">
          <span>${esc(c.name)} (${c.series_count})</span>
          <span class="pill-del" data-del-cat="${c.id}" title="Excluir categoria">&times;</span>
        </button>`
      )
      .join("");

  $$("[data-lib-filter]").forEach((btn) => {
    btn.onclick = (e) => {
      if (e.target.dataset.delLib) return;
      state.filters.libraryId = btn.dataset.libFilter ? Number(btn.dataset.libFilter) : null;
      renderFilterPills();
      updateFilterBadge();
      loadLibrary();
    };
  });
  $$("[data-del-lib]").forEach((sp) => {
    sp.onclick = async (e) => {
      e.stopPropagation();
      const ok = await uiConfirm({
        title: "Excluir biblioteca",
        message: "Excluir esta biblioteca? As séries serão movidas para a Biblioteca Principal.",
        confirmLabel: "Excluir biblioteca",
        danger: true,
      });
      if (!ok) return;
      await api(`/api/libraries/${sp.dataset.delLib}`, { method: "DELETE" });
      if (state.filters.libraryId === Number(sp.dataset.delLib)) state.filters.libraryId = null;
      toast("Biblioteca excluída");
      await Promise.all([loadLibrariesAndCategories(), loadLibrary()]);
    };
  });

  $$("[data-cat-filter]").forEach((btn) => {
    btn.onclick = (e) => {
      if (e.target.dataset.delCat) return;
      state.filters.categoryId = btn.dataset.catFilter ? Number(btn.dataset.catFilter) : null;
      renderFilterPills();
      updateFilterBadge();
      loadLibrary();
    };
  });
  $$("[data-del-cat]").forEach((sp) => {
    sp.onclick = async (e) => {
      e.stopPropagation();
      const ok = await uiConfirm({
        title: "Excluir categoria",
        message: "Excluir esta categoria? As séries permanecerão na sua biblioteca.",
        confirmLabel: "Excluir categoria",
        danger: true,
      });
      if (!ok) return;
      await api(`/api/categories/${sp.dataset.delCat}`, { method: "DELETE" });
      if (state.filters.categoryId === Number(sp.dataset.delCat)) state.filters.categoryId = null;
      toast("Categoria excluída");
      await Promise.all([loadLibrariesAndCategories(), loadLibrary()]);
    };
  });
}

$("#btn-new-library").addEventListener("click", async () => {
  const name = await uiPrompt({
    title: "Nova biblioteca",
    label: "Nome da biblioteca",
    placeholder: "Ex: Mangás, Webtoons, HQs Ocidentais",
    confirmLabel: "Criar biblioteca",
  });
  if (!name || !name.trim()) return;
  try {
    await api("/api/libraries", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: name.trim() }),
    });
    toast(`Biblioteca "${name.trim()}" criada!`);
    loadLibrariesAndCategories();
  } catch (err) { toast(err.message, "error"); }
});

$("#btn-new-category").addEventListener("click", async () => {
  const name = await uiPrompt({
    title: "Nova categoria",
    label: "Nome da categoria ou coleção",
    placeholder: "Ex: Favoritos, Lendo Agora, Seinen",
    confirmLabel: "Criar categoria",
  });
  if (!name || !name.trim()) return;
  try {
    await api("/api/categories", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: name.trim() }),
    });
    toast(`Categoria "${name.trim()}" criada!`);
    loadLibrariesAndCategories();
  } catch (err) { toast(err.message, "error"); }
});

$("#filter-read-status").addEventListener("change", (e) => {
  state.filters.readStatus = e.target.value;
  updateFilterBadge();
  loadLibrary();
});
$("#filter-series-status").addEventListener("change", (e) => {
  state.filters.status = e.target.value;
  updateFilterBadge();
  loadLibrary();
});
$("#filter-sort").addEventListener("change", (e) => {
  state.filters.sort = e.target.value;
  updateFilterBadge();
  loadLibrary();
});

function updateFilterBadge() {
  let count = 0;
  if (state.filters.libraryId) count++;
  if (state.filters.categoryId) count++;
  if (state.filters.readStatus && state.filters.readStatus !== "all") count++;
  if (state.filters.status) count++;
  const badge = $("#active-filter-badge");
  if (!badge) return;
  badge.textContent = String(count);
  badge.classList.toggle("hidden", count === 0);
}

function hasActiveLibraryFilters() {
  return Boolean(
    (state.filters.query || "").trim() ||
    state.filters.libraryId ||
    state.filters.categoryId ||
    (state.filters.readStatus && state.filters.readStatus !== "all") ||
    state.filters.favoriteOnly ||
    state.filters.status
  );
}

$("#btn-toggle-filters").addEventListener("click", () => {
  state.filtersOpen = !state.filtersOpen;
  $("#library-filters-bar").classList.toggle("hidden", !state.filtersOpen);
  $("#btn-toggle-filters").setAttribute("aria-expanded", state.filtersOpen ? "true" : "false");
});

function clearAllLibraryFilters() {
  state.filters.query = "";
  state.filters.libraryId = null;
  state.filters.categoryId = null;
  state.filters.readStatus = "all";
  state.filters.favoriteOnly = false;
  state.filters.status = "";
  state.filters.sort = "updated_desc";
  if ($("#library-search")) $("#library-search").value = "";
  $("#filter-read-status").value = "all";
  $("#filter-series-status").value = "";
  $("#filter-sort").value = "updated_desc";
  syncQuickShelfPills();
  renderFilterPills();
  updateFilterBadge();
  loadLibrary();
}

$("#btn-clear-filters").addEventListener("click", clearAllLibraryFilters);
$("#btn-no-results-clear")?.addEventListener("click", clearAllLibraryFilters);

// ---- Quick Shelf Pills & Multi-Select Bulk Actions (v1.2) ----

function syncQuickShelfPills() {
  let active = "all";
  if (state.filters.favoriteOnly) active = "favorites";
  else if (state.filters.readStatus && state.filters.readStatus !== "all") active = state.filters.readStatus;
  $$("[data-shelf]").forEach((b) => {
    const isAct = b.dataset.shelf === active;
    b.classList.toggle("active", isAct);
    b.setAttribute("aria-pressed", isAct ? "true" : "false");
  });
}

$$("[data-shelf]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const shelf = btn.dataset.shelf;
    if (shelf === "all") {
      state.filters.favoriteOnly = false;
      state.filters.readStatus = "all";
    } else if (shelf === "favorites") {
      state.filters.favoriteOnly = true;
      state.filters.readStatus = "all";
    } else {
      state.filters.favoriteOnly = false;
      state.filters.readStatus = shelf;
    }
    $("#filter-read-status").value = state.filters.readStatus;
    syncQuickShelfPills();
    updateFilterBadge();
    loadLibrary();
  });
});

function updateBulkBar() {
  const bar = $("#bulk-action-bar");
  const count = state.selectedSeriesIds.size;
  $("#btn-toggle-select-mode").textContent = state.selectMode ? "Sair da seleção" : "Selecionar várias";
  if (!state.selectMode || count === 0) {
    bar.classList.add("hidden");
    return;
  }
  bar.classList.remove("hidden");
  $("#bulk-count-label").textContent = `${count} selecionada(s)`;
  const libSel = $("#bulk-library-select");
  libSel.innerHTML = state.libraries.map((l) => `<option value="${l.id}">${esc(l.name)}</option>`).join("");
}

function exitSelectMode() {
  state.selectMode = false;
  state.selectedSeriesIds.clear();
  updateBulkBar();
  renderLibraryGrid();
}

$("#btn-toggle-select-mode").addEventListener("click", () => {
  state.selectMode = !state.selectMode;
  if (!state.selectMode) state.selectedSeriesIds.clear();
  updateBulkBar();
  renderLibraryGrid();
});
$("#btn-bulk-cancel").addEventListener("click", exitSelectMode);

async function runBulkAction(action, extra = {}) {
  const ids = Array.from(state.selectedSeriesIds);
  if (!ids.length) return;
  if (action === "delete") {
    const ok = await uiConfirm({
      title: `Excluir ${ids.length} série(s)`,
      message: `Excluir permanentemente ${ids.length} série(s) selecionada(s), incluindo capítulos, capas e exportações?`,
      confirmLabel: "Excluir séries",
      danger: true,
    });
    if (!ok) return;
  }
  try {
    const res = await api("/api/series/bulk", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ series_ids: ids, action, ...extra }),
    });
    toast(`Ação aplicada em ${res.affected} série(s)!`);
    exitSelectMode();
    await Promise.all([loadLibrariesAndCategories(), loadLibrary(), loadDashboard(), loadAllExports()]);
  } catch (err) { toast(err.message, "error"); }
}

$$("[data-bulk-act]").forEach((btn) => btn.addEventListener("click", () => runBulkAction(btn.dataset.bulkAct)));
$("#btn-bulk-move-lib").addEventListener("click", () => {
  const lid = Number($("#bulk-library-select").value);
  if (lid) runBulkAction("set_library", { library_id: lid });
});

// ---- Library ----

async function loadLibrary(query = null) {
  if (query !== null) state.filters.query = query;
  const qs = new URLSearchParams();
  if (state.filters.query) qs.set("q", state.filters.query);
  if (state.filters.libraryId) qs.set("library_id", String(state.filters.libraryId));
  if (state.filters.categoryId) qs.set("category_id", String(state.filters.categoryId));
  if (state.filters.readStatus && state.filters.readStatus !== "all") qs.set("read_status", state.filters.readStatus);
  if (state.filters.favoriteOnly) qs.set("favorite_only", "true");
  if (state.filters.status) qs.set("status", state.filters.status);
  if (state.filters.sort) qs.set("sort", state.filters.sort);
  const url = qs.toString() ? `/api/series?${qs.toString()}` : "/api/series";
  state.series = await api(url);
  $("#nav-series-count").textContent = state.series.length;
  syncQuickShelfPills();
  renderLibraryGrid();
  populateSeriesSelects();
}

function renderLibraryGrid() {
  const grid = $("#library-grid");
  const empty = $("#library-empty");
  const noResults = $("#library-no-results");

  if (!state.series.length) {
    grid.innerHTML = "";
    if (hasActiveLibraryFilters()) {
      empty.classList.add("hidden");
      if (noResults) {
        const q = (state.filters.query || "").trim();
        const msgEl = $("#library-no-results-msg");
        if (msgEl) {
          msgEl.textContent = q
            ? `Nenhuma série encontrada para "${q}" com os filtros atuais.`
            : "Nenhuma série corresponde aos filtros selecionados.";
        }
        noResults.classList.remove("hidden");
      }
    } else {
      noResults?.classList.add("hidden");
      empty.classList.remove("hidden");
    }
    return;
  }
  empty.classList.add("hidden");
  noResults?.classList.add("hidden");

  grid.innerHTML = state.series
    .map((s) => {
      const isSelected = state.selectedSeriesIds.has(s.id);
      const coverUrl = `/api/series/${s.id}/cover?t=${encodeURIComponent(s.updated_at)}`;
      const zoomOrCheck = state.selectMode
        ? `<div class="series-select-check" aria-hidden="true">${isSelected ? "✓" : ""}</div>`
        : s.has_cover
        ? `<button type="button" class="cover-zoom-btn" data-zoom-src="${coverUrl}" data-zoom-title="${esc(s.title)}" data-zoom-sub="${esc(s.author || s.language)} • ${s.chapter_count} cap" title="Ampliar capa" aria-label="Ampliar capa de ${esc(s.title)}">${ZOOM_SVG}</button>`
        : "";
      const cover = s.has_cover
        ? `<img src="${coverUrl}" alt="Capa de ${esc(s.title)}" loading="lazy" />${zoomOrCheck}`
        : `<div class="cover-placeholder">${esc(s.title)}</div>${zoomOrCheck}`;
      const readPct = s.chapter_count > 0 ? Math.round(((s.read_chapters_count || 0) / s.chapter_count) * 100) : 0;
      const readPill =
        s.read_status === "completed"
          ? `<span class="cover-read-badge done">Lido</span>`
          : s.read_status === "reading"
          ? `<span class="cover-read-badge reading">${s.read_chapters_count > 0 ? `${s.read_chapters_count}/${s.chapter_count} lidos` : "Lendo"}</span>`
          : "";
      const favStar = s.is_favorite ? `<span class="cover-fav-star" title="Favorito" aria-label="Favorito">&#9733;</span>` : "";
      return `
        <article class="series-card ${isSelected ? "selected" : ""}" data-series-id="${s.id}" role="button" tabindex="0"${state.selectMode ? ` aria-pressed="${isSelected ? "true" : "false"}"` : ""}>
          <div class="series-cover">
            ${cover}
            <span class="cover-badge">${s.chapter_count} cap • ${s.reading_direction.toUpperCase()}</span>
            ${readPill}
            ${favStar}
          </div>
          <div class="series-info">
            <div class="series-title" title="${esc(s.title)}">${esc(s.title)}</div>
            <div class="series-meta">${esc(s.author || s.language)} • ${formatNumber(s.total_pages)} págs</div>
            ${readPct > 0 ? `<div class="progress-track" style="margin-top:4px;height:4px;"><div class="progress-fill" style="width:${readPct}%"></div></div>` : ""}
          </div>
        </article>`;
    })
    .join("");

  grid.querySelectorAll(".series-card").forEach((card) => {
    const activate = () => {
      const sid = Number(card.dataset.seriesId);
      if (state.selectMode) {
        if (state.selectedSeriesIds.has(sid)) state.selectedSeriesIds.delete(sid);
        else state.selectedSeriesIds.add(sid);
        updateBulkBar();
        renderLibraryGrid();
      } else {
        openSeriesDetail(sid);
      }
    };
    card.addEventListener("click", activate);
    card.addEventListener("keydown", (e) => {
      if (e.target !== card) return;
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        activate();
      }
    });
  });
}

async function openSeriesDetail(seriesId, opts = {}) {
  const [detail, progressList, volData] = await Promise.all([
    api(`/api/series/${seriesId}`),
    api(`/api/progress/${seriesId}`).catch(() => []),
    api(`/api/series/${seriesId}/volumes`).catch(() => null),
  ]);
  state.activeSeries = detail;
  state.activeVolumesData = volData;
  state.activeProgressMap = {};
  for (const p of progressList) state.activeProgressMap[p.chapter_id] = p;

  $("#library-view-header")?.classList.add("hidden");
  $("#dashboard-strip").classList.add("hidden");
  $("#quick-shelf-bar").classList.add("hidden");
  $("#bulk-action-bar").classList.add("hidden");
  $("#library-filters-bar").classList.add("hidden");
  $("#library-grid").classList.add("hidden");
  $("#library-empty").classList.add("hidden");
  $("#library-no-results")?.classList.add("hidden");
  $("#series-detail").classList.remove("hidden");
  $("#series-health-panel").classList.add("hidden");
  const volCovStatus = $("#vol-covers-status");
  if (volCovStatus) volCovStatus.innerHTML = "";
  syncUrlState("library", detail.id, !!opts.replaceHistory);

  $("#detail-title").textContent = detail.title;
  const bcTitle = $("#detail-breadcrumb-title");
  if (bcTitle) bcTitle.textContent = detail.title;
  const favBtn = $("#btn-detail-favorite");
  favBtn.classList.toggle("btn-fav-active", !!detail.is_favorite);
  favBtn.setAttribute("aria-pressed", detail.is_favorite ? "true" : "false");
  favBtn.innerHTML = detail.is_favorite ? "&#9733; Favorito" : "&#9734; Favoritar";

  const libObj = state.libraries.find((l) => l.id === detail.library_id);
  const statusLabels = { ongoing: "Em andamento", completed: "Finalizado", hiatus: "Hiato", unknown: "" };
  $("#detail-submeta").textContent = [
    detail.author || "Autor não informado",
    detail.artist && detail.artist !== detail.author ? `Arte: ${detail.artist}` : "",
    libObj ? libObj.name : "",
    statusLabels[detail.status] || "",
    detail.language,
    `Leitura ${detail.reading_direction.toUpperCase()}`,
    `${formatNumber(detail.total_pages)} páginas`,
  ]
    .filter(Boolean)
    .join(" • ");
  $("#detail-desc").textContent =
    detail.description || "Sem sinopse. Use 'Editar' ou 'AniList' para preencher os dados da obra.";

  const catChips = (detail.categories || [])
    .map((cid) => state.categories.find((c) => c.id === cid))
    .filter(Boolean)
    .map((c) => `<span class="tag tag-accent">${esc(c.name)}</span>`)
    .join("");
  $("#detail-categories").innerHTML = catChips;
  $("#detail-tags").innerHTML = (detail.tags || []).map((t) => `<span class="tag">${esc(t)}</span>`).join("");

  // Hero Primary Continue / Start CTA + Reading Time Estimate
  const contBtn = $("#btn-detail-continue-read");
  const etaEl = $("#detail-read-eta");
  if (!detail.chapters.length) {
    contBtn.disabled = true;
    contBtn.textContent = "Sem capítulos ainda";
    etaEl.textContent = "";
  } else {
    contBtn.disabled = false;
    let targetCh = null;
    let targetProg = null;
    const inProgress = progressList.find((p) => p.percent > 0 && p.percent < 99);
    if (inProgress) {
      targetCh = detail.chapters.find((c) => c.id === inProgress.chapter_id);
      targetProg = inProgress;
    }
    if (!targetCh) {
      targetCh = detail.chapters.find((c) => !(state.activeProgressMap[c.id]?.percent >= 99)) || detail.chapters[0];
      targetProg = state.activeProgressMap[targetCh.id] || null;
    }
    contBtn.dataset.jumpChId = String(targetCh.id);
    contBtn.dataset.jumpChLabel = `${detail.title} — Cap. ${targetCh.number}`;
    contBtn.textContent = targetProg && targetProg.percent > 0 && targetProg.percent < 99
      ? `▶ Continuar — Cap. ${targetCh.number} (${Math.round(targetProg.percent)}%)`
      : `▶ Começar — Cap. ${targetCh.number}`;

    let remainingPages = 0;
    for (const c of detail.chapters) {
      const p = state.activeProgressMap[c.id];
      if (!p) remainingPages += c.page_count;
      else if (p.percent < 99) remainingPages += Math.max(0, c.page_count - (p.page_index + 1));
    }
    etaEl.textContent = remainingPages > 0
      ? `~${formatNumber(Math.max(1, Math.round(remainingPages / 2.5)))} min restantes (${formatNumber(remainingPages)} págs)`
      : "Série concluída ✓";
  }

  $("#btn-detail-toggle-read").textContent =
    detail.read_status === "completed" ? "Marcar Não Lida" : "Marcar Lida";

  const detailCoverEl = $("#detail-cover");
  detailCoverEl.classList.toggle("has-zoom", !!detail.has_cover);
  if (detail.has_cover) {
    const dcUrl = `/api/series/${detail.id}/cover?t=${encodeURIComponent(detail.updated_at)}`;
    detailCoverEl.innerHTML = `<img src="${dcUrl}" data-zoom-src="${dcUrl}" data-zoom-title="${esc(detail.title)}" data-zoom-sub="${esc(detail.author || detail.language)}" title="Clique para ampliar a capa" alt="Capa de ${esc(detail.title)}" /><button type="button" class="cover-zoom-btn" data-zoom-src="${dcUrl}" data-zoom-title="${esc(detail.title)}" data-zoom-sub="${esc(detail.author || detail.language)}" title="Ampliar capa" aria-label="Ampliar capa de ${esc(detail.title)}">${ZOOM_SVG}</button>`;
  } else {
    detailCoverEl.innerHTML = `<div class="cover-placeholder">${esc(detail.title)}</div>`;
  }

  // Render Tankōbon Volumes Tab
  renderSeriesVolumes(volData);

  $("#detail-ch-count").textContent = detail.chapters.length;
  $("#detail-chapters-list").innerHTML = detail.chapters.length
    ? detail.chapters
        .map((ch) => {
          const prog = state.activeProgressMap[ch.id];
          const isRead = !!(prog && prog.percent >= 99);
          const progBadge = prog
            ? `<span class="tag ${isRead ? "tag-ok" : "tag-accent"}">${isRead ? "Lido" : `${Math.round(prog.percent)}%`}</span>`
            : "";
          const volBadge = ch.volume ? `<span class="tag">Vol. ${esc(ch.volume)}</span>` : "";
          return `
            <div class="list-item">
              <div class="list-item-main">
                <div class="list-item-title">${volBadge} Cap. ${esc(ch.number)} ${ch.title ? `— ${esc(ch.title)}` : ""} ${progBadge}</div>
                <div class="list-item-sub">${formatNumber(ch.page_count)} págs • ${formatBytes(ch.size_bytes)} • fonte: ${esc(ch.source_name)}</div>
              </div>
              <div class="btn-group">
                <button type="button" class="btn btn-primary btn-xs" data-read-ch="${ch.id}" data-read-name="${esc(detail.title)} — Cap. ${esc(ch.number)}">Ler</button>
                <button type="button" class="btn btn-secondary btn-xs" data-edit-bubbles-ch="${ch.id}" data-bubbles-title="${esc(detail.title)} — Cap. ${esc(ch.number)}">Balões</button>
                <button type="button" class="btn btn-secondary btn-xs" data-edit-ch="${ch.id}" data-edit-name="Cap. ${esc(ch.number)}">Páginas</button>
                <details class="row-menu">
                  <summary class="btn btn-ghost btn-xs" aria-label="Mais ações para Cap. ${esc(ch.number)}" title="Mais ações">&hellip;</summary>
                  <div class="row-menu-pop">
                    <button type="button" class="row-menu-item" data-toggle-ch-read="${ch.id}" data-ch-is-read="${isRead ? "1" : "0"}">${isRead ? "Marcar como não lido" : "Marcar como lido"}</button>
                    <button type="button" class="row-menu-item" data-edit-ch-meta="${ch.id}">Editar informações</button>
                    <button type="button" class="row-menu-item" data-cover-ch="${ch.id}">Usar pág. 1 como capa</button>
                    <a class="row-menu-item" href="/opds/download/chapter/${ch.id}">Baixar CBZ</a>
                    <div class="row-menu-divider"></div>
                    <button type="button" class="row-menu-item danger" data-del-ch="${ch.id}" data-del-ch-label="Cap. ${esc(ch.number)}">Excluir capítulo</button>
                  </div>
                </details>
              </div>
            </div>`;
        })
        .join("")
    : `<p class="muted small">Nenhum capítulo importado ainda.</p>`;

  $("#detail-exp-count").textContent = detail.exports.length;
  $("#detail-exports-list").innerHTML = detail.exports.length
    ? detail.exports.map(renderExportRow).join("")
    : `<p class="muted small">Nenhum arquivo pronto ainda. Gere volumes na aba "Volumes" ou no "Estúdio E-Ink".</p>`;

  bindChapterAndExportButtons();
}

function renderSeriesVolumes(volData) {
  const grid = $("#detail-volumes-grid");
  const banner = $("#vol-unassigned-banner");
  const hint = $("#vol-suggestion-hint");
  if (!volData) {
    $("#detail-vol-count").textContent = "0";
    grid.innerHTML = "";
    banner.classList.add("hidden");
    return;
  }

  $("#detail-vol-count").textContent = String(volData.volumes.length);
  $("#vol-cpv-input").value = volData.chapters_per_volume || 8;
  hint.textContent = volData.expected_volumes
    ? `Sugestão da obra: ~${volData.suggested_chapters_per_volume} caps/vol (${volData.expected_volumes} vols publicados)`
    : "";

  if (volData.unassigned_count > 0) {
    banner.classList.remove("hidden");
    banner.textContent = `${volData.unassigned_count} capítulo(s) ainda sem volume atribuído. Ajuste "Capítulos por volume" e clique em "Organizar Volumes" para agrupar automaticamente.`;
  } else {
    banner.classList.add("hidden");
  }

  if (!volData.volumes.length) {
    grid.innerHTML = `<p class="muted small">Nenhum volume organizado ainda. Defina quantos capítulos fecham um volume acima e clique em <strong>Organizar Volumes</strong>.</p>`;
    return;
  }

  grid.innerHTML = volData.volumes
    .map((v) => {
      const readyExp = v.ready_exports && v.ready_exports.length ? v.ready_exports[0] : null;
      const statusPill = v.is_complete
        ? `<span class="volume-status-pill complete">Fechado (${v.chapter_count}/${v.target_chapters})</span>`
        : `<span class="volume-status-pill">Faltam ${v.missing_to_close} cap(s)</span>`;
      const expPill = readyExp ? `<span class="volume-export-pill">${esc(readyExp.format.toUpperCase())} pronto</span>` : "";
      const primaryBtn = readyExp
        ? `<a class="btn btn-primary btn-xs grow-1" href="/api/exports/${readyExp.id}/download">Baixar ${esc(readyExp.format.toUpperCase())}</a>
           <button type="button" class="btn btn-ghost btn-xs" data-vol-export="${esc(v.volume)}" title="Regerar arquivo deste volume" aria-label="Regerar arquivo do Vol. ${esc(v.volume)}">&#8635;</button>`
        : `<button type="button" class="btn btn-primary btn-xs grow-1" data-vol-export="${esc(v.volume)}">Gerar Arquivo</button>`;
      return `
        <div class="volume-card">
          <div class="volume-cover" data-zoom-src="${esc(v.cover_url)}" data-zoom-title="${esc(v.title)}" data-zoom-sub="${esc(v.chapter_range)} • ${v.page_count} págs">
            <img src="${esc(v.cover_url)}" alt="${esc(v.title)}" loading="lazy" />
            ${statusPill}
            ${expPill}
          </div>
          <div class="volume-body">
            <div class="row-between">
              <strong>Vol. ${esc(v.volume)}</strong>
              <span class="small muted">${esc(v.chapter_range)}</span>
            </div>
            <div class="small muted">${v.page_count} págs • ${formatBytes(v.size_bytes)}</div>
            <div class="progress-track" style="height:4px;"><div class="progress-fill" style="width:${v.fill_percent}%"></div></div>
            <div class="volume-actions">
              ${primaryBtn}
              <button type="button" class="btn btn-secondary btn-xs" data-vol-cover="${esc(v.volume)}" title="Definir capa personalizada deste volume">Capa</button>
            </div>
          </div>
        </div>`;
    })
    .join("");

  $$("[data-vol-export]").forEach((b) => {
    b.onclick = async () => {
      if (!state.activeSeries) return;
      const vol = b.dataset.volExport;
      try {
        const job = await api(`/api/series/${state.activeSeries.id}/volumes/${encodeURIComponent(vol)}/export`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            output_format: state.prefs.converter_default_format || "cbz",
            preset_id: state.prefs.converter_default_preset || "koreader",
            generate_bubbles: $("#vol-generate-bubbles").disabled ? false : $("#vol-generate-bubbles").checked,
            bubble_confidence: state.prefs.bubble_default_confidence ?? 0.35,
            include_free_text: !!state.prefs.bubble_include_free_text,
          }),
        });
        toast(`Gerando Vol. ${vol} em segundo plano!`);
        await loadJobs();
        startJobPolling();
      } catch (err) { toast(err.message, "error"); }
    };
  });

  $$("[data-vol-cover]").forEach((b) => {
    b.onclick = () => openVolumeCoverModal(b.dataset.volCover);
  });
}

function openVolumeCoverModal(volLabel) {
  if (!state.activeVolumesData) return;
  const volObj = state.activeVolumesData.volumes.find((v) => v.volume === volLabel);
  if (!volObj) return;
  state.activeVolCoverTarget = volLabel;
  $("#vol-cover-modal-title").textContent = `Capa — Vol. ${volLabel}`;
  $("#vol-cover-file").value = "";
  $("#vol-cover-page-idx").value = "1";
  $("#vol-cover-chapter-select").innerHTML = (volObj.chapters || [])
    .map((c) => `<option value="${c.id}">Cap. ${esc(c.number)} (${c.page_count} págs)</option>`)
    .join("");
  openModal("modal-volume-cover");
}

$("#btn-vol-auto-assign").addEventListener("click", async () => {
  if (!state.activeSeries) return;
  const cpv = Math.max(1, Number($("#vol-cpv-input").value) || 8);
  try {
    await api(`/api/series/${state.activeSeries.id}/volumes/auto-assign`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chapters_per_volume: cpv, start_volume: 1, overwrite_existing: true }),
    });
    toast(`Volumes organizados (${cpv} capítulos por volume)!`);
    await openSeriesDetail(state.activeSeries.id, { replaceHistory: true });
  } catch (err) { toast(err.message, "error"); }
});

async function runAutoFetchVolumeCovers({ overwriteExisting = false, queryOverride = null } = {}) {
  if (!state.activeSeries) return;
  const vols = state.activeVolumesData?.volumes || [];
  if (!vols.length) {
    toast("Organize os volumes primeiro clicando em 'Organizar Volumes'.", "error");
    return;
  }

  const btn = $("#btn-vol-auto-covers");
  const statusEl = $("#vol-covers-status");
  const targetCount = overwriteExisting ? vols.length : vols.filter((v) => !v.has_custom_cover).length;
  const prevLabel = btn ? btn.textContent : "Buscar Capas (Lote)";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Buscando capas...";
  }
  renderInlineProgress(
    statusEl,
    `Buscando capas oficiais online para ${targetCount || vols.length} volume(s) de "${queryOverride || state.activeSeries.title}"...`,
    { indeterminate: true }
  );

  try {
    const res = await api(`/api/series/${state.activeSeries.id}/volumes/covers/auto-fetch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        overwrite_existing: overwriteExisting,
        query: queryOverride || null,
      }),
    });
    if (res.volumes_data) {
      state.activeVolumesData = res.volumes_data;
      renderSeriesVolumes(res.volumes_data);
    }
    const parts = [];
    if (res.updated_count > 0) parts.push(`${res.updated_count} capa(s) definida(s)`);
    if (res.skipped_count > 0) parts.push(`${res.skipped_count} mantida(s)`);
    if (res.not_found_volumes?.length) parts.push(`sem capa online: Vol. ${res.not_found_volumes.join(", ")}`);
    const summary = parts.length
      ? `Capas (${res.matched_title}): ${parts.join(" • ")}.`
      : `Nenhuma capa nova encontrada para "${res.matched_title}".`;
    toast(summary, res.updated_count > 0 ? "ok" : "error");
    if (statusEl) {
      const retryBtn =
        res.updated_count === 0 || (res.not_found_volumes && res.not_found_volumes.length)
          ? ` <button type="button" class="btn btn-ghost btn-xs" id="btn-vol-covers-retry">Tentar outro nome</button>`
          : "";
      statusEl.innerHTML = `<div class="inline-progress"><div class="inline-progress-head"><span>${esc(summary)}</span>${retryBtn}</div></div>`;
      statusEl.querySelector("#btn-vol-covers-retry")?.addEventListener("click", promptVolumeCoversQuery);
    }
  } catch (err) {
    toast(err.message, "error");
    if (statusEl) {
      statusEl.innerHTML = `<div class="inline-progress error"><div class="inline-progress-head"><span>${esc(err.message)}</span><button type="button" class="btn btn-secondary btn-xs" id="btn-vol-covers-retry">Buscar com outro nome</button></div></div>`;
      statusEl.querySelector("#btn-vol-covers-retry")?.addEventListener("click", promptVolumeCoversQuery);
    }
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = prevLabel;
    }
  }
}

async function promptVolumeCoversQuery() {
  if (!state.activeSeries) return;
  const alt = await uiPrompt({
    title: "Buscar capas com outro nome",
    message: "Informe o nome em inglês, japonês (romaji) ou título alternativo do mangá.",
    label: "Nome do mangá",
    placeholder: "Ex: Toukyou Ghoul, Koe no Katachi",
    defaultValue: state.activeSeries.title || "",
    confirmLabel: "Buscar capas",
  });
  if (!alt || !alt.trim()) return;
  await runAutoFetchVolumeCovers({ overwriteExisting: true, queryOverride: alt.trim() });
}

$("#btn-vol-auto-covers")?.addEventListener("click", async () => {
  if (!state.activeSeries) return;
  const vols = state.activeVolumesData?.volumes || [];
  if (!vols.length) {
    toast("Organize os volumes primeiro clicando em 'Organizar Volumes'.", "error");
    return;
  }
  const missingCount = vols.filter((v) => !v.has_custom_cover).length;
  if (missingCount === 0) {
    const ok = await uiConfirm({
      title: "Substituir capas dos volumes",
      message: `Todos os ${vols.length} volume(s) já possuem capa definida. Deseja buscar novamente online e substituir todas?`,
      confirmLabel: "Substituir capas",
    });
    if (!ok) return;
    await runAutoFetchVolumeCovers({ overwriteExisting: true });
  } else {
    await runAutoFetchVolumeCovers({ overwriteExisting: false });
  }
});

async function exportVolumesBulk(onlyComplete) {
  if (!state.activeSeries) return;
  try {
    const res = await api(`/api/series/${state.activeSeries.id}/volumes/export-all`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        output_format: state.prefs.converter_default_format || "cbz",
        preset_id: state.prefs.converter_default_preset || "koreader",
        only_complete: onlyComplete,
        generate_bubbles: $("#vol-generate-bubbles").disabled ? false : $("#vol-generate-bubbles").checked,
        bubble_confidence: state.prefs.bubble_default_confidence ?? 0.35,
        include_free_text: !!state.prefs.bubble_include_free_text,
      }),
    });
    toast(`${res.enqueued_count} volume(s) enfileirado(s) para geração!`);
    await loadJobs();
    startJobPolling();
  } catch (err) { toast(err.message, "error"); }
}

$("#btn-vol-export-complete").addEventListener("click", () => exportVolumesBulk(true));
$("#btn-vol-export-all").addEventListener("click", () => exportVolumesBulk(false));

$("#btn-vol-cover-upload").addEventListener("click", async () => {
  if (!state.activeSeries || !state.activeVolCoverTarget) return;
  const file = $("#vol-cover-file").files[0];
  if (!file) { toast("Escolha uma imagem primeiro.", "error"); return; }
  const fd = new FormData();
  fd.append("file", file);
  try {
    await api(`/api/series/${state.activeSeries.id}/volumes/${encodeURIComponent(state.activeVolCoverTarget)}/cover/upload`, {
      method: "POST",
      body: fd,
    });
    toast(`Capa do Vol. ${state.activeVolCoverTarget} atualizada!`);
    closeModal("modal-volume-cover");
    await openSeriesDetail(state.activeSeries.id);
  } catch (err) { toast(err.message, "error"); }
});

$("#btn-vol-cover-from-page").addEventListener("click", async () => {
  if (!state.activeSeries || !state.activeVolCoverTarget) return;
  const chapterId = Number($("#vol-cover-chapter-select").value);
  const pageIdx = Math.max(0, (Number($("#vol-cover-page-idx").value) || 1) - 1);
  if (!chapterId) return;
  try {
    await api(`/api/series/${state.activeSeries.id}/volumes/${encodeURIComponent(state.activeVolCoverTarget)}/cover/from-page`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chapter_id: chapterId, page_index: pageIdx }),
    });
    toast(`Capa do Vol. ${state.activeVolCoverTarget} definida!`);
    closeModal("modal-volume-cover");
    await openSeriesDetail(state.activeSeries.id);
  } catch (err) { toast(err.message, "error"); }
});

$("#btn-detail-favorite").addEventListener("click", async () => {
  if (!state.activeSeries) return;
  const nextFav = !state.activeSeries.is_favorite;
  await api(`/api/series/${state.activeSeries.id}/favorite`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ favorite: nextFav }),
  });
  toast(nextFav ? "Adicionada aos Favoritos ★" : "Removida dos Favoritos.");
  await Promise.all([openSeriesDetail(state.activeSeries.id), loadLibrary()]);
});

$("#btn-detail-continue-read").addEventListener("click", () => {
  const btn = $("#btn-detail-continue-read");
  const chId = Number(btn.dataset.jumpChId);
  if (!state.activeSeries || !chId) return;
  openWebReader(state.activeSeries.id, chId, btn.dataset.jumpChLabel || state.activeSeries.title);
});

$("#btn-save-chapter-meta").addEventListener("click", async () => {
  if (!state.editingChapterId) return;
  const volRaw = $("#edit-ch-volume").value.trim();
  try {
    await api(`/api/chapters/${state.editingChapterId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        number: $("#edit-ch-number").value.trim() || undefined,
        title: $("#edit-ch-title").value.trim(),
        volume: volRaw || null,
        clear_volume: !volRaw,
      }),
    });
    toast("Capítulo atualizado!");
    closeModal("modal-edit-chapter");
    if (state.activeSeries) await openSeriesDetail(state.activeSeries.id);
  } catch (err) { toast(err.message, "error"); }
});

function renderExportRow(e) {
  const saveBadge =
    e.savings_percent && e.savings_percent > 0
      ? `<span class="save-pill">-${e.savings_percent}%</span>`
      : "";
  const usbBtn = state.targets.length
    ? `<button class="btn btn-secondary btn-xs" data-copy-usb="${e.id}" title="Copiar para destino USB/Pasta salvo">Enviar USB</button>`
    : "";
  const bubblesBtn =
    String(e.format || "").toLowerCase() === "cbz"
      ? `<button class="btn btn-secondary btn-xs" data-edit-bubbles-exp="${e.id}" data-bubbles-title="${esc(e.title)}">Balões</button>`
      : "";
  return `
    <div class="list-item">
      <div class="list-item-main">
        <div class="list-item-title"><span class="fmt-pill">${esc(e.format)}</span>${esc(e.title)}${saveBadge}</div>
        <div class="list-item-sub">Preset: ${esc(e.preset_id)} • ${e.page_count} págs • ${formatBytes(e.file_size)}${e.original_size ? ` (de ${formatBytes(e.original_size)})` : ""}</div>
      </div>
      <div class="btn-group">
        ${bubblesBtn}
        ${usbBtn}
        <a class="btn btn-primary btn-xs" href="/api/exports/${e.id}/download">Baixar</a>
        <button type="button" class="btn btn-danger btn-xs" data-del-exp="${e.id}" aria-label="Remover exportação ${esc(e.title)}">&times;</button>
      </div>
    </div>`;
}

function bindChapterAndExportButtons() {
  $$("[data-read-ch]").forEach((b) => {
    b.onclick = () => openWebReader(state.activeSeries.id, Number(b.dataset.readCh), b.dataset.readName);
  });
  $$("[data-toggle-ch-read]").forEach((b) => {
    b.onclick = async () => {
      const chId = Number(b.dataset.toggleChRead);
      const isRead = b.dataset.chIsRead === "1";
      await api(`/api/chapters/${chId}/read`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ read: !isRead }),
      });
      toast(!isRead ? "Capítulo marcado como lido!" : "Capítulo marcado como não lido.");
      if (state.activeSeries) await openSeriesDetail(state.activeSeries.id);
      loadLibrary();
      loadDashboard();
    };
  });
  $$("[data-cover-ch]").forEach((b) => {
    b.onclick = async () => {
      if (!state.activeSeries) return;
      try {
        await api(`/api/series/${state.activeSeries.id}/cover/from-page`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ chapter_id: Number(b.dataset.coverCh), page_index: 0 }),
        });
        toast("Capa da série atualizada com a página 1!");
        await openSeriesDetail(state.activeSeries.id);
        loadLibrary();
      } catch (err) { toast(err.message, "error"); }
    };
  });
  $$("[data-edit-ch-meta]").forEach((b) => {
    b.onclick = () => {
      if (!state.activeSeries) return;
      const ch = state.activeSeries.chapters.find((c) => c.id === Number(b.dataset.editChMeta));
      if (!ch) return;
      state.editingChapterId = ch.id;
      $("#edit-ch-number").value = ch.number || "";
      $("#edit-ch-volume").value = ch.volume || "";
      $("#edit-ch-title").value = ch.title || "";
      openModal("modal-edit-chapter");
    };
  });
  $$("[data-edit-ch]").forEach((b) => {
    b.onclick = () => openPageEditor(Number(b.dataset.editCh), b.dataset.editName);
  });
  $$("[data-edit-bubbles-ch]").forEach((b) => {
    b.onclick = () => window.KomaBubblesUI?.openForChapter(Number(b.dataset.editBubblesCh), b.dataset.bubblesTitle || "Capítulo");
  });
  $$("[data-edit-bubbles-exp]").forEach((b) => {
    b.onclick = () => window.KomaBubblesUI?.openForExport(Number(b.dataset.editBubblesExp), b.dataset.bubblesTitle || "Exportação CBZ");
  });
  $$("[data-del-ch]").forEach((b) => {
    b.onclick = async () => {
      const menu = b.closest("details.row-menu");
      if (menu) menu.open = false;
      const lbl = b.dataset.delChLabel || "este capítulo";
      const ok = await uiConfirm({
        title: "Excluir capítulo",
        message: `Remover permanentemente ${lbl} e todas as suas páginas do disco?`,
        confirmLabel: "Excluir capítulo",
        danger: true,
      });
      if (!ok) return;
      await api(`/api/chapters/${b.dataset.delCh}`, { method: "DELETE" });
      toast("Capítulo removido");
      if (state.activeSeries) openSeriesDetail(state.activeSeries.id, { replaceHistory: true });
      loadLibrary();
      loadDashboard();
    };
  });
  $$("[data-del-exp]").forEach((b) => {
    b.onclick = async () => {
      const ok = await uiConfirm({
        title: "Remover arquivo exportado",
        message: "Remover este arquivo pronto do disco?",
        confirmLabel: "Remover arquivo",
        danger: true,
      });
      if (!ok) return;
      await api(`/api/exports/${b.dataset.delExp}`, { method: "DELETE" });
      toast("Exportação removida");
      if (state.activeSeries) openSeriesDetail(state.activeSeries.id, { replaceHistory: true });
      loadAllExports();
      loadDashboard();
    };
  });
  $$("[data-copy-usb]").forEach((b) => {
    b.onclick = async () => {
      const exportId = Number(b.dataset.copyUsb);
      const target = state.targets[0];
      if (!target) { toast("Cadastre um destino USB na aba KOReader/USB.", "error"); return; }
      try {
        const res = await api("/api/exports/copy", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ target_id: target.id, export_ids: [exportId] }),
        });
        toast(`Copiado para "${target.name}" (${formatBytes(res.total_bytes)})!`);
      } catch (err) {
        toast(err.message, "error");
      }
    };
  });
}

// ---- Visual Chapter Page Editor ----

async function openPageEditor(chapterId, label) {
  state.editor.chapterId = chapterId;
  $("#editor-title").textContent = `Editor Visual de Páginas — ${label}`;
  $("#editor-pages-grid").innerHTML = `<p class="muted">Inspecionando páginas...</p>`;
  openModal("modal-page-editor");

  const data = await api(`/api/chapters/${chapterId}/pages/inspect`);
  state.editor.pages = data.pages;
  state.editor.order = data.pages.map((p) => p.index);
  $("#editor-subtitle").textContent = `${data.count} páginas • ${data.blank_count} em branco • ${data.corrupt_count} corrompidas`;
  renderEditorGrid();
}

function renderEditorGrid() {
  const grid = $("#editor-pages-grid");
  const stamp = Date.now();
  grid.innerHTML = state.editor.order
    .map((origIdx, pos) => {
      const p = state.editor.pages[origIdx];
      const badges = [];
      if (p.is_blank) badges.push(`<span class="tag tag-accent">Em branco</span>`);
      if (p.corrupt) badges.push(`<span class="tag">Corrompida</span>`);
      if (p.is_color) badges.push(`<span class="tag tag-ok">Cor</span>`);
      if (p.is_spread) badges.push(`<span class="tag">Spread</span>`);
      return `
        <div class="editor-tile ${p.is_blank || p.corrupt ? "flagged" : ""}">
          <div class="editor-tile-bar">
            <label style="display:flex;align-items:center;gap:4px;cursor:pointer;">
              <input type="checkbox" name="ed-del" value="${origIdx}" />
              <strong>#${pos + 1}</strong>
            </label>
            <span class="muted">${p.width}×${p.height}</span>
          </div>
          <img src="${p.url}?t=${stamp}" alt="${esc(p.name)}" loading="lazy" />
          <div class="tags-row">${badges.join("")}</div>
          <div class="editor-tile-bar">
            <button class="btn btn-ghost btn-xs" data-ed-move="${pos}:-1" ${pos === 0 ? "disabled" : ""}>&larr;</button>
            <button class="btn btn-ghost btn-xs" data-ed-rot="${origIdx}" title="Rotacionar 90°">&#8635;</button>
            <button class="btn btn-ghost btn-xs" data-ed-move="${pos}:1" ${pos === state.editor.order.length - 1 ? "disabled" : ""}>&rarr;</button>
          </div>
        </div>`;
    })
    .join("");

  $$("[data-ed-move]").forEach((b) => {
    b.onclick = () => {
      const [pos, delta] = b.dataset.edMove.split(":").map(Number);
      const target = pos + delta;
      if (target < 0 || target >= state.editor.order.length) return;
      const arr = state.editor.order;
      [arr[pos], arr[target]] = [arr[target], arr[pos]];
      renderEditorGrid();
    };
  });

  $$("[data-ed-rot]").forEach((b) => {
    b.onclick = async () => {
      const idx = Number(b.dataset.edRot);
      await api(`/api/chapters/${state.editor.chapterId}/pages/${idx}/rotate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ degrees: 90 }),
      });
      toast("Página rotacionada 90°!");
      openPageEditor(state.editor.chapterId, $("#editor-title").textContent.replace("Editor Visual de Páginas — ", ""));
    };
  });
}

$("#btn-editor-select-blanks").addEventListener("click", () => {
  let count = 0;
  $$('input[name="ed-del"]').forEach((cb) => {
    const p = state.editor.pages[Number(cb.value)];
    if (p && (p.is_blank || p.corrupt)) { cb.checked = true; count++; }
  });
  toast(count ? `${count} página(s) em branco/corrompida(s) marcada(s).` : "Nenhuma página em branco detectada.");
});

$("#btn-editor-delete-sel").addEventListener("click", async () => {
  const indices = $$('input[name="ed-del"]:checked').map((c) => Number(c.value));
  if (!indices.length) { toast("Marque ao menos uma página para excluir.", "error"); return; }
  const ok = await uiConfirm({
    title: "Excluir páginas selecionadas",
    message: `Excluir permanentemente ${indices.length} página(s) deste capítulo?`,
    confirmLabel: "Excluir páginas",
    danger: true,
  });
  if (!ok) return;
  try {
    await api(`/api/chapters/${state.editor.chapterId}/pages/delete`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ indices }),
    });
    toast(`${indices.length} página(s) excluída(s)!`);
    await openPageEditor(state.editor.chapterId, $("#editor-title").textContent.replace("Editor Visual de Páginas — ", ""));
    if (state.activeSeries) openSeriesDetail(state.activeSeries.id);
  } catch (err) {
    toast(err.message, "error");
  }
});

$("#btn-editor-save-order").addEventListener("click", async () => {
  try {
    await api(`/api/chapters/${state.editor.chapterId}/pages/reorder`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ order: state.editor.order }),
    });
    toast("Nova ordem de páginas salva!");
    closeModal("modal-page-editor");
    if (state.activeSeries) openSeriesDetail(state.activeSeries.id);
  } catch (err) {
    toast(err.message, "error");
  }
});

// ---- Collection Health Inspector ----

$("#btn-detail-health").addEventListener("click", async () => {
  if (!state.activeSeries) return;
  const panel = $("#series-health-panel");
  panel.classList.remove("hidden");
  $("#health-issues-list").innerHTML = `<p class="muted small">Auditando integridade de capítulos e imagens...</p>`;
  try {
    const h = await api(`/api/series/${state.activeSeries.id}/health`);
    const badge = $("#health-score-badge");
    badge.textContent = `Saúde: ${h.score}/100`;
    badge.className = `health-score ${h.score < 60 ? "bad" : h.score < 85 ? "warn" : ""}`;

    $("#health-summary-stats").innerHTML = [
      `${h.total_chapters} capítulos`,
      `${h.total_pages} páginas (${formatBytes(h.total_size_bytes)})`,
      `Faltantes: ${h.missing_chapters.length}`,
      `Duplicados: ${h.duplicate_chapters.length}`,
      `Corrompidas: ${h.corrupt_pages.length}`,
      `Spreads: ${h.spread_pages_detected}`,
      `Webtoons longos: ${h.webtoon_pages_detected}`,
    ]
      .map((s) => `<span class="tag">${esc(s)}</span>`)
      .join("");

    $("#health-issues-list").innerHTML = h.issues
      .map(
        (iss) => `
        <div class="list-item issue-item ${esc(iss.severity)}">
          <div class="list-item-main">
            <div class="list-item-title">${esc(iss.message)}</div>
            <div class="list-item-sub">Código: ${esc(iss.code)} • Severidade: ${esc(iss.severity)}</div>
          </div>
        </div>`
      )
      .join("");
  } catch (err) {
    $("#health-issues-list").innerHTML = `<p class="muted">Erro: ${esc(err.message)}</p>`;
  }
});

$("#btn-close-health").addEventListener("click", () => $("#series-health-panel").classList.add("hidden"));

$("#btn-back-library").addEventListener("click", () => {
  state.activeSeries = null;
  $("#series-detail").classList.add("hidden");
  $("#library-view-header")?.classList.remove("hidden");
  $("#dashboard-strip").classList.remove("hidden");
  $("#quick-shelf-bar").classList.remove("hidden");
  $("#library-filters-bar").classList.toggle("hidden", !state.filtersOpen);
  $("#library-grid").classList.remove("hidden");
  syncUrlState("library", null);
  renderLibraryGrid();
  loadDashboard();
});

$("#btn-detail-delete").addEventListener("click", async () => {
  if (!state.activeSeries) return;
  const ok = await uiConfirm({
    title: `Excluir "${state.activeSeries.title}"`,
    message: `Excluir permanentemente "${state.activeSeries.title}", incluindo todos os capítulos, capas e arquivos exportados?`,
    confirmLabel: "Excluir série",
    danger: true,
  });
  if (!ok) return;
  await api(`/api/series/${state.activeSeries.id}`, { method: "DELETE" });
  toast("Série excluída");
  state.activeSeries = null;
  $("#series-detail").classList.add("hidden");
  $("#library-view-header")?.classList.remove("hidden");
  $("#dashboard-strip").classList.remove("hidden");
  $("#quick-shelf-bar").classList.remove("hidden");
  $("#library-filters-bar").classList.toggle("hidden", !state.filtersOpen);
  $("#library-grid").classList.remove("hidden");
  syncUrlState("library", null, true);
  await Promise.all([loadLibrariesAndCategories(), loadLibrary(), loadAllExports(), loadDashboard()]);
});

// ---- Series Metadata Editor, Mark Series Read & Add to Reading List ----

$("#btn-detail-toggle-read").addEventListener("click", async () => {
  if (!state.activeSeries) return;
  const markAsRead = state.activeSeries.read_status !== "completed";
  await api(`/api/series/${state.activeSeries.id}/read`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ read: markAsRead }),
  });
  toast(markAsRead ? "Série marcada como lida!" : "Série marcada como não lida.");
  await Promise.all([openSeriesDetail(state.activeSeries.id), loadLibrary(), loadDashboard()]);
});

$("#btn-detail-edit").addEventListener("click", () => {
  const s = state.activeSeries;
  if (!s) return;
  $("#edit-ser-title").value = s.title || "";
  $("#edit-ser-author").value = s.author || "";
  $("#edit-ser-artist").value = s.artist || "";
  $("#edit-ser-lang").value = s.language || "pt-BR";
  $("#edit-ser-dir").value = s.reading_direction || "rtl";
  $("#edit-ser-status").value = s.status || "unknown";
  $("#edit-ser-tags").value = (s.tags || []).join(", ");
  $("#edit-ser-desc").value = s.description || "";
  $("#edit-ser-cover-file").value = "";

  const libSel = $("#edit-ser-library");
  libSel.innerHTML = state.libraries
    .map((l) => `<option value="${l.id}">${esc(l.name)}</option>`)
    .join("");
  libSel.value = String(s.library_id || 1);

  const catBox = $("#edit-ser-categories");
  if (!state.categories.length) {
    catBox.innerHTML = `<span class="small muted">Nenhuma categoria criada ainda. Use "+ Categoria" na Biblioteca.</span>`;
  } else {
    const activeCats = new Set(s.categories || []);
    catBox.innerHTML = state.categories
      .map(
        (c) => `
        <label class="filter-pill" style="cursor:pointer;">
          <input type="checkbox" name="edit-ser-cat" value="${c.id}" ${activeCats.has(c.id) ? "checked" : ""} />
          <span>${esc(c.name)}</span>
        </label>`
      )
      .join("");
  }
  openModal("modal-edit-series");
});

$("#btn-save-series-meta").addEventListener("click", async () => {
  const s = state.activeSeries;
  if (!s) return;
  const title = $("#edit-ser-title").value.trim();
  if (!title) { toast("O título não pode ficar vazio.", "error"); return; }

  const tags = $("#edit-ser-tags")
    .value.split(",")
    .map((t) => t.trim())
    .filter(Boolean);
  const categoryIds = $$('input[name="edit-ser-cat"]:checked').map((c) => Number(c.value));

  try {
    await api(`/api/series/${s.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        title,
        author: $("#edit-ser-author").value.trim(),
        artist: $("#edit-ser-artist").value.trim(),
        language: $("#edit-ser-lang").value.trim() || "pt-BR",
        reading_direction: $("#edit-ser-dir").value,
        status: $("#edit-ser-status").value,
        library_id: Number($("#edit-ser-library").value) || 1,
        tags,
        description: $("#edit-ser-desc").value.trim(),
      }),
    });
    await api(`/api/series/${s.id}/categories`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ category_ids: categoryIds }),
    });

    const coverFile = $("#edit-ser-cover-file").files[0];
    if (coverFile) {
      const fd = new FormData();
      fd.append("file", coverFile);
      await api(`/api/series/${s.id}/cover/upload`, { method: "POST", body: fd });
    }

    toast("Metadados e capa salvos!");
    closeModal("modal-edit-series");
    await Promise.all([loadLibrariesAndCategories(), loadLibrary(), openSeriesDetail(s.id)]);
  } catch (err) {
    toast(err.message, "error");
  }
});

$("#btn-detail-add-list").addEventListener("click", async () => {
  if (!state.activeSeries) return;
  await loadReadingLists();
  if (!state.readingLists.length) {
    const name = await uiPrompt({
      title: "Criar primeira Lista de Leitura",
      message: "Você ainda não tem uma Lista de Leitura cadastrada.",
      label: "Nome da lista",
      placeholder: "Ex: Para ler no Kindle, Favoritos",
      confirmLabel: "Criar lista",
    });
    if (!name || !name.trim()) return;
    await api("/api/reading-lists", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: name.trim() }),
    });
    await loadReadingLists();
  }
  $("#addlist-select").innerHTML = state.readingLists
    .map((rl) => `<option value="${rl.id}">${esc(rl.name)} (${rl.item_count} itens)</option>`)
    .join("");
  $("#addlist-chapter-select").innerHTML =
    `<option value="">Série inteira</option>` +
    state.activeSeries.chapters
      .map((ch) => `<option value="${ch.id}">Cap. ${esc(ch.number)} ${ch.title ? `— ${esc(ch.title)}` : ""}</option>`)
      .join("");
  $("#addlist-note").value = "";
  openModal("modal-add-to-list");
});

$("#btn-confirm-add-list").addEventListener("click", async () => {
  if (!state.activeSeries) return;
  const listId = Number($("#addlist-select").value);
  const chVal = $("#addlist-chapter-select").value;
  if (!listId) return;
  try {
    await api(`/api/reading-lists/${listId}/items`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        series_id: state.activeSeries.id,
        chapter_id: chVal ? Number(chVal) : null,
        note: $("#addlist-note").value.trim(),
      }),
    });
    toast("Adicionado à Lista de Leitura!");
    closeModal("modal-add-to-list");
    loadReadingLists();
  } catch (err) {
    toast(err.message, "error");
  }
});

// ---- Reading Lists, Recent Updates & Stats View ----

async function loadListsView() {
  await Promise.all([loadReadingLists(), loadBookmarks(), loadRecentUpdates(), loadReadingStats()]);
}

async function loadBookmarks() {
  state.bookmarks = await api("/api/bookmarks");
  const el = $("#bookmarks-list");
  if (!el) return;
  if (!state.bookmarks.length) {
    el.innerHTML = `<p class="small muted">Nenhuma página marcada ainda. Abra qualquer capítulo no Leitor Web e clique em &#128278; (ou pressione <code>B</code>).</p>`;
    return;
  }
  el.innerHTML = state.bookmarks
    .map(
      (b) => `
      <div class="list-item">
        ${b.has_cover ? `<img class="opds-thumb zoomable-thumb" style="width:42px;height:60px;" src="/api/series/${b.series_id}/cover" data-zoom-src="/api/series/${b.series_id}/cover" data-zoom-title="${esc(b.series_title)}" data-zoom-sub="Cap. ${esc(b.chapter_number)} • Pág. ${b.page_index + 1}" title="Ampliar capa" alt="" />` : ""}
        <div class="list-item-main">
          <div class="list-item-title">${esc(b.series_title)} — Cap. ${esc(b.chapter_number)} <span class="tag tag-accent">Pág. ${b.page_index + 1}</span></div>
          <div class="list-item-sub">${esc(b.note || "Sem anotação")} • ${new Date(b.created_at).toLocaleString()}</div>
        </div>
        <div class="btn-group">
          <button class="btn btn-primary btn-xs" data-bm-open="${b.series_id}:${b.chapter_id}:${b.page_index}" data-bm-label="${esc(b.series_title)} — Cap. ${esc(b.chapter_number)}">Abrir</button>
          <button type="button" class="btn btn-danger btn-xs" data-bm-del="${b.id}" aria-label="Remover marcador da página ${b.page_index + 1}">&times;</button>
        </div>
      </div>`
    )
    .join("");

  $$("[data-bm-open]").forEach((btn) => {
    btn.onclick = async () => {
      const [sid, cid, pidx] = btn.dataset.bmOpen.split(":").map(Number);
      switchView("library");
      await openSeriesDetail(sid);
      openWebReader(sid, cid, btn.dataset.bmLabel, pidx);
    };
  });
  $$("[data-bm-del]").forEach((btn) => {
    btn.onclick = async () => {
      await api(`/api/bookmarks/${btn.dataset.bmDel}`, { method: "DELETE" });
      toast("Marcador removido");
      loadBookmarks();
    };
  });
}

$("#btn-refresh-lists-view").addEventListener("click", loadListsView);

async function loadReadingLists() {
  state.readingLists = await api("/api/reading-lists");
  const box = $("#reading-lists-container");
  if (!box) return;
  if (!state.readingLists.length) {
    box.innerHTML = `<p class="small muted">Nenhuma lista criada ainda. Crie uma acima ou clique em "+ Lista de Leitura" dentro de uma série.</p>`;
    return;
  }
  box.innerHTML = state.readingLists
    .map(
      (rl) => `
      <div class="rl-card">
        <div class="row-between">
          <div>
            <strong>${esc(rl.name)}</strong> <span class="tag">${rl.item_count} item(ns)</span>
            ${rl.description ? `<div class="small muted">${esc(rl.description)}</div>` : ""}
          </div>
          <div class="btn-group">
            <a href="/opds/reading-lists/${rl.id}" target="_blank" class="btn btn-ghost btn-xs">OPDS</a>
            <button type="button" class="btn btn-danger btn-xs" data-del-rl="${rl.id}" aria-label="Excluir lista ${esc(rl.name)}">&times;</button>
          </div>
        </div>
        <div class="list-stack">
          ${
            rl.items.length
              ? rl.items
                  .map(
                    (it, idx) => `
                    <div class="list-item">
                      <div class="list-item-main">
                        <div class="list-item-title">#${idx + 1} ${esc(it.series_title)}${it.chapter_number ? ` — Cap. ${esc(it.chapter_number)}` : ""}</div>
                        ${it.note ? `<div class="list-item-sub">${esc(it.note)}</div>` : ""}
                      </div>
                      <div class="btn-group">
                        <button class="btn btn-primary btn-xs" data-rl-open="${it.series_id}:${it.chapter_id || ""}">${it.chapter_id ? "Ler" : "Abrir"}</button>
                        <button type="button" class="btn btn-ghost btn-xs" data-rl-move="${rl.id}:${idx}:-1" aria-label="Mover item para cima" ${idx === 0 ? "disabled" : ""}>&uarr;</button>
                        <button type="button" class="btn btn-ghost btn-xs" data-rl-move="${rl.id}:${idx}:1" aria-label="Mover item para baixo" ${idx === rl.items.length - 1 ? "disabled" : ""}>&darr;</button>
                        <button type="button" class="btn btn-danger btn-xs" data-rl-del-item="${rl.id}:${it.id}" aria-label="Remover item da lista">&times;</button>
                      </div>
                    </div>`
                  )
                  .join("")
              : `<p class="small muted">Lista vazia.</p>`
          }
        </div>
      </div>`
    )
    .join("");

  $$("[data-del-rl]").forEach((b) => {
    b.onclick = async () => {
      const ok = await uiConfirm({
        title: "Excluir lista de leitura",
        message: "Excluir esta lista de leitura? Suas séries continuarão intactas na biblioteca.",
        confirmLabel: "Excluir lista",
        danger: true,
      });
      if (!ok) return;
      await api(`/api/reading-lists/${b.dataset.delRl}`, { method: "DELETE" });
      toast("Lista removida");
      loadReadingLists();
    };
  });
  $$("[data-rl-del-item]").forEach((b) => {
    b.onclick = async () => {
      const [rlId, itemId] = b.dataset.rlDelItem.split(":");
      await api(`/api/reading-lists/${rlId}/items/${itemId}`, { method: "DELETE" });
      loadReadingLists();
    };
  });
  $$("[data-rl-move]").forEach((b) => {
    b.onclick = async () => {
      const [rlId, idx, delta] = b.dataset.rlMove.split(":").map(Number);
      const rl = state.readingLists.find((x) => x.id === rlId);
      if (!rl) return;
      const target = idx + delta;
      if (target < 0 || target >= rl.items.length) return;
      const ids = rl.items.map((it) => it.id);
      [ids[idx], ids[target]] = [ids[target], ids[idx]];
      await api(`/api/reading-lists/${rlId}/reorder`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ item_ids: ids }),
      });
      loadReadingLists();
    };
  });
  $$("[data-rl-open]").forEach((b) => {
    b.onclick = async () => {
      const [sidStr, cidStr] = b.dataset.rlOpen.split(":");
      const sid = Number(sidStr);
      const cid = cidStr ? Number(cidStr) : null;
      switchView("library");
      await openSeriesDetail(sid);
      if (cid) {
        const ch = state.activeSeries?.chapters.find((c) => c.id === cid);
        openWebReader(sid, cid, `${state.activeSeries?.title || ""} — Cap. ${ch?.number || ""}`);
      }
    };
  });
}

$("#btn-create-rl").addEventListener("click", async () => {
  const name = $("#rl-name").value.trim();
  if (!name) { toast("Informe um nome para a lista.", "error"); return; }
  try {
    await api("/api/reading-lists", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, description: $("#rl-desc").value.trim() }),
    });
    $("#rl-name").value = "";
    $("#rl-desc").value = "";
    toast("Lista de leitura criada!");
    loadReadingLists();
  } catch (err) { toast(err.message, "error"); }
});

async function loadRecentUpdates() {
  const items = await api("/api/updates/recent?limit=25");
  const el = $("#recent-updates-list");
  if (!items.length) {
    el.innerHTML = `<p class="small muted">Nenhum capítulo importado ainda.</p>`;
    return;
  }
  el.innerHTML = items
    .map(
      (u) => `
      <div class="list-item">
        ${u.has_cover ? `<img class="opds-thumb zoomable-thumb" style="width:42px;height:60px;" src="/api/series/${u.series_id}/cover" data-zoom-src="/api/series/${u.series_id}/cover" data-zoom-title="${esc(u.series_title)}" data-zoom-sub="Cap. ${esc(u.number)}" title="Ampliar capa" alt="" />` : ""}
        <div class="list-item-main">
          <div class="list-item-title">${esc(u.series_title)} — Cap. ${esc(u.number)}</div>
          <div class="list-item-sub">${u.page_count} págs • ${esc(u.source_name)} • ${new Date(u.created_at).toLocaleString()}</div>
        </div>
        <button class="btn btn-primary btn-xs" data-upd-read="${u.series_id}:${u.chapter_id}" data-upd-label="${esc(u.series_title)} — Cap. ${esc(u.number)}">Ler</button>
      </div>`
    )
    .join("");

  $$("[data-upd-read]").forEach((b) => {
    b.onclick = async () => {
      const [sid, cid] = b.dataset.updRead.split(":").map(Number);
      switchView("library");
      await openSeriesDetail(sid);
      openWebReader(sid, cid, b.dataset.updLabel);
    };
  });
}

async function loadReadingStats() {
  const st = await api("/api/stats");
  $("#st-pages-read").textContent = st.total_pages_read;
  $("#st-active-days").textContent = st.active_days;
  $("#st-completed-ch").textContent = st.completed_chapters;
  $("#st-completed-series").textContent = st.completed_series;

  const chart = $("#stats-daily-chart");
  if (!st.daily || !st.daily.length) {
    chart.innerHTML = `<span class="small muted" style="align-self:center;margin:auto;">Nenhuma página lida ainda neste perfil.</span>`;
  } else {
    const maxPages = Math.max(1, ...st.daily.map((d) => d.pages || 0));
    chart.innerHTML = st.daily
      .map((d) => {
        const pct = Math.max(5, Math.round(((d.pages || 0) / maxPages) * 100));
        return `
          <div class="bar-col" title="${esc(d.read_date)}: ${d.pages} págs (${d.chapters} caps)">
            <span class="bar-val">${d.pages}</span>
            <div class="bar-fill" style="height:${pct}%"></div>
            <span class="bar-label">${esc(d.read_date.slice(5))}</span>
          </div>`;
      })
      .join("");
  }

  const hist = $("#stats-history-list");
  if (!st.recent_history || !st.recent_history.length) {
    hist.innerHTML = `<p class="small muted">Sem histórico de leitura registrado ainda.</p>`;
  } else {
    hist.innerHTML = st.recent_history
      .map(
        (h) => `
        <div class="list-item">
          <div class="list-item-main">
            <div class="list-item-title">${esc(h.series_title)} — Cap. ${esc(h.chapter_number)}</div>
            <div class="list-item-sub">${h.pages_read} págs alcançadas • ${esc(h.read_date)}</div>
          </div>
          <button class="btn btn-secondary btn-xs" data-hist-read="${h.series_id}:${h.chapter_id}" data-hist-label="${esc(h.series_title)} — Cap. ${esc(h.chapter_number)}">Retomar</button>
        </div>`
      )
      .join("");
    $$("[data-hist-read]").forEach((b) => {
      b.onclick = async () => {
        const [sid, cid] = b.dataset.histRead.split(":").map(Number);
        switchView("library");
        await openSeriesDetail(sid);
        openWebReader(sid, cid, b.dataset.histLabel);
      };
    });
  }
}

$("#btn-detail-convert").addEventListener("click", () => {
  if (!state.activeSeries) return;
  switchView("converter");
  $("#conv-series-select").value = String(state.activeSeries.id);
  loadConverterChapters(state.activeSeries.id);
});

$("#btn-detail-add-chapter").addEventListener("click", () => openImportModal(state.activeSeries?.id || null));

let searchTimer = null;
$("#library-search").addEventListener("input", (e) => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => loadLibrary(e.target.value), 250);
});

// ---- Watch Folder Scan ----

async function triggerWatchScan(targetStatusEl = null) {
  const scanBtn = $("#btn-watch-scan-panel");
  const topScanBtn = $("#btn-scan-watch");
  if (scanBtn) scanBtn.disabled = true;
  if (topScanBtn) topScanBtn.disabled = true;
  if (targetStatusEl) renderInlineProgress(targetStatusEl, "Escaneando pasta monitorada...", { indeterminate: true });
  try {
    const res = await api("/api/watch/scan", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    const jobNote = res.triggered_job_ids?.length ? ` • ${res.triggered_job_ids.length} conversão(ões) iniciada(s)` : "";
    const msg = `Pasta automática: ${res.imported_count} novo(s), ${res.skipped_count} já na biblioteca${jobNote}.`;
    toast(msg);
    if (targetStatusEl) targetStatusEl.textContent = msg;
    if (res.imported_count > 0) await Promise.all([loadLibrary(), loadDashboard(), loadJobs()]);
    if (res.triggered_job_ids?.length) startJobPolling();
    loadWatchAutomation();
  } catch (err) {
    toast(err.message, "error");
    if (targetStatusEl) renderInlineProgress(targetStatusEl, `Erro: ${err.message}`, { error: true });
  } finally {
    if (scanBtn) scanBtn.disabled = false;
    if (topScanBtn) topScanBtn.disabled = false;
  }
}

$("#btn-scan-watch").addEventListener("click", () => triggerWatchScan());
$("#btn-watch-scan-panel").addEventListener("click", () => triggerWatchScan($("#watch-scan-result")));

async function loadWatchAutomation() {
  const st = await api("/api/watch/automation");
  const cfg = st.config;
  $("#watch-dir-path").textContent = st.effective_folder;
  $("#watch-folder-input").value = cfg.folder_path || "";
  $("#watch-interval-input").value = cfg.interval_seconds || 20;
  $("#watch-enabled-toggle").checked = !!cfg.enabled;
  $("#watch-autoconv-toggle").checked = !!cfg.auto_convert;
  state.watchGenerateBubbles = cfg.generate_bubbles === undefined ? null : cfg.generate_bubbles;
  state.watchGenerateBubblesDirty = false;
  state.watchBubbleConfidence = cfg.bubble_confidence === undefined ? null : cfg.bubble_confidence;
  state.watchIncludeFreeText = cfg.include_free_text === undefined ? null : cfg.include_free_text;
  $("#watch-generate-bubbles").checked = cfg.generate_bubbles ?? !!state.prefs.generate_bubbles_on_export;

  const pSel = $("#watch-preset-select");
  pSel.innerHTML = state.presets.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("");
  pSel.value = cfg.preset_id || "koreader";

  $("#watch-format-select").value = cfg.output_format || "cbz";

  const tSel = $("#watch-copy-target-select");
  tSel.innerHTML =
    `<option value="">— Não copiar automaticamente —</option>` +
    state.targets.map((t) => `<option value="${t.id}">${esc(t.name)}</option>`).join("");
  tSel.value = cfg.auto_copy_target_id ? String(cfg.auto_copy_target_id) : "";

  const badge = $("#watch-daemon-badge");
  badge.textContent = st.daemon_running ? `Ativo (${cfg.interval_seconds}s)` : "Manual";
  badge.className = `tag ${st.daemon_running ? "tag-ok" : ""}`;
  if (st.last_run_at) {
    $("#watch-scan-result").textContent = `Última checagem: ${new Date(st.last_run_at).toLocaleTimeString()} • Total auto-importado: ${st.total_auto_imported}`;
  }
}

$("#watch-generate-bubbles").addEventListener("change", () => {
  state.watchGenerateBubblesDirty = true;
});

$("#btn-save-watch-auto").addEventListener("click", async () => {
  const copyTargetVal = $("#watch-copy-target-select").value;
  const watchBubEl = $("#watch-generate-bubbles");
  const generateBubbles = watchBubEl.disabled
    ? state.watchGenerateBubbles
    : state.watchGenerateBubbles === null && !state.watchGenerateBubblesDirty
    ? null
    : watchBubEl.checked;
  try {
    await api("/api/watch/automation", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        enabled: $("#watch-enabled-toggle").checked,
        folder_path: $("#watch-folder-input").value.trim(),
        interval_seconds: Number($("#watch-interval-input").value) || 20,
        auto_convert: $("#watch-autoconv-toggle").checked,
        preset_id: $("#watch-preset-select").value || "koreader",
        output_format: $("#watch-format-select").value || "cbz",
        auto_copy_target_id: copyTargetVal ? Number(copyTargetVal) : null,
        generate_bubbles: generateBubbles,
        bubble_confidence: state.watchBubbleConfidence,
        include_free_text: state.watchIncludeFreeText,
      }),
    });
    state.watchGenerateBubbles = generateBubbles;
    state.watchGenerateBubblesDirty = false;
    toast("Regras de automação do Watch Folder salvas!");
    loadWatchAutomation();
  } catch (err) {
    toast(err.message, "error");
  }
});

// ---- Import Modal ----

function populateSeriesSelects() {
  const impSel = $("#imp-series-select");
  const convSel = $("#conv-series-select");
  const prevConv = convSel.value;

  impSel.innerHTML =
    `<option value="">— Criar nova série automaticamente —</option>` +
    state.series.map((s) => `<option value="${s.id}">${esc(s.title)}</option>`).join("");

  convSel.innerHTML = state.series.length
    ? state.series.map((s) => `<option value="${s.id}">${esc(s.title)} (${s.chapter_count} cap)</option>`).join("")
    : `<option value="">Importe uma série primeiro</option>`;

  if (prevConv && state.series.some((s) => String(s.id) === prevConv)) {
    convSel.value = prevConv;
  }
}

function showLibraryGridView() {
  state.activeSeries = null;
  switchView("library");
  $("#series-detail").classList.add("hidden");
  $("#library-view-header")?.classList.remove("hidden");
  $("#dashboard-strip").classList.remove("hidden");
  $("#quick-shelf-bar").classList.remove("hidden");
  $("#library-filters-bar").classList.toggle("hidden", !state.filtersOpen);
  $("#library-grid").classList.remove("hidden");
  renderLibraryGrid();
}

function resetLocalImportPreview() {
  state.localImportPreview = null;
  const box = $("#import-local-preview");
  if (box) {
    box.innerHTML = "";
    box.classList.add("hidden");
  }
  const btn = $("#btn-submit-local");
  if (btn) {
    btn.textContent = "Importar do Disco";
    btn.disabled = Boolean(state.activeLocalImportJobId);
  }
}

function updateLocalImportSubmitButton() {
  const btn = $("#btn-submit-local");
  if (!btn) return;
  if (state.activeLocalImportJobId) {
    btn.disabled = true;
    btn.textContent = "Importando...";
    return;
  }
  const preview = state.localImportPreview;
  if (!preview) {
    btn.disabled = false;
    btn.textContent = "Importar do Disco";
    return;
  }
  const checkedInputs = $$('input[name="imp-file-sel"]:checked');
  const count = checkedInputs.length;
  if (count === 0) {
    btn.disabled = true;
    btn.textContent =
      preview.new_files === 0 && preview.duplicate_files > 0
        ? "Todos os arquivos já estão na biblioteca"
        : "Selecione ao menos 1 arquivo";
    return;
  }
  let totalBytes = 0;
  const seriesSet = new Set();
  checkedInputs.forEach((cb) => {
    totalBytes += Number(cb.dataset.sizeBytes || 0);
    seriesSet.add(cb.dataset.seriesKey || "");
  });
  const serPart = seriesSet.size > 1 ? `${seriesSet.size} séries • ` : "";
  btn.disabled = false;
  btn.textContent = `Importar ${count} arquivo(s) (${serPart}${formatBytes(totalBytes)})`;
}

function renderLocalImportPreview(data) {
  state.localImportPreview = data;
  const box = $("#import-local-preview");
  if (!box) return;
  box.classList.remove("hidden");

  const dupPill =
    data.duplicate_files > 0
      ? `<span class="tag tag-warn">${data.duplicate_files} já importado(s)</span>`
      : "";
  const kindLabel =
    data.series_count > 1
      ? `${data.series_count} séries detectadas`
      : data.series_count === 1
      ? `1 série detectada`
      : "Prévia";

  const groupsHtml = data.series_groups
    .map((grp, gIdx) => {
      const allDup = grp.new_count === 0;
      const statusBadge = allDup
        ? `<span class="tag tag-ok">Já importada</span>`
        : grp.existing_series_id
        ? `<span class="tag tag-accent">Série existente</span>`
        : `<span class="tag">Nova série</span>`;
      const dupSub = grp.duplicate_count > 0 ? ` • ${grp.duplicate_count} duplicado(s)` : "";
      const authorSub = grp.author ? `${esc(grp.author)} • ` : "";
      const filesHtml = grp.items
        .map((it) => {
          const volTag = it.volume ? `Vol. ${esc(it.volume)}` : `Cap. ${esc(it.chapter_number)}`;
          const dupTag = it.is_duplicate ? `<span class="tag tag-ok">Já importado</span>` : "";
          const pageInfo = it.page_count > 0 ? `${it.page_count} págs • ` : "";
          return `
            <label class="import-file-row ${it.is_duplicate ? "is-dup" : ""}">
              <input type="checkbox" name="imp-file-sel" value="${esc(it.path)}" data-group-idx="${gIdx}" data-series-key="${gIdx}" data-size-bytes="${it.size_bytes}" ${it.is_duplicate ? "disabled" : "checked"} />
              <span class="import-file-name truncate" title="${esc(it.name)}">${esc(it.name)}</span>
              <span class="tag">${volTag}</span>
              <span class="small muted tabular">${pageInfo}${formatBytes(it.size_bytes)}</span>
              ${dupTag}
            </label>`;
        })
        .join("");

      return `
        <div class="import-preview-group ${allDup ? "is-dup" : ""}">
          <div class="import-preview-group-head">
            <label class="import-group-check">
              <input type="checkbox" data-imp-group="${gIdx}" ${allDup ? "disabled" : "checked"} />
              <div class="list-item-main">
                <div class="list-item-title">${esc(grp.series_title)} ${statusBadge}</div>
                <div class="list-item-sub">${authorSub}${grp.file_count} arquivo(s) • ${grp.total_pages} págs • ${formatBytes(grp.total_size_bytes)}${dupSub}</div>
              </div>
            </label>
          </div>
          <details class="import-preview-details"${data.series_count === 1 ? " open" : ""}>
            <summary>Ver ${grp.file_count} arquivo(s)</summary>
            <div class="import-preview-files">${filesHtml}</div>
          </details>
        </div>`;
    })
    .join("");

  box.innerHTML = `
    <div class="import-preview-head">
      <div>
        <strong>${kindLabel}</strong>
        <span class="small muted">• ${data.new_files} novo(s) de ${data.total_files} arquivo(s) (${formatBytes(data.new_size_bytes || data.total_size_bytes)})</span>
        ${dupPill}
      </div>
      <div class="btn-group">
        <button type="button" class="btn btn-ghost btn-xs" data-imp-sel-all="1">Todas</button>
        <button type="button" class="btn btn-ghost btn-xs" data-imp-sel-none="1">Nenhuma</button>
      </div>
    </div>
    <div class="import-preview-list">${groupsHtml}</div>`;

  box.querySelectorAll("[data-imp-group]").forEach((gcb) => {
    gcb.addEventListener("change", () => {
      const gIdx = gcb.dataset.impGroup;
      box.querySelectorAll(`input[name="imp-file-sel"][data-group-idx="${gIdx}"]:not(:disabled)`).forEach((fcb) => {
        fcb.checked = gcb.checked;
      });
      updateLocalImportSubmitButton();
    });
  });

  box.querySelectorAll('input[name="imp-file-sel"]').forEach((fcb) => {
    fcb.addEventListener("change", () => {
      const gIdx = fcb.dataset.groupIdx;
      const groupFiles = Array.from(
        box.querySelectorAll(`input[name="imp-file-sel"][data-group-idx="${gIdx}"]:not(:disabled)`)
      );
      const gcb = box.querySelector(`[data-imp-group="${gIdx}"]`);
      if (gcb && groupFiles.length) {
        gcb.checked = groupFiles.some((el) => el.checked);
      }
      updateLocalImportSubmitButton();
    });
  });

  const selAllBtn = box.querySelector("[data-imp-sel-all]");
  const selNoneBtn = box.querySelector("[data-imp-sel-none]");
  if (selAllBtn) {
    selAllBtn.onclick = () => {
      box.querySelectorAll('input[type="checkbox"]:not(:disabled)').forEach((cb) => (cb.checked = true));
      updateLocalImportSubmitButton();
    };
  }
  if (selNoneBtn) {
    selNoneBtn.onclick = () => {
      box.querySelectorAll('input[type="checkbox"]:not(:disabled)').forEach((cb) => (cb.checked = false));
      updateLocalImportSubmitButton();
    };
  }

  updateLocalImportSubmitButton();
}

async function inspectLocalImportPath(silentIfEmpty = false) {
  const pathVal = $("#imp-local-path").value.trim();
  const box = $("#import-local-preview");
  if (!pathVal) {
    resetLocalImportPreview();
    if (!silentIfEmpty) toast("Informe ou escolha uma pasta ou arquivo local.", "error");
    return null;
  }
  if (box) {
    box.classList.remove("hidden");
    renderInlineProgress(box, "Analisando pasta e detectando séries...", { indeterminate: true });
  }
  const inspectBtn = $("#btn-inspect-local");
  if (inspectBtn) inspectBtn.disabled = true;
  try {
    const sid = $("#imp-series-select").value;
    const data = await api("/api/import/local/inspect", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        path: pathVal,
        series_id: sid ? Number(sid) : null,
        series_title: $("#imp-series-title").value.trim() || null,
        chapter_number: $("#imp-ch-num").value.trim() || null,
        volume: $("#imp-vol").value.trim() || null,
      }),
    });
    renderLocalImportPreview(data);
    return data;
  } catch (err) {
    state.localImportPreview = null;
    if (box) {
      box.classList.remove("hidden");
      renderInlineProgress(box, `Não foi possível analisar: ${err.message}`, { error: true });
    }
    updateLocalImportSubmitButton();
    return null;
  } finally {
    if (inspectBtn) inspectBtn.disabled = false;
  }
}

async function attachToLocalImportJob(jobId) {
  const btn = $("#btn-submit-local");
  const statusEl = $("#import-status");
  state.activeLocalImportJobId = jobId;
  if (btn) btn.disabled = true;
  updateLocalImportSubmitButton();
  startJobPolling();

  const cancelCurrent = async () => {
    await api(`/api/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" });
    toast("Cancelamento solicitado...");
    loadJobs();
  };

  try {
    const doneJob = await pollJobUntilDone(jobId, (cur) => {
      const pct = Number.isFinite(Number(cur.progress)) ? Number(cur.progress) : null;
      renderInlineProgress(statusEl, cur.message || "Importando do disco...", {
        pct: pct && pct > 0 ? pct : null,
        indeterminate: !pct || pct <= 0,
        onCancel: cancelCurrent,
      });
    });
    const meta = doneJob.result_meta || {};
    state.lastHandledJobId = jobId;
    renderInlineProgress(statusEl, doneJob.message || "Importação concluída!", { pct: 100 });
    toast(doneJob.message || "Importado com sucesso!");
    state.activeLocalImportJobId = null;
    resetLocalImportPreview();
    closeModal("modal-import");
    await Promise.all([loadLibrariesAndCategories(), loadLibrary(), loadDashboard(), loadJobs()]);
    if ((meta.series_count || 0) > 1) {
      showLibraryGridView();
    } else if (meta.series_id && (meta.chapters_count || 0) > 0) {
      openSeriesDetail(meta.series_id);
    }
  } catch (err) {
    state.lastHandledJobId = jobId;
    state.activeLocalImportJobId = null;
    const isCancel = String(err.message || "").toLowerCase().includes("cancelad");
    renderInlineProgress(statusEl, isCancel ? "Importação cancelada." : `Erro: ${err.message}`, { error: true });
    toast(err.message, isCancel ? "ok" : "error");
    await Promise.all([loadLibrary(), loadDashboard(), loadJobs()]);
    if ($("#imp-local-path").value.trim()) inspectLocalImportPath(true);
  } finally {
    state.activeLocalImportJobId = null;
    updateLocalImportSubmitButton();
  }
}

function openImportModal(preselectSeriesId = null) {
  populateSeriesSelects();
  $("#imp-series-select").value = preselectSeriesId ? String(preselectSeriesId) : "";
  $("#imp-series-title").value = "";
  $("#imp-ch-num").value = "";
  $("#imp-vol").value = "";
  $("#upload-file-summary").textContent = "";
  $("#imp-files").value = "";

  const runningLocal = state.jobs.find(
    (j) => j.kind === "local_import" && (j.status === "running" || j.status === "queued")
  );
  if (runningLocal) {
    $$("[data-import-tab]").forEach((t) => {
      const act = t.dataset.importTab === "local";
      t.classList.toggle("active", act);
      t.setAttribute("aria-selected", act ? "true" : "false");
    });
    $("#import-pane-upload").classList.add("hidden");
    $("#import-pane-local").classList.remove("hidden");
    openModal("modal-import");
    if (state.activeLocalImportJobId !== runningLocal.id) {
      attachToLocalImportJob(runningLocal.id);
    }
    return;
  }

  $("#import-status").textContent = "";
  resetLocalImportPreview();
  openModal("modal-import");
  if ($("#imp-local-path").value.trim() && !$("#import-pane-local").classList.contains("hidden")) {
    inspectLocalImportPath(true);
  }
}

$("#btn-open-import").addEventListener("click", () => openImportModal());
$("#btn-empty-import").addEventListener("click", () => openImportModal());
$("#btn-empty-import").addEventListener("keydown", (e) => {
  if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openImportModal(); }
});

$$("[data-import-tab]").forEach((tab) => {
  tab.addEventListener("click", () => {
    $$("[data-import-tab]").forEach((t) => {
      const act = t === tab;
      t.classList.toggle("active", act);
      t.setAttribute("aria-selected", act ? "true" : "false");
    });
    const mode = tab.dataset.importTab;
    $("#import-pane-upload").classList.toggle("hidden", mode !== "upload");
    $("#import-pane-local").classList.toggle("hidden", mode !== "local");
    if (mode === "local" && $("#imp-local-path").value.trim() && !state.localImportPreview) {
      inspectLocalImportPath(true);
    }
  });
});

$("#btn-inspect-local").addEventListener("click", () => inspectLocalImportPath(false));
$("#imp-local-path").addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    inspectLocalImportPath(false);
  }
});

let impInspectTimer = null;
const scheduleLocalReinspect = () => {
  if (!$("#imp-local-path").value.trim() || $("#import-pane-local").classList.contains("hidden")) return;
  clearTimeout(impInspectTimer);
  impInspectTimer = setTimeout(() => inspectLocalImportPath(true), 350);
};
$("#imp-series-select").addEventListener("change", scheduleLocalReinspect);
$("#imp-series-title").addEventListener("input", scheduleLocalReinspect);

$("#imp-files").addEventListener("change", (e) => {
  const count = e.target.files.length;
  $("#upload-file-summary").textContent = count ? `${count} arquivo(s) selecionado(s)` : "";
});

$("#btn-submit-upload").addEventListener("click", async () => {
  const files = $("#imp-files").files;
  if (!files.length) { toast("Selecione pelo menos um arquivo.", "error"); return; }
  const btn = $("#btn-submit-upload");
  const statusEl = $("#import-status");
  const fd = new FormData();
  for (const f of files) fd.append("files", f);
  const sid = $("#imp-series-select").value;
  if (sid) fd.append("series_id", sid);
  fd.append("series_title", $("#imp-series-title").value.trim());
  fd.append("chapter_number", $("#imp-ch-num").value.trim());
  fd.append("volume", $("#imp-vol").value.trim());
  fd.append("language", state.prefs.default_language || "pt-BR");
  fd.append("reading_direction", state.prefs.default_reading_direction || "rtl");

  btn.disabled = true;
  renderInlineProgress(statusEl, "Enviando arquivos...", { pct: 2 });
  try {
    const res = await uploadFormWithProgress("/api/import/upload", fd, (loaded, total) => {
      const uploadPct = Math.round((loaded / Math.max(1, total)) * 85);
      if (uploadPct >= 85) {
        renderInlineProgress(statusEl, "Processando e salvando capítulos...", { indeterminate: true });
      } else {
        renderInlineProgress(statusEl, `Enviando arquivos (${formatBytes(loaded)} / ${formatBytes(total)})...`, { pct: uploadPct });
      }
    });
    renderInlineProgress(statusEl, "Concluído!", { pct: 100 });
    const sc = res.series_count || 1;
    toast(
      sc > 1
        ? `Importadas ${sc} séries • ${res.chapters.length} capítulo(s)!`
        : `Importado: ${res.chapters.length} capítulo(s) em "${res.series.title}"`
    );
    closeModal("modal-import");
    await Promise.all([loadLibrariesAndCategories(), loadLibrary(), loadDashboard()]);
    if (sc > 1) showLibraryGridView();
    else if (res.series?.id) openSeriesDetail(res.series.id);
  } catch (err) {
    renderInlineProgress(statusEl, `Erro: ${err.message}`, { error: true });
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
  }
});

$("#btn-submit-local").addEventListener("click", async () => {
  if (state.activeLocalImportJobId) return;
  const path = $("#imp-local-path").value.trim();
  if (!path) { toast("Informe um caminho local.", "error"); return; }
  const btn = $("#btn-submit-local");
  const statusEl = $("#import-status");

  let selectedPaths = null;
  if (state.localImportPreview) {
    const checked = $$('input[name="imp-file-sel"]:checked').map((cb) => cb.value);
    if (!checked.length) {
      toast("Selecione ao menos um arquivo novo para importar.", "error");
      return;
    }
    selectedPaths = checked;
  }

  btn.disabled = true;
  renderInlineProgress(statusEl, "Iniciando importação do disco...", { pct: 2 });
  try {
    const sid = $("#imp-series-select").value;
    const job = await api("/api/import/local/async", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        path,
        series_id: sid ? Number(sid) : null,
        series_title: $("#imp-series-title").value.trim() || null,
        chapter_number: $("#imp-ch-num").value.trim() || null,
        volume: $("#imp-vol").value.trim() || null,
        language: state.prefs.default_language || "pt-BR",
        reading_direction: state.prefs.default_reading_direction || "rtl",
        selected_paths: selectedPaths,
        skip_duplicates: true,
      }),
    });
    await attachToLocalImportJob(job.id);
  } catch (err) {
    renderInlineProgress(statusEl, `Erro: ${err.message}`, { error: true });
    toast(err.message, "error");
    btn.disabled = false;
    updateLocalImportSubmitButton();
  }
});

// ---- AniList Metadata ----

$("#btn-detail-anilist").addEventListener("click", () => {
  if (!state.activeSeries) return;
  $("#anilist-query").value = state.activeSeries.title;
  $("#anilist-results").innerHTML = "";
  openModal("modal-anilist");
  runAnilistSearch();
});

$("#btn-anilist-search").addEventListener("click", runAnilistSearch);
$("#anilist-query").addEventListener("keydown", (e) => { if (e.key === "Enter") runAnilistSearch(); });

async function runAnilistSearch() {
  const q = $("#anilist-query").value.trim();
  if (!q) return;
  $("#anilist-results").innerHTML = `<p class="muted">Consultando AniList...</p>`;
  try {
    const items = await api(`/api/metadata/anilist?q=${encodeURIComponent(q)}`);
    if (!items.length) { $("#anilist-results").innerHTML = `<p class="muted">Nenhum resultado encontrado.</p>`; return; }
    $("#anilist-results").innerHTML = items
      .map(
        (m, idx) => `
        <div class="list-item">
          <div class="opds-card-top grow-1">
            ${m.cover_url ? `<img class="opds-thumb zoomable-thumb" src="${esc(m.cover_url)}" data-zoom-src="${esc(m.cover_url)}" data-zoom-title="${esc(m.title)}" data-zoom-sub="${esc(m.author || "")}" title="Ampliar capa" alt="" />` : ""}
            <div class="list-item-main">
              <div class="list-item-title">${esc(m.title)} ${m.native_title ? `<span class="muted">(${esc(m.native_title)})</span>` : ""}</div>
              <div class="list-item-sub">${esc(m.author || "Autor desconhecido")} • ${m.volumes ? `${m.volumes} vols` : ""} ${m.chapters ? `${m.chapters} caps` : ""}</div>
              <div class="small muted">${esc((m.description || "").slice(0, 180))}...</div>
            </div>
          </div>
          <button class="btn btn-primary btn-sm" data-apply-meta="${idx}">Aplicar</button>
        </div>`
      )
      .join("");

    $$("[data-apply-meta]").forEach((btn) => {
      btn.onclick = async () => {
        const chosen = items[Number(btn.dataset.applyMeta)];
        btn.disabled = true;
        btn.textContent = "Aplicando...";
        try {
          await api(`/api/series/${state.activeSeries.id}/metadata/apply`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              anilist_id: chosen.anilist_id,
              title: chosen.title,
              author: chosen.author,
              artist: chosen.artist,
              description: chosen.description,
              genres: chosen.genres,
              cover_url: chosen.cover_url,
              volumes: chosen.volumes,
              chapters: chosen.chapters,
            }),
          });
          toast("Metadados e capa aplicados!");
          closeModal("modal-anilist");
          await loadLibrary();
          await openSeriesDetail(state.activeSeries.id);
        } catch (err) {
          toast(err.message, "error");
          btn.disabled = false;
          btn.textContent = "Aplicar";
        }
      };
    });
  } catch (err) {
    $("#anilist-results").innerHTML = `<p class="muted">Erro: ${esc(err.message)}</p>`;
  }
}

// ---- Full Web Manga Reader Pro (RTL / LTR / Double / Webtoon / Guided Panel View + Chapters + Scrubber + Fit/Filters) ----

async function openWebReader(seriesId, chapterId, titleLabel, startPageIndex = null) {
  let chapters = state.activeSeries && state.activeSeries.id === seriesId ? state.activeSeries.chapters : [];
  let seriesTitle = state.activeSeries && state.activeSeries.id === seriesId ? state.activeSeries.title : "";
  if (!chapters.length) {
    const ser = await api(`/api/series/${seriesId}`).catch(() => null);
    if (ser) {
      chapters = ser.chapters || [];
      seriesTitle = ser.title || "";
    }
  }
  const data = await api(`/api/chapters/${chapterId}/pages`);
  if (!data.pages.length) { toast("Capítulo sem páginas.", "error"); return; }

  const saved = state.activeProgressMap[chapterId];
  const initialIdx =
    startPageIndex !== null && startPageIndex !== undefined
      ? Math.max(0, Math.min(startPageIndex, data.pages.length - 1))
      : saved
      ? Math.min(saved.page_index, data.pages.length - 1)
      : 0;
  state.reader = {
    seriesId,
    seriesTitle,
    chapters,
    chapterId,
    pages: data.pages,
    index: initialIdx,
    mode: saved?.mode || state.prefs.reader_default_mode || state.activeSeries?.reading_direction || "rtl",
    fit: state.prefs.reader_default_fit || "fit-height",
    filter: state.prefs.reader_default_filter || "none",
    panelsCache: {},
    panelIdx: 0,
  };
  $("#reader-title").textContent = titleLabel;
  $("#reader-mode-select").value = state.reader.mode;
  $("#reader-fit-select").value = state.reader.fit;
  $("#reader-filter-select").value = state.reader.filter;
  updateReaderChapterButtons();
  openModal("modal-reader");
  renderReaderView();
}

function preloadNextPages() {
  const r = state.reader;
  for (const offset of [1, 2]) {
    const next = r.pages[r.index + offset];
    if (next && next.url) {
      const img = new Image();
      img.src = next.url;
    }
  }
}

function updateReaderChapterButtons() {
  const r = state.reader;
  const idx = r.chapters.findIndex((c) => c.id === r.chapterId);
  $("#btn-reader-prev-ch").disabled = idx <= 0;
  $("#btn-reader-next-ch").disabled = idx < 0 || idx >= r.chapters.length - 1;
}

async function switchReaderChapter(delta) {
  const r = state.reader;
  const idx = r.chapters.findIndex((c) => c.id === r.chapterId);
  if (idx < 0) return false;
  const target = r.chapters[idx + delta];
  if (!target) return false;
  const label = `${r.seriesTitle || "Série"} — Cap. ${target.number}`;
  toast(delta > 0 ? `Próximo capítulo: Cap. ${target.number}` : `Capítulo anterior: Cap. ${target.number}`);
  await openWebReader(r.seriesId, target.id, label);
  return true;
}

function updateReaderScrubber() {
  const r = state.reader;
  const scrub = $("#reader-scrubber");
  scrub.max = String(Math.max(0, r.pages.length - 1));
  scrub.value = String(Math.min(r.index, Math.max(0, r.pages.length - 1)));
  $("#reader-scrub-label").textContent = `Pág. ${r.index + 1}`;
  $("#reader-scrub-total").textContent = String(r.pages.length);
}

function applyReaderStageClasses() {
  const r = state.reader;
  const stage = $("#reader-stage");
  stage.classList.toggle("webtoon-mode", r.mode === "webtoon");
  stage.classList.toggle("fit-width", r.fit === "fit-width");
  stage.classList.toggle("fit-original", r.fit === "original");
  stage.classList.toggle("filter-sepia", r.filter === "sepia");
  stage.classList.toggle("filter-eink", r.filter === "eink");
}

function persistReaderProgress() {
  const r = state.reader;
  if (!r.seriesId || !r.chapterId || !r.pages.length) return;
  api("/api/progress", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      series_id: r.seriesId,
      chapter_id: r.chapterId,
      page_index: r.index,
      total_pages: r.pages.length,
      mode: r.mode,
    }),
  })
    .then((p) => { state.activeProgressMap[r.chapterId] = p; })
    .catch(() => {});
}

async function getPanelsForPage(pageIndex) {
  const r = state.reader;
  const key = `${r.chapterId}:${pageIndex}`;
  if (r.panelsCache[key]) return r.panelsCache[key];
  const res = await api(`/api/chapters/${r.chapterId}/pages/${pageIndex}/panels?direction=rtl`);
  r.panelsCache[key] = res.panels;
  return res.panels;
}

async function renderGuidedPanel() {
  const r = state.reader;
  const stage = $("#reader-stage");
  applyReaderStageClasses();
  const page = r.pages[r.index];
  const panels = await getPanelsForPage(r.index);
  if (!panels.length) return;
  r.panelIdx = Math.max(0, Math.min(panels.length - 1, r.panelIdx));
  const box = panels[r.panelIdx];

  $("#reader-counter").textContent = `Q ${r.panelIdx + 1}/${panels.length} • Pág ${r.index + 1}/${r.pages.length}`;
  $("#reader-subtitle").textContent = "Guided Panel View RTL: navega automaticamente quadro a quadro (setas ←/→ ou clique)";
  updateReaderScrubber();

  stage.innerHTML = `<canvas id="reader-panel-canvas" class="reader-panel-canvas"></canvas>`;
  const canvas = $("#reader-panel-canvas");
  const img = new Image();
  img.onload = () => {
    const sx = Math.floor(box.x * img.naturalWidth);
    const sy = Math.floor(box.y * img.naturalHeight);
    const sw = Math.max(1, Math.floor(box.w * img.naturalWidth));
    const sh = Math.max(1, Math.floor(box.h * img.naturalHeight));
    canvas.width = sw;
    canvas.height = sh;
    canvas.getContext("2d").drawImage(img, sx, sy, sw, sh, 0, 0, sw, sh);
  };
  img.src = page.url;
  persistReaderProgress();
}

function renderReaderView() {
  const r = state.reader;
  const stage = $("#reader-stage");
  applyReaderStageClasses();
  updateReaderScrubber();

  if (r.mode === "panel_rtl") {
    renderGuidedPanel();
    return;
  }

  if (r.mode === "webtoon") {
    $("#reader-counter").textContent = `${r.pages.length} págs (Webtoon)`;
    $("#reader-subtitle").textContent = "Rolagem vertical contínua";
    stage.innerHTML = r.pages.map((p, i) => `<img src="${p.url}" alt="Página ${i + 1}" loading="lazy" />`).join("");
    r.index = r.pages.length - 1;
    updateReaderScrubber();
    persistReaderProgress();
    return;
  }

  if (r.mode === "double_rtl") {
    const p1 = r.pages[r.index];
    const p2 = r.pages[r.index + 1];
    $("#reader-counter").textContent = p2 ? `${r.index + 1}-${r.index + 2} / ${r.pages.length}` : `${r.index + 1} / ${r.pages.length}`;
    $("#reader-subtitle").textContent = "Página dupla RTL (clique ou setas ←/→)";
    stage.innerHTML = `<div class="reader-spread">${p2 ? `<img src="${p2.url}" alt="" />` : ""}<img src="${p1.url}" alt="" /></div>`;
    persistReaderProgress();
    return;
  }

  const page = r.pages[r.index];
  $("#reader-counter").textContent = `${r.index + 1} / ${r.pages.length}`;
  $("#reader-subtitle").textContent = r.mode === "rtl" ? "Mangá RTL: seta ← avança, seta → volta" : "Ocidental LTR: seta → avança, seta ← volta";
  stage.innerHTML = `<img class="reader-single" src="${page.url}" alt="Página ${r.index + 1}" />`;
  stage.scrollTop = 0;
  preloadNextPages();
  persistReaderProgress();
}

async function stepReader(delta) {
  const r = state.reader;
  if (r.mode === "webtoon") return;

  if (r.mode === "panel_rtl") {
    const panels = await getPanelsForPage(r.index);
    const nextPanel = r.panelIdx + delta;
    if (nextPanel >= 0 && nextPanel < panels.length) {
      r.panelIdx = nextPanel;
      renderGuidedPanel();
      return;
    }
    const nextPage = r.index + (delta > 0 ? 1 : -1);
    if (nextPage >= 0 && nextPage < r.pages.length) {
      r.index = nextPage;
      const np = await getPanelsForPage(r.index);
      r.panelIdx = delta > 0 ? 0 : Math.max(0, np.length - 1);
      renderGuidedPanel();
    } else if (delta > 0 && state.prefs.reader_auto_next_chapter) {
      await switchReaderChapter(1);
    } else if (delta < 0 && state.prefs.reader_auto_next_chapter) {
      await switchReaderChapter(-1);
    }
    return;
  }

  const step = r.mode === "double_rtl" ? 2 : 1;
  const rawNext = r.index + delta * step;
  if (rawNext >= r.pages.length) {
    if (state.prefs.reader_auto_next_chapter) await switchReaderChapter(1);
    return;
  }
  if (rawNext < 0) {
    if (state.prefs.reader_auto_next_chapter) await switchReaderChapter(-1);
    return;
  }
  const next = Math.max(0, Math.min(r.pages.length - 1, rawNext));
  if (next !== r.index) {
    r.index = next;
    renderReaderView();
  }
}

$("#reader-mode-select").addEventListener("change", (e) => {
  state.reader.mode = e.target.value;
  state.reader.panelIdx = 0;
  renderReaderView();
});
$("#reader-fit-select").addEventListener("change", (e) => {
  state.reader.fit = e.target.value;
  applyReaderStageClasses();
});
$("#reader-filter-select").addEventListener("change", (e) => {
  state.reader.filter = e.target.value;
  applyReaderStageClasses();
});
$("#reader-scrubber").addEventListener("input", (e) => {
  const idx = Number(e.target.value);
  if (!Number.isNaN(idx) && idx >= 0 && idx < state.reader.pages.length) {
    state.reader.index = idx;
    state.reader.panelIdx = 0;
    renderReaderView();
  }
});
$("#btn-reader-prev-ch").addEventListener("click", () => switchReaderChapter(-1));
$("#btn-reader-next-ch").addEventListener("click", () => switchReaderChapter(1));
$("#btn-reader-prev").addEventListener("click", () => stepReader(state.reader.mode === "ltr" ? -1 : 1));
$("#btn-reader-next").addEventListener("click", () => stepReader(state.reader.mode === "ltr" ? 1 : -1));
$("#btn-reader-bookmark").addEventListener("click", async () => {
  const r = state.reader;
  if (!r.seriesId || !r.chapterId) return;
  const note = await uiPrompt({
    title: `Marcar página ${r.index + 1}`,
    message: "Adicione uma anotação opcional para lembrar desta cena.",
    label: "Anotação (opcional)",
    placeholder: "Ex: Início da luta, diálogo importante...",
    defaultValue: "",
    confirmLabel: "Salvar marcador",
  });
  if (note === null) return;
  try {
    await api("/api/bookmarks", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        series_id: r.seriesId,
        chapter_id: r.chapterId,
        page_index: r.index,
        note: note.trim(),
      }),
    });
    toast(`Página ${r.index + 1} salva nos Marcadores!`);
  } catch (err) { toast(err.message, "error"); }
});
$("#btn-reader-fullscreen").addEventListener("click", () => {
  const el = $("#modal-reader").querySelector(".modal-reader");
  if (!document.fullscreenElement) el.requestFullscreen?.().catch(() => {});
  else document.exitFullscreen?.().catch(() => {});
});
$("#reader-stage").addEventListener("click", (e) => {
  if (state.reader.mode === "webtoon") return;
  const rect = e.currentTarget.getBoundingClientRect();
  const clickedLeft = e.clientX - rect.left < rect.width / 2;
  if (state.reader.mode === "ltr") stepReader(clickedLeft ? -1 : 1);
  else stepReader(clickedLeft ? 1 : -1);
});

document.addEventListener("keydown", (e) => {
  if ($("#modal-reader").classList.contains("hidden")) return;
  // Ignore reader hotkeys when a stacked dialog (like bookmark prompt) is open on top
  if (_modalStack.length && _modalStack[_modalStack.length - 1].id !== "modal-reader") return;
  const tag = (document.activeElement?.tagName || "").toLowerCase();
  if (tag === "input" || tag === "select" || tag === "textarea") return;
  if (e.key === "ArrowLeft") $("#btn-reader-prev").click();
  if (e.key === "ArrowRight") $("#btn-reader-next").click();
  if (e.key.toLowerCase() === "f") $("#btn-reader-fullscreen").click();
  if (e.key.toLowerCase() === "b") $("#btn-reader-bookmark").click();
});

// ---- Converter Studio, Presets, Live Preview, Batch & Jobs ----

function readConverterEngineOptions() {
  const maxMbRaw = $("#conv-maxmb").value.trim();
  return {
    output_format: $("#conv-format").value,
    preset_id: state.selectedPresetId,
    auto_crop: $("#conv-autocrop").checked,
    crop_black_borders: $("#conv-cropblack").checked,
    grayscale: $("#conv-grayscale").checked,
    preserve_color_pages: $("#conv-smartcolor").checked,
    auto_levels: $("#conv-autolevels").checked,
    anti_moire: $("#conv-antimoire").checked,
    eink_4bit: $("#conv-eink4bit").checked,
    dither: $("#conv-dither").checked,
    slice_webtoon: $("#conv-webtoon").checked,
    remove_blank_pages: $("#conv-removeblank").checked,
    panel_split: $("#conv-panelsplit").checked,
    contrast: Number($("#conv-contrast").value),
    gamma: Number($("#conv-gamma").value),
    spread_mode: $("#conv-spread").value,
    reading_direction: $("#conv-direction").value,
    image_encoding: $("#conv-encoding").value,
    quality: Number($("#conv-quality").value) || 88,
    max_width: $("#conv-width").value ? Number($("#conv-width").value) : null,
    max_height: $("#conv-height").value ? Number($("#conv-height").value) : null,
    max_size_mb: maxMbRaw ? Number(maxMbRaw) : null,
    include_comic_info: $("#conv-comicinfo").checked,
    generate_bubbles: $("#conv-generate-bubbles").disabled ? false : $("#conv-generate-bubbles").checked,
    bubble_confidence: state.prefs.bubble_default_confidence ?? 0.35,
    include_free_text: !!state.prefs.bubble_include_free_text,
  };
}

$("#conv-contrast").addEventListener("input", (e) => ($("#lbl-contrast").textContent = Number(e.target.value).toFixed(2)));
$("#conv-gamma").addEventListener("input", (e) => ($("#lbl-gamma").textContent = Number(e.target.value).toFixed(2)));

$$("[data-conv-mode]").forEach((tab) => {
  tab.addEventListener("click", () => {
    state.convMode = tab.dataset.convMode;
    $$("[data-conv-mode]").forEach((t) => t.classList.toggle("active", t === tab));
    $("#conv-pane-single").classList.toggle("hidden", state.convMode !== "single");
    $("#conv-pane-batch").classList.toggle("hidden", state.convMode !== "batch");
    $("#btn-run-convert").textContent =
      state.convMode === "batch" ? "Gerar Todos os Volumes em Lote (Fila)" : "Iniciar Conversão na Fila";
    if (state.convMode === "batch") previewBatchPlan();
  });
});

async function loadPresets() {
  state.presets = await api("/api/presets");
  if (state.prefs.converter_default_preset && state.presets.some((p) => p.id === state.prefs.converter_default_preset)) {
    state.selectedPresetId = state.prefs.converter_default_preset;
  }
  renderPresetCards();
  applyPresetToForm(state.selectedPresetId);
  const setPresetSel = $("#set-conv-preset");
  if (setPresetSel) {
    setPresetSel.innerHTML = state.presets.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("");
    setPresetSel.value = state.prefs.converter_default_preset || "koreader";
  }
}

function renderPresetCards() {
  $("#preset-cards").innerHTML = state.presets
    .map(
      (p) => `
      <div class="preset-card ${p.id === state.selectedPresetId ? "active" : ""}" data-preset="${esc(p.id)}">
        ${p.is_custom ? `<button type="button" class="preset-del" data-del-preset="${esc(p.id)}" title="Remover preset" aria-label="Remover preset ${esc(p.name)}">&times;</button>` : ""}
        <div class="preset-name">${esc(p.name)}</div>
        <div class="preset-desc">${esc(p.description || "Preset customizado")}</div>
      </div>`
    )
    .join("");

  $$("[data-preset]").forEach((card) => {
    card.onclick = (e) => {
      if (e.target.dataset.delPreset) return;
      state.selectedPresetId = card.dataset.preset;
      renderPresetCards();
      applyPresetToForm(state.selectedPresetId);
    };
  });
  $$("[data-del-preset]").forEach((btn) => {
    btn.onclick = async (e) => {
      e.stopPropagation();
      await api(`/api/presets/custom/${encodeURIComponent(btn.dataset.delPreset)}`, { method: "DELETE" });
      toast("Preset customizado removido");
      if (state.selectedPresetId === btn.dataset.delPreset) state.selectedPresetId = "koreader";
      loadPresets();
    };
  });
}

function applyPresetToForm(presetId) {
  const p = state.presets.find((x) => x.id === presetId);
  if (!p) return;
  $("#conv-format").value = p.default_output_format;
  $("#conv-encoding").value = p.image_encoding;
  $("#conv-spread").value = p.spread_mode;
  $("#conv-direction").value = p.reading_direction;
  $("#conv-autocrop").checked = !!p.auto_crop;
  $("#conv-cropblack").checked = !!p.crop_black_borders;
  $("#conv-grayscale").checked = !!p.grayscale;
  $("#conv-smartcolor").checked = !!p.preserve_color_pages;
  $("#conv-autolevels").checked = !!p.auto_levels;
  $("#conv-antimoire").checked = !!p.anti_moire;
  $("#conv-eink4bit").checked = !!p.eink_4bit;
  $("#conv-dither").checked = !!p.dither;
  $("#conv-webtoon").checked = !!p.slice_webtoon;
  $("#conv-removeblank").checked = !!p.remove_blank_pages;
  $("#conv-panelsplit").checked = !!p.panel_split;
  $("#conv-contrast").value = p.contrast ?? 1.0;
  $("#lbl-contrast").textContent = Number(p.contrast ?? 1.0).toFixed(2);
  $("#conv-gamma").value = p.gamma ?? 1.0;
  $("#lbl-gamma").textContent = Number(p.gamma ?? 1.0).toFixed(2);
  $("#conv-width").value = p.target_width ?? "";
  $("#conv-height").value = p.target_height ?? "";
  $("#conv-quality").value = p.quality ?? 88;
  $("#conv-maxmb").value = p.max_size_mb ?? "";
}

$("#btn-save-custom-preset").addEventListener("click", async () => {
  const name = await uiPrompt({
    title: "Salvar preset customizado",
    label: "Nome do dispositivo / preset",
    placeholder: "Ex: Boox Palma, Remarkable 2",
    confirmLabel: "Salvar preset",
  });
  if (!name || !name.trim()) return;
  const opts = readConverterEngineOptions();
  try {
    const saved = await api("/api/presets/custom", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: name.trim(),
        description: `${opts.max_width || "Orig"}x${opts.max_height || "Orig"} • ${opts.output_format.toUpperCase()} • ${opts.image_encoding.toUpperCase()}`,
        target_width: opts.max_width,
        target_height: opts.max_height,
        grayscale: opts.grayscale,
        preserve_color_pages: opts.preserve_color_pages,
        auto_levels: opts.auto_levels,
        anti_moire: opts.anti_moire,
        eink_4bit: opts.eink_4bit,
        dither: opts.dither,
        contrast: opts.contrast,
        gamma: opts.gamma,
        auto_crop: opts.auto_crop,
        crop_black_borders: opts.crop_black_borders,
        remove_blank_pages: opts.remove_blank_pages,
        slice_webtoon: opts.slice_webtoon,
        panel_split: opts.panel_split,
        image_encoding: opts.image_encoding,
        quality: opts.quality,
        default_output_format: opts.output_format,
        reading_direction: opts.reading_direction,
        spread_mode: opts.spread_mode,
        max_size_mb: opts.max_size_mb,
      }),
    });
    state.selectedPresetId = saved.id;
    toast(`Preset "${saved.name}" salvo!`);
    await loadPresets();
  } catch (err) {
    toast(err.message, "error");
  }
});

async function refreshConverterView() {
  populateSeriesSelects();
  const sid = $("#conv-series-select").value;
  if (sid) await loadConverterChapters(Number(sid));
  else $("#conv-chapters-box").innerHTML = `<p class="muted small">Importe uma série na Biblioteca para converter.</p>`;
  await Promise.all([loadAllExports(), loadJobs()]);
}

async function loadConverterChapters(seriesId) {
  const detail = await api(`/api/series/${seriesId}`);
  const box = $("#conv-chapters-box");
  const prevSel = $("#prev-chapter-select");

  if (!detail.chapters.length) {
    box.innerHTML = `<p class="muted small">Esta série ainda não possui capítulos.</p>`;
    prevSel.innerHTML = "";
    return;
  }

  box.innerHTML = detail.chapters
    .map(
      (ch) => `
      <label class="chapter-check">
        <input type="checkbox" name="conv-ch" value="${ch.id}" checked />
        <span><strong>Cap. ${esc(ch.number)}</strong> ${ch.title ? `— ${esc(ch.title)}` : ""} <span class="muted">(${ch.page_count} págs)</span></span>
      </label>`
    )
    .join("");

  prevSel.innerHTML = detail.chapters
    .map((ch) => `<option value="${ch.id}">Cap. ${esc(ch.number)} (${ch.page_count} págs)</option>`)
    .join("");

  if (state.convMode === "batch") previewBatchPlan();
}

$("#conv-series-select").addEventListener("change", (e) => {
  if (e.target.value) loadConverterChapters(Number(e.target.value));
});
$("#btn-conv-select-all").addEventListener("click", () => $$('input[name="conv-ch"]').forEach((c) => (c.checked = true)));
$("#btn-conv-select-none").addEventListener("click", () => $$('input[name="conv-ch"]').forEach((c) => (c.checked = false)));

// ---- Live Before/After E-Ink Preview ----

$("#btn-run-preview").addEventListener("click", async () => {
  const chapterId = Number($("#prev-chapter-select").value);
  if (!chapterId) { toast("Selecione uma série com capítulos primeiro.", "error"); return; }
  const pageIdx = Math.max(0, (Number($("#prev-page-idx").value) || 1) - 1);
  const opts = readConverterEngineOptions();
  $("#preview-metrics").textContent = "Processando preview E-Ink...";
  try {
    const res = await api("/api/convert/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        chapter_id: chapterId,
        page_index: pageIdx,
        preset_id: opts.preset_id,
        auto_crop: opts.auto_crop,
        crop_black_borders: opts.crop_black_borders,
        grayscale: opts.grayscale,
        preserve_color_pages: opts.preserve_color_pages,
        auto_levels: opts.auto_levels,
        anti_moire: opts.anti_moire,
        eink_4bit: opts.eink_4bit,
        dither: opts.dither,
        contrast: opts.contrast,
        gamma: opts.gamma,
        spread_mode: opts.spread_mode,
        slice_webtoon: opts.slice_webtoon,
        panel_split: opts.panel_split,
        image_encoding: opts.image_encoding,
        quality: opts.quality,
        max_width: opts.max_width,
        max_height: opts.max_height,
      }),
    });
    $("#preview-compare").classList.remove("hidden");
    $("#prev-img-before").src = res.before.data_uri;
    const typeTag = res.before.detected_blank ? "Em branco" : (res.before.detected_color ? "Colorida" : "P&B");
    $("#prev-meta-before").textContent = `${res.before.width}×${res.before.height} • ${formatBytes(res.before.bytes)} • ${typeTag}`;

    const firstAfter = res.after_pages[0];
    $("#prev-img-after").src = firstAfter.data_uri;
    const splitNote = res.pages_generated > 1 ? ` • Gerou ${res.pages_generated} fatias` : "";
    $("#prev-meta-after").textContent = `${firstAfter.width}×${firstAfter.height} • ${formatBytes(res.after_total_bytes)} (${res.savings_percent > 0 ? "-" : "+"}${Math.abs(res.savings_percent)}%)${splitNote}`;
    $("#preview-metrics").innerHTML = `Página <strong>${esc(res.file_name)}</strong> (${res.page_index + 1}/${res.chapter_page_count}) — Economia: <strong class="accent-text">${res.savings_percent}%</strong>`;
  } catch (err) {
    $("#preview-metrics").textContent = `Erro: ${err.message}`;
  }
});

// ---- Batch Volume Plan & Async Job Queue ----

async function previewBatchPlan() {
  const seriesId = Number($("#conv-series-select").value);
  if (!seriesId) return;
  const opts = readConverterEngineOptions();
  try {
    const plan = await api("/api/convert/batch-plan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        series_id: seriesId,
        chapters_per_volume: Number($("#batch-per-vol").value) || 4,
        start_volume: Number($("#batch-start-vol").value) || 1,
        use_existing_volume_field: $("#batch-use-existing").checked,
        ...opts,
      }),
    });
    $("#batch-plan-preview").innerHTML = plan.volumes
      .map(
        (v) => `
        <div class="list-item">
          <div class="list-item-main">
            <div class="list-item-title">${esc(v.title)}</div>
            <div class="list-item-sub">${esc(v.chapter_range)} • ${v.chapter_count} cap(s) • ${v.page_count} págs</div>
          </div>
        </div>`
      )
      .join("");
  } catch (err) {
    $("#batch-plan-preview").innerHTML = `<p class="muted small">${esc(err.message)}</p>`;
  }
}

$("#btn-preview-batch").addEventListener("click", previewBatchPlan);

$("#btn-run-convert").addEventListener("click", async () => {
  const seriesId = Number($("#conv-series-select").value);
  if (!seriesId) { toast("Selecione uma série.", "error"); return; }
  const opts = readConverterEngineOptions();

  try {
    let job;
    if (state.convMode === "batch") {
      job = await api("/api/convert/batch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          series_id: seriesId,
          chapters_per_volume: Number($("#batch-per-vol").value) || 4,
          start_volume: Number($("#batch-start-vol").value) || 1,
          use_existing_volume_field: $("#batch-use-existing").checked,
          ...opts,
        }),
      });
    } else {
      const chapterIds = $$('input[name="conv-ch"]:checked').map((c) => Number(c.value));
      if (!chapterIds.length) { toast("Selecione pelo menos um capítulo.", "error"); return; }
      job = await api("/api/convert/async", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          series_id: seriesId,
          chapter_ids: chapterIds,
          export_title: $("#conv-title").value.trim() || null,
          volume: $("#conv-volume").value.trim() || null,
          ...opts,
        }),
      });
    }
    toast(`Job iniciado em segundo plano: ${job.title}`);
    $("#conv-status").textContent = `Job #${job.id} na fila — acompanhe o progresso no topo.`;
    await loadJobs();
    startJobPolling();
  } catch (err) {
    toast(err.message, "error");
    $("#conv-status").textContent = `Erro: ${err.message}`;
  }
});

async function loadJobs() {
  state.jobs = await api("/api/jobs");
  const card = $("#jobs-card");
  const active = state.jobs.find((j) => j.status === "running" || j.status === "queued");

  if (active) {
    state.activeSidebarJobId = active.id;
    $("#sidebar-active-jobs").classList.remove("hidden");
    $("#sidebar-job-pct").textContent = `${Math.round(active.progress)}%`;
    $("#sidebar-job-bar").style.width = `${active.progress}%`;
    $("#sidebar-job-msg").textContent = active.message || active.title;
  } else {
    state.activeSidebarJobId = null;
    $("#sidebar-active-jobs").classList.add("hidden");
  }

  if (!state.jobs.length) { card.classList.add("hidden"); return; }
  card.classList.remove("hidden");
  $("#jobs-list").innerHTML = state.jobs
    .slice(0, 8)
    .map((j) => {
      const dlLinks = (j.result_export_ids || [])
        .slice(0, 3)
        .map((id, i) => `<a class="btn btn-primary btn-xs" href="/api/exports/${id}/download">Baixar #${i + 1}</a>`)
        .join("");
      const cancelBtn =
        j.status === "queued" || j.status === "running"
          ? `<button class="btn btn-danger btn-xs" data-cancel-job="${esc(j.id)}">Cancelar</button>`
          : "";
      return `
        <div class="list-item">
          <div class="list-item-main">
            <div class="list-item-title">${esc(j.title)} <span class="tag ${j.status === "completed" ? "tag-ok" : j.status === "running" ? "tag-accent" : ""}">${esc(j.status)}</span></div>
            <div class="list-item-sub">${esc(j.message || j.error)}</div>
            <div class="progress-track" style="margin-top:6px;"><div class="progress-fill" style="width:${j.progress}%"></div></div>
          </div>
          <div class="btn-group">${cancelBtn}${dlLinks}</div>
        </div>`;
    })
    .join("");

  $$("[data-cancel-job]").forEach((b) => {
    b.onclick = async () => {
      await api(`/api/jobs/${encodeURIComponent(b.dataset.cancelJob)}/cancel`, { method: "POST" });
      toast("Cancelamento solicitado!");
      loadJobs();
    };
  });
}

function startJobPolling() {
  if (state.jobPoller) return;
  state.jobPoller = setInterval(async () => {
    await loadJobs();
    const stillActive = state.jobs.some((j) => j.status === "running" || j.status === "queued");
    if (!stillActive) {
      clearInterval(state.jobPoller);
      state.jobPoller = null;
      await Promise.all([loadAllExports(), loadLibrariesAndCategories(), loadLibrary(), loadDashboard(), loadWatches()]);
      if (state.activeSeries) await openSeriesDetail(state.activeSeries.id);
      const latest = state.jobs[0];
      if (!latest || latest.id !== state.lastHandledJobId) {
        toast("Tarefa da fila concluída!");
      }
    }
  }, 900);
}

$("#btn-refresh-jobs").addEventListener("click", loadJobs);
$("#btn-sidebar-cancel-job").addEventListener("click", async () => {
  if (!state.activeSidebarJobId) return;
  try {
    await api(`/api/jobs/${encodeURIComponent(state.activeSidebarJobId)}/cancel`, { method: "POST" });
    toast("Cancelamento solicitado!");
    loadJobs();
  } catch (err) {
    toast(err.message || "Não foi possível cancelar.", "error");
  }
});

async function loadAllExports() {
  state.exports = await api("/api/exports");
  $("#nav-exports-count").textContent = state.exports.length;
  $("#all-exports-list").innerHTML = state.exports.length
    ? state.exports.map(renderExportRow).join("")
    : `<p class="muted small">Nenhum arquivo gerado ainda.</p>`;
  bindChapterAndExportButtons();
}

// ---- OPDS Client ----

async function loadOpdsFeeds() {
  state.feeds = await api("/api/opds/feeds");
  const container = $("#saved-opds-list");
  if (!state.feeds.length) {
    container.innerHTML = `<span class="muted small">Nenhum catálogo salvo. Você pode testar inclusive o próprio KomaHub (<code>${esc($("#sidebar-opds-url").textContent)}</code>).</span>`;
    return;
  }
  container.innerHTML = state.feeds
    .map(
      (f) => `
      <div class="btn-group">
        <button class="btn btn-secondary btn-xs" data-open-feed="${f.id}" data-feed-url="${esc(f.url)}">${esc(f.name)}</button>
        <button type="button" class="btn btn-ghost btn-xs" data-del-feed="${f.id}" aria-label="Remover catálogo ${esc(f.name)}">&times;</button>
      </div>`
    )
    .join("");

  $$("[data-open-feed]").forEach((b) => {
    b.onclick = () => {
      state.activeOpdsFeedId = Number(b.dataset.openFeed);
      state.opdsHistory = [];
      browseOpds(b.dataset.feedUrl);
    };
  });
  $$("[data-del-feed]").forEach((b) => {
    b.onclick = async () => {
      await api(`/api/opds/feeds/${b.dataset.delFeed}`, { method: "DELETE" });
      toast("Catálogo removido");
      loadOpdsFeeds();
    };
  });
}

$("#btn-save-opds").addEventListener("click", async () => {
  const name = $("#opds-name").value.trim();
  const url = $("#opds-url").value.trim();
  if (!name || !url) { toast("Preencha nome e URL do catálogo OPDS.", "error"); return; }
  try {
    await api("/api/opds/feeds", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, url, username: $("#opds-user").value.trim(), password: $("#opds-pass").value }),
    });
    toast("Catálogo OPDS salvo!");
    $("#opds-name").value = "";
    loadOpdsFeeds();
  } catch (err) {
    toast(err.message, "error");
  }
});

$("#btn-quick-browse-opds").addEventListener("click", () => {
  const url = $("#opds-url").value.trim();
  if (!url) { toast("Informe uma URL OPDS.", "error"); return; }
  state.activeOpdsFeedId = null;
  state.opdsHistory = [];
  browseOpds(url);
});

$$("[data-opds-tpl]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const [name, url] = btn.dataset.opdsTpl.split("|");
    $("#opds-name").value = name;
    $("#opds-url").value = url;
    $("#opds-url").focus();
    toast(`Template ${name} preenchido — ajuste IP/porta ou API Key.`);
  });
});

async function browseOpds(url, pushHistory = true) {
  const browser = $("#opds-browser");
  browser.classList.remove("hidden");
  $("#opds-entries").innerHTML = `<p class="muted">Carregando feed OPDS...</p>`;
  try {
    const qs = new URLSearchParams({ url });
    if (state.activeOpdsFeedId) qs.set("feed_id", String(state.activeOpdsFeedId));
    const data = await api(`/api/opds/browse?${qs.toString()}`);

    if (pushHistory) state.opdsHistory.push(data.feed_url);
    $("#opds-browse-title").textContent = `${data.title} (OPDS ${data.version})`;
    $("#opds-browse-url").textContent = data.feed_url;
    $("#btn-opds-back").disabled = state.opdsHistory.length <= 1;

    const nextBtn = $("#btn-opds-next");
    if (data.next_url) { nextBtn.classList.remove("hidden"); nextBtn.onclick = () => browseOpds(data.next_url, true); }
    else nextBtn.classList.add("hidden");

    if (!data.entries.length) { $("#opds-entries").innerHTML = `<p class="muted">Feed vazio.</p>`; return; }

    $("#opds-entries").innerHTML = data.entries
      .map((entry, idx) => {
        const navBtn = entry.navigation_links.length
          ? `<button class="btn btn-secondary btn-xs" data-opds-nav="${idx}">Abrir Seção</button>`
          : "";
        const acqBtns = entry.acquisition_links
          .slice(0, 2)
          .map(
            (lk, lidx) =>
              `<button class="btn btn-primary btn-xs" data-opds-imp="${idx}:${lidx}">Importar (${esc((lk.type || "arquivo").split("/").pop().replace("vnd.comicbook+zip", "CBZ").replace("epub+zip", "EPUB"))})</button>`
          )
          .join("");
        return `
          <div class="opds-card">
            <div class="opds-card-top">
              ${entry.cover_url ? `<img class="opds-thumb zoomable-thumb" src="${esc(entry.cover_url)}" data-zoom-src="${esc(entry.cover_url)}" data-zoom-title="${esc(entry.title)}" data-zoom-sub="${esc(entry.author || "")}" title="Ampliar capa" alt="" />` : ""}
              <div class="list-item-main">
                <div class="list-item-title">${esc(entry.title)}</div>
                <div class="list-item-sub">${esc(entry.author || "")}</div>
                <div class="small muted">${esc((entry.summary || "").slice(0, 120))}</div>
              </div>
            </div>
            <div class="btn-group">${navBtn}${acqBtns}</div>
          </div>`;
      })
      .join("");

    $$("[data-opds-nav]").forEach((b) => {
      b.onclick = () => browseOpds(data.entries[Number(b.dataset.opdsNav)].navigation_links[0].href, true);
    });
    $$("[data-opds-imp]").forEach((b) => {
      b.onclick = async () => {
        const [eIdx, lIdx] = b.dataset.opdsImp.split(":").map(Number);
        const entry = data.entries[eIdx];
        const link = entry.acquisition_links[lIdx];
        b.disabled = true;
        b.textContent = "Importando...";
        try {
          const res = await api("/api/opds/import", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              feed_id: state.activeOpdsFeedId,
              download_url: link.href,
              series_title: entry.title,
              chapter_title: entry.title,
              author: entry.author,
              summary: entry.summary,
            }),
          });
          toast(`Importado via OPDS para "${res.series.title}"!`);
          await Promise.all([loadLibrary(), loadDashboard()]);
        } catch (err) {
          toast(err.message, "error");
        } finally {
          b.disabled = false;
          b.textContent = "Importar";
        }
      };
    });
  } catch (err) {
    $("#opds-entries").innerHTML = `<p class="muted">Erro ao ler feed: ${esc(err.message)}</p>`;
  }
}

$("#btn-opds-back").addEventListener("click", () => {
  if (state.opdsHistory.length <= 1) return;
  state.opdsHistory.pop();
  browseOpds(state.opdsHistory[state.opdsHistory.length - 1], false);
});

// ---- Plugins & Series Update Monitor ----

async function loadWatches() {
  state.watches = await api("/api/watches");
  const el = $("#watches-list");
  if (!state.watches.length) {
    el.innerHTML = `<p class="small muted">Nenhuma série monitorada. Abra um conector abaixo, selecione uma obra e clique em "Monitorar Série".</p>`;
    return;
  }
  el.innerHTML = state.watches
    .map(
      (w) => `
      <div class="list-item">
        <div class="list-item-main">
          <div class="list-item-title">${esc(w.series_title)} ${w.new_chapters_count > 0 ? `<span class="tag tag-accent">${w.new_chapters_count} novo(s)!</span>` : `<span class="tag tag-ok">Em dia</span>`}</div>
          <div class="list-item-sub">Fonte: ${esc(w.source_type)}:${esc(w.source_id)} • Último remoto: ${esc(w.latest_remote_chapter || "—")}</div>
        </div>
        <div class="btn-group">
          <button class="btn btn-secondary btn-xs" data-check-watch="${w.id}">Checar</button>
          ${w.new_chapters_count > 0 && w.source_type === "plugin" ? `<button class="btn btn-primary btn-xs" data-imp-watch="${w.id}">Importar Novos</button>` : ""}
          <button type="button" class="btn btn-danger btn-xs" data-del-watch="${w.id}" aria-label="Remover monitoramento">&times;</button>
        </div>
      </div>`
    )
    .join("");

  $$("[data-check-watch]").forEach((b) => {
    b.onclick = async () => {
      b.disabled = true;
      try {
        const res = await api(`/api/watches/${b.dataset.checkWatch}/check`, { method: "POST" });
        toast(`${res.series_title}: ${res.new_chapters_count} capítulo(s) novo(s).`);
        loadWatches();
      } catch (err) { toast(err.message, "error"); b.disabled = false; }
    };
  });

  $$("[data-imp-watch]").forEach((b) => {
    b.onclick = async () => {
      const w = state.watches.find((x) => x.id === Number(b.dataset.impWatch));
      if (!w || !w.new_chapters.length) return;
      b.disabled = true;
      try {
        const job = await api("/api/plugins/import/async", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            connector_id: w.source_id,
            work_id: w.work_id,
            work_title: w.series_title,
            series_id: w.series_id,
            chapters: w.new_chapters,
          }),
        });
        toast(`Download enfileirado: ${job.title}`);
        await loadJobs();
        startJobPolling();
      } catch (err) { toast(err.message, "error"); b.disabled = false; }
    };
  });

  $$("[data-del-watch]").forEach((b) => {
    b.onclick = async () => {
      await api(`/api/watches/${b.dataset.delWatch}`, { method: "DELETE" });
      toast("Monitor removido");
      loadWatches();
    };
  });
}

$("#btn-check-all-watches").addEventListener("click", async () => {
  try {
    const res = await api("/api/watches/check-all", { method: "POST" });
    toast(`Verificadas ${res.checked_count} série(s): ${res.total_new_chapters} capítulo(s) novo(s)!`);
    loadWatches();
  } catch (err) { toast(err.message, "error"); }
});

// ---- Global Monitor Scheduler (Global Update) ----

async function loadGlobalSchedule() {
  try {
    const st = await api("/api/watches/schedule");
    const cfg = st.config;
    $("#gmon-enabled").checked = !!cfg.enabled;
    $("#gmon-hours").value = cfg.interval_hours || 6;
    $("#gmon-autoimport").checked = !!cfg.auto_import_new;
    const badge = $("#gmon-status-badge");
    badge.textContent = st.daemon_running
      ? `Ativo (${cfg.interval_hours}h${cfg.auto_import_new ? " + Auto-Import" : ""})`
      : "Manual";
    badge.className = `tag ${st.daemon_running ? "tag-ok" : ""}`;
  } catch {}
}

$("#btn-save-gmon").addEventListener("click", async () => {
  try {
    await api("/api/watches/schedule", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        enabled: $("#gmon-enabled").checked,
        interval_hours: Math.max(1, Number($("#gmon-hours").value) || 6),
        auto_import_new: $("#gmon-autoimport").checked,
      }),
    });
    toast("Agendamento Global salvo!");
    loadGlobalSchedule();
  } catch (err) { toast(err.message, "error"); }
});

$("#btn-run-gmon-now").addEventListener("click", async () => {
  try {
    const res = await api("/api/watches/schedule/run-now", { method: "POST" });
    const enq = res.queued_import_jobs?.length ? ` • ${res.queued_import_jobs.length} job(s) na fila` : "";
    toast(`Global Update: ${res.total_new_chapters} capítulo(s) novo(s)${enq}.`);
    await loadWatches();
    if (res.queued_import_jobs?.length) {
      await loadJobs();
      startJobPolling();
    }
    loadGlobalSchedule();
  } catch (err) { toast(err.message, "error"); }
});

async function loadPlugins() {
  const data = await api("/api/plugins");
  state.connectors = data.connectors;
  $("#nav-plugins-count").textContent = state.connectors.length;
  $("#plugins-dir-path").textContent = data.plugins_dir;

  const errBox = $("#plugin-errors");
  if (data.errors.length) {
    errBox.classList.remove("hidden");
    errBox.innerHTML = data.errors.map((e) => `<div><strong>${esc(e.file)}:</strong> ${esc(e.error)}</div>`).join("");
  } else errBox.classList.add("hidden");

  $("#connectors-list").innerHTML = state.connectors
    .map(
      (c) => `
      <div class="connector-card ${state.activeConnector?.id === c.id ? "active" : ""}">
        <div class="row-between">
          <strong>${esc(c.name)}</strong>
          <div class="btn-group">
            <span class="tag">${c.runtime === "cli_jsonrpc" ? "Externo" : (c.builtin ? "Integrado" : "Instalado")}</span>
            ${!c.builtin && c.source_file ? `<button type="button" class="btn btn-danger btn-xs" data-uninstall-plugin="${esc(c.source_file)}" title="Desinstalar plugin" aria-label="Desinstalar plugin ${esc(c.name)}">&times;</button>` : ""}
          </div>
        </div>
        <div class="small muted">${esc(c.description)}</div>
        <div class="row-between">
          <span class="small muted">v${esc(c.version)} • ${esc(c.languages.join(", "))}</span>
          <div class="btn-group">
            ${c.config_schema && c.config_schema.length ? `<button class="btn btn-secondary btn-xs" data-cfg-connector="${esc(c.id)}">Configurar</button>` : ""}
            <button class="btn btn-primary btn-xs" data-use-connector="${esc(c.id)}">Abrir</button>
          </div>
        </div>
      </div>`
    )
    .join("");

  $$("[data-use-connector]").forEach((b) => { b.onclick = () => selectConnector(b.dataset.useConnector); });
  $$("[data-cfg-connector]").forEach((b) => { b.onclick = () => openPluginSettings(b.dataset.cfgConnector); });
  $$("[data-uninstall-plugin]").forEach((b) => {
    b.onclick = async () => {
      const ok = await uiConfirm({
        title: "Remover plugin instalado",
        message: `Remover o plugin "${b.dataset.uninstallPlugin}" da pasta plugins/?`,
        confirmLabel: "Remover plugin",
        danger: true,
      });
      if (!ok) return;
      await api(`/api/plugins/installed/${encodeURIComponent(b.dataset.uninstallPlugin)}`, { method: "DELETE" });
      toast("Plugin removido!");
      loadPlugins();
    };
  });
}

// ---- Per-Plugin Settings Modal ----

async function openPluginSettings(connectorId) {
  const data = await api(`/api/plugins/${encodeURIComponent(connectorId)}/settings`);
  state.activePluginSettings = data;
  $("#plugin-settings-title").textContent = `Configurar: ${data.name}`;

  $("#plugin-settings-form").innerHTML = data.schema
    .map((f, idx) => {
      const val = data.values[f.key] ?? f.default ?? "";
      const fid = `pset-field-${idx}`;
      let control = "";
      if (f.type === "boolean") {
        control = `<label class="toggle"><input type="checkbox" id="${fid}" data-pset-key="${esc(f.key)}" ${val ? "checked" : ""} /><span>${esc(f.label)}</span></label>`;
      } else if (f.type === "select") {
        control = `<label for="${fid}">${esc(f.label)}</label><select id="${fid}" class="input" data-pset-key="${esc(f.key)}">${(f.options || []).map((o) => `<option value="${esc(o)}" ${String(val) === o ? "selected" : ""}>${esc(o)}</option>`).join("")}</select>`;
      } else if (f.type === "password") {
        const hasSecret = (data.configured_secrets || []).includes(f.key);
        const placeholder = hasSecret ? "•••••••• (deixe vazio para manter)" : (f.placeholder || "");
        control = `<label for="${fid}">${esc(f.label)}</label><div class="password-field-wrap"><input type="password" id="${fid}" class="input" data-pset-key="${esc(f.key)}" value="${esc(val)}" placeholder="${esc(placeholder)}" autocomplete="current-password" /><button type="button" class="password-toggle-btn" data-toggle-password="${fid}" aria-label="Mostrar senha" aria-pressed="false">${EYE_SVG}</button></div>`;
      } else {
        const itype = f.type === "number" ? "number" : "text";
        control = `<label for="${fid}">${esc(f.label)}</label><input type="${itype}" id="${fid}" class="input" data-pset-key="${esc(f.key)}" value="${esc(val)}" placeholder="${esc(f.placeholder || "")}" />`;
      }
      return `<div class="form-group">${control}${f.description ? `<small class="muted">${esc(f.description)}</small>` : ""}</div>`;
    })
    .join("");

  openModal("modal-plugin-settings");
}

$("#btn-save-plugin-settings").addEventListener("click", async () => {
  if (!state.activePluginSettings) return;
  const settings = {};
  $$("[data-pset-key]").forEach((el) => {
    const key = el.dataset.psetKey;
    settings[key] = el.type === "checkbox" ? el.checked : el.value;
  });
  try {
    await api(`/api/plugins/${encodeURIComponent(state.activePluginSettings.connector_id)}/settings`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ settings }),
    });
    toast("Configurações do plugin salvas!");
    closeModal("modal-plugin-settings");
  } catch (err) {
    toast(err.message, "error");
  }
});

// ---- User-Managed Plugin Repositories (index.json) ----

async function loadPluginRepos() {
  state.pluginRepos = await api("/api/plugin-repos");
  const container = $("#plugin-repos-list");
  if (!state.pluginRepos.length) {
    container.innerHTML = `<span class="muted small">Nenhum repositório externo adicionado ainda.</span>`;
    return;
  }
  container.innerHTML = state.pluginRepos
    .map(
      (r) => `
      <div class="btn-group">
        <button class="btn btn-secondary btn-xs" data-open-repo="${r.id}">${esc(r.name)}</button>
        <button type="button" class="btn btn-ghost btn-xs" data-del-repo="${r.id}" aria-label="Remover repositório ${esc(r.name)}">&times;</button>
      </div>`
    )
    .join("");

  $$("[data-open-repo]").forEach((b) => { b.onclick = () => browsePluginRepo(Number(b.dataset.openRepo)); });
  $$("[data-del-repo]").forEach((b) => {
    b.onclick = async () => {
      await api(`/api/plugin-repos/${b.dataset.delRepo}`, { method: "DELETE" });
      toast("Repositório removido");
      $("#plugin-repo-catalog").classList.add("hidden");
      loadPluginRepos();
    };
  });
}

$("#btn-add-repo").addEventListener("click", async () => {
  const name = $("#repo-name").value.trim();
  const url = $("#repo-url").value.trim();
  if (!name || !url) { toast("Informe nome e URL/caminho do index.json.", "error"); return; }
  try {
    const created = await api("/api/plugin-repos", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, url }),
    });
    toast("Repositório adicionado!");
    $("#repo-name").value = "";
    $("#repo-url").value = "";
    await loadPluginRepos();
    browsePluginRepo(created.id);
  } catch (err) {
    toast(err.message, "error");
  }
});

async function browsePluginRepo(repoId) {
  const box = $("#plugin-repo-catalog");
  box.classList.remove("hidden");
  $("#repo-catalog-items").innerHTML = `<p class="muted small">Lendo index.json...</p>`;
  try {
    const cat = await api(`/api/plugin-repos/${repoId}/catalog`);
    $("#repo-catalog-title").textContent = cat.name;
    $("#repo-catalog-desc").textContent = cat.description || cat.index_url;
    if (!cat.plugins.length) { $("#repo-catalog-items").innerHTML = `<p class="muted small">Repositório vazio.</p>`; return; }
    $("#repo-catalog-items").innerHTML = cat.plugins
      .map(
        (p, idx) => `
        <div class="connector-card">
          <div class="row-between">
            <strong>${esc(p.name)}</strong>
            <span class="tag ${p.installed ? "tag-ok" : ""}">${p.installed ? `Instalado v${esc(p.installed_version)}` : `v${esc(p.version)}`}</span>
          </div>
          <div class="small muted">${esc(p.description || "Sem descrição")}</div>
          <div class="row-between">
            <span class="small muted">${p.sha256 ? "SHA-256 verificado" : "Sem SHA-256"} • ${esc(p.kind)}</span>
            <button class="btn btn-primary btn-xs" data-inst-repo="${idx}">${p.installed ? "Atualizar" : "Instalar"}</button>
          </div>
        </div>`
      )
      .join("");

    $$("[data-inst-repo]").forEach((b) => {
      b.onclick = async () => {
        const p = cat.plugins[Number(b.dataset.instRepo)];
        b.disabled = true;
        b.textContent = "Instalando...";
        try {
          await api("/api/plugin-repos/install", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id: p.id, entry_url: p.entry_url, kind: p.kind, sha256: p.sha256 }),
          });
          toast(`Plugin "${p.name}" instalado e carregado!`);
          await loadPlugins();
          await browsePluginRepo(repoId);
        } catch (err) {
          toast(err.message, "error");
          b.disabled = false;
          b.textContent = "Instalar";
        }
      };
    });
  } catch (err) {
    $("#repo-catalog-items").innerHTML = `<p class="muted small">Erro: ${esc(err.message)}</p>`;
  }
}

$("#btn-reload-plugins").addEventListener("click", async () => {
  await api("/api/plugins/reload", { method: "POST" });
  toast("Plugins recarregados!");
  loadPlugins();
});

function selectConnector(connectorId) {
  const conn = state.connectors.find((c) => c.id === connectorId);
  if (!conn) return;
  state.activeConnector = conn;
  state.activeWork = null;
  $("#connector-workspace").classList.remove("hidden");
  $("#active-connector-name").textContent = conn.name;
  $("#connector-results").innerHTML = `<p class="muted small">Digite um termo ou clique em Buscar para listar obras disponíveis.</p>`;
  $("#connector-chapters-panel").classList.add("hidden");
  loadPlugins();
}

$("#btn-connector-search").addEventListener("click", runConnectorSearch);
$("#connector-search-input").addEventListener("keydown", (e) => { if (e.key === "Enter") runConnectorSearch(); });

async function runConnectorSearch() {
  if (!state.activeConnector) return;
  const q = $("#connector-search-input").value.trim();
  $("#connector-results").innerHTML = `<p class="muted">Consultando conector...</p>`;
  $("#connector-chapters-panel").classList.add("hidden");
  try {
    const items = await api(`/api/plugins/${encodeURIComponent(state.activeConnector.id)}/search?q=${encodeURIComponent(q)}`);
    if (!items.length) { $("#connector-results").innerHTML = `<p class="muted">Nenhuma obra encontrada.</p>`; return; }
    $("#connector-results").innerHTML = items
      .map(
        (w, idx) => `
        <div class="opds-card">
          <div class="opds-card-top">
            ${w.cover_url ? `<img class="opds-thumb zoomable-thumb" src="${esc(w.cover_url)}" data-zoom-src="${esc(w.cover_url)}" data-zoom-title="${esc(w.title)}" data-zoom-sub="${esc(w.author || "")}" title="Ampliar capa" alt="" />` : ""}
            <div class="list-item-main">
              <div class="list-item-title">${esc(w.title)}</div>
              <div class="list-item-sub">${esc(w.author || w.language)}</div>
              <div class="small muted">${esc((w.description || "").slice(0, 120))}</div>
            </div>
          </div>
          <button class="btn btn-secondary btn-xs" data-conn-work="${idx}">Listar Capítulos / Arquivos</button>
        </div>`
      )
      .join("");

    $$("[data-conn-work]").forEach((b) => { b.onclick = () => loadConnectorChapters(items[Number(b.dataset.connWork)]); });
  } catch (err) {
    $("#connector-results").innerHTML = `<p class="muted">Erro: ${esc(err.message)}</p>`;
  }
}

async function loadConnectorChapters(work) {
  state.activeWork = work;
  $("#connector-chapters-panel").classList.remove("hidden");
  $("#connector-work-title").textContent = `${work.title} — Capítulos disponíveis`;
  $("#connector-chapters-list").innerHTML = `<p class="muted small">Carregando capítulos...</p>`;
  $("#connector-import-status").textContent = "";
  try {
    const chapters = await api(
      `/api/plugins/${encodeURIComponent(state.activeConnector.id)}/chapters?work_id=${encodeURIComponent(work.work_id)}`
    );
    state.activeWorkChapters = chapters;
    if (!chapters.length) { $("#connector-chapters-list").innerHTML = `<p class="muted small">Nenhum arquivo disponível.</p>`; return; }
    $("#connector-chapters-list").innerHTML = chapters
      .map(
        (c, idx) => `
        <label class="chapter-check">
          <input type="checkbox" name="conn-ch" value="${idx}" />
          <span><strong>#${esc(c.number)}</strong> — ${esc(c.title)} <span class="muted">${esc(c.format_hint)}</span></span>
        </label>`
      )
      .join("");
  } catch (err) {
    $("#connector-chapters-list").innerHTML = `<p class="muted small">Erro: ${esc(err.message)}</p>`;
  }
}

$("#btn-conn-ch-all").addEventListener("click", () => $$('input[name="conn-ch"]').forEach((c) => (c.checked = true)));

$("#btn-conn-watch").addEventListener("click", async () => {
  if (!state.activeWork || !state.activeConnector) return;
  let existing = state.series.find((s) => s.title.toLowerCase() === state.activeWork.title.toLowerCase());
  if (!existing) {
    existing = await api("/api/series", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        title: state.activeWork.title,
        author: state.activeWork.author || "",
        description: state.activeWork.description || "",
      }),
    });
    await loadLibrary();
  }
  const w = await api("/api/watches", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      series_id: existing.id,
      source_type: "plugin",
      source_id: state.activeConnector.id,
      work_id: state.activeWork.work_id,
      work_title: state.activeWork.title,
    }),
  });
  await api(`/api/watches/${w.id}/check`, { method: "POST" });
  toast(`"${existing.title}" adicionada ao Monitor de Atualizações!`);
  loadWatches();
});

$("#btn-conn-import").addEventListener("click", async () => {
  const chosenIdxs = $$('input[name="conn-ch"]:checked').map((c) => Number(c.value));
  if (!chosenIdxs.length || !state.activeWork || !state.activeConnector) { toast("Selecione pelo menos um capítulo.", "error"); return; }
  const chapters = chosenIdxs.map((i) => state.activeWorkChapters[i]);
  const btn = $("#btn-conn-import");
  btn.disabled = true;
  $("#connector-import-status").textContent = `Enfileirando ${chapters.length} item(ns) em segundo plano...`;
  try {
    const job = await api("/api/plugins/import/async", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        connector_id: state.activeConnector.id,
        work_id: state.activeWork.work_id,
        work_title: state.activeWork.title,
        author: state.activeWork.author,
        description: state.activeWork.description,
        cover_url: state.activeWork.cover_url,
        language: state.activeWork.language || "pt-BR",
        chapters,
      }),
    });
    $("#connector-import-status").textContent = `Job #${job.id} na fila! Acompanhe na barra lateral ou no Estúdio E-Ink.`;
    toast(`Download em fila: ${job.title}`);
    await loadJobs();
    startJobPolling();
  } catch (err) {
    $("#connector-import-status").textContent = `Erro: ${err.message}`;
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
  }
});

// ---- KOReader, Dynamic OPDS, kosync & USB Export Targets ----

async function loadServerInfo() {
  const info = await api("/api/opds/server-info");
  $("#sidebar-opds-url").textContent = info.opds_url;
  $("#kr-opds-url").textContent = info.opds_url;
  $("#kr-kosync-url").textContent = info.kosync_url;
  $("#kr-qr-box").innerHTML = info.qr_svg;

  const dyn = $("#dynamic-opds-list");
  if (dyn && info.dynamic_presets) {
    dyn.innerHTML = info.dynamic_presets
      .map(
        (p) => `
        <div class="list-item">
          <div class="list-item-main">
            <div class="list-item-title"><span class="fmt-pill">${esc(p.format)}</span>${esc(p.name)}</div>
            <div class="list-item-sub"><code>${esc(p.opds_url)}</code></div>
          </div>
          <button class="btn btn-secondary btn-xs" data-copy-dyn="${esc(p.opds_url)}">Copiar URL</button>
        </div>`
      )
      .join("");
    $$("[data-copy-dyn]").forEach((b) => {
      b.onclick = () => copyText(b.dataset.copyDyn, "URL OPDS Dinâmica");
    });
  }
}

async function copyText(text, label) {
  try { await navigator.clipboard.writeText(text); toast(`${label} copiada!`); }
  catch { toast(`Copie manualmente: ${text}`); }
}

$("#btn-copy-opds").addEventListener("click", () => copyText($("#kr-opds-url").textContent, "URL OPDS"));
$("#btn-copy-kosync").addEventListener("click", () => copyText($("#kr-kosync-url").textContent, "URL kosync"));

async function loadKosyncActivity() {
  const items = await api("/api/kosync/activity");
  const el = $("#kosync-activity-list");
  if (!items.length) {
    el.innerHTML = `<p class="small muted">Nenhum progresso sincronizado via KOReader ainda.</p>`;
    return;
  }
  el.innerHTML = items
    .map(
      (i) => `
      <div class="list-item">
        <div class="list-item-main">
          <div class="list-item-title">${esc(i.export_title || i.document.slice(0, 14) + "...")} <span class="tag tag-accent">${Math.round((i.percentage || 0) * 100)}%</span></div>
          <div class="list-item-sub">Usuário: ${esc(i.username)} • Dispositivo: ${esc(i.device || "KOReader")}</div>
        </div>
      </div>`
    )
    .join("");
}

async function loadExportTargets() {
  state.targets = await api("/api/targets");
  const el = $("#targets-list");
  if (!state.targets.length) {
    el.innerHTML = `<p class="small muted">Nenhum destino USB/pasta salvo ainda.</p>`;
    return;
  }
  el.innerHTML = state.targets
    .map(
      (t) => `
      <div class="list-item">
        <div class="list-item-main">
          <div class="list-item-title">${esc(t.name)} <span class="tag ${t.exists ? "tag-ok" : ""}">${t.exists ? "Disponível" : "Desconectado"}</span></div>
          <div class="list-item-sub"><code>${esc(t.path)}</code></div>
        </div>
        <button type="button" class="btn btn-danger btn-xs" data-del-target="${t.id}" aria-label="Remover destino ${esc(t.name)}">&times;</button>
      </div>`
    )
    .join("");

  $$("[data-del-target]").forEach((b) => {
    b.onclick = async () => {
      await api(`/api/targets/${b.dataset.delTarget}`, { method: "DELETE" });
      toast("Destino removido");
      loadExportTargets();
    };
  });
}

$("#btn-save-target").addEventListener("click", async () => {
  const name = $("#target-name").value.trim();
  const path = $("#target-path").value.trim();
  if (!name || !path) { toast("Preencha nome e caminho do destino.", "error"); return; }
  try {
    await api("/api/targets", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, path }),
    });
    toast("Destino salvo!");
    $("#target-name").value = "";
    $("#target-path").value = "";
    await loadExportTargets();
    await loadAllExports();
  } catch (err) {
    toast(err.message, "error");
  }
});

// ---- User Preferences, Themes & System Settings (v1.1 Ink & Studio) ----

const THEME_LABELS = { sumi: "Sumi", washi: "Washi", eink: "E-Ink" };
const THEME_ORDER = ["sumi", "washi", "eink"];

function applyPreferences(prefs) {
  state.prefs = { ...DEFAULT_PREFS, ...prefs };
  const p = state.prefs;
  document.documentElement.dataset.theme = p.theme;
  document.documentElement.dataset.accent = p.accent;
  document.documentElement.dataset.density = p.grid_density;
  localStorage.setItem("komahub_theme", p.theme);
  localStorage.setItem("komahub_accent", p.accent);
  localStorage.setItem("komahub_density", p.grid_density);

  const brand = $("#brand-display-name");
  if (brand) brand.textContent = p.server_display_name || "KomaHub";
  const mBrand = $("#mobile-brand-name");
  if (mBrand) mBrand.textContent = p.server_display_name || "KomaHub";
  document.title = `${p.server_display_name || "KomaHub"} — Biblioteca de Mangás`;

  const themeLbl = $("#sidebar-theme-label");
  if (themeLbl) themeLbl.textContent = THEME_LABELS[p.theme] || "Sumi";

  const statsGrid = $("#dashboard-stats-grid");
  if (statsGrid) statsGrid.classList.toggle("hidden", !p.show_dashboard_stats);

  const convBub = $("#conv-generate-bubbles");
  if (convBub && !convBub.disabled) convBub.checked = !!p.generate_bubbles_on_export;
  const volBub = $("#vol-generate-bubbles");
  if (volBub && !volBub.disabled) volBub.checked = !!p.generate_bubbles_on_export;
  const prefConf = $("#pref-bubble-confidence");
  if (prefConf) prefConf.value = p.bubble_default_confidence ?? 0.35;
  const prefFreeText = $("#pref-bubble-free-text");
  if (prefFreeText) prefFreeText.checked = !!p.bubble_include_free_text;

  $$("[data-pick-theme]").forEach((b) => {
    const active = b.dataset.pickTheme === p.theme;
    b.classList.toggle("active", active);
    b.setAttribute("aria-pressed", active ? "true" : "false");
  });
  $$("[data-pick-accent]").forEach((b) => {
    const active = b.dataset.pickAccent === p.accent;
    b.classList.toggle("active", active);
    b.setAttribute("aria-pressed", active ? "true" : "false");
  });
}

function setSettingsDirty(dirty) {
  const btn = $("#btn-save-settings");
  if (!btn) return;
  btn.classList.toggle("btn-dirty", !!dirty);
  if (!btn.disabled) {
    btn.textContent = dirty ? "Salvar Alterações" : "Salvar Configurações";
  }
}

[
  "#set-server-name", "#set-grid-density", "#set-default-lang", "#set-show-stats", "#set-default-dir",
  "#set-reader-mode", "#set-reader-fit", "#set-reader-filter", "#set-reader-autonext",
  "#set-conv-preset", "#set-conv-format", "#set-conv-quality", "#set-conv-maxmb",
  "#pref-generate-bubbles", "#pref-bubble-confidence", "#pref-bubble-free-text",
].forEach((sel) => {
  const el = $(sel);
  if (el) {
    el.addEventListener("input", () => setSettingsDirty(true));
    el.addEventListener("change", () => setSettingsDirty(true));
  }
});

function populateSettingsForm() {
  const p = state.prefs;
  applyPreferences(p);
  $("#set-server-name").value = p.server_display_name || "KomaHub";
  $("#set-grid-density").value = p.grid_density || "comfortable";
  $("#set-default-lang").value = p.default_language || "pt-BR";
  $("#set-show-stats").checked = !!p.show_dashboard_stats;
  $("#set-default-dir").value = p.default_reading_direction || "rtl";
  $("#set-reader-mode").value = p.reader_default_mode || "rtl";
  $("#set-reader-fit").value = p.reader_default_fit || "fit-height";
  $("#set-reader-filter").value = p.reader_default_filter || "none";
  $("#set-reader-autonext").checked = !!p.reader_auto_next_chapter;
  if ($("#set-conv-preset").options.length) {
    $("#set-conv-preset").value = p.converter_default_preset || "koreader";
  }
  $("#set-conv-format").value = p.converter_default_format || "cbz";
  $("#set-conv-quality").value = p.converter_default_quality || 88;
  $("#set-conv-maxmb").value = p.converter_default_max_mb ?? "";
  $("#pref-generate-bubbles").checked = !!p.generate_bubbles_on_export;
  $("#pref-bubble-confidence").value = p.bubble_default_confidence ?? 0.35;
  $("#pref-bubble-free-text").checked = !!p.bubble_include_free_text;
}

async function loadPreferences() {
  try {
    const p = await api("/api/settings");
    applyPreferences(p);
    populateSettingsForm();
  } catch {
    applyPreferences(state.prefs);
  }
}

async function patchPreferences(patch, silent = false) {
  const updated = await api("/api/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
  applyPreferences(updated);
  populateSettingsForm();
  if (!silent) toast("Configurações salvas!");
  return updated;
}

$$("[data-pick-theme]").forEach((btn) => {
  btn.addEventListener("click", () => patchPreferences({ theme: btn.dataset.pickTheme }, true).then(() => toast(`Tema: ${THEME_LABELS[btn.dataset.pickTheme]}`)));
});

$$("[data-pick-accent]").forEach((btn) => {
  btn.addEventListener("click", () => patchPreferences({ accent: btn.dataset.pickAccent }, true).then(() => toast("Cor de destaque atualizada!")));
});

$("#btn-quick-theme").addEventListener("click", () => {
  const idx = THEME_ORDER.indexOf(state.prefs.theme);
  const next = THEME_ORDER[(idx + 1) % THEME_ORDER.length];
  patchPreferences({ theme: next }, true).then(() => toast(`Tema alternado para ${THEME_LABELS[next]}`));
});

$("#btn-save-settings").addEventListener("click", async () => {
  const saveBtn = $("#btn-save-settings");
  const maxRaw = $("#set-conv-maxmb").value.trim();
  const payload = {
    server_display_name: $("#set-server-name").value.trim() || "KomaHub",
    grid_density: $("#set-grid-density").value,
    default_language: $("#set-default-lang").value.trim() || "pt-BR",
    show_dashboard_stats: $("#set-show-stats").checked,
    default_reading_direction: $("#set-default-dir").value,
    reader_default_mode: $("#set-reader-mode").value,
    reader_default_fit: $("#set-reader-fit").value,
    reader_default_filter: $("#set-reader-filter").value,
    reader_auto_next_chapter: $("#set-reader-autonext").checked,
    converter_default_preset: $("#set-conv-preset").value || "koreader",
    converter_default_format: $("#set-conv-format").value || "cbz",
    converter_default_quality: Number($("#set-conv-quality").value) || 88,
    converter_default_max_mb: maxRaw ? Number(maxRaw) : null,
    clear_converter_max_mb: !maxRaw,
    generate_bubbles_on_export: $("#pref-generate-bubbles").checked,
    bubble_default_confidence: Math.min(0.95, Math.max(0.05, Number($("#pref-bubble-confidence").value) || 0.35)),
    bubble_include_free_text: $("#pref-bubble-free-text").checked,
  };
  saveBtn.disabled = true;
  saveBtn.textContent = "Salvando...";
  try {
    const saved = await patchPreferences(payload);
    state.selectedPresetId = saved.converter_default_preset;
    renderPresetCards();
    applyPresetToForm(state.selectedPresetId);
    $("#conv-format").value = saved.converter_default_format;
    $("#conv-quality").value = saved.converter_default_quality;
    $("#conv-maxmb").value = saved.converter_default_max_mb ?? "";
    setSettingsDirty(false);
  } catch (err) {
    toast(err.message, "error");
  } finally {
    saveBtn.disabled = false;
    setSettingsDirty(saveBtn.classList.contains("btn-dirty"));
  }
});

$("#btn-reset-settings").addEventListener("click", async () => {
  const ok = await uiConfirm({
    title: "Restaurar padrões",
    message: "Restaurar todas as configurações de aparência, leitor e estúdio para os valores originais?",
    confirmLabel: "Restaurar padrões",
    danger: true,
  });
  if (!ok) return;
  const defaults = await api("/api/settings/reset", { method: "POST" });
  applyPreferences(defaults);
  populateSettingsForm();
  setSettingsDirty(false);
  toast("Configurações restauradas!");
});

async function loadSystemInfo() {
  const el = $("#system-info-list");
  if (!el) return;
  try {
    const info = await api("/api/settings/system");
    const rows = [
      ["Versão", `KomaHub v${info.version}`],
      ["Sistema", `${info.platform} (Python ${info.python_version})`],
      ["Tamanho do catálogo", formatBytes(info.db_size_bytes)],
      ["Bibliotecas / Categorias / Perfis", `${info.libraries_count} / ${info.categories_count} / ${info.profiles_count}`],
      ["Fontes ativas", String(info.plugins_count)],
      ["Pasta de dados", info.data_dir],
      ["Pasta automática", info.watch_dir],
      ["Pasta de extensões", info.plugins_dir],
    ];
    el.innerHTML = rows
      .map(
        ([k, v]) => `
        <div class="list-item">
          <span class="small muted">${esc(k)}</span>
          <code class="truncate" style="max-width:65%;">${esc(v)}</code>
        </div>`
      )
      .join("");
  } catch {}
}

// ---- Command Palette (Ctrl+K) with Full Keyboard Navigation ----

let _cmdkItems = [];
let _cmdkActiveIdx = 0;

function openCmdk() {
  $("#cmdk-input").value = "";
  _cmdkActiveIdx = 0;
  renderCmdkResults("");
  openModal("modal-cmdk");
  setTimeout(() => $("#cmdk-input").focus(), 20);
}

function updateCmdkSelection() {
  const btns = Array.from($("#cmdk-results").querySelectorAll(".cmdk-item"));
  btns.forEach((b, i) => {
    const active = i === _cmdkActiveIdx;
    b.classList.toggle("active", active);
    b.setAttribute("aria-selected", active ? "true" : "false");
    if (active) b.scrollIntoView({ block: "nearest" });
  });
}

function renderCmdkResults(query) {
  const q = query.trim().toLowerCase();
  const actions = [
    { label: "Ir para Biblioteca", tag: "Tela", run: () => switchView("library") },
    { label: "Ir para Estúdio E-Ink", tag: "Tela", run: () => switchView("converter") },
    { label: "Ir para Listas & Estatísticas", tag: "Tela", run: () => switchView("lists") },
    { label: "Ir para Explorar & Fontes", tag: "Tela", run: () => switchView("explore") },
    { label: "Ir para KOReader & Sync", tag: "Tela", run: () => switchView("koreader") },
    { label: "Ir para Configurações", tag: "Tela", run: () => switchView("settings") },
    { label: "Importar arquivos ou pasta", tag: "Ação", run: () => openImportModal() },
    { label: "Tema: Sumi Dark", tag: "Tema", run: () => patchPreferences({ theme: "sumi" }, true) },
    { label: "Tema: Washi Daylight (Claro)", tag: "Tema", run: () => patchPreferences({ theme: "washi" }, true) },
    { label: "Tema: E-Ink Paper (P&B)", tag: "Tema", run: () => patchPreferences({ theme: "eink" }, true) },
    ...state.series.map((s) => ({
      label: s.title,
      tag: `${s.chapter_count} cap`,
      run: () => { switchView("library", { keepSeries: true }); openSeriesDetail(s.id); },
    })),
  ];

  const filtered = (q ? actions.filter((a) => a.label.toLowerCase().includes(q) || a.tag.toLowerCase().includes(q)) : actions).slice(0, 14);
  _cmdkItems = filtered;
  _cmdkActiveIdx = 0;
  const box = $("#cmdk-results");
  if (!filtered.length) {
    box.innerHTML = `<div class="small muted" style="padding:12px;">Nenhum resultado para "${esc(query)}".</div>`;
    return;
  }
  box.innerHTML = filtered
    .map((a, idx) => `<button type="button" role="option" aria-selected="${idx === 0 ? "true" : "false"}" class="cmdk-item${idx === 0 ? " active" : ""}" data-cmdk-idx="${idx}"><span>${esc(a.label)}</span><span class="tag">${esc(a.tag)}</span></button>`)
    .join("");
  $$("[data-cmdk-idx]").forEach((b) => {
    b.onclick = () => {
      closeModal("modal-cmdk");
      filtered[Number(b.dataset.cmdkIdx)].run();
    };
    b.onmouseenter = () => {
      _cmdkActiveIdx = Number(b.dataset.cmdkIdx);
      updateCmdkSelection();
    };
  });
}

$("#btn-open-cmdk").addEventListener("click", openCmdk);
$("#cmdk-input").addEventListener("input", (e) => renderCmdkResults(e.target.value));
$("#cmdk-input").addEventListener("keydown", (e) => {
  if (!_cmdkItems.length) return;
  if (e.key === "ArrowDown") {
    e.preventDefault();
    _cmdkActiveIdx = (_cmdkActiveIdx + 1) % _cmdkItems.length;
    updateCmdkSelection();
  } else if (e.key === "ArrowUp") {
    e.preventDefault();
    _cmdkActiveIdx = (_cmdkActiveIdx - 1 + _cmdkItems.length) % _cmdkItems.length;
    updateCmdkSelection();
  } else if (e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey) {
    e.preventDefault();
    if (e.isComposing || e.keyCode === 229) return;
    if (!e.repeat) {
      const target = _cmdkItems[_cmdkActiveIdx];
      if (target) {
        closeModal("modal-cmdk");
        target.run();
      }
    }
  }
});
document.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    if ($("#modal-cmdk").classList.contains("hidden")) openCmdk();
    else closeModal("modal-cmdk");
  }
});

// ---- Native OS Path Picker (Explorer / Finder) ----

document.addEventListener("click", async (ev) => {
  const btn = ev.target.closest("[data-pick-target]");
  if (!btn || btn.disabled) return;
  const targetId = btn.dataset.pickTarget;
  const input = targetId ? document.getElementById(targetId) : null;
  if (!input) return;

  const mode = btn.dataset.pickMode === "file" ? "file" : "directory";
  const title = btn.dataset.pickTitle || "";
  const autoList = btn.dataset.pickAutoList === "true";
  const autoInspect = btn.dataset.pickAutoInspect === "true";
  const originalLabel = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Abrindo...";

  try {
    const res = await api("/api/system/pick-path", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        mode,
        initial_dir: input.value.trim() || null,
        title: title || null,
      }),
    });
    if (res && res.path) {
      input.value = res.path;
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.dispatchEvent(new Event("change", { bubbles: true }));
      if (autoList) {
        document.getElementById("btn-list-bubbles-dir")?.click();
      }
      if (autoInspect) {
        inspectLocalImportPath(true);
      }
    }
  } catch (err) {
    toast(err.message || "Não foi possível abrir o seletor do sistema.", "error");
  } finally {
    btn.disabled = false;
    btn.textContent = originalLabel;
  }
});

// ---- Init ----

async function boot() {
  applyPreferences(state.prefs);
  await Promise.all([loadPreferences(), loadProfiles()]);
  window.KomaBubblesUI?.init();
  await Promise.all([
    loadLibrariesAndCategories(),
    loadDashboard(),
    loadLibrary(),
    loadPresets(),
    loadExportTargets(),
    loadAllExports(),
    loadPlugins(),
    loadPluginRepos(),
    loadWatches(),
    loadGlobalSchedule(),
    loadServerInfo(),
    loadJobs(),
  ]);
  await loadWatchAutomation();
  // Apply saved converter quality & auto-split defaults
  if (state.prefs.converter_default_format) $("#conv-format").value = state.prefs.converter_default_format;
  if (state.prefs.converter_default_quality) $("#conv-quality").value = state.prefs.converter_default_quality;
  if (state.prefs.converter_default_max_mb != null) $("#conv-maxmb").value = state.prefs.converter_default_max_mb;

  const urlParams = new URLSearchParams(window.location.search);
  const initialView = urlParams.get("view") || "library";
  const initialSeries = Number(urlParams.get("series") || "");
  if (initialView === "library" && initialSeries > 0) {
    switchView("library", { keepSeries: true, replaceHistory: true });
    openSeriesDetail(initialSeries, { replaceHistory: true }).catch(() => switchView("library", { replaceHistory: true }));
  } else if (["library", "converter", "lists", "explore", "koreader", "settings"].includes(initialView)) {
    switchView(initialView, { replaceHistory: true });
  }
}

boot().catch((err) => toast("Erro ao iniciar KomaHub: " + err.message, "error"));
