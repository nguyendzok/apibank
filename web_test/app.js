const output = document.querySelector("#jsonOutput");
const healthStatus = document.querySelector("#healthStatus");
const apiKeyInput = document.querySelector("#apiKey");
const tokenInput = document.querySelector("#token");
const savedSessions = document.querySelector("#savedSessions");
const telegramStatus = document.querySelector("#telegramStatus");
const telegramUserBox = document.querySelector("#telegramUserBox");
const telegramHint = document.querySelector("#telegramHint");
const telegramWidgetHost = document.querySelector("#telegramWidgetHost");
const botReadyBadge = document.querySelector("#botReadyBadge");
const sessionTableBody = document.querySelector("#sessionTableBody");
const telegramCardTitle = document.querySelector("#telegramCardTitle");
const checkTelegramButton = document.querySelector("#checkTelegram");
const logoutTelegramButton = document.querySelector("#logoutTelegram");
const mbCardTitle = document.querySelector("#mbCardTitle");
const mbLoginPanel = document.querySelector("#mbLoginPanel");
const activeSessionBox = document.querySelector("#activeSessionBox");
const activeSessionName = document.querySelector("#activeSessionName");
const activeSessionMeta = document.querySelector("#activeSessionMeta");
const mbAccountSelect = document.querySelector("#mbAccount");
const sessionButtons = document.querySelector("#sessionButtons");

const API_KEY = "mbbank_api_key";
const ACTIVE_TOKEN_KEY = "mbbank_active_token";
const TELEGRAM_TOKEN_KEY = "mbbank_telegram_session";
const TELEGRAM_USER_KEY = "mbbank_telegram_user";
const PUBLIC_TOKEN_LENGTH = 28;
const PUBLIC_TOKEN_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";
const PUBLIC_TOKEN_RE = new RegExp(`^[${PUBLIC_TOKEN_ALPHABET}]{${PUBLIC_TOKEN_LENGTH}}$`);
const SAMPLE_PUBLIC_TOKEN = "MB23456789ABCDEFGHJKLMNPQRST";

let telegramUser = null;
let sessionsCache = [];
let authConfig = {};
let checkedAccounts = [];
let activeMbbankSession = null;

apiKeyInput.value = localStorage.getItem(API_KEY) || "";
tokenInput.value = localStorage.getItem(ACTIVE_TOKEN_KEY) || "";
if (tokenInput.value && !PUBLIC_TOKEN_RE.test(tokenInput.value.trim())) {
  tokenInput.value = "";
  localStorage.removeItem(ACTIVE_TOKEN_KEY);
}

function value(id) {
  return document.querySelector(`#${id}`).value.trim();
}

function numberValue(id, fallback) {
  const parsed = Number(value(id));
  return Number.isFinite(parsed) ? parsed : fallback;
}

function getTelegramToken() {
  return localStorage.getItem(TELEGRAM_TOKEN_KEY) || "";
}

function cachedTelegramUser() {
  try {
    const cached = JSON.parse(localStorage.getItem(TELEGRAM_USER_KEY) || "null");
    return cached && cached.telegramId ? cached : null;
  } catch {
    return null;
  }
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
  };
}

function rememberTelegramUser(user) {
  const normalized = normalizeTelegramUser(user, telegramUser);
  if (!normalized?.telegramId) return null;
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
  const apiKey = value("apiKey");
  if (apiKey) headers["X-API-Key"] = apiKey;
  const telegramToken = getTelegramToken();
  if (telegramToken) {
    headers.Authorization = `Bearer ${telegramToken}`;
    headers["X-Telegram-Session"] = telegramToken;
  }
  return headers;
}

function renderJson(data) {
  output.textContent = JSON.stringify(data, null, 2);
}

function isPublicToken(token) {
  return PUBLIC_TOKEN_RE.test(String(token || "").trim());
}

function tokenLengthMessage() {
  return `Token phải là ${PUBLIC_TOKEN_LENGTH} ký tự của phiên MB đã lưu.`;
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
  return String(text || "TG").replace(/^@/, "").slice(0, 2).toUpperCase();
}

function escapeHtml(input) {
  return String(input || "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function moneyText(value, currency = "VND") {
  const raw = String(value ?? "").replace(/[^\d.-]/g, "");
  const amount = Number(raw);
  if (!Number.isFinite(amount)) return value ? `${value} ${currency}` : "";
  return `${amount.toLocaleString("vi-VN")} ${currency}`;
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
  if (!photoUrl) return createAvatarFallback(displayName, Boolean(user));

  const image = document.createElement("img");
  image.className = "telegram-avatar";
  image.src = photoUrl;
  image.alt = "";
  image.loading = "lazy";
  image.referrerPolicy = "no-referrer";
  image.addEventListener("error", () => {
    image.replaceWith(createAvatarFallback(displayName, true));
  });
  return image;
}

function renderTelegramUserBox({ title, subtitle, avatar, authenticated = false }) {
  const text = document.createElement("div");
  const name = document.createElement("strong");
  const detail = document.createElement("span");
  name.textContent = title;
  detail.textContent = subtitle;
  text.append(name, detail);
  telegramUserBox.classList.toggle("is-authenticated", authenticated);
  telegramUserBox.replaceChildren(avatar, text);
}

function renderTelegramState() {
  const logged = Boolean(telegramUser);
  telegramCardTitle.textContent = logged ? "Tài khoản Telegram" : "Đăng nhập Telegram";
  telegramStatus.textContent = logged ? "Telegram API đã xác thực" : "Chưa đăng nhập";
  telegramStatus.classList.toggle("ok", logged);
  telegramWidgetHost.hidden = logged;
  logoutTelegramButton.hidden = !logged;
  checkTelegramButton.hidden = logged;
  telegramHint.hidden = logged;

  if (!logged) {
    renderTelegramUserBox({
      title: "Chưa có phiên Telegram",
      subtitle: "Đăng nhập bằng Telegram Login Widget để lưu phiên hoạt động.",
      avatar: createAvatarFallback("TG"),
    });
    return;
  }

  const displayName = [telegramUser.firstName, telegramUser.lastName].filter(Boolean).join(" ")
    || (telegramUser.username ? `@${telegramUser.username}` : telegramUser.telegramId);
  const accountLine = [
    telegramUser.username ? `@${telegramUser.username}` : "",
    `ID ${telegramUser.telegramId}`,
  ].filter(Boolean).join(" · ");
  renderTelegramUserBox({
    title: displayName,
    subtitle: `Telegram API verified · ${accountLine}`,
    avatar: createTelegramAvatar(telegramUser, displayName),
    authenticated: true,
  });
}

function renderMbbankState() {
  const hasSession = Boolean(activeMbbankSession || tokenInput.value.trim());
  mbCardTitle.textContent = hasSession ? "Phiên MBBank đang dùng" : "Tạo phiên MBBank";
  mbLoginPanel.hidden = hasSession;
  activeSessionBox.hidden = !hasSession;
  if (!hasSession) return;

  const account = sessionAccount(activeMbbankSession);
  activeSessionName.textContent = accountLabel(account) || "Token MBBank đang chọn";
  activeSessionMeta.textContent = activeMbbankSession?.session_id
    ? `Session ${activeMbbankSession.session_id}`
    : "Token đang lưu trong trình duyệt";
}

function setActiveMbbankSession(session, token = "") {
  activeMbbankSession = session || null;
  if (token) {
    tokenInput.value = token;
    localStorage.setItem(ACTIVE_TOKEN_KEY, token);
  }
  renderMbbankState();
}

function clearTelegramWidget() {
  telegramWidgetHost.innerHTML = "";
}

function renderTelegramWidget() {
  clearTelegramWidget();
  const ready = Boolean(authConfig.officialLoginReady && authConfig.botUsername);
  botReadyBadge.textContent = ready ? `@${authConfig.botUsername}` : "Thiếu bot";
  botReadyBadge.classList.toggle("ok", ready);

  if (telegramUser) {
    telegramWidgetHost.hidden = true;
    return;
  }

  if (!ready) {
    telegramWidgetHost.innerHTML = '<div class="empty-widget">Telegram Login Widget chưa sẵn sàng.</div>';
    telegramHint.textContent = authConfig.botConfigError || "Thiếu TELEGRAM_BOT_TOKEN hoặc TELEGRAM_BOT_USERNAME.";
    return;
  }

  const script = document.createElement("script");
  script.async = true;
  script.src = "https://telegram.org/js/telegram-widget.js?22";
  script.setAttribute("data-telegram-login", authConfig.botUsername);
  script.setAttribute("data-size", "large");
  script.setAttribute("data-radius", "8");
  script.setAttribute("data-request-access", "write");
  script.setAttribute("data-onauth", "onTelegramAuth(user)");
  telegramWidgetHost.appendChild(script);
  telegramHint.textContent = `Bot @${authConfig.botUsername} đã sẵn sàng. Phiên Telegram sẽ được lưu khi widget trả payload hợp lệ.`;
}

async function loadAuthConfig() {
  const data = await requestJson("/api/auth/config", { render: false, busy: false });
  authConfig = data?.data || {};
  renderTelegramWidget();
}

window.onTelegramAuth = async function onTelegramAuth(user) {
  const data = await requestJson("/api/auth/telegram", { method: "POST", payload: user });
  if (data?.ok && data?.data?.token) {
    localStorage.setItem(TELEGRAM_TOKEN_KEY, data.data.token);
    rememberTelegramUser(data.data.user);
    renderTelegramState();
    renderTelegramWidget();
    await loadRemoteSessions(false);
  }
};

async function checkTelegram(render = true) {
  if (!getTelegramToken()) {
    clearTelegramSession();
    renderTelegramState();
    return false;
  }
  if (!telegramUser && cachedTelegramUser() && getTelegramToken()) {
    rememberTelegramUser(cachedTelegramUser());
    renderTelegramState();
  }
  const data = await requestJson("/api/auth/me", { render, busy: render });
  if (data?.ok && data?.data?.user?.verified === true) {
    rememberTelegramUser(data.data.user);
  } else {
    const status = Number(data?._httpStatus || 0);
    const hasCachedSession = Boolean(getTelegramToken() && telegramUser);
    if (status === 401 || status === 403 || (data?.ok && data?.data?.user?.verified !== true)) {
      clearTelegramSession();
      telegramHint.textContent = "Phiên Telegram cũ chưa xác thực bằng Telegram API.";
    } else if (hasCachedSession) {
      telegramHint.textContent = "Đang giữ phiên Telegram đã lưu; server sẽ xác minh lại khi kết nối ổn định.";
    }
  }
  renderTelegramState();
  return Boolean(telegramUser);
}

async function logoutTelegram() {
  if (getTelegramToken()) {
    await requestJson("/api/auth/logout", { method: "POST", payload: {} });
  }
  clearTelegramSession();
  sessionsCache = [];
  refreshSessions();
  renderTelegramState();
  renderTelegramWidget();
}

function tokenPayload() {
  const account = selectedAccount();
  return {
    mode: "real",
    bank: value("bank") || "MB",
    username: value("username"),
    password: value("password"),
    account_no: account?.account_no || mbAccountSelect.value,
    ttl_days: numberValue("ttlDays", 30),
    timeout: numberValue("timeout", 25),
    retry_times: numberValue("retryTimes", 6),
    save: true,
  };
}

async function checkMbbankAccounts() {
  const payload = {
    mode: "real",
    bank: value("bank") || "MB",
    username: value("username"),
    password: value("password"),
    timeout: numberValue("timeout", 25),
    retry_times: numberValue("retryTimes", 6),
  };
  if (!payload.username || !payload.password) {
    renderJson({ ok: false, error: { type: "ValidationError", message: "Nhập username và mật khẩu MB trước." } });
    return;
  }
  const data = await requestJson("/api/accounts", { method: "POST", payload });
  const accounts = data?.data?.accounts || [];
  renderAccountOptions(accounts);
  if (accounts.length) {
    mbAccountSelect.focus();
  }
}

async function createMbbankToken() {
  if (!telegramUser?.verified) {
    renderJson({ ok: false, error: { type: "Unauthorized", message: "Đăng nhập Telegram API trước khi lưu phiên MBBank." } });
    return;
  }
  if (!selectedAccount()) {
    renderJson({ ok: false, error: { type: "ValidationError", message: "Bấm Kiểm tra tài khoản và chọn một tài khoản MB trước." } });
    return;
  }
  const data = await requestJson("/api/session", { method: "POST", payload: tokenPayload() });
  const token = data?.data?.token;
  if (token) {
    const savedSession = data?.data?.saved_session || { token, session: data?.data?.session };
    setActiveMbbankSession(savedSession, token);
    document.querySelector("#password").value = "";
    await loadRemoteSessions(false);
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
    sessionButtons.innerHTML = "<span>Chưa có phiên</span>";
    sessionTableBody.innerHTML = '<tr><td colspan="4">Chưa có phiên</td></tr>';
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
    row.innerHTML = `
      <td>${escapeHtml(item.bank || "MB")}</td>
      <td>${escapeHtml(account.account_no || item.username_masked || "")}</td>
      <td><span class="mode-chip">active</span></td>
      <td>${escapeHtml(item.expires_at || "")}</td>
    `;
    sessionTableBody.appendChild(row);
  });
  highlightActiveSessionButton();
}

function highlightActiveSessionButton() {
  const activeId = activeMbbankSession?.session_id || savedSessions.value;
  sessionButtons.querySelectorAll(".session-token-button").forEach((button) => {
    button.classList.toggle("is-active", Boolean(activeId && button.dataset.sessionId === activeId));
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
        balance: "/api/balance?token=<token>",
        history_20: "/historyapimbb/<token>",
        history_20_api: "/api/transaction-history?limit=20&token=<token>",
      },
    },
  });
  highlightActiveSessionButton();
}

async function loadRemoteSessions(render = true) {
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
  const sessionId = savedSessions.value;
  if (!sessionId) {
    renderJson({ ok: false, error: { type: "ValidationError", message: "Chưa chọn phiên để thu hồi." } });
    return;
  }
  await requestJson("/api/session/revoke", { method: "POST", payload: { session_id: sessionId } });
  if (activeMbbankSession?.session_id === sessionId) {
    activeMbbankSession = null;
    tokenInput.value = "";
    localStorage.removeItem(ACTIVE_TOKEN_KEY);
  }
  await loadRemoteSessions(false);
  renderMbbankState();
}

function activeToken() {
  return tokenInput.value.trim();
}

function checkedActionToken() {
  const token = activeToken();
  if (!token) {
    renderJson({ ok: false, error: { type: "ValidationError", message: "Chưa chọn token MBBank." } });
    return "";
  }
  if (!isPublicToken(token)) {
    renderJson({ ok: false, error: { type: "ValidationError", message: tokenLengthMessage() } });
    return "";
  }
  const matched = sessionsCache.find((session) => session.token === token);
  if (matched && activeMbbankSession?.session_id !== matched.session_id) {
    activeMbbankSession = matched;
    savedSessions.value = matched.session_id;
    renderMbbankState();
    highlightActiveSessionButton();
  } else if (activeMbbankSession?.token && activeMbbankSession.token !== token) {
    activeMbbankSession = null;
    renderMbbankState();
    highlightActiveSessionButton();
  }
  return token;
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

async function loadHealth() {
  const data = await requestJson("/api/health", { render: false, busy: false });
  healthStatus.textContent = data?.ok ? "API online" : "Lỗi health";
  healthStatus.classList.toggle("ok", Boolean(data?.ok));
}

function buildApiDocs() {
  const baseUrl = window.location.origin;
  const token = activeToken() || SAMPLE_PUBLIC_TOKEN;
  const withToken = (path) => `${baseUrl}${path}${path.includes("?") ? "&" : "?"}token=${encodeURIComponent(token)}`;
  const historyDirectUrl = `${baseUrl}/historyapimbb/${encodeURIComponent(token)}`;
  const historyRefreshUrl = `${historyDirectUrl}?refresh=1`;
  const historyCompactUrl = `${historyDirectUrl}?compact=1`;
  const historySample = {
    totalRows: "23",
    maxAcentrysmo: "15400380592",
    transactionInfos: [
      {
        id: "15200528490",
        arrangementId: "043208795,VND-1719225343588-f60598f689b4727410b23271dcf70b811f86b1d47ab4dfd3ebe15caf0214ebd2",
        reference: "000ZP03XX41626664",
        xref: "0002416188729436",
        description: "GIAO DICH THE 3705 TAI APPLE.COM/BILLITUNES.COMIE",
        category: "transaction_CategoryCardSpend",
        bookingDate: "2024-06-09",
        valueDate: "2024-06-10",
        amount: "260000",
        currency: "VND",
        creditDebitIndicator: "DBIT",
        runningBalance: "63000",
        ofsAcctNo: "00000036023",
        ofsAcctName: "NOSTRO-VCB-THANH TOAN VISA",
        creditorBankNameVn: "Ngân hàng Thương mại Cổ phần Tiên Phong",
        creditorBankNameEn: "Tien Phong Commercial Joint Stock Bank",
      },
      {
        id: "15200522600",
        arrangementId: "00005308795,VND-1719225343588-f60598f689b4727410b23271dcf70b811f86b1d47ab4dfd3ebe15caf0214ebd2",
        reference: "661V602241626017",
        xref: "PGN0001146543592",
        description: "chuyen khoan-090624-11:10:16 906455",
        category: "transaction_CategoryMoneyIn",
        bookingDate: "2024-06-09",
        valueDate: "2024-06-10",
        amount: "300000",
        currency: "VND",
        creditDebitIndicator: "CRDT",
        runningBalance: "323000",
        ofsAcctNo: "16467921",
        creditorBankNameVn: "Ngân hàng Á Châu",
        creditorBankNameEn: "Asia Commercial Bank",
      },
    ],
  };
  return {
    ok: true,
    action: "api.docs",
    title: "Tài liệu API",
    active_bank: "MBBANK",
    base_url: baseUrl,
    token: {
      format: `${PUBLIC_TOKEN_LENGTH} ký tự`,
      current: token,
      note: "Token là token công khai của từng phiên MB đã lưu. Mỗi token gắn với đúng một tài khoản MB đã chọn.",
    },
    polling: {
      enabled: false,
      note: "Web không tự check mỗi 5 giây. API chỉ chạy khi bạn bấm nút hoặc gọi link có token hợp lệ.",
    },
    history_cache: {
      enabled: true,
      default_seconds: 15,
      env: "MBBANK_HISTORY_CACHE_SECONDS",
      note: "Endpoint /historyapimbb/<token> mặc định trả JSON dạng dọc dễ đọc và vẫn dùng cache MongoDB. Thêm ?compact=1 nếu muốn JSON một dòng để máy đọc nhanh hơn, hoặc ?refresh=1 để lấy mới từ MB.",
    },
    endpoints: {
      health: {
        method: "GET",
        url: `${baseUrl}/api/health`,
        token_required: false,
        sample_response: { ok: true, action: "health", data: { service: "MBBank API Token Gateway" } },
      },
      accounts: {
        method: "POST",
        url: `${baseUrl}/api/accounts`,
        token_required: false,
        body: {
          mode: "real",
          bank: "MB",
          username: "TEN_DANG_NHAP_MB",
          password: "MAT_KHAU_MB",
          timeout: 25,
          retry_times: 6,
        },
        sample_response: {
          ok: true,
          action: "accounts",
          data: {
            accounts: [
              { account_no: "0123456789", account_name: "NGUYEN VAN A", currency: "VND", balance: "12500000" },
            ],
          },
        },
      },
      create_session: {
        method: "POST",
        url: `${baseUrl}/api/session`,
        token_required: false,
        auth_required: "Telegram session",
        headers: { Authorization: "Bearer <telegram_session>", "X-Telegram-Session": "<telegram_session>" },
        body: {
          mode: "real",
          bank: "MB",
          username: "TEN_DANG_NHAP_MB",
          password: "MAT_KHAU_MB",
          account_no: "0123456789",
          ttl_days: 30,
          timeout: 25,
          retry_times: 6,
        },
        sample_response: {
          ok: true,
          action: "session.create",
          data: {
            token: SAMPLE_PUBLIC_TOKEN,
            token_type: "MBBANK_PUBLIC_TOKEN",
            token_length: PUBLIC_TOKEN_LENGTH,
            session: { bank: "MB", account_no: "0123456789", account_name: "NGUYEN VAN A" },
          },
        },
      },
      session_info: {
        method: "GET",
        url: withToken("/api/session/info"),
        token_required: true,
        sample_response: { ok: true, action: "session.info", data: { bank: "MB", account_no: "0123456789" } },
      },
      balance: {
        method: "GET",
        url: withToken("/api/balance"),
        token_required: true,
        sample_response: {
          ok: true,
          action: "balance",
          data: { selectedAccount: { account_no: "0123456789", balance: "12500000", currency: "VND" } },
        },
      },
      transaction_history_20: {
        method: "GET",
        title: "Lịch sử 20 giao dịch gần nhất",
        url: historyDirectUrl,
        display: `GET ${historyDirectUrl}`,
        refresh_url: historyRefreshUrl,
        refresh_display: `GET ${historyRefreshUrl}`,
        compact_url: historyCompactUrl,
        compact_display: `GET ${historyCompactUrl}`,
        token_required: true,
        note: "Endpoint này trả thẳng JSON lịch sử theo format transactionInfos, không bọc ok/data. Mặc định JSON xuống dòng dễ đọc; thêm ?compact=1 nếu muốn một dòng.",
        sample_response: historySample,
      },
      transaction_history_20_api: {
        method: "GET",
        url: withToken("/api/transaction-history?limit=20"),
        token_required: true,
        note: "Endpoint API chuẩn vẫn bọc response trong ok/data/meta, nhưng data có cùng format với transactionInfos.",
        sample_response: {
          ok: true,
          action: "transaction_history",
          data: historySample,
        },
      },
      userinfo: {
        method: "GET",
        url: withToken("/api/userinfo"),
        token_required: true,
      },
      cards: {
        method: "GET",
        url: withToken("/api/cards"),
        token_required: true,
      },
      savings: {
        method: "GET",
        url: withToken("/api/savings"),
        token_required: true,
      },
      loans: {
        method: "GET",
        url: withToken("/api/loans"),
        token_required: true,
      },
    },
    headers: {
      optional_api_key: "X-API-Key: <MBBANK_WEB_API_KEY nếu server bật>",
      token_header_alternative: `X-MBBank-Token: <token ${PUBLIC_TOKEN_LENGTH} ký tự>`,
    },
  };
}

checkTelegramButton.addEventListener("click", () => checkTelegram(true));
logoutTelegramButton.addEventListener("click", logoutTelegram);
document.querySelector("#checkAccounts").addEventListener("click", checkMbbankAccounts);
document.querySelector("#createToken").addEventListener("click", createMbbankToken);
document.querySelector("#sessionInfo").addEventListener("click", async () => {
  const token = checkedActionToken();
  if (!token) return;
  await requestJson(`/api/session/info?token=${encodeURIComponent(token)}`);
});
document.querySelector("#checkBalance").addEventListener("click", checkBalance);
document.querySelector("#checkHistory").addEventListener("click", checkTransactionHistory);
document.querySelector("#newMbbankSession").addEventListener("click", () => {
  activeMbbankSession = null;
  tokenInput.value = "";
  localStorage.removeItem(ACTIVE_TOKEN_KEY);
  renderMbbankState();
  highlightActiveSessionButton();
});
document.querySelector("#copyToken").addEventListener("click", async () => navigator.clipboard.writeText(tokenInput.value.trim()));
document.querySelector("#loadSessions").addEventListener("click", () => loadRemoteSessions(true));
document.querySelector("#revokeSession").addEventListener("click", revokeSession);
document.querySelector("#apiDocs").addEventListener("click", () => renderJson(buildApiDocs()));
document.querySelector("#copyJson").addEventListener("click", async () => navigator.clipboard.writeText(output.textContent));

savedSessions.addEventListener("change", () => {
  const item = sessionsCache.find((session) => session.session_id === savedSessions.value);
  if (item?.token) selectSavedSession(item);
});

apiKeyInput.addEventListener("input", () => localStorage.setItem(API_KEY, value("apiKey")));
tokenInput.addEventListener("input", () => {
  const token = tokenInput.value.trim();
  tokenInput.value = token;
  if (token && isPublicToken(token)) {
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
  document.querySelector(`#${id}`).addEventListener("input", () => renderAccountOptions([], "Bấm kiểm tra tài khoản trước"));
});

if (getTelegramToken()) {
  telegramUser = cachedTelegramUser();
}
renderTelegramState();
refreshSessions();
renderMbbankState();
loadHealth();
loadAuthConfig();
checkTelegram(false).then((ok) => {
  if (ok) loadRemoteSessions(false);
});
