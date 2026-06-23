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

const API_KEY = "mbbank_api_key";
const ACTIVE_TOKEN_KEY = "mbbank_active_token";
const TELEGRAM_TOKEN_KEY = "mbbank_telegram_session";
const TELEGRAM_USER_KEY = "mbbank_telegram_user";

let telegramUser = null;
let sessionsCache = [];
let authConfig = {};

apiKeyInput.value = localStorage.getItem(API_KEY) || "";
tokenInput.value = localStorage.getItem(ACTIVE_TOKEN_KEY) || "";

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
  telegramHint.textContent = "Đã đăng nhập Telegram. Nút đăng nhập đã được thay bằng đăng xuất.";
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
    telegramHint.textContent = "Đã lưu phiên Telegram từ Telegram API.";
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
  return {
    mode: "real",
    bank: value("bank") || "MB",
    username: value("username"),
    password: value("password"),
    ttl_days: numberValue("ttlDays", 30),
    timeout: numberValue("timeout", 25),
    retry_times: numberValue("retryTimes", 6),
    validate: document.querySelector("#validateLogin").checked,
    save: true,
  };
}

async function createMbbankToken() {
  if (!telegramUser?.verified) {
    renderJson({ ok: false, error: { type: "Unauthorized", message: "Đăng nhập Telegram API trước khi lưu phiên MBBank." } });
    return;
  }
  const data = await requestJson("/api/session", { method: "POST", payload: tokenPayload() });
  const token = data?.data?.token;
  if (token) {
    tokenInput.value = token;
    localStorage.setItem(ACTIVE_TOKEN_KEY, token);
    await loadRemoteSessions(false);
  }
}

function sessionLabel(item) {
  return `${item.bank || "MB"} - ${item.username_masked || "token"} - ${item.mode || "real"}`;
}

function refreshSessions() {
  savedSessions.innerHTML = '<option value="">Chọn phiên đã lưu</option>';
  sessionTableBody.innerHTML = "";

  if (!sessionsCache.length) {
    sessionTableBody.innerHTML = '<tr><td colspan="4">Chưa có phiên trong MongoDB.</td></tr>';
    return;
  }

  sessionsCache.forEach((item) => {
    const option = document.createElement("option");
    option.value = item.session_id;
    option.textContent = sessionLabel(item);
    savedSessions.appendChild(option);

    const row = document.createElement("tr");
    row.innerHTML = `
      <td>${escapeHtml(item.bank || "MB")}</td>
      <td>${escapeHtml(item.username_masked || "")}</td>
      <td><span class="mode-chip">active</span></td>
      <td>${escapeHtml(item.expires_at || "")}</td>
    `;
    sessionTableBody.appendChild(row);
  });
}

async function loadRemoteSessions(render = true) {
  const data = await requestJson("/api/sessions", { render, busy: render });
  if (data?.ok && Array.isArray(data?.data?.sessions)) {
    sessionsCache = data.data.sessions;
    refreshSessions();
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
  await loadRemoteSessions(false);
}

async function loadHealth() {
  const data = await requestJson("/api/health", { render: false, busy: false });
  healthStatus.textContent = data?.ok ? "API online" : "Lỗi health";
  healthStatus.classList.toggle("ok", Boolean(data?.ok));
}

checkTelegramButton.addEventListener("click", () => checkTelegram(true));
logoutTelegramButton.addEventListener("click", logoutTelegram);
document.querySelector("#createToken").addEventListener("click", createMbbankToken);
document.querySelector("#sessionInfo").addEventListener("click", async () => {
  const token = tokenInput.value.trim();
  if (!token) {
    renderJson({ ok: false, error: { type: "ValidationError", message: "Chưa có token." } });
    return;
  }
  await requestJson(`/api/session/info?token=${encodeURIComponent(token)}`);
});
document.querySelector("#copyToken").addEventListener("click", async () => navigator.clipboard.writeText(tokenInput.value.trim()));
document.querySelector("#loadSessions").addEventListener("click", () => loadRemoteSessions(true));
document.querySelector("#revokeSession").addEventListener("click", revokeSession);
document.querySelector("#copyJson").addEventListener("click", async () => navigator.clipboard.writeText(output.textContent));

savedSessions.addEventListener("change", () => {
  const item = sessionsCache.find((session) => session.session_id === savedSessions.value);
  if (item?.token) {
    tokenInput.value = item.token;
    localStorage.setItem(ACTIVE_TOKEN_KEY, item.token);
  }
});

apiKeyInput.addEventListener("input", () => localStorage.setItem(API_KEY, value("apiKey")));
tokenInput.addEventListener("input", () => localStorage.setItem(ACTIVE_TOKEN_KEY, tokenInput.value.trim()));

if (getTelegramToken()) {
  telegramUser = cachedTelegramUser();
}
renderTelegramState();
refreshSessions();
loadHealth();
loadAuthConfig();
checkTelegram(false).then((ok) => {
  if (ok) loadRemoteSessions(false);
});
