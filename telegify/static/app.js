(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
  const csrfToken = $('meta[name="csrf-token"]')?.content || "";

  const ACTION_LABELS = {
    starting: "Запуск",
    updated: "Описание обновлено",
    cleared: "Описание очищено",
    no_change: "Без изменений",
    paused: "Синхронизация на паузе",
    idle_kept: "Простой: описание сохранено",
    spotify_not_connected: "Spotify не подключён",
    telegram_not_connected: "Telegram не подключён",
    error: "Ошибка",
  };

  // Toasts -----------------------------------------------------------------
  function showToast(message, level = "ok") {
    let container = $("[data-toasts]");
    if (!container) {
      container = document.createElement("div");
      container.className = "toasts";
      container.dataset.toasts = "";
      container.setAttribute("aria-live", "polite");
      document.body.append(container);
    }
    const toast = document.createElement("div");
    toast.className = `toast toast--${level}`;
    toast.setAttribute("role", "status");
    const text = document.createElement("span");
    text.className = "toast-text";
    text.textContent = message;
    const close = document.createElement("button");
    close.type = "button";
    close.className = "toast-close";
    close.setAttribute("aria-label", "Закрыть");
    close.textContent = "×";
    close.addEventListener("click", () => dismissToast(toast));
    toast.append(text, close);
    container.append(toast);
    window.setTimeout(() => dismissToast(toast), 6000);
  }

  function dismissToast(toast) {
    if (!toast || toast.classList.contains("is-hiding")) return;
    toast.classList.add("is-hiding");
    window.setTimeout(() => toast.remove(), 220);
  }

  $$("[data-dismiss]").forEach((button) => {
    button.addEventListener("click", () => dismissToast(button.closest(".toast")));
  });
  $$(".toast").forEach((toast) => {
    window.setTimeout(() => dismissToast(toast), 6000);
  });

  // Password reveal --------------------------------------------------------
  $$("[data-toggle-password]").forEach((button) => {
    button.addEventListener("click", () => {
      const input = button.closest(".input-with-action")?.querySelector("input");
      if (!input) return;
      const show = input.type === "password";
      input.type = show ? "text" : "password";
      button.setAttribute("aria-label", show ? "Скрыть пароль" : "Показать пароль");
    });
  });

  // Copy buttons -----------------------------------------------------------
  async function copyText(value) {
    try {
      await navigator.clipboard.writeText(value);
      return true;
    } catch (_) {
      const area = document.createElement("textarea");
      area.value = value;
      area.setAttribute("readonly", "");
      area.className = "clipboard-helper";
      document.body.append(area);
      area.select();
      let ok = false;
      try {
        ok = document.execCommand("copy");
      } catch (_error) {
        ok = false;
      }
      area.remove();
      return ok;
    }
  }

  $$("[data-copy]").forEach((button) => {
    button.addEventListener("click", async () => {
      const value = button.dataset.copy || "";
      const ok = await copyText(value);
      showToast(ok ? "Скопировано в буфер обмена." : "Не удалось скопировать.", ok ? "ok" : "error");
    });
  });

  // Confirmations and loading ---------------------------------------------
  $$("form[data-confirm]").forEach((form) => {
    form.addEventListener("submit", (event) => {
      if (!window.confirm(form.dataset.confirm || "Продолжить?")) {
        event.preventDefault();
      }
    });
  });

  $$("form[data-loading-form]").forEach((form) => {
    form.addEventListener("submit", (event) => {
      if (event.defaultPrevented) return;
      const button = form.querySelector('button[type="submit"]');
      if (!button) return;
      window.setTimeout(() => {
        button.disabled = true;
        button.classList.add("is-loading");
      }, 0);
      window.setTimeout(() => {
        button.disabled = false;
        button.classList.remove("is-loading");
      }, 15000);
    });
  });

  // Range output -----------------------------------------------------------
  $$("input[type='range'][data-range-output]").forEach((input) => {
    const output = $(input.dataset.rangeOutput);
    const sync = () => {
      if (output) output.textContent = `${input.value} сек`;
    };
    input.addEventListener("input", sync);
    sync();
  });

  // Idle mode --------------------------------------------------------------
  const idleMode = $("[data-idle-mode]");
  const idleInput = $("[data-idle-input]");
  function syncIdleMode() {
    if (!idleMode || !idleInput) return;
    const active = idleMode.value === "text";
    idleInput.readOnly = !active;
    idleInput.classList.toggle("is-inactive", !active);
  }
  if (idleMode) {
    idleMode.addEventListener("change", syncIdleMode);
    syncIdleMode();
  }

  // Placeholder chips ------------------------------------------------------
  $$("[data-insert-placeholder]").forEach((button) => {
    button.addEventListener("click", () => {
      const target = $(button.dataset.target || "");
      if (!target) return;
      const token = button.dataset.insertPlaceholder || "";
      const start = target.selectionStart ?? target.value.length;
      const end = target.selectionEnd ?? start;
      target.setRangeText(token, start, end, "end");
      target.focus();
      target.dispatchEvent(new Event("input", { bubbles: true }));
    });
  });

  // Relative dates ---------------------------------------------------------
  function relativeTime(value) {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return null;
    const seconds = Math.round((Date.now() - date.getTime()) / 1000);
    if (seconds < 0) return "сейчас";
    if (seconds < 15) return "только что";
    if (seconds < 60) return `${seconds} сек назад`;
    const minutes = Math.floor(seconds / 60);
    if (minutes < 60) return `${minutes} мин назад`;
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return `${hours} ч назад`;
    const days = Math.floor(hours / 24);
    if (days < 7) return `${days} дн назад`;
    return date.toLocaleDateString("ru-RU", { day: "numeric", month: "short" });
  }

  function renderRelativeTimes() {
    $$("time[data-relative]").forEach((node) => {
      const raw = node.getAttribute("datetime");
      if (!raw) return;
      const label = relativeTime(raw);
      if (label) node.textContent = label;
    });
  }

  renderRelativeTimes();
  window.setInterval(renderRelativeTimes, 30000);

  // Live preview -----------------------------------------------------------
  const previewNode = $("#template-preview");
  const previewCount = $("#preview-count");
  const previewMax = $("#preview-max");
  const previewError = $("#preview-error");
  const previewInputs = $$("[data-preview-input]");
  let previewTimer = null;
  let previewController = null;

  function collectPreviewPayload() {
    const check = $('input[name="bio_append_url"]');
    return {
      bio_template: $("#bio_template")?.value || "",
      bio_paused_template: $("#bio_paused_template")?.value || "",
      bio_idle_template: $("#bio_idle_template")?.value || "",
      bio_idle_mode: $("#bio_idle_mode")?.value || "text",
      bio_append_url: Boolean(check?.checked),
      bio_max_length: $("#bio_max_length")?.value || "70",
      csrf_token: csrfToken,
    };
  }

  async function refreshPreview() {
    if (!previewNode) return;
    if (previewController) previewController.abort();
    previewController = new AbortController();
    try {
      const response = await fetch("/api/preview", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": csrfToken,
        },
        body: JSON.stringify(collectPreviewPayload()),
        signal: previewController.signal,
      });
      if (response.status === 401) {
        window.location.href = "/login";
        return;
      }
      const data = await response.json();
      if (previewError) {
        previewError.hidden = Boolean(data.ok);
        previewError.textContent = data.ok ? "" : data.error || "Не удалось построить предпросмотр.";
      }
      if (data.ok) {
        previewNode.textContent = data.text || "—";
        if (previewCount) previewCount.textContent = String(data.length);
        if (previewMax) previewMax.textContent = String(data.max_length);
      }
    } catch (error) {
      if (error?.name !== "AbortError") {
        // Keep the last good preview; the server will validate on save.
      }
    }
  }

  function schedulePreview() {
    window.clearTimeout(previewTimer);
    previewTimer = window.setTimeout(refreshPreview, 220);
  }

  previewInputs.forEach((input) => {
    input.addEventListener("input", schedulePreview);
    input.addEventListener("change", schedulePreview);
  });
  idleMode?.addEventListener("change", schedulePreview);

  // Status polling ---------------------------------------------------------
  const status = {
    track: null,
    baseProgress: 0,
    receivedAt: 0,
    serverOffset: 0,
    enabled: true,
  };

  function setHidden(node, hidden) {
    if (node) node.hidden = hidden;
  }

  function formatDuration(milliseconds) {
    const total = Math.max(0, Math.floor((milliseconds || 0) / 1000));
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const seconds = total % 60;
    if (hours) {
      return `${hours}:${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
    }
    return `${minutes}:${String(seconds).padStart(2, "0")}`;
  }

  function updateProgress() {
    const track = status.track;
    const progress = $("#now-progress");
    if (!track || !progress) return;
    let value = status.baseProgress;
    if (track.is_playing) {
      value += Math.max(0, Date.now() - status.receivedAt);
    }
    value = Math.max(0, Math.min(value, track.duration_ms || 0));
    progress.max = Math.max(1, track.duration_ms || 1);
    progress.value = value;
    const elapsed = $("#now-elapsed");
    const duration = $("#now-duration");
    if (elapsed) elapsed.textContent = formatDuration(value);
    if (duration) duration.textContent = formatDuration(track.duration_ms);
  }

  function applyTrack(track, serverTime) {
    const empty = $("#now-empty");
    const content = $("#now-content");
    setHidden(empty, Boolean(track));
    setHidden(content, !track);
    if (!track) {
      status.track = null;
      $("#now-equalizer")?.classList.add("is-paused");
      return;
    }

    const trackChanged =
      !status.track ||
      status.track.id !== track.id ||
      status.track.fetched_at !== track.fetched_at ||
      status.track.is_playing !== track.is_playing;

    status.track = track;
    if (trackChanged) {
      const reference = Date.parse(serverTime || track.fetched_at);
      const fetched = Date.parse(track.fetched_at);
      const sinceFetch = Number.isNaN(reference) || Number.isNaN(fetched) ? 0 : reference - fetched;
      status.baseProgress = Math.max(0, track.progress_ms + sinceFetch);
      status.receivedAt = Date.now();
    }

    const title = $("#now-title");
    const artists = $("#now-artists");
    const album = $("#now-album");
    const kind = $("#now-kind");
    const link = $("#now-link");
    if (title) title.textContent = track.title || "—";
    if (artists) artists.textContent = track.artists || "";
    if (album) album.textContent = track.album || "";
    if (kind) kind.textContent = track.is_episode ? "подкаст" : "трек";

    const cover = $("#now-cover");
    const fallback = $("#now-cover-fallback");
    if (cover && fallback) {
      if (track.image_url && failedCoverUrl !== track.image_url) {
        if (cover.getAttribute("src") !== track.image_url) cover.src = track.image_url;
        setHidden(cover, false);
        setHidden(fallback, true);
      } else {
        setHidden(cover, true);
        setHidden(fallback, false);
      }
    }

    if (link) {
      if (track.url) {
        link.href = track.url;
        setHidden(link, false);
      } else {
        setHidden(link, true);
      }
    }

    const equalizer = $("#now-equalizer");
    if (equalizer) equalizer.classList.toggle("is-paused", !track.is_playing);
    const liveDot = $("#live-dot");
    if (liveDot) liveDot.classList.toggle("is-paused", !track.is_playing);
    updateProgress();
  }

  function updateTopStatus(worker, spotifyConnected, telegramConnected) {
    const hasError = Boolean(worker.last_error);
    const ready = Boolean(spotifyConnected && telegramConnected);
    const on = Boolean(worker.enabled);
    const topStatus = $("#top-status");
    if (topStatus) {
      topStatus.classList.toggle("is-error", hasError);
      topStatus.classList.toggle("is-idle", !hasError && !ready);
      topStatus.classList.toggle("is-on", !hasError && ready && on);
      topStatus.classList.toggle("is-off", !hasError && ready && !on);
    }
    const topText = $("#top-status-text");
    if (topText) {
      topText.textContent = hasError
        ? "Ошибка"
        : !ready
          ? "Не настроено"
          : on
            ? "Синхронизация"
            : "Пауза";
    }
  }

  function applyWorker(worker, spotifyConnected, telegramConnected) {
    updateTopStatus(worker, spotifyConnected, telegramConnected);

    const errorBox = $("#sync-error");
    const errorText = $("#sync-error-text");
    setHidden(errorBox, !hasError);
    if (hasError && errorText) errorText.textContent = worker.last_error;

    const bio = $("#live-bio");
    if (bio) {
      if (worker.last_bio === null || worker.last_bio === undefined) {
        bio.textContent = "Описание ещё не обновлялось";
      } else if (worker.last_bio === "") {
        bio.textContent = "Описание очищено";
      } else {
        bio.textContent = worker.last_bio;
      }
    }
    const liveCount = $("#live-bio-count");
    if (liveCount) {
      const value = worker.last_bio || "";
      liveCount.textContent = String(value.length);
    }

    const total = $("#updates-total");
    if (total) total.textContent = String(worker.updates_total ?? 0);
    const action = $("#action-label");
    if (action) action.textContent = ACTION_LABELS[worker.last_action] || worker.last_action || "—";

    const success = $("#last-success");
    if (success) {
      if (worker.last_success_at) {
        success.setAttribute("datetime", worker.last_success_at);
        success.textContent = relativeTime(worker.last_success_at) || "только что";
      } else {
        success.removeAttribute("datetime");
        success.textContent = "ещё не было";
      }
    }

    const toggleButton = $('form[action="/sync/toggle"] button');
    if (toggleButton) {
      toggleButton.textContent = on ? "Поставить на паузу" : "Включить синхронизацию";
    }

    status.enabled = on;
    applyTrack(worker.last_track, worker.server_time);
  }

  let fetching = false;
  async function refreshStatus() {
    if (fetching || document.hidden) return;
    fetching = true;
    try {
      const response = await fetch("/api/status", {
        headers: { Accept: "application/json" },
        cache: "no-store",
      });
      if (response.status === 401) {
        window.location.href = "/login";
        return;
      }
      if (!response.ok) return;
      const data = await response.json();
      if (data.worker) {
        applyWorker(data.worker, data.spotify?.connected, data.telegram?.connected);
      }
    } catch (_) {
      // transient network error; next poll will retry
    } finally {
      fetching = false;
    }
  }

  // Cover fallback ---------------------------------------------------------
  const coverImage = $("#now-cover");
  const coverFallback = $("#now-cover-fallback");
  let failedCoverUrl = null;
  coverImage?.addEventListener("error", () => {
    failedCoverUrl = coverImage.getAttribute("src");
    coverImage.hidden = true;
    if (coverFallback) coverFallback.hidden = false;
  });
  if (coverImage && !coverImage.hidden && coverImage.complete && coverImage.naturalWidth === 0) {
    coverImage.hidden = true;
    if (coverFallback) coverFallback.hidden = false;
  }

  // Timers -----------------------------------------------------------------
  if ($("#now-progress")) {
    window.setInterval(updateProgress, 1000);
  }
  if ($("[data-relative]") || $("#now-title")) {
    refreshStatus();
    window.setInterval(refreshStatus, 5000);
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) {
        refreshStatus();
        renderRelativeTimes();
      }
    });
  }
})();
