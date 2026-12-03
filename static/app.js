"use strict";

const ALLOWED_TOP_FOLDERS = [
  "Active Projects",
  "University and Academics",
  "Work and Career",
  "Finance and Receipts",
  "Software and Drivers",
  "Photos and Media",
  "Personal and Admin",
  "Archive",
  "Needs Review",
];

const CLOUD_BATCH_SIZE = 25;
const OLLAMA_BATCH_SIZE = 10;
const SNIPPET_LIMIT = 220;
const MAX_DRIVE_NAME_LENGTH = 200;
const COMPOUND_EXTENSIONS = [".tar.gz", ".tar.bz2", ".tar.xz"];
const LEADING_DATE_STAMP_RE = /^((?:19|20)\d{2}-\d{2}-\d{2})(?:\s+|$)([\s\S]*)$/;
const SEPARATOR_CHARS_RE = /[\/\\:*?"<>|_\-\u2010-\u2015\u2212;,()\[\]]+/g;
const CONTROL_CHARS_RE = /[\x00-\x1f\x7f]+/g;
const SINGLE_EXTENSION_RE = /\.([A-Za-z0-9]{1,15})$/;
const MULTI_DOTS_RE = /\.{2,}/g;
const BOUNDARY_DOTS_RE = /(?:^|\s)\.+(?=\s|$)/g;

const BATCH_JSON_SCHEMA = {
  type: "object",
  properties: {
    items: {
      type: "array",
      items: {
        type: "object",
        properties: {
          i: { type: "integer" },
          f: { type: "string", enum: ALLOWED_TOP_FOLDERS },
          s: { type: "string" },
          n: { type: "string" },
        },
        required: ["i", "f", "s", "n"],
        additionalProperties: false,
      },
    },
  },
  required: ["items"],
  additionalProperties: false,
};

const GEMINI_RESPONSE_SCHEMA = {
  type: "OBJECT",
  properties: {
    items: {
      type: "ARRAY",
      items: {
        type: "OBJECT",
        properties: {
          i: { type: "INTEGER" },
          f: { type: "STRING", enum: ALLOWED_TOP_FOLDERS },
          s: { type: "STRING" },
          n: { type: "STRING" },
        },
        required: ["i", "f", "s", "n"],
      },
    },
  },
  required: ["items"],
};

const STORAGE_KEYS = {
  provider: "gdo_llm_provider",
  geminiKey: "gdo_gemini_api_key",
  geminiModel: "gdo_gemini_model",
  openrouterKey: "gdo_openrouter_api_key",
  openrouterModel: "gdo_openrouter_model",
  ollamaUrl: "gdo_ollama_url",
  ollamaModel: "gdo_ollama_model",
  lastDryRun: "gdo_last_dry_run",
};

const els =
  typeof document !== "undefined"
    ? {
        authErrorBanner: document.getElementById("authErrorBanner"),
        scopeModeBadge: document.getElementById("scopeModeBadge"),
        authBadge: document.getElementById("authBadge"),
        signedOutPanel: document.getElementById("signedOutPanel"),
        signInBtn: document.getElementById("signInBtn"),
        oauthSetupHint: document.getElementById("oauthSetupHint"),
        signedInPanel: document.getElementById("signedInPanel"),
        signOutBtn: document.getElementById("signOutBtn"),
        excludedFoldersInput: document.getElementById("excludedFoldersInput"),
        pickerKeyWarning: document.getElementById("pickerKeyWarning"),
        pickerGroup: document.getElementById("pickerGroup"),
        openPickerBtn: document.getElementById("openPickerBtn"),
        pickerSummary: document.getElementById("pickerSummary"),
        clearPickerBtn: document.getElementById("clearPickerBtn"),
        clearKeysBtn: document.getElementById("clearKeysBtn"),
        providerTabs: Array.from(document.querySelectorAll(".seg-btn")),
        panelGemini: document.getElementById("panelGemini"),
        panelOpenRouter: document.getElementById("panelOpenRouter"),
        panelOllama: document.getElementById("panelOllama"),
        geminiApiKeyInput: document.getElementById("geminiApiKeyInput"),
        geminiModelSelect: document.getElementById("geminiModelSelect"),
        openrouterApiKeyInput: document.getElementById("openrouterApiKeyInput"),
        openrouterModelInput: document.getElementById("openrouterModelInput"),
        ollamaUrlInput: document.getElementById("ollamaUrlInput"),
        ollamaModelSelect: document.getElementById("ollamaModelSelect"),
        testOllamaBtn: document.getElementById("testOllamaBtn"),
        ollamaStatusText: document.getElementById("ollamaStatusText"),
        toggleOllamaTipBtn: document.getElementById("toggleOllamaTipBtn"),
        ollamaCorsTip: document.getElementById("ollamaCorsTip"),
        dryRunBtn: document.getElementById("dryRunBtn"),
        applyLiveBtn: document.getElementById("applyLiveBtn"),
        downloadCsvBtn: document.getElementById("downloadCsvBtn"),
        restoreDryRunBtn: document.getElementById("restoreDryRunBtn"),
        phasePill: document.getElementById("phasePill"),
        progressMessage: document.getElementById("progressMessage"),
        progressPct: document.getElementById("progressPct"),
        progressFill: document.getElementById("progressFill"),
        progressMetaRow: document.getElementById("progressMetaRow"),
        progressStepText: document.getElementById("progressStepText"),
        progressEtaText: document.getElementById("progressEtaText"),
        logDetails: document.getElementById("logDetails"),
        logFeed: document.getElementById("logFeed"),
        resultsToolbar: document.getElementById("resultsToolbar"),
        planMeta: document.getElementById("planMeta"),
        folderFilterSelect: document.getElementById("folderFilterSelect"),
        searchInput: document.getElementById("searchInput"),
        tableContainer: document.getElementById("tableContainer"),
        confirmModal: document.getElementById("confirmModal"),
        confirmBody: document.getElementById("confirmBody"),
        cancelLiveBtn: document.getElementById("cancelLiveBtn"),
        confirmLiveBtn: document.getElementById("confirmLiveBtn"),
      }
    : {};

const APPLY_CHUNK_SIZE = 12;
const RATE_LIMIT_BACKOFF_MS = [15000, 30000, 60000];
const modelsWithoutThinkSupport = new Set();

const state = {
  config: null,
  provider: "gemini",
  selectedPickerItems: [],
  scanResult: null,
  planItems: [],
  selectedFileIds: new Set(),
  lastClickedIndex: null,
  isBusy: false,
  logs: [],
  logStickToBottom: true,
  pickerApiPromise: null,
  modalReturnFocus: null,
};

function stripSpacesAndDots(value) {
  return String(value ?? "").replace(/^[ .]+|[ .]+$/g, "");
}

function lstripSpacesAndDots(value) {
  return String(value ?? "").replace(/^[ .]+/, "");
}

function rstripSpacesAndDots(value) {
  return String(value ?? "").replace(/[ .]+$/, "");
}

function sanitize_drive_name(name, is_renamed = false, options = {}) {
  const isFolder = Boolean(options && options.isFolder);
  const mimeType = String((options && options.mimeType) || "");
  const fallback = isFolder ? "General" : "Untitled File";

  const raw = String(name ?? "").replace(CONTROL_CHARS_RE, " ").trim();
  if (!raw) {
    return fallback;
  }

  let stem = raw;
  let ext = "";
  if (!isFolder && !mimeType.startsWith("application/vnd.google-apps.")) {
    if (raw.endsWith(".")) {
      const working = rstripSpacesAndDots(raw);
      if (!working) {
        return fallback;
      }
      stem = working;
    } else {
      const working = raw;
      const lowerWorking = working.toLowerCase();
      let matchedCompound = false;
      for (const compound of COMPOUND_EXTENSIONS) {
        if (lowerWorking.endsWith(compound) && working.length > compound.length) {
          const splitIdx = working.length - compound.length;
          stem = working.slice(0, splitIdx);
          ext = working.slice(splitIdx);
          matchedCompound = true;
          break;
        }
      }
      if (!matchedCompound) {
        const extMatch = working.match(SINGLE_EXTENSION_RE);
        if (extMatch && /[A-Za-z]/.test(extMatch[1]) && working.length > extMatch[0].length) {
          ext = extMatch[0];
          stem = working.slice(0, working.length - ext.length);
        }
      }
    }

    while (ext) {
      const strippedStem = rstripSpacesAndDots(stem);
      if (strippedStem.toLowerCase().endsWith(ext.toLowerCase())) {
        stem = strippedStem.slice(0, strippedStem.length - ext.length);
      } else {
        break;
      }
    }
  }

  stem = lstripSpacesAndDots(stem);
  let datePrefix = "";
  if (is_renamed && !isFolder) {
    const dateMatch = stem.match(LEADING_DATE_STAMP_RE);
    if (dateMatch) {
      datePrefix = dateMatch[1];
      stem = dateMatch[2];
    }
  }

  stem = stem.replace(SEPARATOR_CHARS_RE, " ");
  stem = stem.replace(MULTI_DOTS_RE, " ");
  stem = stem.replace(BOUNDARY_DOTS_RE, " ");
  stem = stripSpacesAndDots(stem.trim().replace(/\s+/g, " "))
    .trim()
    .replace(/\s+/g, " ");

  let fullStem;
  if (datePrefix) {
    fullStem = stem ? `${datePrefix} ${stem}` : `${datePrefix} ${fallback}`;
  } else {
    fullStem = stem || fallback;
  }

  const extChars = Array.from(ext);
  const maxStem = Math.max(1, MAX_DRIVE_NAME_LENGTH - extChars.length);
  const stemChars = Array.from(fullStem);
  if (stemChars.length > maxStem) {
    fullStem = rstripSpacesAndDots(stemChars.slice(0, maxStem).join(""));
    if (!fullStem) {
      fullStem = rstripSpacesAndDots(Array.from(fallback).slice(0, maxStem).join("")) || "File";
    }
  }

  return `${fullStem}${ext}`;
}

const sanitizeDriveName = sanitize_drive_name;

function trimSnippet(rawText, limit = SNIPPET_LIMIT) {
  return String(rawText ?? "")
    .trim()
    .replace(/\s+/g, " ")
    .slice(0, limit)
    .trim();
}

function getBatchSizeForProvider(provider) {
  return String(provider || "").trim().toLowerCase() === "ollama"
    ? OLLAMA_BATCH_SIZE
    : CLOUD_BATCH_SIZE;
}

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function setBadge(el, stateClass, text) {
  el.className = "status-text " + stateClass;
  el.textContent = text;
}

function formatEtaRemaining(remainingMs) {
  if (!Number.isFinite(remainingMs) || remainingMs <= 0) {
    return "Estimating time remaining";
  }
  const totalSec = Math.max(1, Math.round(remainingMs / 1000));
  if (totalSec < 60) {
    return `About ${totalSec}s remaining`;
  }
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return secs > 0 ? `About ${mins}m ${secs}s remaining` : `About ${mins}m remaining`;
}

function computeRollingEtaLabel(durationsMs, remainingSteps) {
  if (!durationsMs.length || remainingSteps <= 0) {
    return "Estimating time remaining";
  }
  const recent = durationsMs.slice(-5);
  const avgMs = recent.reduce((sum, val) => sum + val, 0) / recent.length;
  return formatEtaRemaining(avgMs * remainingSteps);
}

function setProgressMeta(stepText, etaText = "") {
  if (!els.progressMetaRow) {
    return;
  }
  if (!stepText && !etaText) {
    els.progressMetaRow.classList.add("hidden");
    els.progressStepText.textContent = "";
    els.progressEtaText.textContent = "";
    return;
  }
  els.progressMetaRow.classList.remove("hidden");
  els.progressStepText.textContent = stepText;
  els.progressEtaText.textContent = etaText;
}

function clearProgressMeta() {
  setProgressMeta("", "");
}

function formatProviderLabel(providerCfg) {
  if (providerCfg.provider === "gemini") {
    return `Google Gemini (${providerCfg.model})`;
  }
  if (providerCfg.provider === "openrouter") {
    return `OpenRouter (${providerCfg.model})`;
  }
  return `Ollama (${providerCfg.model})`;
}

function resetRunLogs() {
  state.logs = [];
  state.logStickToBottom = true;
  els.logFeed.innerHTML = "";
  if (els.logDetails) {
    els.logDetails.open = true;
  }
}

function appendLog(level, message) {
  const now = new Date();
  const time = now.toTimeString().slice(0, 8);
  state.logs.push({ time, level, message });

  const lineEl = document.createElement("div");
  lineEl.className = level === "ERROR" ? "log-line error" : "log-line";

  const timeEl = document.createElement("span");
  timeEl.className = "log-time";
  timeEl.textContent = time;

  lineEl.appendChild(timeEl);
  lineEl.appendChild(document.createTextNode(String(message ?? "")));
  els.logFeed.appendChild(lineEl);

  if (state.logs.length > 200) {
    state.logs.shift();
    if (els.logFeed.firstElementChild) {
      els.logFeed.firstElementChild.remove();
    }
  }

  if (state.logStickToBottom) {
    els.logFeed.scrollTop = els.logFeed.scrollHeight;
  }
}

function setProgress(phase, percent, message, tone = "active") {
  const clamped = Math.max(0, Math.min(100, Math.round(percent)));
  els.phasePill.textContent = phase;
  els.phasePill.className = "phase-label";
  els.progressFill.className = "progress-fill";

  if (tone === "done") {
    els.phasePill.classList.add("done");
    els.progressFill.classList.add("done");
  } else if (tone === "error") {
    els.phasePill.classList.add("error");
    els.progressFill.classList.add("error");
  } else if (tone === "active") {
    els.phasePill.classList.add("active");
  }

  els.progressMessage.textContent = message;
  els.progressPct.textContent = `${clamped}%`;
  els.progressFill.style.width = `${clamped}%`;
}

function readSavedDryRun() {
  if (typeof localStorage === "undefined") {
    return null;
  }
  try {
    const raw = localStorage.getItem(STORAGE_KEYS.lastDryRun);
    if (!raw) {
      return null;
    }
    const parsed = JSON.parse(raw);
    if (!parsed || !Array.isArray(parsed.planItems) || parsed.planItems.length === 0) {
      return null;
    }
    const currentEmail = state.config?.user_email || "";
    const currentScope = state.config?.scope_mode || "";
    if (currentEmail && parsed.userEmail && parsed.userEmail !== currentEmail) {
      return null;
    }
    if (currentScope && parsed.scopeMode && parsed.scopeMode !== currentScope) {
      return null;
    }
    return parsed;
  } catch (err) {
    return null;
  }
}

function saveDryRunToStorage() {
  if (typeof localStorage === "undefined" || !state.planItems || state.planItems.length === 0) {
    return;
  }
  const basePayload = {
    savedAt: new Date().toISOString(),
    userEmail: state.config?.user_email || "",
    scopeMode: state.config?.scope_mode || "testing",
    scanResult: state.scanResult
      ? {
          root_id: state.scanResult.root_id || "root",
          root_existing_names: state.scanResult.root_existing_names || [],
          folders: state.scanResult.folders || [],
        }
      : { root_id: "root", root_existing_names: [], folders: [] },
    planItems: state.planItems,
    selectedFileIds: Array.from(state.selectedFileIds),
  };
  try {
    localStorage.setItem(STORAGE_KEYS.lastDryRun, JSON.stringify(basePayload));
  } catch (err) {
    try {
      const compactPayload = {
        ...basePayload,
        scanResult: {
          root_id: basePayload.scanResult.root_id,
          root_existing_names: [],
          folders: [],
        },
      };
      localStorage.setItem(STORAGE_KEYS.lastDryRun, JSON.stringify(compactPayload));
    } catch (innerErr) {
      // Ignore storage quota or private browsing errors
    }
  }
  updateRestoreDryRunButton();
}

function clearSavedDryRun() {
  if (typeof localStorage === "undefined") {
    return;
  }
  try {
    localStorage.removeItem(STORAGE_KEYS.lastDryRun);
  } catch (err) {
    // Ignore storage errors
  }
  updateRestoreDryRunButton();
}

function updateRestoreDryRunButton() {
  if (!els.restoreDryRunBtn) {
    return;
  }
  const authed = Boolean(state.config && state.config.authenticated);
  const canRestore = authed && !state.isBusy && state.planItems.length === 0 && Boolean(readSavedDryRun());
  els.restoreDryRunBtn.classList.toggle("hidden", !canRestore);
}

function restoreLastDryRun() {
  const saved = readSavedDryRun();
  if (!saved) {
    updateRestoreDryRunButton();
    return;
  }
  state.scanResult = saved.scanResult || {
    root_id: "root",
    root_existing_names: [],
    folders: [],
  };
  state.planItems = saved.planItems;
  const restoredIds = Array.isArray(saved.selectedFileIds)
    ? saved.selectedFileIds
    : saved.planItems.filter((item) => item.status !== "MOVED").map((item) => item.file_id);
  state.selectedFileIds = new Set(restoredIds);
  renderPlanTable();
  clearProgressMeta();
  const pendingCount = state.planItems.filter((item) => item.status !== "MOVED").length;
  const msg = `Restored last dry run (${state.planItems.length} files, ${pendingCount} pending).`;
  setProgress("Dry Run Restored", 100, msg, "done");
  appendLog("INFO", msg);
}

function updateActionButtons() {
  const authed = Boolean(state.config && state.config.authenticated);
  const hasPendingSelection = state.planItems.some(
    (item) => item.status !== "MOVED" && state.selectedFileIds.has(item.file_id)
  );
  els.dryRunBtn.disabled = state.isBusy || !authed;
  els.applyLiveBtn.disabled = state.isBusy || !authed || !hasPendingSelection;
  els.downloadCsvBtn.classList.toggle("hidden", state.planItems.length === 0);
  updateRestoreDryRunButton();
}

function selectProvider(provider) {
  state.provider = ["gemini", "openrouter", "ollama"].includes(provider) ? provider : "gemini";
  localStorage.setItem(STORAGE_KEYS.provider, state.provider);

  els.providerTabs.forEach((btn) => {
    const active = btn.dataset.provider === state.provider;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
    btn.setAttribute("tabindex", active ? "0" : "-1");
  });

  els.panelGemini.classList.toggle("hidden", state.provider !== "gemini");
  els.panelOpenRouter.classList.toggle("hidden", state.provider !== "openrouter");
  els.panelOllama.classList.toggle("hidden", state.provider !== "ollama");
}

function restoreLocalSettings() {
  const savedProvider = localStorage.getItem(STORAGE_KEYS.provider) || "gemini";
  selectProvider(savedProvider);

  els.geminiApiKeyInput.value = localStorage.getItem(STORAGE_KEYS.geminiKey) || "";
  const savedGeminiModel = localStorage.getItem(STORAGE_KEYS.geminiModel);
  if (savedGeminiModel) {
    els.geminiModelSelect.value = savedGeminiModel;
  }

  els.openrouterApiKeyInput.value = localStorage.getItem(STORAGE_KEYS.openrouterKey) || "";
  const savedOrModel = localStorage.getItem(STORAGE_KEYS.openrouterModel);
  if (savedOrModel) {
    els.openrouterModelInput.value = savedOrModel;
  }

  const savedOllamaUrl = localStorage.getItem(STORAGE_KEYS.ollamaUrl);
  if (savedOllamaUrl) {
    els.ollamaUrlInput.value = savedOllamaUrl;
  }
  const savedOllamaModel = localStorage.getItem(STORAGE_KEYS.ollamaModel);
  if (savedOllamaModel) {
    ensureSelectOption(els.ollamaModelSelect, savedOllamaModel, savedOllamaModel);
    els.ollamaModelSelect.value = savedOllamaModel;
  }
}

function ensureSelectOption(selectEl, value, label) {
  const exists = Array.from(selectEl.options).some((opt) => opt.value === value);
  if (!exists) {
    const opt = document.createElement("option");
    opt.value = value;
    opt.textContent = label;
    selectEl.appendChild(opt);
  }
}

function populateFolderFilter() {
  const current = els.folderFilterSelect.value;
  els.folderFilterSelect.innerHTML = [
    '<option value="">All Folders</option>',
    '<option value="__renamed__">Renamed Only</option>',
    ...ALLOWED_TOP_FOLDERS.map(
      (folder) => `<option value="${escapeHtml(folder)}">${escapeHtml(folder)}</option>`
    ),
  ].join("");
  els.folderFilterSelect.value = current;
}

async function fetchRuntimeConfig() {
  const params = new URLSearchParams(window.location.search);
  const authError = params.get("auth_error");
  if (authError) {
    els.authErrorBanner.textContent = `Google sign-in returned an error: ${authError}`;
    els.authErrorBanner.classList.remove("hidden");
  }

  try {
    const res = await fetch("/api/config", { credentials: "same-origin" });
    const cfg = await res.json();
    state.config = cfg;

    if (cfg.excluded_folders_default && !els.excludedFoldersInput.dataset.edited) {
      els.excludedFoldersInput.value = cfg.excluded_folders_default;
    }

    if (cfg.scope_mode === "public") {
      setBadge(els.scopeModeBadge, "ready", "Public mode, Google Picker");
    } else {
      setBadge(els.scopeModeBadge, "warn", "Full My Drive access");
    }

    const missingPickerKey = cfg.scope_mode === "public" && !cfg.picker_api_key_configured;
    if (els.pickerKeyWarning) {
      els.pickerKeyWarning.classList.toggle("hidden", !missingPickerKey);
    }
    els.openPickerBtn.disabled = missingPickerKey;

    if (cfg.authenticated) {
      const label = cfg.user_email
        ? `Signed in as ${cfg.user_email}`
        : "Signed in to Google Drive";
      setBadge(els.authBadge, "ready", label);
      els.signedOutPanel.classList.add("hidden");
      els.signedInPanel.classList.remove("hidden");
      els.pickerGroup.classList.toggle("hidden", !cfg.picker_enabled);
      els.progressMessage.textContent = cfg.picker_enabled
        ? missingPickerKey
          ? "Set GOOGLE_PICKER_API_KEY on the server to enable Google Picker."
          : "Choose files with Google Picker, then click Run Dry Run."
        : "Ready. Click Run Dry Run to scan and preview proposed moves.";
    } else {
      setBadge(els.authBadge, cfg.oauth_configured ? "warn" : "error", "Not signed in");
      els.signedOutPanel.classList.remove("hidden");
      els.signedInPanel.classList.add("hidden");
      els.pickerGroup.classList.add("hidden");
      els.oauthSetupHint.classList.toggle("hidden", cfg.oauth_configured);
      els.signInBtn.classList.toggle("hidden", !cfg.oauth_configured);
    }
  } catch (err) {
    setBadge(els.authBadge, "error", "Server unreachable");
  }
  updateActionButtons();
}

function updatePickerSummary() {
  const count = state.selectedPickerItems.length;
  els.pickerSummary.textContent =
    count === 0 ? "No files selected" : `${count} file${count === 1 ? "" : "s"} selected`;
  els.clearPickerBtn.classList.toggle("hidden", count === 0);
}

function loadGooglePickerApi() {
  if (window.google && window.google.picker) {
    return Promise.resolve();
  }
  if (state.pickerApiPromise) {
    return state.pickerApiPromise;
  }
  state.pickerApiPromise = new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = "https://apis.google.com/js/api.js";
    script.async = true;
    script.onload = () => {
      if (!window.gapi) {
        reject(new Error("Google API loader unavailable."));
        return;
      }
      window.gapi.load("picker", {
        callback: () => resolve(),
        onerror: () => reject(new Error("Failed to load Google Picker library.")),
      });
    };
    script.onerror = () => reject(new Error("Failed to load https://apis.google.com/js/api.js."));
    document.head.appendChild(script);
  });
  return state.pickerApiPromise;
}

async function openGooglePicker() {
  try {
    const tokenRes = await fetch("/api/auth/picker-token", { credentials: "same-origin" });
    const tokenData = await tokenRes.json();
    if (!tokenRes.ok) {
      throw new Error(tokenData.detail || "Unable to initialize Google Picker.");
    }

    await loadGooglePickerApi();
    const isPublicMode = state.config?.scope_mode === "public";
    const docsView = new window.google.picker.DocsView(window.google.picker.ViewId.DOCS)
      .setIncludeFolders(true)
      .setSelectFolderEnabled(!isPublicMode);

    const builder = new window.google.picker.PickerBuilder()
      .addView(docsView)
      .enableFeature(window.google.picker.Feature.MULTISELECT_ENABLED)
      .setOAuthToken(tokenData.access_token)
      .setCallback((data) => {
        if (data.action === window.google.picker.Action.PICKED) {
          const docs = Array.isArray(data.docs) ? data.docs : [];
          state.selectedPickerItems = docs.map((doc) => ({
            id: doc.id,
            name: doc.name,
            mimeType: doc.mimeType,
          }));
          updatePickerSummary();
          appendLog("INFO", `Selected ${state.selectedPickerItems.length} item(s) via Google Picker.`);
        }
      });

    if (tokenData.app_id) {
      builder.setAppId(tokenData.app_id);
    }
    if (tokenData.picker_api_key) {
      builder.setDeveloperKey(tokenData.picker_api_key);
    }

    builder.build().setVisible(true);
  } catch (err) {
    appendLog("ERROR", err.message || "Failed to open Google Picker.");
    alert(err.message || "Failed to open Google Picker.");
  }
}

async function testOllamaConnection() {
  const baseUrl = els.ollamaUrlInput.value.trim().replace(/\/+$/, "");
  if (!baseUrl) {
    els.ollamaStatusText.textContent = "Enter an Ollama endpoint first.";
    return;
  }

  localStorage.setItem(STORAGE_KEYS.ollamaUrl, baseUrl);
  els.testOllamaBtn.disabled = true;
  els.ollamaStatusText.textContent = `Testing ${baseUrl}/api/tags...`;

  try {
    const res = await fetch(`${baseUrl}/api/tags`);
    if (!res.ok) {
      throw new Error(`HTTP ${res.status}`);
    }
    const data = await res.json();
    const models = Array.isArray(data.models)
      ? data.models.map((m) => String(m.name || "").trim()).filter(Boolean)
      : [];

    els.ollamaModelSelect.innerHTML = "";
    if (models.length === 0) {
      ensureSelectOption(els.ollamaModelSelect, "qwen2.5:3b", "qwen2.5:3b (no models pulled)");
      els.ollamaStatusText.textContent = "Connected to Ollama, but no pulled models were listed.";
    } else {
      models.forEach((name) => ensureSelectOption(els.ollamaModelSelect, name, name));
      const saved = localStorage.getItem(STORAGE_KEYS.ollamaModel);
      if (saved && models.includes(saved)) {
        els.ollamaModelSelect.value = saved;
      } else {
        localStorage.setItem(STORAGE_KEYS.ollamaModel, els.ollamaModelSelect.value);
      }
      els.ollamaStatusText.textContent = `Connected, ${models.length} model(s) loaded.`;
    }
    els.ollamaCorsTip.classList.add("hidden");
  } catch (err) {
    els.ollamaStatusText.textContent =
      `Cannot reach ${baseUrl} from browser (${err.message || "network/CORS blocked"}).`;
    els.ollamaCorsTip.classList.remove("hidden");
  } finally {
    els.testOllamaBtn.disabled = false;
  }
}

function buildLlmMessages(batchItems, knownSubfolders) {
  const systemPrompt =
    "Classify each file into ONE folder: " +
    ALLOWED_TOP_FOLDERS.join(", ") +
    ". Rules: " +
    "s=Title Case topic subfolder using spaces only (no numbers, codes, _, -, /); '' if unsure; reuse sub pairs. " +
    "n=short space-only Title Case phrase (no date/ext) ONLY for messy camera/scan names, else ''. " +
    'Reply JSON only: {"items":[{"i":0,"f":"...","s":"...","n":""}]}.';

  const summaries = batchItems.map((item, idx) => {
    const entry = {
      i: idx,
      n: item.original_name,
      m: String(item.mime_type || "").replace(/^application\/vnd\.google-apps\./, ""),
      d: item.created_date,
    };
    if (item.original_folder_hint) {
      entry.h = item.original_folder_hint;
    }
    const snippet = trimSnippet(item.text_snippet, SNIPPET_LIMIT);
    if (snippet) {
      entry.t = snippet;
    }
    return entry;
  });

  const userPayload = { files: summaries };
  if (knownSubfolders.length > 0) {
    userPayload.sub = knownSubfolders.slice(-30);
  }

  return [
    { role: "system", content: systemPrompt },
    { role: "user", content: JSON.stringify(userPayload) },
  ];
}

class LlmFatalError extends Error {
  constructor(message) {
    super(message);
    this.name = "LlmFatalError";
    this.fatal = true;
  }
}

class LlmRateLimitError extends Error {
  constructor(message, retryAfterMs = 0) {
    super(message);
    this.name = "LlmRateLimitError";
    this.retryAfterMs = retryAfterMs;
  }
}

function parseRetryAfterMs(res, errorBody) {
  const header = res.headers.get("Retry-After");
  if (header) {
    const trimmed = header.trim();
    const seconds = Number(trimmed);
    if (Number.isFinite(seconds) && seconds >= 0) {
      return Math.ceil(seconds * 1000);
    }
    const parsedDate = Date.parse(trimmed);
    if (!Number.isNaN(parsedDate)) {
      return Math.max(0, parsedDate - Date.now());
    }
  }

  const details = errorBody?.error?.details;
  if (Array.isArray(details)) {
    for (const entry of details) {
      if (entry && typeof entry.retryDelay === "string") {
        const secs = parseFloat(entry.retryDelay);
        if (Number.isFinite(secs) && secs >= 0) {
          return Math.ceil(secs * 1000);
        }
      }
    }
  }

  const resetMs = errorBody?.error?.metadata?.headers?.["X-RateLimit-Reset"];
  if (resetMs !== undefined) {
    const resetNum = Number(resetMs);
    if (Number.isFinite(resetNum) && resetNum > Date.now()) {
      return Math.max(0, resetNum - Date.now());
    }
  }

  return 0;
}

async function preflightOllamaCheck(baseUrl, model) {
  let res;
  try {
    res = await fetch(`${baseUrl}/api/tags`);
  } catch (err) {
    els.ollamaCorsTip.classList.remove("hidden");
    throw new LlmFatalError(
      `Cannot reach Ollama at ${baseUrl}. Make sure Ollama is running with OLLAMA_ORIGINS="*" and click Allow on the browser network prompt.`
    );
  }
  if (res.status === 403) {
    els.ollamaCorsTip.classList.remove("hidden");
    throw new LlmFatalError(
      'Ollama blocked this website origin (HTTP 403). Set OLLAMA_ORIGINS="*" and restart Ollama.'
    );
  }
  if (!res.ok) {
    throw new LlmFatalError(`Ollama preflight failed (HTTP ${res.status}).`);
  }
  const data = await res.json().catch(() => ({}));
  const models = Array.isArray(data.models)
    ? data.models.map((m) => String(m.name || "").trim()).filter(Boolean)
    : [];
  if (models.length === 0) {
    throw new LlmFatalError(
      `Connected to Ollama, but no models are installed. Run "ollama pull ${model}" first.`
    );
  }
}

function extractJsonObject(rawContent) {
  let cleaned = String(rawContent || "")
    .replace(/<think>[\s\S]*?<\/think>/gi, "")
    .replace(/<think>[\s\S]*$/gi, "")
    .trim();
  if (cleaned.startsWith("```")) {
    cleaned = cleaned.replace(/^```(?:json)?\s*/i, "").replace(/\s*```$/, "").trim();
  }

  const firstBrace = cleaned.indexOf("{");
  const firstBracket = cleaned.indexOf("[");
  if (firstBracket !== -1 && (firstBrace === -1 || firstBracket < firstBrace)) {
    const lastBracket = cleaned.lastIndexOf("]");
    if (lastBracket > firstBracket) {
      cleaned = cleaned.slice(firstBracket, lastBracket + 1);
    }
  } else if (firstBrace !== -1) {
    const lastBrace = cleaned.lastIndexOf("}");
    if (lastBrace > firstBrace) {
      cleaned = cleaned.slice(firstBrace, lastBrace + 1);
    }
  }

  let parsed;
  try {
    parsed = JSON.parse(cleaned);
  } catch (firstErr) {
    const withoutTrailingCommas = cleaned.replace(/,\s*([}\]])/g, "$1");
    parsed = JSON.parse(withoutTrailingCommas);
  }

  if (Array.isArray(parsed)) {
    return { items: parsed };
  }
  if (!parsed || typeof parsed !== "object") {
    throw new Error("LLM JSON root must be an object or array.");
  }
  if (Array.isArray(parsed.items)) {
    return parsed;
  }
  if (Array.isArray(parsed.files)) {
    return { items: parsed.files };
  }
  if (Array.isArray(parsed.results)) {
    return { items: parsed.results };
  }
  if (
    (Number.isInteger(parsed.i) || Number.isInteger(parsed.index)) &&
    typeof (parsed.f ?? parsed.main_folder) === "string"
  ) {
    return { items: [parsed] };
  }
  return parsed;
}

async function callGeminiBatch(messages, apiKey, model) {
  const modelId = model.replace(/^models\//, "");
  const url = `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(
    modelId
  )}:generateContent`;
  const headers = {
    "x-goog-api-key": apiKey,
    "Content-Type": "application/json",
  };
  let payload = {
    systemInstruction: { parts: [{ text: messages[0].content }] },
    contents: [{ role: "user", parts: [{ text: messages[1].content }] }],
    generationConfig: {
      responseMimeType: "application/json",
      responseSchema: GEMINI_RESPONSE_SCHEMA,
      temperature: 0.1,
    },
  };

  let res = await fetch(url, { method: "POST", headers, body: JSON.stringify(payload) });
  if (res.status === 400) {
    const firstErrBody = await res.clone().json().catch(() => ({}));
    const firstErrMsg = String(firstErrBody?.error?.message || "");
    if (/api[_\s-]?key/i.test(firstErrMsg)) {
      throw new LlmFatalError(`Invalid Google Gemini API key (${firstErrMsg}).`);
    }
    payload = {
      ...payload,
      generationConfig: { responseMimeType: "application/json", temperature: 0.1 },
    };
    res = await fetch(url, { method: "POST", headers, body: JSON.stringify(payload) });
  }
  if (!res.ok) {
    const errBody = await res.json().catch(() => ({}));
    const errMsg = errBody?.error?.message ? `: ${errBody.error.message}` : "";
    if (res.status === 401 || res.status === 403) {
      throw new LlmFatalError(`Gemini rejected your API key (HTTP ${res.status}${errMsg}).`);
    }
    if (res.status === 404) {
      throw new LlmFatalError(`Gemini model "${modelId}" was not found (HTTP 404${errMsg}).`);
    }
    if (res.status === 429) {
      throw new LlmRateLimitError(
        `Gemini rate limit exceeded (HTTP 429${errMsg})`,
        parseRetryAfterMs(res, errBody)
      );
    }
    throw new Error(`Gemini HTTP ${res.status}${errMsg}`);
  }

  const body = await res.json();
  const parts = body?.candidates?.[0]?.content?.parts || [];
  let texts = parts.filter((p) => p && !p.thought && p.text).map((p) => String(p.text));
  if (texts.length === 0) {
    texts = parts.filter((p) => p && p.text).map((p) => String(p.text));
  }
  return extractJsonObject(texts.join("\n"));
}

async function callOpenRouterBatch(messages, apiKey, model) {
  const url = "https://openrouter.ai/api/v1/chat/completions";
  const headers = {
    Authorization: `Bearer ${apiKey}`,
    "Content-Type": "application/json",
    "HTTP-Referer": window.location.origin,
    "X-Title": "Google Drive Organizer",
  };
  let payload = {
    model,
    messages,
    temperature: 0.1,
    response_format: {
      type: "json_schema",
      json_schema: {
        name: "drive_classification_batch",
        strict: true,
        schema: BATCH_JSON_SCHEMA,
      },
    },
  };

  let res = await fetch(url, { method: "POST", headers, body: JSON.stringify(payload) });
  if (res.status === 400) {
    payload = { ...payload, response_format: { type: "json_object" } };
    res = await fetch(url, { method: "POST", headers, body: JSON.stringify(payload) });
  }
  if (!res.ok) {
    const errBody = await res.json().catch(() => ({}));
    const errMsg = errBody?.error?.message ? `: ${errBody.error.message}` : "";
    if (res.status === 401 || res.status === 403) {
      throw new LlmFatalError(`OpenRouter rejected your API key (HTTP ${res.status}${errMsg}).`);
    }
    if (res.status === 404) {
      throw new LlmFatalError(`OpenRouter model "${model}" was not found (HTTP 404${errMsg}).`);
    }
    if (res.status === 429) {
      throw new LlmRateLimitError(
        `OpenRouter rate limit exceeded (HTTP 429${errMsg})`,
        parseRetryAfterMs(res, errBody)
      );
    }
    throw new Error(`OpenRouter HTTP ${res.status}${errMsg}`);
  }
  const body = await res.json();
  const content = body?.choices?.[0]?.message?.content || "";
  return extractJsonObject(content);
}

async function fetchOllamaChat(url, payload) {
  try {
    return await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  } catch (err) {
    els.ollamaCorsTip.classList.remove("hidden");
    throw err;
  }
}

async function callOllamaBatch(messages, baseUrl, model) {
  const url = `${baseUrl.replace(/\/+$/, "")}/api/chat`;
  let payload = {
    model,
    messages,
    stream: false,
    format: BATCH_JSON_SCHEMA,
    options: { num_ctx: 8192, temperature: 0.1 },
  };
  if (!modelsWithoutThinkSupport.has(model)) {
    payload.think = false;
  }

  let res = await fetchOllamaChat(url, payload);

  if (res.status === 400 && "think" in payload) {
    modelsWithoutThinkSupport.add(model);
    const { think, ...withoutThink } = payload;
    payload = withoutThink;
    res = await fetchOllamaChat(url, payload);
  }
  if (res.status === 400) {
    payload = { ...payload, format: "json" };
    res = await fetchOllamaChat(url, payload);
  }
  if (res.status === 403) {
    els.ollamaCorsTip.classList.remove("hidden");
    throw new LlmFatalError(
      'Ollama blocked this browser origin (HTTP 403). Set OLLAMA_ORIGINS="*" and restart Ollama.'
    );
  }
  if (res.status === 404) {
    throw new LlmFatalError(
      `Ollama model "${model}" was not found (HTTP 404). Pull the model or select an installed model.`
    );
  }
  if (res.status === 429) {
    throw new LlmRateLimitError("Ollama rate limit exceeded (HTTP 429)", parseRetryAfterMs(res, {}));
  }
  if (!res.ok) {
    throw new Error(`Ollama HTTP ${res.status}`);
  }
  const body = await res.json();
  return extractJsonObject(body?.message?.content || "");
}

async function invokeClientLlmBatch(
  batchItems,
  knownSubfolders,
  providerCfg,
  batchNumber = 1,
  onRateLimitWait = null
) {
  const messages = buildLlmMessages(batchItems, knownSubfolders);
  let lastError = null;
  const maxAttempts = 4;

  for (let attempt = 0; attempt < maxAttempts; attempt++) {
    try {
      let parsed;
      if (providerCfg.provider === "gemini") {
        parsed = await callGeminiBatch(messages, providerCfg.apiKey, providerCfg.model);
      } else if (providerCfg.provider === "openrouter") {
        parsed = await callOpenRouterBatch(messages, providerCfg.apiKey, providerCfg.model);
      } else {
        parsed = await callOllamaBatch(messages, providerCfg.baseUrl, providerCfg.model);
      }

      const entries = Array.isArray(parsed.items) ? parsed.items : [];
      const mapped = new Map();
      const normalizeLlmEntry = (entry, fallbackIdx) => {
        const rawMain = String(entry.f ?? entry.main_folder ?? "Needs Review").trim();
        const rawSub = String(entry.s ?? entry.subfolder ?? "").trim();
        const rawClean = String(entry.n ?? entry.clean_filename ?? "").trim();
        const sanitizedMain = rawMain ? sanitize_drive_name(rawMain, false, { isFolder: true }) : "Needs Review";
        const sanitizedSub =
          rawSub && /[\p{L}\p{N}]/u.test(rawSub.replace(SEPARATOR_CHARS_RE, " "))
            ? sanitize_drive_name(rawSub, false, { isFolder: true })
            : "";
        const sanitizedClean = rawClean
          ? sanitize_drive_name(rawClean, false, { mimeType: batchItems[fallbackIdx]?.mime_type || "" })
          : "";
        return {
          index: fallbackIdx,
          main_folder: sanitizedMain,
          subfolder: sanitizedSub,
          clean_filename: sanitizedClean,
        };
      };

      for (const entry of entries) {
        if (!entry || typeof entry !== "object") continue;
        const idx = entry.i ?? entry.index;
        if (Number.isInteger(idx) && idx >= 0 && idx < batchItems.length) {
          mapped.set(idx, normalizeLlmEntry(entry, idx));
        }
      }

      if (mapped.size === 0 && entries.length === batchItems.length) {
        entries.forEach((entry, posIdx) => {
          if (entry && typeof (entry.f ?? entry.main_folder) === "string") {
            mapped.set(posIdx, normalizeLlmEntry(entry, posIdx));
          }
        });
      }

      if (batchItems.length > 0 && mapped.size === 0) {
        throw new Error("LLM returned zero valid item classifications for this batch.");
      }

      return mapped;
    } catch (err) {
      if (err?.fatal) {
        throw err;
      }
      lastError = err;
      if (attempt + 1 < maxAttempts) {
        let delayMs;
        if (err instanceof LlmRateLimitError) {
          const expDelay = RATE_LIMIT_BACKOFF_MS[Math.min(attempt, RATE_LIMIT_BACKOFF_MS.length - 1)];
          delayMs = Math.max(expDelay, err.retryAfterMs || 0);
          const secs = Math.ceil(delayMs / 1000);
          appendLog(
            "WARN",
            `Waiting ${secs}s for rate limit before retrying batch ${batchNumber}`
          );
          if (onRateLimitWait) {
            onRateLimitWait(delayMs, secs);
          }
        } else {
          delayMs = 1500 * Math.pow(2, attempt);
          const secs = Math.ceil(delayMs / 1000);
          appendLog(
            "WARN",
            `Retrying batch ${batchNumber} in ${secs}s after error (${err.message})`
          );
        }
        await sleep(delayMs);
      }
    }
  }

  appendLog(
    "ERROR",
    `Batch ${batchNumber} failed (${lastError?.message || "unknown error"}); using Needs Review fallback.`
  );
  return new Map();
}

function getValidatedProviderConfig() {
  if (state.provider === "gemini") {
    const apiKey = els.geminiApiKeyInput.value.trim();
    const model = els.geminiModelSelect.value.trim() || "gemini-3.5-flash-lite";
    if (!apiKey) {
      throw new Error("Enter your Google Gemini API key first.");
    }
    return { provider: "gemini", apiKey, model };
  }
  if (state.provider === "openrouter") {
    const apiKey = els.openrouterApiKeyInput.value.trim();
    const model = els.openrouterModelInput.value.trim() || "openai/gpt-4o-mini";
    if (!apiKey) {
      throw new Error("Enter your OpenRouter API key first.");
    }
    return { provider: "openrouter", apiKey, model };
  }
  const baseUrl = els.ollamaUrlInput.value.trim().replace(/\/+$/, "");
  const model = els.ollamaModelSelect.value.trim();
  if (!baseUrl || !model) {
    throw new Error("Enter your local Ollama endpoint and select a model.");
  }
  return { provider: "ollama", baseUrl, model };
}

async function apiJson(url, options = {}) {
  const res = await fetch(url, {
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (res.status === 401) {
    await fetchRuntimeConfig();
    throw new Error(data.detail || "Your Google session expired. Please sign in again.");
  }
  if (!res.ok) {
    throw new Error(data.detail || `Request failed (HTTP ${res.status}).`);
  }
  return data;
}

function getFilteredPlanItems() {
  const query = els.searchInput.value.trim().toLowerCase();
  const folderFilter = els.folderFilterSelect.value;

  return state.planItems.filter((item) => {
    if (folderFilter === "__renamed__" && !item.renamed) {
      return false;
    }
    if (folderFilter && folderFilter !== "__renamed__" && item.proposed_main_folder !== folderFilter) {
      return false;
    }
    if (!query) {
      return true;
    }
    return (
      item.original_filename.toLowerCase().includes(query) ||
      item.proposed_filename.toLowerCase().includes(query) ||
      item.proposed_full_folder_path.toLowerCase().includes(query) ||
      item.original_folder_path.toLowerCase().includes(query)
    );
  });
}

function renderPlanTable() {
  if (state.planItems.length === 0) {
    state.lastClickedIndex = null;
    if (els.resultsToolbar) {
      els.resultsToolbar.classList.add("hidden");
    }
    els.planMeta.textContent = "No preview generated yet";
    els.tableContainer.innerHTML = "";
    updateActionButtons();
    return;
  }

  if (els.resultsToolbar) {
    els.resultsToolbar.classList.remove("hidden");
  }

  const filtered = getFilteredPlanItems();
  const checkedTotal = state.selectedFileIds.size;
  els.planMeta.textContent = `${checkedTotal} of ${state.planItems.length} selected, showing ${filtered.length}`;

  if (filtered.length === 0) {
    els.tableContainer.innerHTML =
      '<div class="empty-state">No files match your search or folder filter.</div>';
    updateActionButtons();
    return;
  }

  const selectable = filtered.filter((item) => item.status !== "MOVED");
  const allFilteredChecked =
    selectable.length > 0 && selectable.every((item) => state.selectedFileIds.has(item.file_id));
  const rowsHtml = filtered
    .map((item, idx) => {
      const isMoved = item.status === "MOVED";
      const isChecked = !isMoved && state.selectedFileIds.has(item.file_id);
      const checked = isChecked ? "checked" : "";
      const disabled = isMoved ? "disabled" : "";
      const origHint =
        item.original_folder_path && item.original_folder_path !== "(Root)"
          ? `<span class="file-sub">From ${escapeHtml(item.original_folder_path)}</span>`
          : "";
      const nameClass = item.renamed ? "name-renamed" : "name-unchanged";
      const renamedNote = item.renamed ? '<span class="inline-note-tag">(Renamed)</span>' : "";
      let statusNote = "";
      if (isMoved) {
        statusNote = '<span class="inline-note-tag">(Applied)</span>';
      } else if (item.status === "FAILED") {
        statusNote = '<span class="inline-note-tag error-tag">(Failed)</span>';
      } else if (item.status === "NEEDS_REVIEW") {
        statusNote = '<span class="inline-note-tag error-tag">(Needs review)</span>';
      } else if (item.status === "SKIPPED_NO_PERMISSION") {
        statusNote = '<span class="inline-note-tag">(No permission)</span>';
      }
      const errorHint = item.error_reason
        ? `<span class="file-sub error-sub">${escapeHtml(item.error_reason)}</span>`
        : "";
      const rowClass = isChecked ? "" : ' class="is-unchecked"';
      return `
        <tr${rowClass} data-row-index="${idx}" data-file-id="${escapeHtml(item.file_id)}">
          <td class="col-check">
            <label class="check-target">
              <input type="checkbox" class="row-check" data-row-index="${idx}" data-file-id="${escapeHtml(item.file_id)}" ${checked} ${disabled} aria-label="Select ${escapeHtml(item.original_filename)}">
            </label>
          </td>
          <td>${escapeHtml(item.original_filename)}${origHint}</td>
          <td><span class="${nameClass}">${escapeHtml(item.proposed_filename)}</span>${renamedNote}${statusNote}${errorHint}</td>
          <td>${escapeHtml(item.proposed_full_folder_path)}</td>
        </tr>
      `;
    })
    .join("");

  els.tableContainer.innerHTML = `
    <table>
      <thead>
        <tr>
          <th class="col-check">
            <label class="check-target">
              <input type="checkbox" id="selectAllCheckbox" ${allFilteredChecked ? "checked" : ""} ${selectable.length === 0 ? "disabled" : ""} aria-label="Select all visible files">
            </label>
          </th>
          <th>Original Name</th>
          <th>New Name</th>
          <th>Destination Folder</th>
        </tr>
      </thead>
      <tbody>${rowsHtml}</tbody>
    </table>
  `;

  const applySelectionRange = (idx, checked, shiftKey) => {
    if (shiftKey && state.lastClickedIndex !== null) {
      const start = Math.min(state.lastClickedIndex, idx);
      const end = Math.max(state.lastClickedIndex, idx);
      for (let i = start; i <= end; i++) {
        const target = filtered[i];
        if (!target || target.status === "MOVED") continue;
        if (checked) {
          state.selectedFileIds.add(target.file_id);
        } else {
          state.selectedFileIds.delete(target.file_id);
        }
      }
    } else {
      const target = filtered[idx];
      if (target && target.status !== "MOVED") {
        if (checked) {
          state.selectedFileIds.add(target.file_id);
        } else {
          state.selectedFileIds.delete(target.file_id);
        }
      }
    }
    state.lastClickedIndex = idx;
    saveDryRunToStorage();
    renderPlanTable();
    const nextFocus = els.tableContainer.querySelector(`.row-check[data-row-index="${idx}"]`);
    if (nextFocus) {
      nextFocus.focus({ preventScroll: true });
    }
  };

  const selectAllEl = document.getElementById("selectAllCheckbox");
  if (selectAllEl) {
    selectAllEl.addEventListener("change", () => {
      filtered.forEach((item) => {
        if (item.status === "MOVED") return;
        if (selectAllEl.checked) {
          state.selectedFileIds.add(item.file_id);
        } else {
          state.selectedFileIds.delete(item.file_id);
        }
      });
      saveDryRunToStorage();
      renderPlanTable();
      const restored = document.getElementById("selectAllCheckbox");
      if (restored) restored.focus({ preventScroll: true });
    });
  }

  els.tableContainer.querySelectorAll(".row-check").forEach((checkbox) => {
    checkbox.addEventListener("click", (event) => {
      event.stopPropagation();
      if (checkbox.disabled) return;
      const idx = Number(checkbox.dataset.rowIndex);
      applySelectionRange(idx, checkbox.checked, event.shiftKey);
    });
  });

  els.tableContainer.querySelectorAll("tbody tr").forEach((row) => {
    row.addEventListener("click", (event) => {
      if (event.target.closest("input, label, a, button")) {
        return;
      }
      const idx = Number(row.dataset.rowIndex);
      const id = row.dataset.fileId;
      const targetItem = filtered[idx];
      if (!targetItem || targetItem.status === "MOVED") {
        return;
      }
      const nextChecked = !state.selectedFileIds.has(id);
      applySelectionRange(idx, nextChecked, event.shiftKey);
    });
  });

  const tableEl = els.tableContainer.querySelector("table");
  if (tableEl) {
    tableEl.addEventListener("keydown", (event) => {
      if (event.key !== "ArrowDown" && event.key !== "ArrowUp") {
        return;
      }
      const focusables = [
        document.getElementById("selectAllCheckbox"),
        ...Array.from(els.tableContainer.querySelectorAll(".row-check")),
      ].filter(Boolean);
      const currentIdx = focusables.indexOf(document.activeElement);
      if (currentIdx === -1) return;
      event.preventDefault();
      const nextIdx =
        event.key === "ArrowDown"
          ? Math.min(focusables.length - 1, currentIdx + 1)
          : Math.max(0, currentIdx - 1);
      focusables[nextIdx].focus();
    });
  }

  updateActionButtons();
}

async function runDryRunPreview() {
  let providerCfg;
  try {
    providerCfg = getValidatedProviderConfig();
  } catch (err) {
    alert(err.message);
    return;
  }

  if (state.config?.picker_enabled && state.selectedPickerItems.length === 0) {
    alert("Choose at least one file with Google Picker before running Dry Run.");
    return;
  }

  state.isBusy = true;
  resetRunLogs();
  state.planItems = [];
  state.selectedFileIds.clear();
  renderPlanTable();
  updateActionButtons();

  try {
    if (providerCfg.provider === "ollama") {
      setProgress("Checking Ollama", 5, `Checking local Ollama at ${providerCfg.baseUrl}...`);
      setProgressMeta("Checking local Ollama connection", "Estimating time remaining");
      appendLog("INFO", `Checking Ollama at ${providerCfg.baseUrl} for model ${providerCfg.model}...`);
      await preflightOllamaCheck(providerCfg.baseUrl, providerCfg.model);
    }

    const excludedFolders = els.excludedFoldersInput.value
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const selectedIds = state.selectedPickerItems.map((item) => item.id);

    setProgress("Scanning Drive", 10, "Scanning Google Drive files and folders...");
    setProgressMeta("Scanning Google Drive", "Estimating time remaining");
    appendLog(
      "INFO",
      state.config?.picker_enabled
        ? `Scanning ${selectedIds.length} selected Drive file(s)...`
        : "Scanning My Drive folders and files..."
    );
    const scanData = await apiJson("/api/drive/scan", {
      method: "POST",
      body: JSON.stringify({ excluded_folders: excludedFolders, selected_ids: selectedIds }),
    });
    state.scanResult = scanData;

    const files = scanData.files || [];
    appendLog(
      "INFO",
      `Discovered ${files.length} file(s) across ${scanData.folders?.length || 0} folder(s).`
    );

    if (files.length === 0) {
      clearProgressMeta();
      setProgress("Completed", 100, "No eligible files were found to organize.", "done");
      return;
    }

    const snippetTargets = files.filter((f) => f.needs_snippet);
    const snippetMap = new Map();
    const snippetChunkSize = 15;
    if (snippetTargets.length > 0) {
      appendLog("INFO", `Reading text snippets for ${snippetTargets.length} document file(s)...`);
      const totalSnippetChunks = Math.ceil(snippetTargets.length / snippetChunkSize);
      const snippetDurations = [];
      for (let i = 0; i < snippetTargets.length; i += snippetChunkSize) {
        const chunkIdx = Math.floor(i / snippetChunkSize);
        const chunk = snippetTargets.slice(i, i + snippetChunkSize);
        const readCount = Math.min(i + chunk.length, snippetTargets.length);
        const pct = 15 + (readCount / snippetTargets.length) * 25;
        setProgress(
          "Extracting snippets",
          pct,
          `Extracting content snippets (${readCount}/${snippetTargets.length})...`
        );
        setProgressMeta(
          `Reading text snippets (${readCount} of ${snippetTargets.length})`,
          computeRollingEtaLabel(snippetDurations, totalSnippetChunks - chunkIdx)
        );
        const snippetStart = performance.now();
        const snippetRes = await apiJson("/api/drive/snippets", {
          method: "POST",
          body: JSON.stringify({
            items: chunk.map((f) => ({
              file_id: f.file_id,
              original_name: f.original_name,
              mime_type: f.mime_type,
              size_bytes: f.size_bytes,
            })),
          }),
        });
        snippetDurations.push(performance.now() - snippetStart);
        Object.entries(snippetRes.snippets || {}).forEach(([id, text]) => snippetMap.set(id, text));
      }
      appendLog("INFO", `Finished reading text snippets for ${snippetTargets.length} file(s).`);
    } else {
      appendLog("INFO", "No document files required text snippet extraction.");
    }

    const filesWithSnippets = files.map((f) => ({
      ...f,
      text_snippet: snippetMap.get(f.file_id) || "",
    }));

    const batchSize = getBatchSizeForProvider(providerCfg.provider);
    const totalBatches = Math.ceil(filesWithSnippets.length / batchSize);
    const knownSubfolders = [];
    const seenPairs = new Set();
    const decisions = [];
    const providerLabel = formatProviderLabel(providerCfg);
    const batchDurations = [];

    for (let batchIdx = 0; batchIdx < totalBatches; batchIdx++) {
      const batchNumber = batchIdx + 1;
      const start = batchIdx * batchSize;
      const batch = filesWithSnippets.slice(start, start + batchSize);
      const pct = 42 + (batchIdx / totalBatches) * 44;
      const stepLabel = `Classifying batch ${batchNumber} of ${totalBatches}`;
      setProgress(
        "Classifying in browser",
        pct,
        `Classifying batch ${batchNumber}/${totalBatches} via ${providerCfg.provider}...`
      );
      setProgressMeta(
        stepLabel,
        computeRollingEtaLabel(batchDurations, totalBatches - batchIdx)
      );
      appendLog(
        "INFO",
        `Starting batch ${batchNumber} of ${totalBatches} (${batch.length} file(s)) via ${providerLabel}...`
      );

      const batchStart = performance.now();
      const batchMap = await invokeClientLlmBatch(
        batch,
        knownSubfolders,
        providerCfg,
        batchNumber,
        (waitMs) => {
          const recent = batchDurations.slice(-5);
          const avgRemaining =
            recent.length > 0
              ? (recent.reduce((sum, v) => sum + v, 0) / recent.length) *
                Math.max(0, totalBatches - batchIdx - 1)
              : 0;
          setProgressMeta(stepLabel, formatEtaRemaining(waitMs + avgRemaining));
        }
      );

      if (batchMap.size > 0) {
        appendLog(
          "INFO",
          `Completed batch ${batchNumber} of ${totalBatches} (${batchMap.size} of ${batch.length} file(s) classified via ${providerLabel}).`
        );
      } else {
        appendLog("WARN", `Batch ${batchNumber} of ${totalBatches} fell back to Needs Review.`);
      }

      batch.forEach((item, localIdx) => {
        const decision = batchMap.get(localIdx) || {
          index: localIdx,
          main_folder: "Needs Review",
          subfolder: "",
          clean_filename: item.original_name,
        };
        const globalIdx = start + localIdx;
        decisions.push({
          index: globalIdx,
          main_folder: decision.main_folder,
          subfolder: decision.subfolder,
          clean_filename: decision.clean_filename,
        });
        if (decision.main_folder !== "Archive" && decision.subfolder) {
          const key = `${decision.main_folder.toLowerCase()}::${decision.subfolder.toLowerCase()}`;
          if (!seenPairs.has(key)) {
            seenPairs.add(key);
            knownSubfolders.push([decision.main_folder, decision.subfolder]);
          }
        }
      });

      let pacingMs = 0;
      if (batchIdx + 1 < totalBatches) {
        if (providerCfg.provider === "gemini") {
          pacingMs = 4000;
        } else if (
          providerCfg.provider === "openrouter" &&
          providerCfg.model.toLowerCase().endsWith(":free")
        ) {
          pacingMs = 3500;
        }
      }

      batchDurations.push(performance.now() - batchStart + pacingMs);

      if (pacingMs > 0) {
        setProgressMeta(
          `Pacing before batch ${batchNumber + 1} of ${totalBatches}`,
          computeRollingEtaLabel(batchDurations, totalBatches - batchIdx - 1)
        );
        await sleep(pacingMs);
      }
    }

    setProgress("Finalizing plan", 92, "Applying Archive, >=2 subfolder, and filename rules...");
    setProgressMeta("Generating organization plan", "About 1s remaining");
    appendLog("INFO", "Building final organization plan and checking filename rules...");
    const planRes = await apiJson("/api/drive/plan", {
      method: "POST",
      body: JSON.stringify({ files, decisions }),
    });

    state.planItems = planRes.items || [];
    state.planItems.forEach((item) => state.selectedFileIds.add(item.file_id));
    saveDryRunToStorage();
    renderPlanTable();

    clearProgressMeta();
    const summary = `Dry run complete, ${state.planItems.length} files ready (${planRes.renamed_count} renamed). Uncheck any files to skip, then click Apply Changes.`;
    setProgress("Dry Run Ready", 100, summary, "done");
    appendLog(
      "INFO",
      `Plan summary ready for ${state.planItems.length} file(s) with ${planRes.renamed_count} rename(s) proposed.`
    );
  } catch (err) {
    clearProgressMeta();
    setProgress("Error", 100, err.message || "Dry Run failed.", "error");
    appendLog("ERROR", err.message || "Dry Run failed.");
  } finally {
    clearProgressMeta();
    state.isBusy = false;
    updateActionButtons();
  }
}

async function applyLiveChanges() {
  const selectedItems = state.planItems.filter(
    (item) => item.status !== "MOVED" && state.selectedFileIds.has(item.file_id)
  );
  if (selectedItems.length === 0 || !state.scanResult) {
    return;
  }

  state.isBusy = true;
  updateActionButtons();
  resetRunLogs();
  const totalChunks = Math.ceil(selectedItems.length / APPLY_CHUNK_SIZE);
  const chunkDurations = [];
  let totalApplied = 0;
  let totalTrashedFolders = 0;
  appendLog(
    "INFO",
    `Starting live apply for ${selectedItems.length} selected file(s) in ${totalChunks} chunk(s)...`
  );

  try {
    for (let chunkIdx = 0; chunkIdx < totalChunks; chunkIdx++) {
      const chunkNum = chunkIdx + 1;
      const start = chunkIdx * APPLY_CHUNK_SIZE;
      const chunk = selectedItems.slice(start, start + APPLY_CHUNK_SIZE);
      const isLastChunk = chunkNum === totalChunks;
      const pct = Math.round(((chunkIdx + 0.5) / totalChunks) * 95);
      setProgress(
        "Applying changes",
        pct,
        `Applying chunk ${chunkNum}/${totalChunks} (${chunk.length} file(s))...`
      );
      setProgressMeta(
        `Moving files chunk ${chunkNum} of ${totalChunks}`,
        computeRollingEtaLabel(chunkDurations, totalChunks - chunkIdx)
      );

      const chunkStart = performance.now();
      const sanitizedChunk = chunk.map((item) => ({
        ...item,
        proposed_main_folder: sanitize_drive_name(item.proposed_main_folder, false, { isFolder: true }),
        proposed_subfolder: item.proposed_subfolder
          ? sanitize_drive_name(item.proposed_subfolder, false, { isFolder: true })
          : "",
      }));
      const res = await apiJson("/api/drive/apply", {
        method: "POST",
        body: JSON.stringify({
          confirmed: true,
          root_id: state.scanResult.root_id,
          root_existing_names: state.scanResult.root_existing_names || [],
          folders: isLastChunk ? state.scanResult.folders || [] : [],
          selected_items: sanitizedChunk,
        }),
      });
      chunkDurations.push(performance.now() - chunkStart);

      totalApplied += Number(res.applied_count || 0);
      totalTrashedFolders += Number(res.trashed_folder_count || 0);

      const appliedById = new Map((res.items || []).map((row) => [row.file_id, row]));
      state.planItems = state.planItems.map((item) => {
        const updated = appliedById.get(item.file_id);
        if (!updated) {
          return item;
        }
        if (updated.status === "MOVED") {
          state.selectedFileIds.delete(item.file_id);
        } else if (updated.status === "FAILED" && updated.error_reason) {
          appendLog("ERROR", `${item.original_filename}: ${updated.error_reason}`);
        }
        return {
          ...item,
          status: updated.status,
          error_reason: updated.error_reason || "",
        };
      });
      saveDryRunToStorage();
      renderPlanTable();
      appendLog("INFO", `Moved ${totalApplied} of ${selectedItems.length} files`);
      if (isLastChunk && totalTrashedFolders > 0) {
        appendLog("INFO", `Moved ${totalTrashedFolders} empty folder(s) to Trash.`);
      }
    }

    clearProgressMeta();
    const doneMsg = `Changes applied, ${totalApplied} file(s) moved and ${totalTrashedFolders} empty folder(s) moved to Trash.`;
    setProgress("Completed", 100, doneMsg, "done");
    appendLog("INFO", doneMsg);
  } catch (err) {
    clearProgressMeta();
    renderPlanTable();
    setProgress("Error", 100, err.message || "Live apply failed.", "error");
    appendLog("ERROR", err.message || "Live apply failed.");
  } finally {
    clearProgressMeta();
    state.isBusy = false;
    updateActionButtons();
  }
}

function downloadPlanCsv() {
  if (state.planItems.length === 0) {
    return;
  }
  const columns = [
    "file_id",
    "original_filename",
    "original_folder_path",
    "proposed_main_folder",
    "proposed_subfolder",
    "proposed_full_folder_path",
    "proposed_filename",
    "renamed",
    "status",
  ];
  const escapeCsv = (val) => `"${String(val ?? "").replace(/"/g, '""')}"`;
  const lines = [
    columns.join(","),
    ...state.planItems.map((row) => columns.map((col) => escapeCsv(row[col])).join(",")),
  ];
  const blob = new Blob([lines.join("\n")], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "drive_cleanup_plan.csv";
  link.click();
  URL.revokeObjectURL(url);
}

function bindEvents() {
  els.providerTabs.forEach((btn, idx) => {
    btn.addEventListener("click", () => selectProvider(btn.dataset.provider));
    btn.addEventListener("keydown", (event) => {
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      event.preventDefault();
      const nextIdx =
        event.key === "ArrowRight"
          ? (idx + 1) % els.providerTabs.length
          : (idx - 1 + els.providerTabs.length) % els.providerTabs.length;
      const nextBtn = els.providerTabs[nextIdx];
      selectProvider(nextBtn.dataset.provider);
      nextBtn.focus();
    });
  });

  els.geminiApiKeyInput.addEventListener("input", () => {
    localStorage.setItem(STORAGE_KEYS.geminiKey, els.geminiApiKeyInput.value.trim());
  });
  const saveGeminiModel = () => {
    localStorage.setItem(STORAGE_KEYS.geminiModel, els.geminiModelSelect.value.trim());
  };
  els.geminiModelSelect.addEventListener("input", saveGeminiModel);
  els.geminiModelSelect.addEventListener("change", saveGeminiModel);

  els.openrouterApiKeyInput.addEventListener("input", () => {
    localStorage.setItem(STORAGE_KEYS.openrouterKey, els.openrouterApiKeyInput.value.trim());
  });
  els.openrouterModelInput.addEventListener("input", () => {
    localStorage.setItem(STORAGE_KEYS.openrouterModel, els.openrouterModelInput.value.trim());
  });

  els.ollamaUrlInput.addEventListener("input", () => {
    localStorage.setItem(STORAGE_KEYS.ollamaUrl, els.ollamaUrlInput.value.trim());
  });
  els.ollamaModelSelect.addEventListener("change", () => {
    localStorage.setItem(STORAGE_KEYS.ollamaModel, els.ollamaModelSelect.value);
  });
  els.testOllamaBtn.addEventListener("click", testOllamaConnection);
  els.toggleOllamaTipBtn.addEventListener("click", () => {
    els.ollamaCorsTip.classList.toggle("hidden");
  });

  els.excludedFoldersInput.addEventListener("input", () => {
    els.excludedFoldersInput.dataset.edited = "true";
  });

  els.clearKeysBtn.addEventListener("click", () => {
    localStorage.removeItem(STORAGE_KEYS.geminiKey);
    localStorage.removeItem(STORAGE_KEYS.openrouterKey);
    els.geminiApiKeyInput.value = "";
    els.openrouterApiKeyInput.value = "";
    appendLog("INFO", "Cleared saved browser API keys from localStorage.");
  });

  els.signOutBtn.addEventListener("click", async () => {
    await fetch("/auth/logout", { method: "POST", credentials: "same-origin" });
    state.planItems = [];
    state.selectedFileIds.clear();
    state.selectedPickerItems = [];
    clearSavedDryRun();
    clearProgressMeta();
    if (els.logDetails) {
      els.logDetails.open = false;
    }
    updatePickerSummary();
    renderPlanTable();
    await fetchRuntimeConfig();
  });

  els.logFeed.addEventListener("scroll", () => {
    const distanceFromBottom =
      els.logFeed.scrollHeight - els.logFeed.scrollTop - els.logFeed.clientHeight;
    state.logStickToBottom = distanceFromBottom <= 24;
  });

  els.openPickerBtn.addEventListener("click", openGooglePicker);
  els.clearPickerBtn.addEventListener("click", () => {
    state.selectedPickerItems = [];
    updatePickerSummary();
  });

  els.dryRunBtn.addEventListener("click", runDryRunPreview);
  els.downloadCsvBtn.addEventListener("click", downloadPlanCsv);
  if (els.restoreDryRunBtn) {
    els.restoreDryRunBtn.addEventListener("click", restoreLastDryRun);
  }
  els.folderFilterSelect.addEventListener("change", renderPlanTable);
  els.searchInput.addEventListener("input", renderPlanTable);

  const openConfirmModal = () => {
    const count = state.planItems.filter(
      (item) => item.status !== "MOVED" && state.selectedFileIds.has(item.file_id)
    ).length;
    if (count === 0) return;
    state.modalReturnFocus = document.activeElement;
    els.confirmBody.textContent =
      `This will flatten and organize ${count} checked file(s) into clean Title Case folders ` +
      "in your Google Drive, and trash any folders left completely empty.";
    els.confirmModal.classList.add("open");
    els.cancelLiveBtn.focus();
  };

  const closeConfirmModal = ({ restoreFocus = true } = {}) => {
    els.confirmModal.classList.remove("open");
    if (restoreFocus && state.modalReturnFocus && typeof state.modalReturnFocus.focus === "function") {
      state.modalReturnFocus.focus();
    }
    state.modalReturnFocus = null;
  };

  els.applyLiveBtn.addEventListener("click", openConfirmModal);

  els.cancelLiveBtn.addEventListener("click", () => closeConfirmModal({ restoreFocus: true }));
  els.confirmLiveBtn.addEventListener("click", () => {
    closeConfirmModal({ restoreFocus: false });
    applyLiveChanges();
  });
  els.confirmModal.addEventListener("click", (event) => {
    if (event.target === els.confirmModal) {
      closeConfirmModal({ restoreFocus: true });
    }
  });

  document.addEventListener("keydown", (event) => {
    if (els.confirmModal.classList.contains("open")) {
      if (event.key === "Escape") {
        event.preventDefault();
        closeConfirmModal({ restoreFocus: true });
        return;
      }
      if (event.key === "Tab") {
        const focusables = [els.cancelLiveBtn, els.confirmLiveBtn];
        const idx = focusables.indexOf(document.activeElement);
        event.preventDefault();
        if (event.shiftKey) {
          const prev = idx <= 0 ? focusables[focusables.length - 1] : focusables[idx - 1];
          prev.focus();
        } else {
          const next = idx === -1 || idx === focusables.length - 1 ? focusables[0] : focusables[idx + 1];
          next.focus();
        }
        return;
      }
    }

    if (event.key === "Escape") {
      if (document.activeElement === els.searchInput) {
        els.searchInput.blur();
      }
      return;
    }

    if (
      event.key === "/" &&
      !event.ctrlKey &&
      !event.metaKey &&
      !event.altKey &&
      !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)
    ) {
      event.preventDefault();
      els.searchInput.focus();
      els.searchInput.select();
    }
  });
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    sanitize_drive_name,
    sanitizeDriveName,
    trimSnippet,
    getBatchSizeForProvider,
    buildLlmMessages,
    extractJsonObject,
  };
} else {
  populateFolderFilter();
  restoreLocalSettings();
  bindEvents();
  fetchRuntimeConfig();
}
