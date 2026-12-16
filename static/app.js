const state = {
  currentVideo: null,
  activeEventSource: null,
  isDownloading: false,
  history: [],
  accessKeyRequired: false,
  suggestTimer: null,
  searchTimer: null,
  suggestController: null,
  searchController: null,
  lastSearchedQuery: "",
  activeSuggestIndex: -1,
  suggestions: [],
};

const els = {
  serverPills: document.getElementById("serverPills"),
  accessKeyBox: document.getElementById("accessKeyBox"),
  accessKeyInput: document.getElementById("accessKeyInput"),
  searchForm: document.getElementById("searchForm"),
  urlInput: document.getElementById("urlInput"),
  clearInputBtn: document.getElementById("clearInputBtn"),
  pasteBtn: document.getElementById("pasteBtn"),
  analyzeBtn: document.getElementById("analyzeBtn"),
  analyzeSpinner: document.getElementById("analyzeSpinner"),
  suggestList: document.getElementById("suggestList"),
  liveHint: document.getElementById("liveHint"),
  errorBanner: document.getElementById("errorBanner"),
  resultSection: document.getElementById("resultSection"),
  videoThumb: document.getElementById("videoThumb"),
  videoDuration: document.getElementById("videoDuration"),
  videoTitle: document.getElementById("videoTitle"),
  videoChannel: document.getElementById("videoChannel"),
  videoViews: document.getElementById("videoViews"),
  audioPanel: document.getElementById("audioPanel"),
  videoPanel: document.getElementById("videoPanel"),
  searchResultsSection: document.getElementById("searchResultsSection"),
  searchResultsTitle: document.getElementById("searchResultsTitle"),
  searchStatusBadge: document.getElementById("searchStatusBadge"),
  searchResultsList: document.getElementById("searchResultsList"),
  progressBox: document.getElementById("progressBox"),
  progressMessage: document.getElementById("progressMessage"),
  progressMeta: document.getElementById("progressMeta"),
  progressFill: document.getElementById("progressFill"),
  downloadReadyBox: document.getElementById("downloadReadyBox"),
  readyFilename: document.getElementById("readyFilename"),
  readySize: document.getElementById("readySize"),
  directDownloadBtn: document.getElementById("directDownloadBtn"),
  historySection: document.getElementById("historySection"),
  historyList: document.getElementById("historyList"),
  clearHistoryBtn: document.getElementById("clearHistoryBtn"),
};

function getAccessKey() {
  return (els.accessKeyInput.value || localStorage.getItem("cleantube_key") || "").trim();
}

function apiHeaders(isJson = true) {
  const headers = {};
  if (isJson) headers["Content-Type"] = "application/json";
  const key = getAccessKey();
  if (key) headers["X-Access-Key"] = key;
  return headers;
}

function withKeyQuery(url) {
  const key = getAccessKey();
  if (!key) return url;
  const sep = url.includes("?") ? "&" : "?";
  return `${url}${sep}key=${encodeURIComponent(key)}`;
}

function isYoutubeUrl(text) {
  const val = (text || "").trim();
  if (!val || /\s/.test(val)) return false;
  return /^(https?:\/\/)?(www\.|m\.|music\.)?(youtube\.com|youtu\.be)\//i.test(val);
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatBytes(bytes) {
  if (!bytes || bytes <= 0) return "";
  const units = ["B", "KB", "MB", "GB"];
  let i = 0;
  let val = bytes;
  while (val >= 1024 && i < units.length - 1) {
    val /= 1024;
    i++;
  }
  return `~${val.toFixed(i >= 2 ? 1 : 0)} ${units[i]}`;
}

function formatViews(views) {
  if (!views) return "";
  return `${Number(views).toLocaleString("vi-VN")} lượt xem`;
}

function showError(msg) {
  if (!msg) {
    els.errorBanner.classList.add("hidden");
    els.errorBanner.textContent = "";
    return;
  }
  els.errorBanner.textContent = msg;
  els.errorBanner.classList.remove("hidden");
}

function showLiveHint(msg) {
  if (!msg) {
    els.liveHint.classList.add("hidden");
    els.liveHint.textContent = "";
    return;
  }
  els.liveHint.textContent = msg;
  els.liveHint.classList.remove("hidden");
}

function hideSuggestions() {
  els.suggestList.classList.add("hidden");
  els.suggestList.innerHTML = "";
  state.suggestions = [];
  state.activeSuggestIndex = -1;
}

async function checkHealth() {
  try {
    const res = await fetch("/api/health");
    const data = await res.json();
    const pills = [];
    pills.push(`<span class="pill ok">yt-dlp ${data.yt_dlp_version}</span>`);
    pills.push(
      data.ffmpeg_available
        ? `<span class="pill ok">FFmpeg OK</span>`
        : `<span class="pill warn">Thiếu FFmpeg</span>`
    );
    if (data.cookies_configured) pills.push(`<span class="pill ok">Cookies ON</span>`);
    if (data.proxy_configured) pills.push(`<span class="pill ok">Proxy ON</span>`);
    els.serverPills.innerHTML = pills.join("");

    state.accessKeyRequired = Boolean(data.access_key_required);
    if (state.accessKeyRequired) {
      els.accessKeyBox.classList.remove("hidden");
      els.accessKeyInput.value = localStorage.getItem("cleantube_key") || "";
    }
  } catch {
    els.serverPills.innerHTML = `<span class="pill warn">Mất kết nối</span>`;
  }
}

els.accessKeyInput.addEventListener("input", () => {
  localStorage.setItem("cleantube_key", els.accessKeyInput.value.trim());
});

// Live typing handler: suggestions (160ms) + live video results (550ms)
els.urlInput.addEventListener("input", () => {
  const val = els.urlInput.value.trim();
  els.clearInputBtn.classList.toggle("hidden", !val);
  showError("");

  clearTimeout(state.suggestTimer);
  clearTimeout(state.searchTimer);

  if (!val) {
    hideSuggestions();
    showLiveHint("");
    els.analyzeBtn.querySelector(".btn-label").textContent = "Tìm";
    return;
  }

  if (isYoutubeUrl(val)) {
    hideSuggestions();
    els.analyzeBtn.querySelector(".btn-label").textContent = "Phân tích";
    // Auto-analyze immediately when user pastes a YouTube link on mobile/desktop
    state.searchTimer = setTimeout(() => {
      analyzeUrl(val, { scrollToResult: true });
    }, 150);
    return;
  }

  els.analyzeBtn.querySelector(".btn-label").textContent = "Tìm";

  if (val.length < 2) {
    hideSuggestions();
    return;
  }

  // 1. Fast keyword autocomplete while typing
  state.suggestTimer = setTimeout(() => {
    fetchSuggestions(val);
  }, 160);

  // 2. Real-time YouTube video search (ultra-fast via Innertube API)
  state.searchTimer = setTimeout(() => {
    performSearch(val, { isLive: true });
  }, 400);
});

// Keyboard navigation for suggestions
els.urlInput.addEventListener("keydown", (e) => {
  if (els.suggestList.classList.contains("hidden") || state.suggestions.length === 0) return;
  if (e.key === "ArrowDown") {
    e.preventDefault();
    state.activeSuggestIndex = (state.activeSuggestIndex + 1) % state.suggestions.length;
    highlightSuggestion();
  } else if (e.key === "ArrowUp") {
    e.preventDefault();
    state.activeSuggestIndex =
      (state.activeSuggestIndex - 1 + state.suggestions.length) % state.suggestions.length;
    highlightSuggestion();
  } else if (e.key === "Escape") {
    hideSuggestions();
  } else if (e.key === "Enter" && state.activeSuggestIndex >= 0) {
    e.preventDefault();
    const chosen = state.suggestions[state.activeSuggestIndex];
    els.urlInput.value = chosen;
    hideSuggestions();
    performSearch(chosen, { isLive: false });
  }
});

function highlightSuggestion() {
  els.suggestList.querySelectorAll(".suggest-item").forEach((el, idx) => {
    el.classList.toggle("active", idx === state.activeSuggestIndex);
  });
}

document.addEventListener("click", (e) => {
  if (!e.target.closest(".search-wrapper")) {
    hideSuggestions();
  }
});

els.clearInputBtn.addEventListener("click", () => {
  els.urlInput.value = "";
  els.clearInputBtn.classList.add("hidden");
  hideSuggestions();
  showLiveHint("");
  showError("");
  els.urlInput.focus();
});

els.pasteBtn.addEventListener("click", async () => {
  try {
    const text = (await navigator.clipboard.readText()).trim();
    if (text) {
      els.urlInput.value = text;
      els.clearInputBtn.classList.remove("hidden");
      if (isYoutubeUrl(text)) {
        hideSuggestions();
        analyzeUrl(text);
      } else {
        performSearch(text, { isLive: false });
      }
    }
  } catch {
    els.urlInput.focus();
  }
});

async function fetchSuggestions(query) {
  if (state.suggestController) state.suggestController.abort();
  state.suggestController = new AbortController();

  try {
    const res = await fetch(
      `/api/suggest?q=${encodeURIComponent(query)}&limit=7`,
      { headers: apiHeaders(false), signal: state.suggestController.signal }
    );
    if (!res.ok) return;
    const data = await res.json();
    if (els.urlInput.value.trim() !== query) return;

    const list = data.suggestions || [];
    state.suggestions = list;
    state.activeSuggestIndex = -1;

    if (list.length === 0) {
      hideSuggestions();
      return;
    }

    els.suggestList.innerHTML = list
      .map(
        (item, idx) => `
        <li class="suggest-item" role="option" data-idx="${idx}">
          <span class="suggest-icon">🔍</span>
          <span>${escapeHtml(item)}</span>
        </li>
      `
      )
      .join("");
    els.suggestList.classList.remove("hidden");

    els.suggestList.querySelectorAll(".suggest-item").forEach((li) => {
      li.addEventListener("click", () => {
        const chosen = state.suggestions[Number(li.dataset.idx)];
        els.urlInput.value = chosen;
        els.clearInputBtn.classList.remove("hidden");
        hideSuggestions();
        clearTimeout(state.searchTimer);
        performSearch(chosen, { isLive: false });
      });
    });
  } catch (err) {
    if (err.name !== "AbortError") hideSuggestions();
  }
}

async function performSearch(query, { isLive = false } = {}) {
  const q = (query || "").trim();
  if (!q) return;
  if (isLive && q === state.lastSearchedQuery) return;

  if (state.searchController) state.searchController.abort();
  state.searchController = new AbortController();
  state.lastSearchedQuery = q;

  els.searchResultsSection.classList.remove("hidden");
  els.searchResultsTitle.textContent = `Kết quả cho "${q}"`;
  els.searchStatusBadge.textContent = "Đang tìm...";
  els.searchStatusBadge.classList.remove("hidden");
  showLiveHint("");

  if (!isLive) {
    setAnalyzeLoading(true, "Đang tìm...");
  }

  try {
    const res = await fetch(
      `/api/search?q=${encodeURIComponent(q)}&limit=6`,
      { headers: apiHeaders(false), signal: state.searchController.signal }
    );
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "Không thể tìm kiếm lúc này.");
    }
    renderSearchResults(data.results || [], q);
    if (!isLive) {
      els.searchResultsSection.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  } catch (err) {
    if (err.name !== "AbortError") {
      showError(err.message || "Lỗi khi tìm kiếm YouTube.");
    }
  } finally {
    els.searchStatusBadge.classList.add("hidden");
    if (!isLive) {
      setAnalyzeLoading(false, "Tìm");
    }
  }
}

function renderSearchResults(results, query) {
  els.searchResultsTitle.textContent = `Kết quả cho "${query}" (${results.length})`;
  if (results.length === 0) {
    els.searchResultsList.innerHTML = `<div style="color:var(--muted);padding:12px 4px;">Không tìm thấy video phù hợp.</div>`;
    return;
  }

  els.searchResultsList.innerHTML = results
    .map(
      (item) => `
      <article class="search-item">
        <div class="search-thumb" data-url="${escapeHtml(item.webpage_url)}">
          <img src="${escapeHtml(item.thumbnail)}" alt="" loading="lazy" />
          ${item.duration_string ? `<span class="duration-badge">${escapeHtml(item.duration_string)}</span>` : ""}
        </div>
        <div class="search-info">
          <div class="search-title" data-url="${escapeHtml(item.webpage_url)}">${escapeHtml(item.title)}</div>
          <div class="search-meta">
            ${escapeHtml(item.uploader)}${item.view_count ? " • " + formatViews(item.view_count) : ""}
          </div>
          <div class="search-actions">
            <button type="button" class="btn-quick-mp3" data-url="${escapeHtml(item.webpage_url)}" data-mode="m4a">
              ⚡ Tải nhanh (M4A)
            </button>
            <button type="button" class="btn-quick-mp3" data-url="${escapeHtml(item.webpage_url)}" data-mode="mp3">
              MP3
            </button>
            <button type="button" class="btn-more-fmt" data-url="${escapeHtml(item.webpage_url)}">
              Khác
            </button>
          </div>
        </div>
      </article>
    `
    )
    .join("");

  els.searchResultsList.querySelectorAll(".search-thumb, .search-title, .btn-more-fmt").forEach((el) => {
    el.addEventListener("click", () => {
      const targetUrl = el.dataset.url;
      if (targetUrl) {
        hideSuggestions();
        analyzeUrl(targetUrl, { scrollToResult: true });
      }
    });
  });

  els.searchResultsList.querySelectorAll(".btn-quick-mp3").forEach((btn) => {
    btn.addEventListener("click", () => {
      const targetUrl = btn.dataset.url;
      const mode = btn.dataset.mode || "mp3";
      if (targetUrl) {
        hideSuggestions();
        startDownload({ url: targetUrl, mode, bitrate: "192", height: 720 });
      }
    });
  });
}

document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    const tab = btn.dataset.tab;
    els.audioPanel.classList.toggle("hidden", tab !== "audio");
    els.videoPanel.classList.toggle("hidden", tab !== "video");
  });
});

function setAnalyzeLoading(loading, label) {
  els.analyzeBtn.disabled = loading;
  els.analyzeSpinner.classList.toggle("hidden", !loading);
  els.analyzeBtn.querySelector(".btn-label").textContent = label;
}

function renderVideoResult(data) {
  state.currentVideo = data;
  els.videoThumb.src = data.thumbnail || "";
  els.videoDuration.textContent = data.duration_string || "";
  els.videoDuration.classList.toggle("hidden", !data.duration_string);
  els.videoTitle.textContent = data.title || "YouTube Video";
  els.videoChannel.textContent = data.uploader || "YouTube";
  els.videoViews.textContent = formatViews(data.view_count);

  els.audioPanel.innerHTML = data.audio_options
    .map(
      (opt) => `
      <div class="format-item">
        <div>
          <div class="format-title">${escapeHtml(opt.label)}</div>
          <div class="format-sub">${escapeHtml(opt.badge)}${opt.estimated_size ? " • " + formatBytes(opt.estimated_size) : ""}</div>
        </div>
        <button type="button" class="btn-dl" data-mode="${opt.mode}" data-bitrate="${opt.bitrate}">
          Tải ngay
        </button>
      </div>
    `
    )
    .join("");

  els.videoPanel.innerHTML = data.video_options
    .map(
      (opt) => `
      <div class="format-item">
        <div>
          <div class="format-title">${escapeHtml(opt.label)}</div>
          <div class="format-sub">MP4${opt.estimated_size ? " • " + formatBytes(opt.estimated_size) : ""}</div>
        </div>
        <button type="button" class="btn-dl" data-mode="mp4" data-height="${opt.height}">
          Tải ngay
        </button>
      </div>
    `
    )
    .join("");

  document.querySelectorAll(".btn-dl").forEach((btn) => {
    btn.addEventListener("click", () => {
      startDownload({
        url: data.webpage_url,
        mode: btn.dataset.mode,
        bitrate: btn.dataset.bitrate || "320",
        height: Number(btn.dataset.height || 720),
      });
    });
  });

  els.resultSection.classList.remove("hidden");
}

function setDownloadButtonsDisabled(disabled) {
  state.isDownloading = disabled;
  document.querySelectorAll(".btn-dl, .btn-quick-mp3").forEach((b) => {
    b.disabled = disabled;
  });
}

async function analyzeUrl(url, { scrollToResult = false } = {}) {
  showError("");
  showLiveHint("");
  setAnalyzeLoading(true, "Đang phân tích...");

  try {
    const res = await fetch("/api/info", {
      method: "POST",
      headers: apiHeaders(true),
      body: JSON.stringify({ url }),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || "Không thể phân tích đường dẫn này.");
    }
    renderVideoResult(data);
    if (scrollToResult) {
      els.resultSection.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  } catch (err) {
    showError(err.message || "Có lỗi xảy ra khi phân tích video.");
  } finally {
    setAnalyzeLoading(false, isYoutubeUrl(els.urlInput.value) ? "Phân tích" : "Tìm");
  }
}

els.searchForm.addEventListener("submit", (e) => {
  e.preventDefault();
  const val = els.urlInput.value.trim();
  if (!val) return;
  hideSuggestions();
  clearTimeout(state.suggestTimer);
  clearTimeout(state.searchTimer);

  if (isYoutubeUrl(val)) {
    analyzeUrl(val, { scrollToResult: true });
  } else {
    performSearch(val, { isLive: false });
  }
});

async function startDownload(payload) {
  if (state.activeEventSource) {
    state.activeEventSource.close();
    state.activeEventSource = null;
  }

  showError("");
  setDownloadButtonsDisabled(true);
  els.progressBox.classList.remove("hidden");
  els.downloadReadyBox.classList.add("hidden");
  els.progressFill.style.width = "4%";
  els.progressMessage.textContent = "Đang gửi yêu cầu tải tới server...";
  els.progressMeta.textContent = "0%";
  els.progressBox.scrollIntoView({ behavior: "smooth", block: "nearest" });

  try {
    const res = await fetch("/api/download", {
      method: "POST",
      headers: apiHeaders(true),
      body: JSON.stringify(payload),
    });
    const job = await res.json();
    if (!res.ok) {
      throw new Error(job.detail || "Không thể tạo tác vụ tải.");
    }
    subscribeJobEvents(job.job_id);
  } catch (err) {
    setDownloadButtonsDisabled(false);
    showError(err.message || "Lỗi khi bắt đầu tải.");
    els.progressBox.classList.add("hidden");
  }
}

function subscribeJobEvents(jobId) {
  const es = new EventSource(withKeyQuery(`/api/jobs/${jobId}/events`));
  state.activeEventSource = es;

  es.onmessage = (event) => {
    const job = JSON.parse(event.data);
    els.progressFill.style.width = `${Math.max(4, job.progress || 0)}%`;
    els.progressMessage.textContent = job.message || "Đang xử lý...";

    const metaParts = [`${Math.round(job.progress || 0)}%`];
    if (job.speed) metaParts.push(job.speed);
    if (job.eta) metaParts.push(`ETA ${job.eta}`);
    els.progressMeta.textContent = metaParts.join(" • ");

    if (job.status === "ready") {
      es.close();
      state.activeEventSource = null;
      setDownloadButtonsDisabled(false);

      const fileUrl = withKeyQuery(job.download_url);
      els.readyFilename.textContent = job.download_filename;
      els.readySize.textContent = formatBytes(job.file_size).replace("~", "");
      els.directDownloadBtn.href = fileUrl;
      els.directDownloadBtn.setAttribute("download", job.download_filename);
      els.downloadReadyBox.classList.remove("hidden");

      addHistoryItem({
        filename: job.download_filename,
        size: formatBytes(job.file_size).replace("~", ""),
        url: fileUrl,
      });

      const a = document.createElement("a");
      a.href = fileUrl;
      a.download = job.download_filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
    } else if (job.status === "error") {
      es.close();
      state.activeEventSource = null;
      setDownloadButtonsDisabled(false);
      showError(job.error || "Tải thất bại.");
    }
  };

  es.onerror = () => {
    es.close();
    state.activeEventSource = null;
    setDownloadButtonsDisabled(false);
  };
}

function addHistoryItem(item) {
  state.history.unshift(item);
  state.history = state.history.slice(0, 10);
  renderHistory();
}

function renderHistory() {
  if (state.history.length === 0) {
    els.historySection.classList.add("hidden");
    return;
  }
  els.historySection.classList.remove("hidden");
  els.historyList.innerHTML = state.history
    .map(
      (item) => `
      <li class="history-item">
        <span>${escapeHtml(item.filename)} ${item.size ? `(${escapeHtml(item.size)})` : ""}</span>
        <a href="${item.url}" download="${escapeHtml(item.filename)}">Tải lại</a>
      </li>
    `
    )
    .join("");
}

els.clearHistoryBtn.addEventListener("click", () => {
  state.history = [];
  renderHistory();
});

checkHealth();

// =========================================================
// CINEMATIC MOTION & VISUAL INTERACTIONS
// =========================================================

// 1. Seamless Crossfade Loop for Hero Background Video (Idea 2)
(function initHeroVideoCrossfade() {
  const video = document.getElementById("heroVideo");
  if (!video) return;

  let fadeRaf = null;
  let isFadingOut = false;

  function animateOpacity(from, to, durationMs, onDone) {
    if (fadeRaf) cancelAnimationFrame(fadeRaf);
    const start = performance.now();
    function step(now) {
      const t = Math.min(1, (now - start) / durationMs);
      video.style.opacity = String(from + (to - from) * t);
      if (t < 1) {
        fadeRaf = requestAnimationFrame(step);
      } else if (onDone) {
        onDone();
      }
    }
    fadeRaf = requestAnimationFrame(step);
  }

  function startHeroVideo() {
    video.play().catch(() => {});
    animateOpacity(0, 0.85, 500);
  }

  if (video.readyState >= 2) {
    startHeroVideo();
  } else {
    video.addEventListener("canplay", startHeroVideo, { once: true });
  }

  video.addEventListener("timeupdate", () => {
    if (!video.duration || isFadingOut) return;
    const remaining = video.duration - video.currentTime;
    if (remaining <= 0.55) {
      isFadingOut = true;
      const currentOp = parseFloat(video.style.opacity || "0.85");
      animateOpacity(currentOp, 0, 500);
    }
  });

  video.addEventListener("ended", () => {
    video.style.opacity = "0";
    setTimeout(() => {
      video.currentTime = 0;
      isFadingOut = false;
      video.play().catch(() => {});
      animateOpacity(0, 0.85, 500);
    }, 100);
  });
})();

// 2. IntersectionObserver for Staggered Pull-Up / Scale Entrances
(function initScrollObservers() {
  const targets = document.querySelectorAll(".observe-reveal");
  if (!targets.length) return;

  if (!("IntersectionObserver" in window)) {
    targets.forEach((el) => el.classList.add("is-visible"));
    return;
  }

  const observer = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) {
          entry.target.classList.add("is-visible");
          observer.unobserve(entry.target);
        }
      });
    },
    { threshold: 0.12, rootMargin: "0px 0px -60px 0px" }
  );

  targets.forEach((el) => observer.observe(el));
})();

// 3. Scroll-Linked Character Opacity Reveal (Idea 1)
(function initScrollCharReveal() {
  const paragraph = document.getElementById("scrollRevealText");
  if (!paragraph) return;

  const rawText = (paragraph.textContent || "").trim().replace(/\s+/g, " ");
  if (!rawText) return;

  const chars = Array.from(rawText);
  paragraph.innerHTML = chars
    .map((ch) => (ch === " " ? " " : `<span class="scroll-char">${escapeHtml(ch)}</span>`))
    .join("");

  const spans = Array.from(paragraph.querySelectorAll(".scroll-char"));
  const total = spans.length;
  if (!total) return;

  let ticking = false;
  function updateChars() {
    ticking = false;
    const rect = paragraph.getBoundingClientRect();
    const vh = window.innerHeight || 800;
    const startY = vh * 0.85;
    const endY = vh * 0.25;
    const progress = Math.max(0, Math.min(1, (startY - rect.top) / (startY - endY + rect.height * 0.45)));

    for (let i = 0; i < total; i++) {
      const charPos = i / total;
      const local = Math.max(0, Math.min(1, (progress - (charPos - 0.1)) / 0.15));
      spans[i].style.opacity = String(0.22 + local * 0.78);
    }
  }

  function onScroll() {
    if (!ticking) {
      ticking = true;
      requestAnimationFrame(updateChars);
    }
  }

  window.addEventListener("scroll", onScroll, { passive: true });
  window.addEventListener("resize", onScroll, { passive: true });
  updateChars();
})();

// 4. Quick-focus search triggers on feature cards & footer
document.querySelectorAll(".js-focus-search").forEach((btn) => {
  btn.addEventListener("click", () => {
    window.scrollTo({ top: 0, behavior: "smooth" });
    setTimeout(() => {
      els.urlInput.focus();
    }, 350);
  });
});
