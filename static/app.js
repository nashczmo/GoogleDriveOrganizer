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

const BATCH_JSON_SCHEMA = {
  type: "object",
  properties: {
    items: {
      type: "array",
      items: {
        type: "object",
        properties: {
          index: { type: "integer" },
          main_folder: { type: "string", enum: ALLOWED_TOP_FOLDERS },
          subfolder: { type: "string" },
          clean_filename: { type: "string" },
        },
        required: ["index", "main_folder", "subfolder", "clean_filename"],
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
          index: { type: "INTEGER" },
          main_folder: { type: "STRING", enum: ALLOWED_TOP_FOLDERS },
          subfolder: { type: "STRING" },
          clean_filename: { type: "STRING" },
        },
        required: ["index", "main_folder", "subfolder", "clean_filename"],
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
};

const els = {
  authErrorBanner: document.getElementById("authErrorBanner"),
  scopeModeBadge: document.getElementById("scopeModeBadge"),
  authBadge: document.getElementById("authBadge"),
  signedOutPanel: document.getElementById("signedOutPanel"),
  signInBtn: document.getElementById("signInBtn"),
  oauthSetupHint: document.getElementById("oauthSetupHint"),
  signedInPanel: document.getElementById("signedInPanel"),
  signOutBtn: document.getElementById("signOutBtn"),
  excludedFoldersInput: document.getElementById("excludedFoldersInput"),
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
  phasePill: document.getElementById("phasePill"),
  progressMessage: document.getElementById("progressMessage"),
  progressPct: document.getElementById("progressPct"),
  progressFill: document.getElementById("progressFill"),
  logFeed: document.getElementById("logFeed"),
  planMeta: document.getElementById("planMeta"),
  folderFilterSelect: document.getElementById("folderFilterSelect"),
  searchInput: document.getElementById("searchInput"),
  tableContainer: document.getElementById("tableContainer"),
  confirmModal: document.getElementById("confirmModal"),
  confirmBody: document.getElementById("confirmBody"),
  cancelLiveBtn: document.getElementById("cancelLiveBtn"),
  confirmLiveBtn: document.getElementById("confirmLiveBtn"),
};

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
  pickerApiPromise: null,
};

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
  el.className = "badge " + stateClass;
  el.innerHTML = `<span class="dot"></span><span>${escapeHtml(text)}</span>`;
}

function appendLog(level, message) {
  const now = new Date();
  const time = now.toTimeString().slice(0, 8);
  state.logs.push({ time, level, message });
  if (state.logs.length > 150) {
    state.logs.shift();
  }
  els.logFeed.innerHTML = state.logs
    .map((entry) => {
      const cls = entry.level === "ERROR" ? "log-line error" : "log-line";
      return `<div class="${cls}"><span class="log-time">${escapeHtml(entry.time)}</span>${escapeHtml(entry.message)}</div>`;
    })
    .join("");
  els.logFeed.scrollTop = els.logFeed.scrollHeight;
}

function setProgress(phase, percent, message, tone = "active") {
  const clamped = Math.max(0, Math.min(100, Math.round(percent)));
  els.phasePill.textContent = phase;
  els.phasePill.className = "phase-pill";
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

function updateActionButtons() {
  const authed = Boolean(state.config && state.config.authenticated);
  els.dryRunBtn.disabled = state.isBusy || !authed;
  els.applyLiveBtn.disabled =
    state.isBusy || !authed || state.planItems.length === 0 || state.selectedFileIds.size === 0;
  els.downloadCsvBtn.classList.toggle("hidden", state.planItems.length === 0);
}

function selectProvider(provider) {
  state.provider = ["gemini", "openrouter", "ollama"].includes(provider) ? provider : "gemini";
  localStorage.setItem(STORAGE_KEYS.provider, state.provider);

  els.providerTabs.forEach((btn) => {
    const active = btn.dataset.provider === state.provider;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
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
      setBadge(els.scopeModeBadge, "ready", "Public · Picker");
    } else {
      setBadge(els.scopeModeBadge, "warn", "Testing · Full Drive");
    }

    if (cfg.authenticated) {
      const label = cfg.user_email || "Connected";
      setBadge(els.authBadge, "ready", label);
      els.signedOutPanel.classList.add("hidden");
      els.signedInPanel.classList.remove("hidden");
      els.pickerGroup.classList.toggle("hidden", !cfg.picker_enabled);
      els.progressMessage.textContent = cfg.picker_enabled
        ? "Select files via Google Picker, then run a dry run."
        : "Authenticated. Run Dry Run to scan and classify files.";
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
    count === 0 ? "No items selected" : `${count} item${count === 1 ? "" : "s"} selected`;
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
    const docsView = new window.google.picker.DocsView(window.google.picker.ViewId.DOCS)
      .setIncludeFolders(true)
      .setSelectFolderEnabled(true);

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
      els.ollamaStatusText.textContent = `Connected · ${models.length} model(s) detected.`;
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
    "You are an expert personal file organizer. Classify each file into EXACTLY ONE " +
    "allowed top-level folder:\n" +
    ALLOWED_TOP_FOLDERS.map((f) => `- ${f}`).join("\n") +
    "\n\nRules:\n" +
    "1. NEVER use numbers, numeric prefixes, course codes, or underscores (_) in any " +
    "folder or subfolder name.\n" +
    "2. Use clean Title Case for `subfolder` (e.g., 'Graduation Photos', " +
    "'Project DANILO', 'Computer Science'). Leave `subfolder` as '' when unsure or unrelated.\n" +
    "3. Reuse existing (main_folder, subfolder) pairs when files belong to the same event, " +
    "course, or project.\n" +
    "4. For `clean_filename`, provide a short descriptive Title Case phrase (no underscores, " +
    "no date prefix, no extension) if it looks like a messy camera or scan file; otherwise " +
    "return the original filename.\n" +
    '5. Respond ONLY with valid JSON of the exact shape: {"items": [{"index": 0, ' +
    '"main_folder": "...", "subfolder": "...", "clean_filename": "..."}]}.';

  const summaries = batchItems.map((item, idx) => ({
    index: idx,
    filename: item.original_name,
    mime_type: item.mime_type,
    original_folder_hint: item.original_folder_hint,
    created_date: item.created_date,
    size_bytes: item.size_bytes,
    text_snippet: (item.text_snippet || "").slice(0, 500),
  }));

  const userPayload = {
    existing_event_or_topic_subfolders: knownSubfolders
      .slice(-50)
      .map(([main_folder, subfolder]) => ({ main_folder, subfolder })),
    files: summaries,
  };

  return [
    { role: "system", content: systemPrompt },
    { role: "user", content: JSON.stringify(userPayload) },
  ];
}

function extractJsonObject(rawContent) {
  let cleaned = String(rawContent || "")
    .replace(/<think>[\s\S]*?<\/think>/g, "")
    .trim();
  if (cleaned.startsWith("```")) {
    cleaned = cleaned.replace(/^```(?:json)?\s*/i, "").replace(/\s*```$/, "");
  }
  const start = cleaned.indexOf("{");
  const end = cleaned.lastIndexOf("}");
  if (start !== -1 && end > start) {
    cleaned = cleaned.slice(start, end + 1);
  }
  const parsed = JSON.parse(cleaned);
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new Error("LLM JSON root must be an object.");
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
    payload = {
      ...payload,
      generationConfig: { responseMimeType: "application/json", temperature: 0.1 },
    };
    res = await fetch(url, { method: "POST", headers, body: JSON.stringify(payload) });
  }
  if (!res.ok) {
    throw new Error(`Gemini HTTP ${res.status}`);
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
    throw new Error(`OpenRouter HTTP ${res.status}`);
  }
  const body = await res.json();
  const content = body?.choices?.[0]?.message?.content || "";
  return extractJsonObject(content);
}

async function callOllamaBatch(messages, baseUrl, model) {
  const url = `${baseUrl.replace(/\/+$/, "")}/api/chat`;
  let payload = {
    model,
    messages,
    stream: false,
    format: BATCH_JSON_SCHEMA,
    options: { num_ctx: 4096, temperature: 0.1 },
    think: false,
  };

  let res;
  try {
    res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  } catch (err) {
    els.ollamaCorsTip.classList.remove("hidden");
    throw err;
  }

  if (res.status === 400 && "think" in payload) {
    const { think, ...withoutThink } = payload;
    payload = withoutThink;
    res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  }
  if (res.status === 400) {
    payload = { ...payload, format: "json" };
    res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  }
  if (!res.ok) {
    throw new Error(`Ollama HTTP ${res.status}`);
  }
  const body = await res.json();
  return extractJsonObject(body?.message?.content || "");
}

async function invokeClientLlmBatch(batchItems, knownSubfolders, providerCfg) {
  const messages = buildLlmMessages(batchItems, knownSubfolders);
  let lastError = null;

  for (let attempt = 0; attempt < 3; attempt++) {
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
      for (const entry of entries) {
        if (entry && Number.isInteger(entry.index) && entry.index >= 0 && entry.index < batchItems.length) {
          mapped.set(entry.index, {
            index: entry.index,
            main_folder: String(entry.main_folder || "Needs Review").trim(),
            subfolder: String(entry.subfolder || "").trim(),
            clean_filename: String(entry.clean_filename || "").trim(),
          });
        }
      }
      return mapped;
    } catch (err) {
      lastError = err;
      if (attempt < 2) {
        const delayMs = 1500 * Math.pow(2, attempt);
        appendLog("WARN", `LLM batch attempt ${attempt + 1} failed (${err.message}). Retrying...`);
        await sleep(delayMs);
      }
    }
  }

  appendLog("ERROR", `LLM batch failed (${lastError?.message || "unknown error"}); using Needs Review fallback.`);
  return new Map();
}

function getValidatedProviderConfig() {
  if (state.provider === "gemini") {
    const apiKey = els.geminiApiKeyInput.value.trim();
    const model = els.geminiModelSelect.value.trim();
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

function renderFilenameDiff(origName, newName) {
  const orig = String(origName ?? "");
  const next = String(newName ?? "");
  if (orig === next) {
    return {
      origHtml: escapeHtml(orig),
      newHtml: `<span class="diff-unchanged">${escapeHtml(next)}</span>`,
      changed: false,
    };
  }

  let prefixLen = 0;
  const minLen = Math.min(orig.length, next.length);
  while (prefixLen < minLen && orig[prefixLen] === next[prefixLen]) {
    prefixLen++;
  }

  let suffixLen = 0;
  while (
    suffixLen < minLen - prefixLen &&
    orig[orig.length - 1 - suffixLen] === next[next.length - 1 - suffixLen]
  ) {
    suffixLen++;
  }

  const origPrefix = orig.slice(0, prefixLen);
  const origMid = orig.slice(prefixLen, orig.length - suffixLen);
  const origSuffix = suffixLen > 0 ? orig.slice(orig.length - suffixLen) : "";

  const newPrefix = next.slice(0, prefixLen);
  const newMid = next.slice(prefixLen, next.length - suffixLen);
  const newSuffix = suffixLen > 0 ? next.slice(next.length - suffixLen) : "";

  const origHtml =
    escapeHtml(origPrefix) +
    (origMid ? `<span class="diff-del">${escapeHtml(origMid)}</span>` : "") +
    escapeHtml(origSuffix);

  const newHtml =
    escapeHtml(newPrefix) +
    (newMid ? `<span class="diff-add">${escapeHtml(newMid)}</span>` : "") +
    escapeHtml(newSuffix);

  return { origHtml, newHtml, changed: true };
}

function renderFolderPath(pathStr) {
  const parts = String(pathStr ?? "")
    .split("/")
    .map((p) => p.trim())
    .filter(Boolean);
  if (parts.length === 0) {
    return `<span class="dest-path">${escapeHtml(pathStr)}</span>`;
  }
  const inner = parts
    .map((part) => `<span>${escapeHtml(part)}</span>`)
    .join('<span class="path-sep" aria-hidden="true">/</span>');
  return `<span class="dest-path">${inner}</span>`;
}

function renderPlanTable() {
  if (state.planItems.length === 0) {
    state.lastClickedIndex = null;
    els.planMeta.textContent = "0 selected · awaiting scan";
    els.tableContainer.innerHTML =
      '<div class="empty-state">' +
      '<p class="empty-title">No scan results yet</p>' +
      '<p class="empty-desc">Configure your Drive scope and AI provider in the left rail, then select Run Dry Run to review renames and destination paths.</p>' +
      "</div>";
    updateActionButtons();
    return;
  }

  const filtered = getFilteredPlanItems();
  const checkedTotal = state.selectedFileIds.size;
  els.planMeta.textContent = `${checkedTotal} of ${state.planItems.length} selected · showing ${filtered.length}`;

  if (filtered.length === 0) {
    els.tableContainer.innerHTML =
      '<div class="empty-state">' +
      '<p class="empty-title">No matching files</p>' +
      '<p class="empty-desc">Adjust your search query or folder filter to view proposed file moves.</p>' +
      "</div>";
    updateActionButtons();
    return;
  }

  const allFilteredChecked = filtered.every((item) => state.selectedFileIds.has(item.file_id));
  const rowsHtml = filtered
    .map((item, idx) => {
      const isChecked = state.selectedFileIds.has(item.file_id);
      const checked = isChecked ? "checked" : "";
      const diff = renderFilenameDiff(item.original_filename, item.proposed_filename);
      const origHint =
        item.original_folder_path && item.original_folder_path !== "(Root)"
          ? `<span class="file-sub">from ${escapeHtml(item.original_folder_path)}</span>`
          : "";
      const statusNote =
        item.status === "MOVED" ? '<span class="status-tag">Applied</span>' : "";
      const rowClass = isChecked ? "" : ' class="is-unchecked"';
      const arrowClass = diff.changed ? "col-arrow changed" : "col-arrow";
      return `
        <tr${rowClass} data-row-index="${idx}" data-file-id="${escapeHtml(item.file_id)}">
          <td class="col-check">
            <input type="checkbox" class="row-check" data-row-index="${idx}" data-file-id="${escapeHtml(item.file_id)}" ${checked} aria-label="Select ${escapeHtml(item.original_filename)}">
          </td>
          <td class="mono-cell">${diff.origHtml}${origHint}</td>
          <td class="${arrowClass}" aria-hidden="true">&rarr;</td>
          <td class="mono-cell">${diff.newHtml}${statusNote}</td>
          <td>${renderFolderPath(item.proposed_full_folder_path)}</td>
        </tr>
      `;
    })
    .join("");

  els.tableContainer.innerHTML = `
    <table>
      <thead>
        <tr>
          <th class="col-check">
            <input type="checkbox" id="selectAllCheckbox" ${allFilteredChecked ? "checked" : ""} aria-label="Select all visible files">
          </th>
          <th>Original Name</th>
          <th class="col-arrow" aria-hidden="true"></th>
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
        if (!target) continue;
        if (checked) {
          state.selectedFileIds.add(target.file_id);
        } else {
          state.selectedFileIds.delete(target.file_id);
        }
      }
    } else {
      const target = filtered[idx];
      if (target) {
        if (checked) {
          state.selectedFileIds.add(target.file_id);
        } else {
          state.selectedFileIds.delete(target.file_id);
        }
      }
    }
    state.lastClickedIndex = idx;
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
        if (selectAllEl.checked) {
          state.selectedFileIds.add(item.file_id);
        } else {
          state.selectedFileIds.delete(item.file_id);
        }
      });
      renderPlanTable();
      const restored = document.getElementById("selectAllCheckbox");
      if (restored) restored.focus({ preventScroll: true });
    });
  }

  els.tableContainer.querySelectorAll(".row-check").forEach((checkbox) => {
    checkbox.addEventListener("click", (event) => {
      event.stopPropagation();
      const idx = Number(checkbox.dataset.rowIndex);
      applySelectionRange(idx, checkbox.checked, event.shiftKey);
    });
  });

  els.tableContainer.querySelectorAll("tbody tr").forEach((row) => {
    row.addEventListener("click", (event) => {
      if (event.target.closest("input, a, button")) {
        return;
      }
      const idx = Number(row.dataset.rowIndex);
      const id = row.dataset.fileId;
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
    alert("Choose at least one file or folder with Google Picker before running Dry Run.");
    return;
  }

  state.isBusy = true;
  state.logs = [];
  state.planItems = [];
  state.selectedFileIds.clear();
  renderPlanTable();
  updateActionButtons();

  try {
    const excludedFolders = els.excludedFoldersInput.value
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    const selectedIds = state.selectedPickerItems.map((item) => item.id);

    setProgress("Scanning Drive", 10, "Scanning Google Drive files and folders...");
    appendLog("INFO", "Scanning Google Drive...");
    const scanData = await apiJson("/api/drive/scan", {
      method: "POST",
      body: JSON.stringify({ excluded_folders: excludedFolders, selected_ids: selectedIds }),
    });
    state.scanResult = scanData;

    const files = scanData.files || [];
    appendLog(
      "INFO",
      `Found ${files.length} file(s) across ${scanData.folders?.length || 0} folder(s).`
    );

    if (files.length === 0) {
      setProgress("Completed", 100, "No eligible files were found to organize.", "done");
      return;
    }

    const snippetTargets = files.filter((f) => f.needs_snippet);
    const snippetMap = new Map();
    const snippetChunkSize = 15;
    for (let i = 0; i < snippetTargets.length; i += snippetChunkSize) {
      const chunk = snippetTargets.slice(i, i + snippetChunkSize);
      const pct = 15 + ((i + chunk.length) / Math.max(1, snippetTargets.length)) * 25;
      setProgress(
        "Extracting snippets",
        pct,
        `Extracting content snippets (${Math.min(i + chunk.length, snippetTargets.length)}/${snippetTargets.length})...`
      );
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
      Object.entries(snippetRes.snippets || {}).forEach(([id, text]) => snippetMap.set(id, text));
    }

    const filesWithSnippets = files.map((f) => ({
      ...f,
      text_snippet: snippetMap.get(f.file_id) || "",
    }));

    const batchSize = state.config?.batch_size || 15;
    const totalBatches = Math.ceil(filesWithSnippets.length / batchSize);
    const knownSubfolders = [];
    const seenPairs = new Set();
    const decisions = [];

    for (let batchIdx = 0; batchIdx < totalBatches; batchIdx++) {
      const start = batchIdx * batchSize;
      const batch = filesWithSnippets.slice(start, start + batchSize);
      const pct = 42 + (batchIdx / totalBatches) * 44;
      setProgress(
        "Classifying in browser",
        pct,
        `Classifying batch ${batchIdx + 1}/${totalBatches} via ${providerCfg.provider}...`
      );
      appendLog("INFO", `Classifying batch ${batchIdx + 1}/${totalBatches} (${batch.length} files) in browser...`);

      const batchMap = await invokeClientLlmBatch(batch, knownSubfolders, providerCfg);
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

      if (providerCfg.provider === "gemini" && batchIdx + 1 < totalBatches) {
        await sleep(4000);
      }
    }

    setProgress("Finalizing plan", 92, "Applying Archive, >=2 subfolder, and filename rules...");
    const planRes = await apiJson("/api/drive/plan", {
      method: "POST",
      body: JSON.stringify({ files, decisions }),
    });

    state.planItems = planRes.items || [];
    state.planItems.forEach((item) => state.selectedFileIds.add(item.file_id));
    renderPlanTable();

    const summary = `Dry Run complete — ${state.planItems.length} files ready (${planRes.renamed_count} rename(s)). Uncheck any files you want to skip, then click Apply Live Changes.`;
    setProgress("Dry Run Ready", 100, summary, "done");
    appendLog("INFO", summary);
  } catch (err) {
    setProgress("Error", 100, err.message || "Dry Run failed.", "error");
    appendLog("ERROR", err.message || "Dry Run failed.");
  } finally {
    state.isBusy = false;
    updateActionButtons();
  }
}

async function applyLiveChanges() {
  const selectedItems = state.planItems.filter((item) => state.selectedFileIds.has(item.file_id));
  if (selectedItems.length === 0 || !state.scanResult) {
    return;
  }

  state.isBusy = true;
  updateActionButtons();
  setProgress("Applying changes", 45, `Organizing ${selectedItems.length} selected file(s) in Google Drive...`);
  appendLog("INFO", `Applying live changes for ${selectedItems.length} selected file(s)...`);

  try {
    const res = await apiJson("/api/drive/apply", {
      method: "POST",
      body: JSON.stringify({
        confirmed: true,
        root_id: state.scanResult.root_id,
        root_existing_names: state.scanResult.root_existing_names || [],
        folders: state.scanResult.folders || [],
        selected_items: selectedItems,
      }),
    });

    const appliedById = new Map((res.items || []).map((row) => [row.file_id, row]));
    state.planItems = state.planItems.map((item) => {
      const updated = appliedById.get(item.file_id);
      return updated ? { ...item, status: updated.status } : item;
    });
    renderPlanTable();

    const doneMsg = `Live organization complete — ${res.applied_count} file(s) moved, ${res.trashed_folder_count} empty folder(s) trashed.`;
    setProgress("Completed", 100, doneMsg, "done");
    appendLog("INFO", doneMsg);
  } catch (err) {
    setProgress("Error", 100, err.message || "Live apply failed.", "error");
    appendLog("ERROR", err.message || "Live apply failed.");
  } finally {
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
  els.geminiModelSelect.addEventListener("change", () => {
    localStorage.setItem(STORAGE_KEYS.geminiModel, els.geminiModelSelect.value);
  });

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
    updatePickerSummary();
    renderPlanTable();
    await fetchRuntimeConfig();
  });

  els.openPickerBtn.addEventListener("click", openGooglePicker);
  els.clearPickerBtn.addEventListener("click", () => {
    state.selectedPickerItems = [];
    updatePickerSummary();
  });

  els.dryRunBtn.addEventListener("click", runDryRunPreview);
  els.downloadCsvBtn.addEventListener("click", downloadPlanCsv);
  els.folderFilterSelect.addEventListener("change", renderPlanTable);
  els.searchInput.addEventListener("input", renderPlanTable);

  els.applyLiveBtn.addEventListener("click", () => {
    const count = state.selectedFileIds.size;
    els.confirmBody.textContent =
      `This will flatten and organize ${count} checked file(s) into clean Title Case folders ` +
      "in your Google Drive, and trash any folders left completely empty.";
    els.confirmModal.classList.add("open");
  });

  els.cancelLiveBtn.addEventListener("click", () => els.confirmModal.classList.remove("open"));
  els.confirmLiveBtn.addEventListener("click", () => {
    els.confirmModal.classList.remove("open");
    applyLiveChanges();
  });
  els.confirmModal.addEventListener("click", (event) => {
    if (event.target === els.confirmModal) {
      els.confirmModal.classList.remove("open");
    }
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      if (els.confirmModal.classList.contains("open")) {
        els.confirmModal.classList.remove("open");
        return;
      }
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

populateFolderFilter();
restoreLocalSettings();
bindEvents();
fetchRuntimeConfig();
