const authGate = document.querySelector("#authGate");
const adminWorkspace = document.querySelector("#adminWorkspace");
const gateHealthBadge = document.querySelector("#gateHealthBadge");
const gateAlert = document.querySelector("#gateAlert");
const gateOriginLabel = document.querySelector("#gateOriginLabel");
const toastStack = document.querySelector("#toastStack");

const output = document.querySelector("#jsonOutput");
const responseMetaBadge = document.querySelector("#responseMetaBadge");
const tabOutput = document.querySelector("#tabOutput");
const apiDocsButton = document.querySelector("#apiDocs");

const healthStatus = document.querySelector("#healthStatus");
const tokenInput = document.querySelector("#token");
const savedSessions = document.querySelector("#savedSessions");
const telegramUserBox = document.querySelector("#telegramUserBox");
const telegramWidgetHost = document.querySelector("#telegramWidgetHost");
const botReadyBadge = document.querySelector("#botReadyBadge");
const sessionTableBody = document.querySelector("#sessionTableBody");
const checkTelegramButton = document.querySelector("#checkTelegram");
const logoutTelegramButton = document.querySelector("#logoutTelegram");

const mbCardTitle = document.querySelector("#mbCardTitle");
const mbLoginPanel = document.querySelector("#mbLoginPanel");
const activeSessionBox = document.querySelector("#activeSessionBox");
const activeSessionName = document.querySelector("#activeSessionName");
const activeSessionMeta = document.querySelector("#activeSessionMeta");
const directHistoryPreview = document.querySelector("#directHistoryPreview");
const balanceUrlPreview = document.querySelector("#balanceUrlPreview");
const mbAccountSelect = document.querySelector("#mbAccount");
const sessionButtons = document.querySelector("#sessionButtons");

const kpiSessionCount = document.querySelector("#kpiSessionCount");
const kpiStorageMode = document.querySelector("#kpiStorageMode");
const kpiActiveAccount = document.querySelector("#kpiActiveAccount");
const kpiActiveHolder = document.querySelector("#kpiActiveHolder");
const kpiCacheTtl = document.querySelector("#kpiCacheTtl");

const ACTIVE_TOKEN_KEY = "mbbank_active_token";
const PROXY_KEY = "mbbank_proxy_url";
const TELEGRAM_TOKEN_KEY = "mbbank_telegram_session";
const TELEGRAM_USER_KEY = "mbbank_telegram_user";
const PUBLIC_TOKEN_LENGTH = 28;
const PUBLIC_TOKEN_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";
const PUBLIC_TOKEN_RE = new RegExp(`^[${PUBLIC_TOKEN_ALPHABET}]{${PUBLIC_TOKEN_LENGTH}}$`);
const STATELESS_TOKEN_RE = /^[A-Za-z0-9_-]{80,}$/;
const SAMPLE_PUBLIC_TOKEN = "MB23456789ABCDEFGHJKLMNPQRST";

let telegramUser = null;
let sessionsCache = [];
let authConfig = {};
let healthInfo = {};
let checkedAccounts = [];
let activeMbbankSession = null;
let lastOutputData = { ok: true, status: "Admin session ready" };

if (gateOriginLabel) {
  gateOriginLabel.textContent = window.location.host || "apibank-mb.vercel.app";
}

function showToast(message, tone = "ok") {
  if (!toastStack) return;
  const el = document.createElement("div");
  el.className = `toast ${tone}`;
  el.innerHTML = `<span class="toast-dot" aria-hidden="true"></span><span>${escapeHtml(message)}</span>`;
  toastStack.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transform = "translateY(6px)";
    el.style.transition = "opacity 200ms ease, transform 200ms ease";
    setTimeout(() => el.remove(), 220);
  }, 2800);
}

function setGateAlert(message, tone = "") {
  if (!gateAlert) return;
  gateAlert.textContent = message;
  gateAlert.className = `gate-alert${tone ? ` is-${tone}` : ""}`;
}

function value(id) {
  const el = document.querySelector(`#${id}`);
  return el ? el.value.trim() : "";
}

function numberValue(id, fallback) {
  const parsed = Number(value(id));
  return Number.isFinite(parsed) ? parsed : fallback;
}

function getTelegramToken() {
  return localStorage.getItem(TELEGRAM_TOKEN_KEY) || "";
}

function isValidTokenFormat(token) {
  const clean = String(token || "").trim();
  return PUBLIC_TOKEN_RE.test(clean) || STATELESS_TOKEN_RE.test(clean);
}

function normalizeTelegramUser(user, fallback = null) {
  if (!user) return fallback || null;
  return {
    telegramId: String(user.telegramId || user.id || fallback?.telegramId || ""),
    username: String(user.username || fallback?.username || "").replace(/^@/, ""),
    firstName: String(user.firstName || user.first_name || fallback?.firstName || ""),
    lastName: String(user.lastName || user.last_name || fallback?.lastName || ""),
    photoUrl: safePhotoUrl(user.photoUrl || user.photo_url || fallback?.photoUrl || ""),
    verified: Boolean(user.verified ?? fallback?.verified),
    isAdmin: Boolean(user.isAdmin ?? fallback?.isAdmin),
  };
}

function isAuthorizedAdmin(user) {
  return Boolean(user && user.verified === true && user.isAdmin === true && user.telegramId);
}

function rememberTelegramUser(user) {
  const normalized = normalizeTelegramUser(user, telegramUser);
  if (!isAuthorizedAdmin(normalized)) return null;
  telegramUser = normalized;
  localStorage.setItem(TELEGRAM_USER_KEY, JSON.stringify(normalized));
  return normalized;
}

function clearTelegramSession() {
  localStorage.removeItem(TELEGRAM_TOKEN_KEY);
  localStorage.removeItem(TELEGRAM_USER_KEY);
  telegramUser = null;
}

function apiHeaders(json = true) {
  const headers = {};
  if (json) headers["Content-Type"] = "application/json";
  const telegramToken = getTelegramToken();
  if (telegramToken) {
    headers.Authorization = `Bearer ${telegramToken}`;
    headers["X-Telegram-Session"] = telegramToken;
  }
  return headers;
}

function escapeHtml(input) {
  return String(input ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function highlightJson(obj) {
  const raw = JSON.stringify(obj, null, 2);
  const escaped = escapeHtml(raw);
  return escaped.replace(
    /("(\\u[a-zA-Z0-9]{4}|\\[^u]|[^\\"])*"(\s*:)?|\b(true|false|null)\b|-?\d+(?:\.\d*)?(?:[eE][+\-]?\d+)?)/g,
    (match) => {
      if (match.startsWith('"')) {
        if (match.endsWith(":")) return `<span class="j-key">${match}</span>`;
        return `<span class="j-str">${match}</span>`;
      }
      if (match === "true" || match === "false") return `<span class="j-bool">${match}</span>`;
      if (match === "null") return `<span class="j-null">${match}</span>`;
      return `<span class="j-num">${match}</span>`;
    }
  );
}

function setConsoleTab(mode) {
  const isDocs = mode === "docs";
  tabOutput.classList.toggle("is-active", !isDocs);
  tabOutput.setAttribute("aria-selected", String(!isDocs));
  apiDocsButton.classList.toggle("is-active", isDocs);
  apiDocsButton.setAttribute("aria-selected", String(isDocs));
}

function renderJson(data, { isDocs = false } = {}) {
  if (!isDocs) lastOutputData = data;
  setConsoleTab(isDocs ? "docs" : "output");
  output.innerHTML = highlightJson(data);
  if (responseMetaBadge) {
    if (isDocs) {
      responseMetaBadge.textContent = "API DOCS";
      responseMetaBadge.className = "meta-badge mono ok";
    } else {
      const ok = data?.ok !== false;
      const status = data?._httpStatus ? `HTTP ${data._httpStatus}` : ok ? "OK" : "ERROR";
      responseMetaBadge.textContent = status;
      responseMetaBadge.className = `meta-badge mono ${ok ? "ok" : "err"}`;
    }
  }
}

function setBusy(isBusy) {
  document.body.classList.toggle("is-busy", isBusy);
  document.querySelectorAll("button").forEach((button) => {
    button.disabled = isBusy || button.dataset.locked === "true";
  });
}

async function requestJson(path, options = {}) {
  const { method = "GET", payload, render = true, busy = true } = options;
  if (busy) setBusy(true);
  try {
    const response = await fetch(path, {
      method,
      headers: apiHeaders(Boolean(payload)),
      body: payload ? JSON.stringify(payload) : undefined,
      cache: "no-store",
    });
    const data = await response.json();
    Object.defineProperty(data, "_httpStatus", { value: response.status, enumerable: false });
    if (render) renderJson(data);
    return data;
  } catch (error) {
    const data = { ok: false, error: { type: error.name || "FetchError", message: error.message || String(error) } };
    if (render) renderJson(data);
    return data;
  } finally {
    if (busy) setBusy(false);
  }
}

function initials(text) {
  return String(text || "AD").replace(/^@/, "").slice(0, 2).toUpperCase();
}

function moneyText(val, currency = "VND") {
  const raw = String(val ?? "").replace(/[^\d.-]/g, "");
  const amount = Number(raw);
  if (!Number.isFinite(amount)) return val ? `${val} ${currency}` : "";
  return `${amount.toLocaleString("vi-VN")} ${currency}`;
}

function formatDateShort(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toLocaleDateString("vi-VN", { day: "2-digit", month: "2-digit", year: "numeric" });
}

function accountLabel(account) {
  if (!account) return "Chưa chọn tài khoản";
  const number = account.account_no || account.accountNo || "";
  const name = account.account_name || account.accountName || account.alias || "";
  const balance = moneyText(account.balance, account.currency || "VND");
  if (!number && !name && !balance) return "";
  return [number, name, balance].filter(Boolean).join(" · ");
}

function sessionAccount(session) {
  const account = session?.account || session?.session?.account || {};
  return {
    account_no: session?.account_no || session?.session?.account_no || account.account_no || "",
    account_name: session?.account_name || session?.session?.account_name || account.account_name || "",
    alias: account.alias || "",
    balance: account.balance,
    currency: account.currency || "VND",
  };
}

function renderAccountOptions(accounts, emptyText = "Không tìm thấy tài khoản MB") {
  checkedAccounts = Array.isArray(accounts) ? accounts.filter(Boolean) : [];
  mbAccountSelect.innerHTML = "";
  if (!checkedAccounts.length) {
    mbAccountSelect.disabled = true;
    mbAccountSelect.append(new Option(emptyText, ""));
    return;
  }
  mbAccountSelect.disabled = false;
  mbAccountSelect.append(new Option("Chọn tài khoản để tạo token", ""));
  checkedAccounts.forEach((account) => {
    const option = new Option(accountLabel(account), account.account_no || "");
    option.dataset.account = JSON.stringify(account);
    mbAccountSelect.append(option);
  });
}

function selectedAccount() {
  const accountNo = mbAccountSelect.value;
  return checkedAccounts.find((account) => account.account_no === accountNo) || null;
}

function safePhotoUrl(rawUrl) {
  try {
    const parsed = new URL(String(rawUrl || ""));
    return ["http:", "https:"].includes(parsed.protocol) ? parsed.href : "";
  } catch {
    return "";
  }
}

function createAvatarFallback(text, live = false) {
  const avatar = document.createElement("div");
  avatar.className = live ? "avatar-fallback is-live" : "avatar-fallback";
  avatar.textContent = initials(text);
  return avatar;
}

function createTelegramAvatar(user, displayName) {
  const photoUrl = safePhotoUrl(user?.photoUrl || user?.photo_url);
  if (!photoUrl) return createAvatarFallback(displayName, true);

  const image = document.createElement("img");
  image.className = "telegram-avatar";
  image.src = photoUrl;
  image.alt = `Ảnh đại diện ${displayName}`;
  image.loading = "lazy";
  image.referrerPolicy = "no-referrer";
  image.addEventListener("error", () => {
    image.replaceWith(createAvatarFallback(displayName, true));
  });
  return image;
}

function renderAdminProfile() {
  if (!isAuthorizedAdmin(telegramUser)) return;
  const displayName =
    [telegramUser.firstName, telegramUser.lastName].filter(Boolean).join(" ") ||
    (telegramUser.username ? `@${telegramUser.username}` : "Admin");
  const accountLine = [
    telegramUser.username ? `@${telegramUser.username}` : "",
    `ID ${telegramUser.telegramId}`,
  ]
    .filter(Boolean)
    .join(" · ");

  const meta = document.createElement("div");
  meta.className = "admin-profile-meta";
  const nameEl = document.createElement("strong");
  const subEl = document.createElement("span");
  nameEl.textContent = displayName;
  subEl.textContent = accountLine;
  meta.append(nameEl, subEl);
  telegramUserBox.replaceChildren(createTelegramAvatar(telegramUser, displayName), meta);
}

function renderAuthViews() {
  const unlocked = isAuthorizedAdmin(telegramUser);
  authGate.hidden = unlocked;
  adminWorkspace.hidden = !unlocked;
  if (unlocked) {
    renderAdminProfile();
    renderMbbankState();
    updateKpis();
  }
}

function updateKpis() {
  if (kpiSessionCount) {
    kpiSessionCount.textContent = String(sessionsCache.length);
  }
  if (kpiStorageMode) {
    if (healthInfo.mongo_enabled) {
      kpiStorageMode.textContent = `MongoDB · ${healthInfo.mongo_db || "mbbank_gateway"}`;
    } else if (healthInfo.blob_enabled) {
      kpiStorageMode.textContent = "Vercel Blob Private · Token 28 ký tự";
    } else {
      kpiStorageMode.textContent = "Chế độ Stateless";
    }
  }
  if (kpiCacheTtl) {
    const ttl = Number(healthInfo.history_cache_seconds ?? 15);
    const region = healthInfo.vercel_region || "sin1";
    const proxyTag = healthInfo.mbbank_proxy_configured ? "Proxy ON" : "Direct";
    kpiCacheTtl.textContent = `Region ${region} · ${proxyTag} · Cache ${ttl}s`;
  }

  const account = sessionAccount(activeMbbankSession);
  if (kpiActiveAccount && kpiActiveHolder) {
    if (account.account_no) {
      kpiActiveAccount.textContent = account.account_no;
      kpiActiveHolder.textContent = account.account_name || account.alias || "MBBank · Đang hoạt động";
    } else if (tokenInput.value.trim()) {
      kpiActiveAccount.textContent = "Token tùy chỉnh";
      kpiActiveHolder.textContent = "Đang dùng token trực tiếp trong ô truy cập";
    } else {
      kpiActiveAccount.textContent = "Chưa chọn";
      kpiActiveHolder.textContent = "Chọn phiên đã lưu hoặc tạo phiên mới";
    }
  }
}

function renderMbbankState() {
  const currentToken = tokenInput.value.trim();
  const hasSession = Boolean(activeMbbankSession || currentToken);
  mbCardTitle.textContent = "Tạo phiên MBBank mới";
  mbLoginPanel.hidden = hasSession;
  activeSessionBox.hidden = !hasSession;
  updateKpis();
  if (!hasSession) return;

  const account = sessionAccount(activeMbbankSession);
  activeSessionName.textContent = accountLabel(account) || "Token MBBank đang chọn";
  activeSessionMeta.textContent = activeMbbankSession?.session_id
    ? `Session ${activeMbbankSession.session_id}`
    : "Token phiên Admin đang lưu cục bộ";

  const previewToken = currentToken || activeMbbankSession?.token || "";
  if (directHistoryPreview) {
    directHistoryPreview.textContent = previewToken
      ? `${window.location.origin}/historyapimbb/${previewToken}`
      : "/historyapimbb/<token>";
  }
  if (balanceUrlPreview) {
    balanceUrlPreview.textContent = previewToken
      ? `${window.location.origin}/api/balance?token=${previewToken}`
      : "/api/balance?token=<token>";
  }
}

function setActiveMbbankSession(session, token = "") {
  activeMbbankSession = session || null;
  if (token) {
    tokenInput.value = token;
    localStorage.setItem(ACTIVE_TOKEN_KEY, token);
  }
  renderMbbankState();
}

function renderTelegramWidget() {
  telegramWidgetHost.innerHTML = "";
  const ready = Boolean(authConfig.officialLoginReady && authConfig.botUsername);
  botReadyBadge.textContent = ready ? `@${authConfig.botUsername}` : "Thiếu cấu hình Bot";
  botReadyBadge.classList.toggle("ok", ready);

  if (isAuthorizedAdmin(telegramUser)) {
    return;
  }

  if (!ready) {
    telegramWidgetHost.innerHTML = `
      <div class="empty-widget">
        Chưa kích hoạt Telegram Login Widget.<br />
        Cần cấu hình <code>TELEGRAM_BOT_TOKEN</code> trên Vercel và đặt domain bằng <code>/setdomain</code> trên @BotFather.
      </div>
    `;
    setGateAlert(
      authConfig.botConfigError || "Thiếu TELEGRAM_BOT_TOKEN để xác thực Telegram API.",
      "warn"
    );
    return;
  }

  const script = document.createElement("script");
  script.async = true;
  script.src = "https://telegram.org/js/telegram-widget.js?22";
  script.setAttribute("data-telegram-login", authConfig.botUsername);
  script.setAttribute("data-size", "large");
  script.setAttribute("data-radius", "10");
  script.setAttribute("data-request-access", "write");
  script.setAttribute("data-onauth", "onTelegramAuth(user)");
  telegramWidgetHost.appendChild(script);
  setGateAlert(
    `Bot @${authConfig.botUsername} đã sẵn sàng. Bấm đăng nhập bằng tài khoản Telegram Admin để mở khóa hệ thống.`,
    "ok"
  );
}

async function loadAuthConfig() {
  const data = await requestJson("/api/auth/config", { render: false, busy: false });
  authConfig = data?.data || {};
  renderTelegramWidget();
}

window.onTelegramAuth = async function onTelegramAuth(user) {
  setGateAlert("Đang xác minh chữ ký Telegram API và quyền Admin...");
  const data = await requestJson("/api/auth/telegram", {
    method: "POST",
    payload: user,
    render: false,
  });

  if (data?.ok && data?.data?.token && isAuthorizedAdmin(data?.data?.user)) {
    localStorage.setItem(TELEGRAM_TOKEN_KEY, data.data.token);
    rememberTelegramUser(data.data.user);
    renderAuthViews();
    renderJson(data);
    showToast("Xác thực Admin Telegram API thành công");
    await loadRemoteSessions(false);
    return;
  }

  clearTelegramSession();
  renderAuthViews();
  const message =
    data?.error?.message || "Truy cập bị từ chối. Chỉ tài khoản Telegram Admin được phép đăng nhập.";
  setGateAlert(message, "error");
  showToast(message, "err");
};

async function checkTelegram(interactive = true) {
  if (!getTelegramToken()) {
    clearTelegramSession();
    renderAuthViews();
    if (interactive) {
      setGateAlert("Chưa có phiên Telegram Admin. Vui lòng đăng nhập qua Telegram Login Widget ở trên.", "warn");
    }
    return false;
  }

  const data = await requestJson("/api/auth/me", { render: false, busy: interactive });
  if (data?.ok && isAuthorizedAdmin(data?.data?.user)) {
    rememberTelegramUser(data.data.user);
    renderAuthViews();
    if (interactive) {
      renderJson(data);
      showToast("Phiên Admin Telegram hợp lệ");
    }
    return true;
  }

  clearTelegramSession();
  renderAuthViews();
  renderTelegramWidget();
  const errMsg = data?.error?.message || "Phiên đã hết hạn hoặc không thuộc tài khoản Admin.";
  setGateAlert(errMsg, "error");
  if (interactive) showToast(errMsg, "err");
  return false;
}

async function logoutTelegram() {
  if (getTelegramToken()) {
    await requestJson("/api/auth/logout", { method: "POST", payload: {}, render: false });
  }
  clearTelegramSession();
  sessionsCache = [];
  activeMbbankSession = null;
  tokenInput.value = "";
  localStorage.removeItem(ACTIVE_TOKEN_KEY);
  refreshSessions();
  renderAuthViews();
  renderTelegramWidget();
  setGateAlert("Đã đăng xuất khỏi phiên Admin.", "");
  showToast("Đã đăng xuất phiên Admin");
}

function tokenPayload() {
  const account = selectedAccount();
  return {
    mode: "real",
    bank: value("bank") || "MB",
    username: value("username"),
    password: value("password"),
    proxy: value("mbProxy"),
    account_no: account?.account_no || mbAccountSelect.value,
    ttl_days: numberValue("ttlDays", 30),
    timeout: numberValue("timeout", 25),
    retry_times: numberValue("retryTimes", 3),
    save: true,
  };
}

async function checkMbbankAccounts() {
  if (!isAuthorizedAdmin(telegramUser)) {
    showToast("Cần đăng nhập Telegram Admin trước", "err");
    return;
  }
  const payload = {
    mode: "real",
    bank: value("bank") || "MB",
    username: value("username"),
    password: value("password"),
    proxy: value("mbProxy"),
    timeout: numberValue("timeout", 25),
    retry_times: numberValue("retryTimes", 3),
  };
  if (!payload.username || !payload.password) {
    const err = { ok: false, error: { type: "ValidationError", message: "Nhập tên đăng nhập và mật khẩu MB trước." } };
    renderJson(err);
    showToast("Nhập tên đăng nhập và mật khẩu MB trước", "err");
    return;
  }
  const data = await requestJson("/api/accounts", { method: "POST", payload });
  const accounts = data?.data?.accounts || [];
  renderAccountOptions(accounts);
  if (accounts.length) {
    mbAccountSelect.focus();
    showToast(`Tìm thấy ${accounts.length} tài khoản MBBank`);
  } else {
    showToast(data?.error?.message || "Không lấy được danh sách tài khoản MB", "err");
  }
}

async function createMbbankToken() {
  if (!isAuthorizedAdmin(telegramUser)) {
    showToast("Cần đăng nhập Telegram Admin trước", "err");
    return;
  }
  if (!selectedAccount()) {
    const err = { ok: false, error: { type: "ValidationError", message: "Bấm Kiểm tra TK và chọn một tài khoản MB trước." } };
    renderJson(err);
    showToast("Hãy chọn một tài khoản MB trước", "err");
    return;
  }
  const data = await requestJson("/api/session", { method: "POST", payload: tokenPayload() });
  const token = data?.data?.token;
  if (token) {
    const savedSession = data?.data?.saved_session || { token, session: data?.data?.session };
    setActiveMbbankSession(savedSession, token);
    document.querySelector("#password").value = "";
    showToast("Đã tạo và lưu phiên MBBank mới");
    await loadRemoteSessions(false);
  } else {
    showToast(data?.error?.message || "Không tạo được phiên MBBank", "err");
  }
}

function sessionLabel(item) {
  const account = sessionAccount(item);
  return `${item.bank || "MB"} · ${account.account_no || item.username_masked || "token"}`;
}

function refreshSessions() {
  savedSessions.innerHTML = '<option value="">Chọn phiên đã lưu</option>';
  sessionButtons.innerHTML = "";
  sessionTableBody.innerHTML = "";

  if (!sessionsCache.length) {
    sessionButtons.innerHTML = '<div class="empty-inline">Chưa có phiên nào được lưu.</div>';
    sessionTableBody.innerHTML = '<tr><td colspan="5" class="empty-cell">Chưa có phiên MBBank nào trong hệ thống.</td></tr>';
    updateKpis();
    return;
  }

  sessionsCache.forEach((item) => {
    const account = sessionAccount(item);
    const option = document.createElement("option");
    option.value = item.session_id;
    option.textContent = sessionLabel(item);
    savedSessions.appendChild(option);

    const button = document.createElement("button");
    button.type = "button";
    button.className = "session-token-button";
    button.dataset.sessionId = item.session_id;
    button.innerHTML = `
      <strong>${escapeHtml(account.account_no || item.username_masked || "MBBank")}</strong>
      <span>${escapeHtml(account.account_name || account.alias || item.bank || "MB")}</span>
    `;
    button.addEventListener("click", () => selectSavedSession(item));
    sessionButtons.appendChild(button);

    const row = document.createElement("tr");
    row.className = "is-clickable";
    row.dataset.sessionId = item.session_id;
    row.innerHTML = `
      <td><span class="mini-tag">${escapeHtml(item.bank || "MB")}</span></td>
      <td class="mono">${escapeHtml(account.account_no || item.username_masked || "—")}</td>
      <td>${escapeHtml(account.account_name || account.alias || "—")}</td>
      <td><span class="mode-chip">Active</span></td>
      <td class="mono">${escapeHtml(formatDateShort(item.expires_at))}</td>
    `;
    row.addEventListener("click", () => selectSavedSession(item));
    sessionTableBody.appendChild(row);
  });

  highlightActiveSessionButton();
  updateKpis();
}

function highlightActiveSessionButton() {
  const activeId = activeMbbankSession?.session_id || savedSessions.value;
  sessionButtons.querySelectorAll(".session-token-button").forEach((button) => {
    button.classList.toggle("is-active", Boolean(activeId && button.dataset.sessionId === activeId));
  });
  sessionTableBody.querySelectorAll("tr[data-session-id]").forEach((row) => {
    row.classList.toggle("is-selected", Boolean(activeId && row.dataset.sessionId === activeId));
  });
}

function selectSavedSession(item) {
  if (!item?.token) return;
  savedSessions.value = item.session_id;
  setActiveMbbankSession(item, item.token);
  renderJson({
    ok: true,
    action: "session.selected",
    data: {
      session: item,
      endpoints: {
        balance: `${window.location.origin}/api/balance?token=${item.token}`,
        history_20: `${window.location.origin}/historyapimbb/${item.token}`,
        history_20_api: `${window.location.origin}/api/transaction-history?limit=20&token=${item.token}`,
      },
    },
  });
  highlightActiveSessionButton();
  showToast(`Đã chọn tài khoản ${sessionAccount(item).account_no || item.session_id}`);
}

async function loadRemoteSessions(render = true) {
  if (!isAuthorizedAdmin(telegramUser)) return null;
  const data = await requestJson("/api/sessions", { render, busy: render });
  if (data?.ok && Array.isArray(data?.data?.sessions)) {
    sessionsCache = data.data.sessions;
    const currentToken = tokenInput.value.trim();
    const matched = currentToken ? sessionsCache.find((session) => session.token === currentToken) : null;
    if (matched) {
      activeMbbankSession = matched;
      savedSessions.value = matched.session_id;
    } else if (!currentToken && !activeMbbankSession && sessionsCache.length === 1 && sessionsCache[0]?.token) {
      setActiveMbbankSession(sessionsCache[0], sessionsCache[0].token);
    }
    refreshSessions();
    renderMbbankState();
  }
  return data;
}

async function revokeSession() {
  const sessionId = activeMbbankSession?.session_id || savedSessions.value;
  if (!sessionId) {
    renderJson({ ok: false, error: { type: "ValidationError", message: "Chưa chọn phiên để thu hồi." } });
    showToast("Chọn một phiên trong danh sách trước", "err");
    return;
  }
  const data = await requestJson("/api/session/revoke", { method: "POST", payload: { session_id: sessionId } });
  if (data?.ok) {
    if (activeMbbankSession?.session_id === sessionId) {
      activeMbbankSession = null;
      tokenInput.value = "";
      localStorage.removeItem(ACTIVE_TOKEN_KEY);
    }
    showToast(`Đã thu hồi phiên ${sessionId}`);
    await loadRemoteSessions(false);
    renderMbbankState();
  } else {
    showToast(data?.error?.message || "Không thu hồi được phiên", "err");
  }
}

function activeToken() {
  return tokenInput.value.trim();
}

function checkedActionToken() {
  const token = activeToken();
  if (!token) {
    renderJson({ ok: false, error: { type: "ValidationError", message: "Chưa có token MBBank." } });
    showToast("Chưa chọn token MBBank", "err");
    return "";
  }
  if (!isValidTokenFormat(token)) {
    renderJson({
      ok: false,
      error: { type: "ValidationError", message: "Định dạng token MBBank không hợp lệ." },
    });
    showToast("Định dạng token không hợp lệ", "err");
    return "";
  }
  const matched = sessionsCache.find((session) => session.token === token);
  if (matched && activeMbbankSession?.session_id !== matched.session_id) {
    activeMbbankSession = matched;
    savedSessions.value = matched.session_id;
    renderMbbankState();
    highlightActiveSessionButton();
  }
  return token;
}

async function checkSessionInfo() {
  const token = checkedActionToken();
  if (!token) return;
  await requestJson(`/api/session/info?token=${encodeURIComponent(token)}`);
}

async function checkBalance() {
  const token = checkedActionToken();
  if (!token) return;
  await requestJson(`/api/balance?token=${encodeURIComponent(token)}`);
}

async function checkTransactionHistory() {
  const token = checkedActionToken();
  if (!token) return;
  await requestJson(`/historyapimbb/${encodeURIComponent(token)}`);
}

async function copyText(text, successMsg) {
  if (!text) {
    showToast("Không có nội dung để copy", "err");
    return;
  }
  try {
    await navigator.clipboard.writeText(text);
    showToast(successMsg);
  } catch {
    showToast("Trình duyệt chặn clipboard", "err");
  }
}

async function loadHealth() {
  const data = await requestJson("/api/health", { render: false, busy: false });
  healthInfo = data?.data || {};
  const isOk = Boolean(data?.ok);
  if (healthStatus) {
    healthStatus.innerHTML = `<span class="dot"></span>${isOk ? "API Online" : "Lỗi kết nối"}`;
    healthStatus.classList.toggle("ok", isOk);
  }
  if (gateHealthBadge) {
    gateHealthBadge.textContent = isOk ? "API Online" : "API Offline";
    gateHealthBadge.classList.toggle("ok", isOk);
  }
  updateKpis();
}

function buildApiDocs() {
  const baseUrl = window.location.origin;
  const token = activeToken() || SAMPLE_PUBLIC_TOKEN;
  const withToken = (path) => `${baseUrl}${path}${path.includes("?") ? "&" : "?"}token=${encodeURIComponent(token)}`;
  const historyDirectUrl = `${baseUrl}/historyapimbb/${encodeURIComponent(token)}`;
  return {
    ok: true,
    action: "api.docs",
    access_policy: "ADMIN_ONLY_TELEGRAM_API",
    free_access: false,
    base_url: baseUrl,
    token: {
      current: token,
      note: "Chỉ Admin Telegram được ủy quyền mới tạo được token sau khi xác thực qua Telegram Login API.",
    },
    endpoints: {
      auth_telegram: {
        method: "POST",
        url: `${baseUrl}/api/auth/telegram`,
        note: "Chỉ nhận payload có chữ ký HMAC-SHA256 hợp lệ từ Telegram Login API và đúng tài khoản Admin.",
      },
      sessions: {
        method: "GET",
        url: `${baseUrl}/api/sessions`,
        headers: { Authorization: "Bearer <admin_telegram_session>" },
      },
      create_session: {
        method: "POST",
        url: `${baseUrl}/api/session`,
        headers: { Authorization: "Bearer <admin_telegram_session>" },
      },
      balance: {
        method: "GET",
        url: withToken("/api/balance"),
      },
      transaction_history_20: {
        method: "GET",
        url: historyDirectUrl,
        refresh_url: `${historyDirectUrl}?refresh=1`,
        compact_url: `${historyDirectUrl}?compact=1`,
      },
      transaction_history_api: {
        method: "GET",
        url: withToken("/api/transaction-history?limit=20"),
      },
    },
  };
}

async function pingMbbank() {
  if (!isAuthorizedAdmin(telegramUser)) return;
  const proxy = value("mbProxy");
  const qs = proxy ? `?proxy=${encodeURIComponent(proxy)}` : "";
  const data = await requestJson(`/api/mbbank/ping${qs}`);
  if (data?.ok) {
    showToast(`Kết nối MBBank OK (${data?.data?.elapsed_ms ?? "?"}ms · ${data?.data?.http_client || "http"})`);
  } else {
    showToast(data?.data?.error_message || data?.error?.message_vi || "Không kết nối được tới MBBank", "err");
  }
}

// Event wiring
checkTelegramButton.addEventListener("click", () => checkTelegram(true));
logoutTelegramButton.addEventListener("click", logoutTelegram);
document.querySelector("#pingMbbank")?.addEventListener("click", pingMbbank);
document.querySelector("#checkAccounts").addEventListener("click", checkMbbankAccounts);
document.querySelector("#createToken").addEventListener("click", createMbbankToken);
document.querySelector("#sessionInfo").addEventListener("click", checkSessionInfo);
document.querySelector("#checkBalance").addEventListener("click", checkBalance);
document.querySelector("#checkHistory").addEventListener("click", checkTransactionHistory);
document.querySelector("#quickInfoBtn").addEventListener("click", checkSessionInfo);
document.querySelector("#quickBalanceBtn").addEventListener("click", checkBalance);
document.querySelector("#quickHistoryBtn").addEventListener("click", checkTransactionHistory);

document.querySelector("#newMbbankSession").addEventListener("click", () => {
  activeMbbankSession = null;
  tokenInput.value = "";
  localStorage.removeItem(ACTIVE_TOKEN_KEY);
  renderMbbankState();
  highlightActiveSessionButton();
});

document.querySelector("#copyToken").addEventListener("click", () =>
  copyText(activeToken(), "Đã copy token MBBank")
);
document.querySelector("#copyHistoryUrl").addEventListener("click", () => {
  const token = activeToken();
  copyText(token ? `${window.location.origin}/historyapimbb/${token}` : "", "Đã copy link lịch sử 20 GD");
});
document.querySelector("#copyBalanceUrl").addEventListener("click", () => {
  const token = activeToken();
  copyText(token ? `${window.location.origin}/api/balance?token=${token}` : "", "Đã copy link số dư");
});

document.querySelector("#loadSessions").addEventListener("click", () => loadRemoteSessions(true));
document.querySelector("#revokeSession").addEventListener("click", revokeSession);

tabOutput.addEventListener("click", () => renderJson(lastOutputData, { isDocs: false }));
apiDocsButton.addEventListener("click", () => renderJson(buildApiDocs(), { isDocs: true }));
document.querySelector("#copyJson").addEventListener("click", () =>
  copyText(output.textContent, "Đã copy JSON")
);

document.querySelector("#togglePassword").addEventListener("click", (event) => {
  const input = document.querySelector("#password");
  const isSecret = input.type === "password";
  input.type = isSecret ? "text" : "password";
  event.currentTarget.textContent = isSecret ? "Ẩn" : "Hiện";
});

const mbProxyInput = document.querySelector("#mbProxy");
if (mbProxyInput) {
  mbProxyInput.value = localStorage.getItem(PROXY_KEY) || "";
  mbProxyInput.addEventListener("input", () => {
    const p = mbProxyInput.value.trim();
    if (p) localStorage.setItem(PROXY_KEY, p);
    else localStorage.removeItem(PROXY_KEY);
  });
}

tokenInput.value = localStorage.getItem(ACTIVE_TOKEN_KEY) || "";
if (tokenInput.value && !isValidTokenFormat(tokenInput.value.trim())) {
  tokenInput.value = "";
  localStorage.removeItem(ACTIVE_TOKEN_KEY);
}

tokenInput.addEventListener("input", () => {
  const token = tokenInput.value.trim();
  tokenInput.value = token;
  if (token && isValidTokenFormat(token)) {
    localStorage.setItem(ACTIVE_TOKEN_KEY, token);
    const matched = sessionsCache.find((session) => session.token === token);
    activeMbbankSession = matched || null;
    if (matched) savedSessions.value = matched.session_id;
    renderMbbankState();
    highlightActiveSessionButton();
  } else {
    localStorage.removeItem(ACTIVE_TOKEN_KEY);
  }
});

["username", "password"].forEach((id) => {
  document
    .querySelector(`#${id}`)
    .addEventListener("input", () => renderAccountOptions([], "Bấm Kiểm tra tài khoản trước"));
});

// Boot sequence: stay strictly locked until server confirms verified Admin Telegram session
renderAuthViews();
refreshSessions();
loadHealth();
loadAuthConfig();
checkTelegram(false).then((ok) => {
  if (ok) {
    loadRemoteSessions(false);
  }
});
