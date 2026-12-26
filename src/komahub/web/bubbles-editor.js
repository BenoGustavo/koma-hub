(() => {
  "use strict";

  const SUSPECT_CONF_THRESHOLD = 0.55;
  const MIN_BOX_SIZE = 0.02;
  const HANDLE_RADIUS = 7;
  const DEFAULT_CUDA_CMD =
    'pip install -e ".[bubbles]" --extra-index-url https://download.pytorch.org/whl/cu126';

  const ui = {
    initialized: false,
    status: null,
    mode: null, // "chapter" | "cbz" | "export"
    chapterId: null,
    cbzPath: null,
    exportId: null,
    title: "",
    direction: "rtl",
    pageCount: 1,
    currentPage: 1,
    pagesMap: {},
    bubbles: [],
    selectedIdx: -1,
    dirty: false,
    addMode: false,
    image: null,
    imageW: 0,
    imageH: 0,
    imageLoadToken: 0,
    sessionToken: 0,
    editRevision: 0,
    drawRect: { x: 0, y: 0, w: 0, h: 0 },
    interaction: null,
    dragListIdx: -1,
  };

  function hEsc(value) {
    if (typeof window.esc === "function") return window.esc(value);
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function notify(msg, kind = "ok") {
    if (typeof window.toast === "function") window.toast(msg, kind);
  }

  function clamp(val, min, max) {
    return Math.max(min, Math.min(max, val));
  }

  function normalizeBox(box, enforceMinSize = false) {
    const minSize = enforceMinSize ? MIN_BOX_SIZE : 0;
    const w = clamp(Number(box.w) || 0, minSize, 1);
    const h = clamp(Number(box.h) || 0, minSize, 1);
    const x = clamp(Number(box.x) || 0, 0, Math.max(0, 1 - w));
    const y = clamp(Number(box.y) || 0, 0, Math.max(0, 1 - h));
    const parsedConf = Number(box.conf ?? 1);
    const conf = Number.isFinite(parsedConf) ? clamp(parsedConf, 0, 1) : 1.0;
    return {
      x: Number(x.toFixed(5)),
      y: Number(y.toFixed(5)),
      w: Number(w.toFixed(5)),
      h: Number(h.toFixed(5)),
      kind: String(box.kind || "manual"),
      conf,
    };
  }

  function getBubbleConfidencePref() {
    const input = document.getElementById("pref-bubble-confidence");
    const raw = input ? String(input.value).trim() : "";
    const val = raw === "" ? 0.35 : Number(raw);
    if (!Number.isFinite(val)) return 0.35;
    return clamp(val, 0.05, 0.95);
  }

  function getFreeTextPref() {
    const input = document.getElementById("pref-bubble-free-text");
    return Boolean(input && input.checked);
  }

  function formatBytesLocal(bytes) {
    if (!bytes) return "0 KB";
    if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }

  function getCssToken(name, fallback) {
    const raw = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return raw || fallback;
  }

  function setDirty(flag) {
    ui.dirty = Boolean(flag);
    if (ui.dirty) ui.editRevision += 1;
    const badge = document.getElementById("bubble-dirty-badge");
    if (badge) badge.classList.toggle("hidden", !ui.dirty);
  }

  function setAddMode(active) {
    ui.addMode = Boolean(active);
    const btn = document.getElementById("btn-bubble-add");
    if (btn) {
      btn.classList.toggle("btn-primary", ui.addMode);
      btn.classList.toggle("btn-secondary", !ui.addMode);
      btn.textContent = ui.addMode ? "Desenhando... (ESC)" : "+ Novo Balão";
    }
    const canvas = document.getElementById("bubble-editor-canvas");
    if (canvas) canvas.style.cursor = ui.addMode ? "crosshair" : "default";
  }

  function confirmDiscardIfDirty() {
    if (!ui.dirty) return true;
    return window.confirm("Existem alterações não salvas nesta página. Deseja descartar e continuar?");
  }

  function isPageSuspect(pageNum) {
    const entry = ui.pagesMap[String(pageNum)];
    const list = entry && Array.isArray(entry.bubbles) ? entry.bubbles : [];
    if (list.some((b) => Number(b.conf ?? 1) < SUSPECT_CONF_THRESHOLD)) {
      return true;
    }
    if (list.length === 0 && pageNum > 1 && pageNum < ui.pageCount) {
      return true;
    }
    return false;
  }

  function countSuspectPages() {
    let total = 0;
    for (let p = 1; p <= ui.pageCount; p += 1) {
      if (isPageSuspect(p)) total += 1;
    }
    return total;
  }

  function updateSubtitle() {
    const sub = document.getElementById("bubble-editor-subtitle");
    if (!sub) return;
    const modeLabel =
      ui.mode === "chapter" ? "Capítulo" : ui.mode === "export" ? "CBZ Exportado (embutido)" : "CBZ Externo (sidecar)";
    const suspectCount = countSuspectPages();
    const pageMeta = ui.pagesMap[String(ui.currentPage)];
    const editedTag = pageMeta && pageMeta.edited ? " • editada" : "";
    sub.textContent = `${modeLabel} • Pág. ${ui.currentPage}/${ui.pageCount}${editedTag} • ${suspectCount} página(s) suspeita(s)`;
  }

  function applyToggleAvailability(available, reason) {
    const ids = [
      document.getElementById("conv-generate-bubbles"),
      document.getElementById("vol-generate-bubbles"),
      document.getElementById("watch-generate-bubbles"),
    ];
    for (const cb of ids) {
      if (!cb) continue;
      cb.disabled = !available;
      cb.title = available ? "Detecta balões para leitura guiada no KOReader" : reason;
    }
  }

  function renderStatus(st) {
    ui.status = st;
    const available = Boolean(st && st.available);
    const modelsReady = Boolean(st && st.models_ready);
    const pill = document.getElementById("conv-bubbles-pill");
    const card = document.getElementById("bubbles-ai-status-card");
    const warn = document.getElementById("bubbles-cuda-warning");

    let label = "IA não instalada";
    let tone = "tag-warn";
    if (available && st.device === "cuda") {
      const gpu = st.gpu_name ? `${st.gpu_name}` : "CUDA";
      const vram = st.vram_gb ? ` (${Number(st.vram_gb).toFixed(1)} GB)` : "";
      label = modelsReady ? `GPU: ${gpu}${vram}` : `GPU: ${gpu}${vram} • Baixar modelos`;
      tone = modelsReady ? "tag-ok" : "tag-warn";
    } else if (available && st.device === "cpu") {
      label = modelsReady ? "CPU ativa (mais lento)" : "CPU • Baixar modelos";
      tone = "tag-warn";
    } else if (st && st.device === "cpu" && st.missing_packages && st.missing_packages.length) {
      label = "Pacotes IA incompletos";
      tone = "tag-warn";
    }

    if (pill) {
      pill.textContent = label;
      pill.className = `tag ${tone}`;
    }

    if (card) {
      const engine = st && st.engine ? hEsc(st.engine) : "rtdetr-v2";
      const modelTag = modelsReady
        ? `<span class="tag tag-ok">Modelos prontos</span>`
        : `<span class="tag tag-warn">Modelos pendentes</span>`;
      const devLabel =
        st && st.device === "cuda"
          ? `CUDA • ${hEsc(st.gpu_name || "GPU NVIDIA")}${st.vram_gb ? ` • ${Number(st.vram_gb).toFixed(1)} GB VRAM` : ""}`
          : st && st.device === "cpu"
          ? `CPU${st.gpu_name ? ` (GPU detectada: ${hEsc(st.gpu_name)})` : ""}`
          : "Indisponível";
      card.innerHTML = `
        <div>
          <strong>${hEsc(label)}</strong>
          <div class="small muted">${devLabel} • Motor: ${engine}</div>
        </div>
        ${modelTag}`;
    }

    const cudaWarnText = (st && st.cuda_warning) || "";
    const missing = st && Array.isArray(st.missing_packages) ? st.missing_packages : [];
    const showWarn = !available || Boolean(cudaWarnText);

    if (warn) {
      if (showWarn) {
        const msgLines = [];
        if (cudaWarnText) msgLines.push(hEsc(cudaWarnText));
        if (!available && missing.length) {
          msgLines.push(`Pacotes ausentes ou desatualizados: ${hEsc(missing.join(", "))}`);
        } else if (!available && !cudaWarnText) {
          msgLines.push("Dependências de IA não encontradas neste ambiente Python.");
        }
        warn.innerHTML = `
          <div>${msgLines.join("<br />")}</div>
          <code>${hEsc(DEFAULT_CUDA_CMD)}</code>
          <div class="btn-group">
            <button type="button" class="btn btn-secondary btn-xs" data-copy-cuda-cmd="1">Copiar comando CUDA</button>
          </div>`;
        warn.classList.remove("hidden");
        const copyBtn = warn.querySelector("[data-copy-cuda-cmd]");
        if (copyBtn) {
          copyBtn.onclick = async () => {
            try {
              await navigator.clipboard.writeText(DEFAULT_CUDA_CMD);
              notify("Comando CUDA copiado!");
            } catch {
              notify(`Copie manualmente: ${DEFAULT_CUDA_CMD}`);
            }
          };
        }
      } else {
        warn.classList.add("hidden");
        warn.innerHTML = "";
      }
    }

    const reason = cudaWarnText || (missing.length ? `Instale: ${missing.join(", ")}` : "IA de balões indisponível");
    applyToggleAvailability(available, reason);
  }

  async function refreshStatus() {
    try {
      const st = await window.api("/api/bubbles/status");
      renderStatus(st);
      return st;
    } catch (err) {
      renderStatus({
        available: false,
        device: "unavailable",
        gpu_name: null,
        vram_gb: null,
        cuda_warning: "",
        models_ready: false,
        missing_packages: [],
        engine: "",
      });
      return null;
    }
  }

  async function downloadModels() {
    try {
      const job = await window.api("/api/bubbles/models/download", { method: "POST" });
      notify(`Download de modelos iniciado: ${job.title}`);
      if (typeof window.loadJobs === "function") await window.loadJobs();
      if (typeof window.startJobPolling === "function") window.startJobPolling();
    } catch (err) {
      notify(err.message || "Falha ao baixar modelos.", "error");
    }
  }

  async function installKoreaderPlugin() {
    const input = document.getElementById("koreader-plugin-install-path");
    const statusEl = document.getElementById("koreader-plugin-status");
    const targetDir = input ? input.value.trim() : "";
    if (!targetDir) {
      notify("Informe o caminho da pasta koreader/plugins.", "error");
      return;
    }
    if (statusEl) {
      if (typeof window.renderInlineProgress === "function") {
        window.renderInlineProgress(statusEl, "Instalando plugin no KOReader...", { indeterminate: true });
      } else {
        statusEl.textContent = "Instalando plugin...";
      }
    }
    try {
      const res = await window.api("/api/koreader/install-plugin", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ target_dir: targetDir }),
      });
      const msg = `Plugin instalado em ${res.destination} (${(res.files || []).length} arquivos).`;
      if (statusEl) statusEl.textContent = msg;
      notify("Plugin komabubbles.koplugin instalado!");
    } catch (err) {
      const msg = `Erro: ${err.message || "falha ao instalar"}`;
      if (statusEl) {
        if (typeof window.renderInlineProgress === "function") {
          window.renderInlineProgress(statusEl, msg, { error: true });
        } else {
          statusEl.textContent = msg;
        }
      }
      notify(err.message || "Falha ao instalar plugin.", "error");
    }
  }

  async function refreshCbzFolderList() {
    const dirInput = document.getElementById("bubbles-cbz-dir");
    const listEl = document.getElementById("bubbles-cbz-list");
    if (!listEl) return;
    const dir = dirInput ? dirInput.value.trim() : "";
    if (!dir) {
      notify("Informe a pasta com arquivos .cbz.", "error");
      return;
    }
    if (typeof window.renderInlineProgress === "function") {
      window.renderInlineProgress(listEl, "Listando arquivos CBZ...", { indeterminate: true });
    } else {
      listEl.innerHTML = `<p class="small muted">Listando arquivos CBZ...</p>`;
    }
    try {
      const res = await window.api(`/api/bubbles/cbz/list?dir=${encodeURIComponent(dir)}`);
      const items = Array.isArray(res.items) ? res.items : [];
      if (!items.length) {
        listEl.innerHTML = `<p class="small muted">Nenhum arquivo .cbz encontrado nesta pasta.</p>`;
        return;
      }
      listEl.innerHTML = items
        .map((item, idx) => {
          const badge = item.has_bubbles
            ? `<span class="tag tag-ok">${item.bubble_count} balões</span>`
            : `<span class="tag tag-warn">Sem mapa</span>`;
          const editedBadge = item.manually_edited ? `<span class="tag tag-accent">Editado</span>` : "";
          return `
            <div class="list-item">
              <div class="list-item-main">
                <div class="list-item-title">${hEsc(item.name)} ${badge} ${editedBadge}</div>
                <div class="list-item-sub">${item.page_count} págs • ${formatBytesLocal(item.size_bytes)}</div>
              </div>
              <button type="button" class="btn btn-secondary btn-xs" data-open-cbz-bubbles="${idx}">Balões</button>
            </div>`;
        })
        .join("");

      listEl.querySelectorAll("[data-open-cbz-bubbles]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const chosen = items[Number(btn.dataset.openCbzBubbles)];
          if (chosen) openForCbz(chosen.path, chosen.name);
        });
      });
    } catch (err) {
      listEl.innerHTML = `<p class="small muted">Erro: ${hEsc(err.message)}</p>`;
      notify(err.message || "Falha ao listar pasta.", "error");
    }
  }

  async function scanCbzFolder() {
    const dirInput = document.getElementById("bubbles-cbz-dir");
    const modeSel = document.getElementById("bubbles-cbz-scan-mode");
    const listEl = document.getElementById("bubbles-cbz-list");
    const scanBtn = document.getElementById("btn-scan-bubbles-dir");
    const dir = dirInput ? dirInput.value.trim() : "";
    if (!dir) {
      notify("Informe a pasta com arquivos .cbz para escanear.", "error");
      return;
    }
    if (scanBtn) scanBtn.disabled = true;
    if (listEl && typeof window.renderInlineProgress === "function") {
      window.renderInlineProgress(listEl, "Iniciando varredura de balões na GPU...", { pct: 2 });
    }
    try {
      const job = await window.api("/api/bubbles/scan/cbz", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          path: dir,
          scan_mode: modeSel ? modeSel.value : "missing_only",
          direction: "rtl",
          confidence: getBubbleConfidencePref(),
          include_free_text: getFreeTextPref(),
        }),
      });
      notify(`Varredura iniciada: ${job.title}`);
      if (typeof window.loadJobs === "function") await window.loadJobs();
      if (typeof window.startJobPolling === "function") window.startJobPolling();
      if (listEl && typeof window.pollJobUntilDone === "function") {
        const cancelScan = async () => {
          await window.api(`/api/jobs/${encodeURIComponent(job.id)}/cancel`, { method: "POST" });
          notify("Cancelamento solicitado...");
          if (typeof window.loadJobs === "function") window.loadJobs();
        };
        await window.pollJobUntilDone(job.id, (cur) => {
          const pct = Number.isFinite(Number(cur.progress)) ? Number(cur.progress) : null;
          if (typeof window.renderInlineProgress === "function") {
            window.renderInlineProgress(listEl, cur.message || "Detectando balões...", {
              pct: pct && pct > 0 ? pct : null,
              indeterminate: !pct || pct <= 0,
              onCancel: cancelScan,
            });
          }
        });
        await refreshCbzFolderList();
      }
    } catch (err) {
      if (listEl && typeof window.renderInlineProgress === "function") {
        window.renderInlineProgress(listEl, `Erro: ${err.message || "falha na varredura"}`, { error: true });
      }
      notify(err.message || "Falha ao iniciar varredura.", "error");
    } finally {
      if (scanBtn) scanBtn.disabled = false;
    }
  }

  function getPageImageUrl(pageNum) {
    if (ui.mode === "chapter") {
      // Chapter image route is 0-based while /api/bubbles/* routes are 1-based.
      return `/api/chapters/${encodeURIComponent(ui.chapterId)}/pages/${pageNum - 1}`;
    }
    if (ui.mode === "export") {
      return `/api/bubbles/cbz/page-image?export_id=${encodeURIComponent(ui.exportId)}&page=${pageNum}`;
    }
    return `/api/bubbles/cbz/page-image?path=${encodeURIComponent(ui.cbzPath)}&page=${pageNum}`;
  }

  async function fetchCurrentMap() {
    if (ui.mode === "chapter") {
      return window.api(`/api/bubbles/chapter/${encodeURIComponent(ui.chapterId)}`);
    }
    if (ui.mode === "export") {
      return window.api(`/api/bubbles/cbz?export_id=${encodeURIComponent(ui.exportId)}`);
    }
    return window.api(`/api/bubbles/cbz?path=${encodeURIComponent(ui.cbzPath)}`);
  }

  function loadEditorPage(pageNum, options = {}) {
    const target = clamp(Number(pageNum) || 1, 1, Math.max(1, ui.pageCount));
    if (!options.force && target !== ui.currentPage && !confirmDiscardIfDirty()) {
      const pageInput = document.getElementById("bubble-page-input");
      if (pageInput) pageInput.value = String(ui.currentPage);
      return;
    }

    ui.currentPage = target;
    ui.editRevision += 1;
    setAddMode(false);
    setDirty(false);
    const pageInput = document.getElementById("bubble-page-input");
    if (pageInput) pageInput.value = String(ui.currentPage);
    const totalEl = document.getElementById("bubble-page-total");
    if (totalEl) totalEl.textContent = String(ui.pageCount);

    const pData = ui.pagesMap[String(ui.currentPage)];
    ui.bubbles = pData && Array.isArray(pData.bubbles) ? pData.bubbles.map((b) => normalizeBox(b, false)) : [];
    ui.selectedIdx = ui.bubbles.length ? 0 : -1;

    updateSubtitle();
    renderBubbleList();
    renderPreviewCanvas();

    const token = (ui.imageLoadToken += 1);
    const img = new Image();
    img.onload = () => {
      if (token !== ui.imageLoadToken) return;
      ui.image = img;
      ui.imageW = img.naturalWidth || img.width || 1;
      ui.imageH = img.naturalHeight || img.height || 1;
      renderEditorCanvas();
      renderPreviewCanvas();
    };
    img.onerror = () => {
      if (token !== ui.imageLoadToken) return;
      ui.image = null;
      notify(`Falha ao carregar imagem da página ${target}.`, "error");
      renderEditorCanvas();
      renderPreviewCanvas();
    };
    img.src = getPageImageUrl(target);
  }

  function syncCanvasSize() {
    const canvas = document.getElementById("bubble-editor-canvas");
    const wrap = document.getElementById("bubble-canvas-wrap");
    if (!canvas || !wrap) return null;

    const maxW = Math.max(240, wrap.clientWidth - 24);
    const maxH = Math.max(240, wrap.clientHeight - 24);
    let nextW;
    let nextH;
    if (!ui.image) {
      nextW = Math.min(600, maxW);
      nextH = Math.min(400, maxH);
    } else {
      const ratio = ui.imageW / Math.max(1, ui.imageH);
      let drawW = maxW;
      let drawH = drawW / ratio;
      if (drawH > maxH) {
        drawH = maxH;
        drawW = drawH * ratio;
      }
      nextW = Math.max(1, Math.round(drawW));
      nextH = Math.max(1, Math.round(drawH));
    }
    if (canvas.width !== nextW || canvas.height !== nextH) {
      canvas.width = nextW;
      canvas.height = nextH;
    }
    ui.drawRect = { x: 0, y: 0, w: nextW, h: nextH };
    return canvas;
  }

  function getHandlePositions(box, rect) {
    const px = rect.x + box.x * rect.w;
    const py = rect.y + box.y * rect.h;
    const pw = box.w * rect.w;
    const ph = box.h * rect.h;
    return [
      { key: "nw", x: px, y: py, cursor: "nwse-resize" },
      { key: "ne", x: px + pw, y: py, cursor: "nesw-resize" },
      { key: "sw", x: px, y: py + ph, cursor: "nesw-resize" },
      { key: "se", x: px + pw, y: py + ph, cursor: "nwse-resize" },
    ];
  }

  function renderEditorCanvas() {
    const canvas = syncCanvasSize();
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const rect = ui.drawRect;
    ctx.clearRect(0, 0, canvas.width, canvas.height);

    if (ui.image) {
      ctx.drawImage(ui.image, rect.x, rect.y, rect.w, rect.h);
    } else {
      ctx.fillStyle = getCssToken("--surface-2", "#191c24");
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.fillStyle = getCssToken("--text-secondary", "#9fa4b6");
      ctx.font = "14px sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("Carregando página...", canvas.width / 2, canvas.height / 2);
      return;
    }

    const accent = getCssToken("--accent", "#f97316");
    const okColor = getCssToken("--ok", "#10b981");
    const warnColor = getCssToken("--warn", "#f59e0b");
    const onAccent = getCssToken("--text-on-accent", "#ffffff");

    ui.bubbles.forEach((b, idx) => {
      const px = rect.x + b.x * rect.w;
      const py = rect.y + b.y * rect.h;
      const pw = b.w * rect.w;
      const ph = b.h * rect.h;
      const isSelected = idx === ui.selectedIdx;
      const isSuspect = Number(b.conf ?? 1) < SUSPECT_CONF_THRESHOLD;
      const stroke = isSelected ? accent : isSuspect ? warnColor : okColor;

      ctx.save();
      ctx.fillStyle = isSelected
        ? "rgba(249, 115, 22, 0.22)"
        : isSuspect
        ? "rgba(245, 158, 11, 0.24)"
        : "rgba(16, 185, 129, 0.14)";
      ctx.fillRect(px, py, pw, ph);

      ctx.strokeStyle = stroke;
      ctx.lineWidth = isSelected ? 3 : 2;
      if (isSuspect && !isSelected) ctx.setLineDash([6, 4]);
      ctx.strokeRect(px, py, pw, ph);
      ctx.setLineDash([]);

      // Number badge
      const badgeLabel = isSuspect ? `${idx + 1}!` : String(idx + 1);
      ctx.font = "bold 12px sans-serif";
      const textW = ctx.measureText(badgeLabel).width;
      const chipW = Math.max(22, textW + 10);
      const chipH = 19;
      const chipY = py - chipH >= 0 ? py - chipH : py;
      ctx.fillStyle = stroke;
      ctx.fillRect(px, chipY, chipW, chipH);
      ctx.fillStyle = isSuspect && !isSelected ? "#111111" : onAccent;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(badgeLabel, px + chipW / 2, chipY + chipH / 2 + 0.5);

      if (isSelected) {
        const handles = getHandlePositions(b, rect);
        for (const hd of handles) {
          ctx.fillStyle = "#ffffff";
          ctx.strokeStyle = stroke;
          ctx.lineWidth = 2;
          ctx.fillRect(hd.x - HANDLE_RADIUS, hd.y - HANDLE_RADIUS, HANDLE_RADIUS * 2, HANDLE_RADIUS * 2);
          ctx.strokeRect(hd.x - HANDLE_RADIUS, hd.y - HANDLE_RADIUS, HANDLE_RADIUS * 2, HANDLE_RADIUS * 2);
        }
      }
      ctx.restore();
    });

    if (ui.interaction && ui.interaction.type === "draw" && ui.interaction.previewBox) {
      const db = ui.interaction.previewBox;
      ctx.save();
      ctx.strokeStyle = accent;
      ctx.fillStyle = "rgba(249, 115, 22, 0.18)";
      ctx.lineWidth = 2;
      ctx.setLineDash([5, 4]);
      ctx.fillRect(db.x * rect.w, db.y * rect.h, db.w * rect.w, db.h * rect.h);
      ctx.strokeRect(db.x * rect.w, db.y * rect.h, db.w * rect.w, db.h * rect.h);
      ctx.restore();
    }
  }

  function renderPreviewCanvas() {
    const canvas = document.getElementById("bubble-preview-canvas");
    const badgeEl = document.getElementById("bubble-preview-badge");
    if (!canvas) return;

    const dpr = window.devicePixelRatio || 1;
    const cssW = Math.max(200, canvas.clientWidth || 296);
    const cssH = Math.max(140, canvas.clientHeight || 170);
    const nextW = Math.round(cssW * dpr);
    const nextH = Math.round(cssH * dpr);
    if (canvas.width !== nextW || canvas.height !== nextH) {
      canvas.width = nextW;
      canvas.height = nextH;
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);

    ctx.fillStyle = getCssToken("--surface-input", "#0e1015");
    ctx.fillRect(0, 0, cssW, cssH);

    const b = ui.bubbles[ui.selectedIdx];
    if (!b || !ui.image) {
      if (badgeEl) badgeEl.textContent = ui.bubbles.length ? `0/${ui.bubbles.length}` : "—";
      ctx.fillStyle = getCssToken("--text-tertiary", "#6b7085");
      ctx.font = "12.5px sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(ui.bubbles.length ? "Selecione um balão" : "Nenhum balão nesta página", cssW / 2, cssH / 2);
      return;
    }

    const total = ui.bubbles.length;
    const idxText = `${ui.selectedIdx + 1}/${total}`;
    if (badgeEl) badgeEl.textContent = idxText;

    const padX = b.w * 0.08;
    const padY = b.h * 0.08;
    const nx = clamp(b.x - padX, 0, 1);
    const ny = clamp(b.y - padY, 0, 1);
    const nw = clamp(b.x + b.w + padX, 0, 1) - nx;
    const nh = clamp(b.y + b.h + padY, 0, 1) - ny;

    const sx = nx * ui.imageW;
    const sy = ny * ui.imageH;
    const sw = Math.max(1, nw * ui.imageW);
    const sh = Math.max(1, nh * ui.imageH);

    const margin = 8;
    const availW = cssW - margin * 2;
    const availH = cssH - margin * 2;
    const scale = Math.min(availW / sw, availH / sh);
    const dw = sw * scale;
    const dh = sh * scale;
    const dx = (cssW - dw) / 2;
    const dy = (cssH - dh) / 2;

    ctx.fillStyle = "#ffffff";
    ctx.fillRect(dx - 2, dy - 2, dw + 4, dh + 4);
    ctx.drawImage(ui.image, sx, sy, sw, sh, dx, dy, dw, dh);
    ctx.strokeStyle = getCssToken("--accent", "#f97316");
    ctx.lineWidth = 2;
    ctx.strokeRect(dx - 2, dy - 2, dw + 4, dh + 4);

    // Draw idx/total pill on live preview
    ctx.font = "bold 11px sans-serif";
    const tw = ctx.measureText(idxText).width;
    const pw = tw + 12;
    const ph = 18;
    ctx.fillStyle = "rgba(9, 9, 11, 0.85)";
    ctx.fillRect(cssW - pw - 6, cssH - ph - 6, pw, ph);
    ctx.fillStyle = "#ffffff";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(idxText, cssW - pw / 2 - 6, cssH - ph / 2 - 6);
  }

  function moveBubbleInList(fromIdx, toIdx) {
    if (fromIdx === toIdx || fromIdx < 0 || toIdx < 0) return;
    if (fromIdx >= ui.bubbles.length || toIdx >= ui.bubbles.length) return;
    const [item] = ui.bubbles.splice(fromIdx, 1);
    ui.bubbles.splice(toIdx, 0, item);
    ui.selectedIdx = toIdx;
    setDirty(true);
    renderBubbleList();
    renderEditorCanvas();
    renderPreviewCanvas();
  }

  function deleteBubbleAt(idx) {
    if (idx < 0 || idx >= ui.bubbles.length) return;
    ui.bubbles.splice(idx, 1);
    if (ui.selectedIdx >= ui.bubbles.length) {
      ui.selectedIdx = ui.bubbles.length - 1;
    }
    setDirty(true);
    renderBubbleList();
    renderEditorCanvas();
    renderPreviewCanvas();
  }

  function renderBubbleList() {
    const listEl = document.getElementById("bubble-editor-list");
    const countEl = document.getElementById("bubble-list-count");
    if (countEl) countEl.textContent = String(ui.bubbles.length);
    if (!listEl) return;

    if (!ui.bubbles.length) {
      listEl.innerHTML = `<p class="small muted">Nenhum balão nesta página. Use <strong>+ Novo Balão</strong> ou <strong>Re-rodar IA pág.</strong></p>`;
      return;
    }

    listEl.innerHTML = ui.bubbles
      .map((b, idx) => {
        const isSelected = idx === ui.selectedIdx;
        const isSuspect = Number(b.conf ?? 1) < SUSPECT_CONF_THRESHOLD;
        const confPct = Math.round(Number(b.conf ?? 1) * 100);
        return `
          <div class="bubble-item ${isSelected ? "active" : ""} ${isSuspect ? "suspect" : ""}" draggable="true" data-b-idx="${idx}">
            <div class="bubble-item-idx">${idx + 1}</div>
            <div class="bubble-item-meta">
              <div class="row-between">
                <strong>${hEsc(b.kind || "manual")}</strong>
                <span class="tag ${isSuspect ? "tag-warn" : ""}">${confPct}%</span>
              </div>
              <div class="small muted tabular">${Math.round(b.w * 100)}% × ${Math.round(b.h * 100)}%</div>
            </div>
            <div class="bubble-item-actions">
              <button type="button" class="btn btn-ghost btn-xs" data-b-move="${idx}:-1" ${idx === 0 ? "disabled" : ""} title="Subir" aria-label="Mover balão ${idx + 1} para cima">&uarr;</button>
              <button type="button" class="btn btn-ghost btn-xs" data-b-move="${idx}:1" ${idx === ui.bubbles.length - 1 ? "disabled" : ""} title="Descer" aria-label="Mover balão ${idx + 1} para baixo">&darr;</button>
              <button type="button" class="btn btn-danger btn-xs" data-b-del="${idx}" title="Remover" aria-label="Remover balão ${idx + 1}">&times;</button>
            </div>
          </div>`;
      })
      .join("");

    listEl.querySelectorAll(".bubble-item").forEach((row) => {
      const idx = Number(row.dataset.bIdx);
      row.addEventListener("click", (e) => {
        if (e.target.closest("button")) return;
        ui.selectedIdx = idx;
        renderBubbleList();
        renderEditorCanvas();
        renderPreviewCanvas();
      });
      row.addEventListener("dragstart", (e) => {
        ui.dragListIdx = idx;
        if (e.dataTransfer) {
          e.dataTransfer.effectAllowed = "move";
          e.dataTransfer.setData("text/plain", String(idx));
        }
      });
      row.addEventListener("dragover", (e) => {
        e.preventDefault();
        row.classList.add("drag-over");
      });
      row.addEventListener("dragleave", () => row.classList.remove("drag-over"));
      row.addEventListener("drop", (e) => {
        e.preventDefault();
        row.classList.remove("drag-over");
        let fromIdx = ui.dragListIdx;
        if (fromIdx < 0) {
          const raw = (e.dataTransfer?.getData("text/plain") || "").trim();
          fromIdx = raw !== "" && /^\d+$/.test(raw) ? Number(raw) : -1;
        }
        ui.dragListIdx = -1;
        if (Number.isInteger(fromIdx) && fromIdx >= 0 && fromIdx !== idx) {
          moveBubbleInList(fromIdx, idx);
        }
      });
    });

    listEl.querySelectorAll("[data-b-move]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const [idx, delta] = btn.dataset.bMove.split(":").map(Number);
        moveBubbleInList(idx, idx + delta);
      });
    });

    listEl.querySelectorAll("[data-b-del]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        deleteBubbleAt(Number(btn.dataset.bDel));
      });
    });
  }

  function pointerToCanvas(e, canvas) {
    const bounds = canvas.getBoundingClientRect();
    const scaleX = canvas.width / Math.max(1, bounds.width);
    const scaleY = canvas.height / Math.max(1, bounds.height);
    return {
      cx: (e.clientX - bounds.left) * scaleX,
      cy: (e.clientY - bounds.top) * scaleY,
    };
  }

  function hitTestHandle(cx, cy) {
    if (ui.selectedIdx < 0 || ui.selectedIdx >= ui.bubbles.length) return null;
    const handles = getHandlePositions(ui.bubbles[ui.selectedIdx], ui.drawRect);
    for (const hd of handles) {
      if (Math.abs(cx - hd.x) <= HANDLE_RADIUS + 4 && Math.abs(cy - hd.y) <= HANDLE_RADIUS + 4) {
        return hd;
      }
    }
    return null;
  }

  function hitTestBox(cx, cy) {
    const rect = ui.drawRect;
    const nx = cx / Math.max(1, rect.w);
    const ny = cy / Math.max(1, rect.h);
    if (ui.selectedIdx >= 0 && ui.selectedIdx < ui.bubbles.length) {
      const sel = ui.bubbles[ui.selectedIdx];
      if (nx >= sel.x && nx <= sel.x + sel.w && ny >= sel.y && ny <= sel.y + sel.h) {
        return ui.selectedIdx;
      }
    }
    for (let i = ui.bubbles.length - 1; i >= 0; i -= 1) {
      const b = ui.bubbles[i];
      if (nx >= b.x && nx <= b.x + b.w && ny >= b.y && ny <= b.y + b.h) {
        return i;
      }
    }
    return -1;
  }

  function bindCanvasInteractions() {
    const canvas = document.getElementById("bubble-editor-canvas");
    if (!canvas) return;

    canvas.addEventListener("pointerdown", (e) => {
      if (!ui.image || e.button !== 0) return;
      const { cx, cy } = pointerToCanvas(e, canvas);
      const nx = clamp(cx / Math.max(1, ui.drawRect.w), 0, 1);
      const ny = clamp(cy / Math.max(1, ui.drawRect.h), 0, 1);

      if (ui.addMode || e.shiftKey) {
        ui.interaction = {
          type: "draw",
          startX: nx,
          startY: ny,
          previewBox: { x: nx, y: ny, w: 0, h: 0 },
        };
        canvas.setPointerCapture?.(e.pointerId);
        return;
      }

      const handle = hitTestHandle(cx, cy);
      if (handle) {
        ui.interaction = {
          type: "resize",
          idx: ui.selectedIdx,
          handle: handle.key,
          orig: { ...ui.bubbles[ui.selectedIdx] },
        };
        canvas.setPointerCapture?.(e.pointerId);
        return;
      }

      const hitIdx = hitTestBox(cx, cy);
      if (hitIdx >= 0) {
        ui.selectedIdx = hitIdx;
        ui.interaction = {
          type: "move",
          idx: hitIdx,
          offsetX: nx - ui.bubbles[hitIdx].x,
          offsetY: ny - ui.bubbles[hitIdx].y,
          orig: { ...ui.bubbles[hitIdx] },
        };
        canvas.setPointerCapture?.(e.pointerId);
        renderBubbleList();
        renderEditorCanvas();
        renderPreviewCanvas();
      } else {
        ui.selectedIdx = -1;
        renderBubbleList();
        renderEditorCanvas();
        renderPreviewCanvas();
      }
    });

    canvas.addEventListener("pointermove", (e) => {
      if (!ui.image) return;
      const { cx, cy } = pointerToCanvas(e, canvas);
      const nx = clamp(cx / Math.max(1, ui.drawRect.w), 0, 1);
      const ny = clamp(cy / Math.max(1, ui.drawRect.h), 0, 1);

      if (!ui.interaction) {
        if (ui.addMode || e.shiftKey) {
          canvas.style.cursor = "crosshair";
          return;
        }
        const hd = hitTestHandle(cx, cy);
        if (hd) {
          canvas.style.cursor = hd.cursor;
          return;
        }
        canvas.style.cursor = hitTestBox(cx, cy) >= 0 ? "move" : "default";
        return;
      }

      if (ui.interaction.type === "draw") {
        const x0 = Math.min(ui.interaction.startX, nx);
        const y0 = Math.min(ui.interaction.startY, ny);
        const x1 = Math.max(ui.interaction.startX, nx);
        const y1 = Math.max(ui.interaction.startY, ny);
        ui.interaction.previewBox = { x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
        renderEditorCanvas();
        return;
      }

      if (ui.interaction.type === "move") {
        const b = ui.bubbles[ui.interaction.idx];
        if (!b) return;
        b.x = Number(clamp(nx - ui.interaction.offsetX, 0, Math.max(0, 1 - b.w)).toFixed(5));
        b.y = Number(clamp(ny - ui.interaction.offsetY, 0, Math.max(0, 1 - b.h)).toFixed(5));
        setDirty(true);
        renderEditorCanvas();
        renderPreviewCanvas();
        return;
      }

      if (ui.interaction.type === "resize") {
        const b = ui.bubbles[ui.interaction.idx];
        const orig = ui.interaction.orig;
        if (!b) return;
        let x0 = orig.x;
        let y0 = orig.y;
        let x1 = orig.x + orig.w;
        let y1 = orig.y + orig.h;
        if (ui.interaction.handle.includes("w")) x0 = nx;
        if (ui.interaction.handle.includes("e")) x1 = nx;
        if (ui.interaction.handle.includes("n")) y0 = ny;
        if (ui.interaction.handle.includes("s")) y1 = ny;
        const left = Math.min(x0, x1);
        const top = Math.min(y0, y1);
        const right = Math.max(x0, x1);
        const bottom = Math.max(y0, y1);
        const resized = normalizeBox(
          {
            ...b,
            x: left,
            y: top,
            w: Math.max(MIN_BOX_SIZE, right - left),
            h: Math.max(MIN_BOX_SIZE, bottom - top),
          },
          true
        );
        Object.assign(b, resized);
        setDirty(true);
        renderEditorCanvas();
        renderPreviewCanvas();
      }
    });

    const finishPointer = (e) => {
      if (!ui.interaction) return;
      const act = ui.interaction;
      ui.interaction = null;
      canvas.releasePointerCapture?.(e.pointerId);

      if (act.type === "draw" && act.previewBox) {
        const pb = act.previewBox;
        if (pb.w >= MIN_BOX_SIZE && pb.h >= MIN_BOX_SIZE) {
          ui.bubbles.push(
            normalizeBox(
              {
                x: pb.x,
                y: pb.y,
                w: pb.w,
                h: pb.h,
                kind: "manual",
                conf: 1.0,
              },
              true
            )
          );
          ui.selectedIdx = ui.bubbles.length - 1;
          setDirty(true);
          setAddMode(false);
        }
      }
      renderBubbleList();
      renderEditorCanvas();
      renderPreviewCanvas();
    };

    canvas.addEventListener("pointerup", finishPointer);
    canvas.addEventListener("pointercancel", finishPointer);
  }

  function stepPage(delta) {
    const suspectOnly = Boolean(document.getElementById("bubble-filter-suspect")?.checked);
    if (!suspectOnly) {
      loadEditorPage(ui.currentPage + delta);
      return;
    }
    for (let p = ui.currentPage + delta; p >= 1 && p <= ui.pageCount; p += delta) {
      if (isPageSuspect(p)) {
        loadEditorPage(p);
        return;
      }
    }
    notify(delta > 0 ? "Não há mais páginas suspeitas à frente." : "Não há mais páginas suspeitas antes.");
  }

  async function saveCurrentPage() {
    if (!ui.mode) return;
    const token = ui.sessionToken;
    const targetPage = ui.currentPage;
    const rev = ui.editRevision;
    const payload = {
      bubbles: ui.bubbles.map((b) => normalizeBox(b, false)),
      direction: ui.direction,
      edited: true,
    };
    const saveBtn = document.getElementById("btn-bubble-save");
    if (saveBtn) saveBtn.disabled = true;
    try {
      let url = "";
      if (ui.mode === "chapter") {
        url = `/api/bubbles/chapter/${encodeURIComponent(ui.chapterId)}/page/${targetPage}`;
      } else if (ui.mode === "export") {
        url = `/api/bubbles/cbz/page?export_id=${encodeURIComponent(ui.exportId)}&page=${targetPage}`;
      } else {
        url = `/api/bubbles/cbz/page?path=${encodeURIComponent(ui.cbzPath)}&page=${targetPage}`;
      }
      const res = await window.api(url, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (token !== ui.sessionToken) return;
      ui.pagesMap[String(targetPage)] = res.page_data || {
        w: ui.imageW,
        h: ui.imageH,
        edited: true,
        bubbles: payload.bubbles,
      };
      if (targetPage === ui.currentPage && rev === ui.editRevision) {
        setDirty(false);
      }
      updateSubtitle();
      notify(`Página ${targetPage} salva!`);
    } catch (err) {
      if (token === ui.sessionToken) {
        notify(err.message || "Falha ao salvar página.", "error");
      }
    } finally {
      if (saveBtn) saveBtn.disabled = false;
    }
  }

  async function redetectCurrentPage() {
    if (!ui.mode) return;
    const token = ui.sessionToken;
    const targetPage = ui.currentPage;
    const rev = ui.editRevision;
    const btn = document.getElementById("btn-bubble-redetect");
    if (btn) btn.disabled = true;
    try {
      const body = {
        page: targetPage,
        direction: ui.direction,
        confidence: getBubbleConfidencePref(),
        include_free_text: getFreeTextPref(),
      };
      if (ui.mode === "chapter") body.chapter_id = Number(ui.chapterId);
      else if (ui.mode === "export") body.export_id = Number(ui.exportId);
      else body.path = ui.cbzPath;

      const res = await window.api("/api/bubbles/detect-page", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (token !== ui.sessionToken || targetPage !== ui.currentPage || rev !== ui.editRevision) return;
      ui.bubbles = Array.isArray(res.bubbles) ? res.bubbles.map((b) => normalizeBox(b, false)) : [];
      ui.selectedIdx = ui.bubbles.length ? 0 : -1;
      setDirty(true);
      renderBubbleList();
      renderEditorCanvas();
      renderPreviewCanvas();
      notify(`IA detectou ${ui.bubbles.length} balão(ões) na página ${targetPage}.`);
    } catch (err) {
      if (token === ui.sessionToken) {
        notify(err.message || "Falha ao re-rodar IA.", "error");
      }
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function reorderCurrentPage() {
    if (!ui.bubbles.length) return;
    const token = ui.sessionToken;
    const targetPage = ui.currentPage;
    const rev = ui.editRevision;
    const targetDir = ui.direction;
    try {
      const res = await window.api("/api/bubbles/reorder", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          bubbles: ui.bubbles.map((b) => normalizeBox(b, false)),
          page_w: Math.max(1, Math.round(ui.imageW || 1000)),
          page_h: Math.max(1, Math.round(ui.imageH || 1400)),
          direction: targetDir,
        }),
      });
      if (token !== ui.sessionToken || targetPage !== ui.currentPage || rev !== ui.editRevision) return;
      ui.bubbles = Array.isArray(res.bubbles) ? res.bubbles.map((b) => normalizeBox(b, false)) : ui.bubbles;
      ui.selectedIdx = ui.bubbles.length ? 0 : -1;
      setDirty(true);
      renderBubbleList();
      renderEditorCanvas();
      renderPreviewCanvas();
      notify(`Balões reordenados em ${targetDir.toUpperCase()}.`);
    } catch (err) {
      if (token === ui.sessionToken) {
        notify(err.message || "Falha ao reordenar balões.", "error");
      }
    }
  }

  function requestClose() {
    if (!confirmDiscardIfDirty()) return;
    ui.sessionToken += 1;
    ui.imageLoadToken += 1;
    ui.editRevision += 1;
    setDirty(false);
    setAddMode(false);
    if (typeof window.closeModal === "function") {
      window.closeModal("modal-bubble-editor");
    } else {
      document.getElementById("modal-bubble-editor")?.classList.add("hidden");
    }
  }

  async function openSession(mode, targetIdOrPath, title) {
    const token = ++ui.sessionToken;
    ui.imageLoadToken += 1;
    ui.editRevision += 1;
    ui.mode = mode;
    ui.chapterId = mode === "chapter" ? targetIdOrPath : null;
    ui.exportId = mode === "export" ? targetIdOrPath : null;
    ui.cbzPath = mode === "cbz" ? targetIdOrPath : null;
    ui.title = title || "Editor de Balões";
    ui.pagesMap = {};
    ui.bubbles = [];
    ui.selectedIdx = -1;
    ui.image = null;
    setDirty(false);
    setAddMode(false);

    const titleEl = document.getElementById("bubble-editor-title");
    if (titleEl) titleEl.textContent = `Balões — ${ui.title}`;
    const filterEl = document.getElementById("bubble-filter-suspect");
    if (filterEl) filterEl.checked = false;

    if (typeof window.openModal === "function") {
      window.openModal("modal-bubble-editor");
    } else {
      document.getElementById("modal-bubble-editor")?.classList.remove("hidden");
    }

    try {
      const resp = await fetchCurrentMap();
      if (token !== ui.sessionToken) return;
      ui.pageCount = Math.max(1, Number(resp.page_count) || 1);
      ui.direction = resp.direction === "ltr" ? "ltr" : "rtl";
      ui.pagesMap = (resp.data && resp.data.pages) || {};
      const dirSel = document.getElementById("bubble-editor-direction");
      if (dirSel) dirSel.value = ui.direction;
      loadEditorPage(1, { force: true });
    } catch (err) {
      if (token !== ui.sessionToken) return;
      notify(err.message || "Falha ao carregar mapa de balões.", "error");
      requestClose();
    }
  }

  function openForChapter(chapterId, title) {
    return openSession("chapter", Number(chapterId), title);
  }

  function openForCbz(path, title) {
    return openSession("cbz", String(path), title);
  }

  function openForExport(exportId, title) {
    return openSession("export", Number(exportId), title);
  }

  function bindUiEvents() {
    const dlBtn = document.getElementById("btn-download-bubble-models");
    if (dlBtn) dlBtn.addEventListener("click", downloadModels);

    const instBtn = document.getElementById("btn-install-koreader-plugin");
    if (instBtn) instBtn.addEventListener("click", installKoreaderPlugin);

    const listBtn = document.getElementById("btn-list-bubbles-dir");
    if (listBtn) listBtn.addEventListener("click", refreshCbzFolderList);

    const scanBtn = document.getElementById("btn-scan-bubbles-dir");
    if (scanBtn) scanBtn.addEventListener("click", scanCbzFolder);

    const prevBtn = document.getElementById("btn-bubble-prev-page");
    if (prevBtn) prevBtn.addEventListener("click", () => stepPage(-1));

    const nextBtn = document.getElementById("btn-bubble-next-page");
    if (nextBtn) nextBtn.addEventListener("click", () => stepPage(1));

    const pageInput = document.getElementById("bubble-page-input");
    if (pageInput) {
      pageInput.addEventListener("change", (e) => loadEditorPage(Number(e.target.value) || 1));
    }

    const dirSel = document.getElementById("bubble-editor-direction");
    if (dirSel) {
      dirSel.addEventListener("change", (e) => {
        ui.direction = e.target.value === "ltr" ? "ltr" : "rtl";
        setDirty(true);
      });
    }

    const suspectFilter = document.getElementById("bubble-filter-suspect");
    if (suspectFilter) {
      suspectFilter.addEventListener("change", () => {
        if (suspectFilter.checked && !isPageSuspect(ui.currentPage)) {
          for (let p = 1; p <= ui.pageCount; p += 1) {
            if (isPageSuspect(p)) {
              loadEditorPage(p);
              return;
            }
          }
          notify("Nenhuma página suspeita encontrada.");
        }
      });
    }

    const redetectBtn = document.getElementById("btn-bubble-redetect");
    if (redetectBtn) redetectBtn.addEventListener("click", redetectCurrentPage);

    const reorderBtn = document.getElementById("btn-bubble-reorder");
    if (reorderBtn) reorderBtn.addEventListener("click", reorderCurrentPage);

    const addBtn = document.getElementById("btn-bubble-add");
    if (addBtn) addBtn.addEventListener("click", () => setAddMode(!ui.addMode));

    const saveBtn = document.getElementById("btn-bubble-save");
    if (saveBtn) saveBtn.addEventListener("click", saveCurrentPage);

    const closeBtn = document.getElementById("btn-bubble-close");
    if (closeBtn) closeBtn.addEventListener("click", requestClose);

    const modal = document.getElementById("modal-bubble-editor");
    if (modal) {
      // Capture phase so backdrop clicks respect unsaved-change confirmation before app.js closes it.
      modal.addEventListener(
        "click",
        (e) => {
          if (e.target === modal) {
            e.stopPropagation();
            requestClose();
          }
        },
        true
      );
    }

    bindCanvasInteractions();

    document.addEventListener("keydown", (e) => {
      const modalEl = document.getElementById("modal-bubble-editor");
      if (!modalEl || modalEl.classList.contains("hidden")) return;

      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        saveCurrentPage();
        return;
      }

      const tag = (e.target && e.target.tagName ? e.target.tagName : "").toLowerCase();
      if (tag === "input" || tag === "select" || tag === "textarea") return;

      if (e.key === "Escape") {
        e.preventDefault();
        if (ui.addMode) setAddMode(false);
        else requestClose();
        return;
      }
      if ((e.key === "Delete" || e.key === "Backspace") && ui.selectedIdx >= 0) {
        e.preventDefault();
        deleteBubbleAt(ui.selectedIdx);
        return;
      }
      if (e.key === "ArrowLeft") {
        e.preventDefault();
        stepPage(-1);
        return;
      }
      if (e.key === "ArrowRight") {
        e.preventDefault();
        stepPage(1);
      }
    });

    window.addEventListener("resize", () => {
      const modalEl = document.getElementById("modal-bubble-editor");
      if (modalEl && !modalEl.classList.contains("hidden")) {
        renderEditorCanvas();
        renderPreviewCanvas();
      }
    });
  }

  function init() {
    if (!ui.initialized) {
      ui.initialized = true;
      bindUiEvents();
    }
    refreshStatus();
  }

  window.KomaBubblesUI = {
    init,
    refreshStatus,
    openForChapter,
    openForCbz,
    openForExport,
    refreshCbzFolderList,
  };
})();
