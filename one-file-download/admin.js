/* Админка: вход, статус файла и загрузка замены */

const loginView = document.getElementById("loginView");
const panelView = document.getElementById("panelView");

const loginForm = document.getElementById("loginForm");
const passwordInput = document.getElementById("password");
const loginBtn = document.getElementById("loginBtn");
const loginMsg = document.getElementById("loginMsg");

const logoutBtn = document.getElementById("logoutBtn");
const limitText = document.getElementById("limit");

const curName = document.getElementById("curName");
const curVersion = document.getElementById("curVersion");
const curSize = document.getElementById("curSize");
const curDate = document.getElementById("curDate");
const curSha = document.getElementById("curSha");

const uploadForm = document.getElementById("uploadForm");
const drop = document.getElementById("drop");
const fileInput = document.getElementById("fileInput");
const dropHint = document.getElementById("dropHint");
const versionInput = document.getElementById("versionInput");
const nameInput = document.getElementById("nameInput");
const uploadBtn = document.getElementById("uploadBtn");
const uploadProgress = document.getElementById("uploadProgress");
const uploadFill = document.getElementById("uploadFill");
const uploadPct = document.getElementById("uploadPct");
const uploadMsg = document.getElementById("uploadMsg");

let csrf = "";
let maxBytes = 0;
let selectedFile = null;
let uploading = false;
let progressTimer = 0;

/* ===== Утилиты ===== */

class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    cache: "no-store",
    ...options,
    headers: {
      Accept: "application/json",
      ...(options.headers || {}),
    },
  });

  let data = {};
  const type = res.headers.get("content-type") || "";
  if (type.includes("application/json")) {
    try {
      data = await res.json();
    } catch {
      data = {};
    }
  }

  if (!res.ok) {
    throw new ApiError(data.error || `HTTP ${res.status}`, res.status);
  }
  return data;
}

function fmtBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return "—";
  const units = ["Б", "КБ", "МБ", "ГБ", "ТБ"];
  const i = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  const value = bytes / 1024 ** i;
  return `${new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 1 }).format(value)} ${units[i]}`;
}

function fmtDate(iso) {
  if (!iso) return "—";
  const date = new Date(`${iso}T00:00:00`);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat("ru-RU", {
    day: "numeric",
    month: "long",
    year: "numeric",
  }).format(date);
}

function setMsg(node, text, kind = "") {
  node.textContent = text;
  node.className = `msg${kind ? ` msg--${kind}` : ""}`;
}

/* ===== Виды ===== */

function showLogin(message = "") {
  csrf = "";
  loginView.hidden = false;
  panelView.hidden = true;
  setMsg(loginMsg, message, message ? "error" : "");
  passwordInput.focus();
}

function showPanel() {
  loginView.hidden = true;
  panelView.hidden = false;
}

/* ===== Текущий файл ===== */

function renderCurrent(file) {
  if (!file) {
    curName.textContent = "Файл ещё не загружен";
    curVersion.textContent = "—";
    curSize.textContent = "—";
    curDate.textContent = "—";
    curSha.textContent = "—";
    return;
  }

  curName.textContent = file.name;
  curVersion.textContent = `v${file.version}`;
  curSize.textContent = fmtBytes(file.size);
  curDate.textContent = fmtDate(file.date);
  curSha.textContent = file.sha256 || "—";

  versionInput.value = file.version || "";
  nameInput.placeholder = file.name || "как у файла";
}

async function loadCurrent() {
  try {
    const file = await api("/api/file");
    renderCurrent(file);
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      showLogin("Сессия истекла. Войдите заново.");
      return;
    }
    renderCurrent(null);
  }
}

/* ===== Вход / выход ===== */

loginForm.addEventListener("submit", async (event) => {
  event.preventDefault();

  const password = passwordInput.value;
  if (!password) return;

  loginBtn.disabled = true;
  setMsg(loginMsg, "Проверяем…");

  try {
    const data = await api("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password }),
    });
    csrf = data.csrf || "";
    passwordInput.value = "";
    setMsg(loginMsg, "");
    showPanel();
    await loadCurrent();
  } catch (error) {
    setMsg(loginMsg, error.message || "Не удалось войти.", "error");
  } finally {
    loginBtn.disabled = false;
  }
});

logoutBtn.addEventListener("click", async () => {
  try {
    await api("/api/logout", {
      method: "POST",
      headers: { "X-CSRF-Token": csrf },
    });
  } catch {
    /* даже если сервер недоступен, показываем форму входа */
  }
  showLogin();
});

/* ===== Выбор файла ===== */

function setSelectedFile(file) {
  if (!file) return;

  if (!file.size) {
    setMsg(uploadMsg, "Файл пустой.", "error");
    return;
  }
  if (maxBytes && file.size > maxBytes) {
    setMsg(uploadMsg, `Файл больше лимита (${fmtBytes(maxBytes)}).`, "error");
    return;
  }

  selectedFile = file;
  drop.classList.add("drop--has-file");
  dropHint.textContent = `${file.name} · ${fmtBytes(file.size)}`;
  nameInput.placeholder = file.name;
  setMsg(uploadMsg, "");
  uploadBtn.disabled = uploading || !csrf;
}

fileInput.addEventListener("change", () => {
  if (fileInput.files && fileInput.files[0]) {
    setSelectedFile(fileInput.files[0]);
  }
});

["dragenter", "dragover"].forEach((name) => {
  drop.addEventListener(name, (event) => {
    event.preventDefault();
    drop.classList.add("drop--over");
  });
});

["dragleave", "drop"].forEach((name) => {
  drop.addEventListener(name, (event) => {
    event.preventDefault();
    drop.classList.remove("drop--over");
  });
});

drop.addEventListener("drop", (event) => {
  const file = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
  if (file) setSelectedFile(file);
});

/* ===== Загрузка ===== */

uploadForm.addEventListener("submit", (event) => {
  event.preventDefault();
  if (!selectedFile || !csrf || uploading) return;

  uploading = true;
  clearTimeout(progressTimer);
  uploadBtn.disabled = true;
  fileInput.disabled = true;
  uploadProgress.hidden = false;
  uploadFill.style.width = "0%";
  uploadPct.textContent = "0%";
  setMsg(uploadMsg, "Загружаем…");

  const xhr = new XMLHttpRequest();
  xhr.open("POST", "/api/upload");

  xhr.setRequestHeader("X-CSRF-Token", csrf);
  xhr.setRequestHeader("X-Filename", encodeURIComponent(selectedFile.name));

  const version = versionInput.value.trim();
  if (version) xhr.setRequestHeader("X-File-Version", encodeURIComponent(version));

  const displayName = nameInput.value.trim();
  if (displayName) xhr.setRequestHeader("X-Display-Name", encodeURIComponent(displayName));

  xhr.upload.onprogress = (progressEvent) => {
    if (!progressEvent.lengthComputable) {
      uploadPct.textContent = "…";
      return;
    }
    const percent = Math.min(100, (progressEvent.loaded / progressEvent.total) * 100);
    uploadFill.style.width = `${percent}%`;
    uploadPct.textContent = `${Math.floor(percent)}%`;
  };

  const finish = () => {
    uploading = false;
    uploadBtn.disabled = !selectedFile || !csrf;
    fileInput.disabled = false;
  };

  xhr.onload = () => {
    let data = {};
    try {
      data = JSON.parse(xhr.responseText);
    } catch {
      data = {};
    }

    if (xhr.status === 200 && data.ok) {
      uploadFill.style.width = "100%";
      uploadPct.textContent = "100%";
      renderCurrent(data.file);
      setMsg(uploadMsg, "Файл заменён. Сайт уже отдаёт новую версию.", "success");

      selectedFile = null;
      fileInput.value = "";
      drop.classList.remove("drop--has-file");
      dropHint.textContent = "Перетащите файл или нажмите";
      nameInput.value = "";
      clearTimeout(progressTimer);
      progressTimer = setTimeout(() => {
        uploadProgress.hidden = true;
      }, 1200);
      finish();
      return;
    }

    if (xhr.status === 401) {
      showLogin("Сессия истекла. Войдите заново.");
      finish();
      return;
    }

    uploadProgress.hidden = true;
    setMsg(uploadMsg, data.error || `Не удалось загрузить (HTTP ${xhr.status}).`, "error");
    finish();
  };

  xhr.onerror = () => {
    uploadProgress.hidden = true;
    setMsg(uploadMsg, "Сеть недоступна. Попробуйте ещё раз.", "error");
    finish();
  };

  xhr.send(selectedFile);
});

/* ===== Старт ===== */

(async function init() {
  try {
    const session = await api("/api/session");
    maxBytes = (session.max_upload_mb || 0) * 1024 * 1024;
    limitText.textContent = session.max_upload_mb
      ? `до ${session.max_upload_mb} МБ`
      : "—";

    if (session.authenticated && session.csrf) {
      csrf = session.csrf;
      showPanel();
      await loadCurrent();
    } else {
      showLogin();
    }
  } catch {
    showLogin("Сервер недоступен.");
  }
})();
