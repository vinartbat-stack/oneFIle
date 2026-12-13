/**
 * Значения по умолчанию.
 * Если сайт открыт статически (без server.py), используются они.
 * Если работает server.py — данные приходят из /api/file.
 */
const DEFAULT_FILE = {
  name: "release.zip",
  url: "files/release.zip",
  version: "1.0.0",
  date: "2026-12-09",
  size: 291,
  sha256: "d060ad604d85aa1dd5a1e09c5f80f8c79905ab2d4b045c05f4b77fa7a37d0c89",
};

const FILE = { ...DEFAULT_FILE };

/* ===== Элементы ===== */
const el = {
  version: document.getElementById("version"),
  fileName: document.getElementById("fileName"),
  fileSize: document.getElementById("fileSize"),
  fileDate: document.getElementById("fileDate"),
  downloadBtn: document.getElementById("downloadBtn"),
  downloadLabel: document.getElementById("downloadLabel"),
  downloadSize: document.getElementById("downloadSize"),
  progress: document.getElementById("progress"),
  progressFill: document.getElementById("progressFill"),
  progressText: document.getElementById("progressText"),
  progressSpeed: document.getElementById("progressSpeed"),
  status: document.getElementById("status"),
  sha256: document.getElementById("sha256"),
  copyBtn: document.getElementById("copyBtn"),
};

const track = el.progress.querySelector(".progress__track");

// Большие файлы не буферизуем в памяти браузера — отдаём их напрямую.
const DIRECT_DOWNLOAD_LIMIT = 200 * 1024 * 1024;

let busy = false;
let knownSize = FILE.size || 0;
let metadataFromApi = false;

/* ===== Форматирование ===== */
const UNITS = ["Б", "КБ", "МБ", "ГБ", "ТБ"];

function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return "—";
  const i = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), UNITS.length - 1);
  const value = bytes / 1024 ** i;
  return `${new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 1 }).format(value)} ${UNITS[i]}`;
}

function formatDate(iso) {
  const date = new Date(`${iso}T00:00:00`);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat("ru-RU", {
    day: "numeric",
    month: "long",
    year: "numeric",
  }).format(date);
}

function setStatus(text, kind = "") {
  el.status.textContent = text;
  el.status.className = `status${kind ? ` status--${kind}` : ""}`;
}

/* ===== Отрисовка ===== */
function render() {
  document.title = `Скачать ${FILE.name}`;
  el.version.textContent = FILE.version;
  el.fileName.textContent = FILE.name;
  el.fileSize.textContent = knownSize ? formatBytes(knownSize) : "размер уточняется";
  el.fileDate.textContent = formatDate(FILE.date);
  el.downloadSize.textContent = knownSize ? formatBytes(knownSize) : "";
  el.sha256.textContent = FILE.sha256 || "не указана";
  el.sha256.title = FILE.sha256 || "";
}

async function loadMetadata() {
  try {
    const res = await fetch("/api/file", {
      cache: "no-store",
      headers: { Accept: "application/json" },
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);

    const data = await res.json();
    if (!data || typeof data.name !== "string" || !data.name) {
      throw new Error("Некорректный ответ API");
    }

    FILE.name = data.name;
    FILE.url = typeof data.url === "string" && data.url ? data.url : FILE.url;
    FILE.version = data.version || FILE.version;
    FILE.date = data.date || FILE.date;
    FILE.size = Number(data.size) || 0;
    FILE.sha256 = data.sha256 || FILE.sha256;
    knownSize = FILE.size;
    metadataFromApi = true;
    render();
  } catch {
    // Статический хостинг или сервер недоступен — остаёмся на значениях по умолчанию.
    refineSize();
  }
}

async function refineSize() {
  try {
    const res = await fetch(FILE.url, { method: "HEAD", cache: "no-store" });
    const length = Number(res.headers.get("content-length"));
    if (res.ok && length > 0 && length !== knownSize) {
      knownSize = length;
      render();
    }
  } catch {
    /* CORS или file:// — не критично */
  }
}

/* ===== Прогресс ===== */
function resetProgress(unknownTotal = false) {
  el.progress.hidden = false;
  el.progress.classList.toggle("progress--indeterminate", unknownTotal);
  el.progressFill.style.width = unknownTotal ? "" : "0%";
  el.progressText.textContent = unknownTotal ? "Загрузка…" : "0%";
  el.progressSpeed.textContent = "";
  track.setAttribute("role", "progressbar");
  track.setAttribute("aria-valuemin", "0");
  track.setAttribute("aria-valuemax", "100");
  if (!unknownTotal) track.setAttribute("aria-valuenow", "0");
  else track.removeAttribute("aria-valuenow");
}

function updateProgress(received, total, startedAt) {
  const hasTotal = total > 0;
  const percent = hasTotal ? Math.min(100, (received / total) * 100) : 0;

  el.progress.classList.remove("progress--indeterminate");
  el.progressFill.style.width = hasTotal ? `${percent}%` : "40%";
  el.progressText.textContent = hasTotal
    ? `${Math.floor(percent)}% · ${formatBytes(received)} из ${formatBytes(total)}`
    : `Загружено ${formatBytes(received)}`;

  if (hasTotal) track.setAttribute("aria-valuenow", String(Math.floor(percent)));

  const seconds = (performance.now() - startedAt) / 1000;
  if (seconds > 0.4) {
    el.progressSpeed.textContent = `${formatBytes(received / seconds)}/с`;
  }
}

function finishProgress() {
  el.progress.classList.remove("progress--indeterminate");
  el.progressFill.style.width = "100%";
  el.progressText.textContent = "100%";
  el.progressSpeed.textContent = "";
  track.setAttribute("aria-valuenow", "100");
}

/* ===== Скачивание ===== */
function setBusy(value) {
  busy = value;
  el.downloadBtn.disabled = value;
  el.downloadBtn.setAttribute("aria-busy", String(value));
  el.downloadLabel.textContent = value ? "Скачиваем…" : "Скачать";
}

function saveBlob(blob) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = FILE.name;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

function directDownload() {
  const a = document.createElement("a");
  a.href = FILE.url;
  a.download = FILE.name;
  document.body.append(a);
  a.click();
  a.remove();
}

function errorMessage(error) {
  return error instanceof Error ? error.message : String(error);
}

async function download() {
  if (busy) return;

  setBusy(true);
  setStatus("Готовим файл…");
  resetProgress(!knownSize);

  try {
    const res = await fetch(FILE.url, { cache: "no-store" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);

    const total = Number(res.headers.get("content-length")) || knownSize || 0;
    knownSize = total;
    if (total) render();

    if (total > DIRECT_DOWNLOAD_LIMIT) {
      if (res.body) res.body.cancel().catch(() => {});
      el.progress.hidden = true;
      directDownload();
      setStatus("Большой файл — скачивание передано браузеру.", "success");
      return;
    }

    if (!res.body) {
      // Нет потокового чтения — отдаём файл браузеру напрямую.
      el.progress.hidden = true;
      directDownload();
      setStatus("Скачивание началось.", "success");
      return;
    }

    const reader = res.body.getReader();
    const chunks = [];
    let received = 0;
    const startedAt = performance.now();

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      chunks.push(value);
      received += value.length;
      updateProgress(received, total, startedAt);
    }

    const type = res.headers.get("content-type") || "application/octet-stream";
    const blob = new Blob(chunks, { type });

    saveBlob(blob);
    finishProgress();
    setStatus("Готово — файл скачан. При желании сверьте SHA-256.", "success");
  } catch (error) {
    // Сетевая ошибка или CORS: fetch не даёт прогресс, но прямая ссылка сработает.
    if (error instanceof TypeError) {
      directDownload();
      el.progress.hidden = true;
      setStatus("Прогресс недоступен — начинаем обычное скачивание.", "success");
      return;
    }

    el.progress.hidden = true;
    setStatus(`Не удалось скачать файл: ${errorMessage(error)}.`, "error");
  } finally {
    setBusy(false);
  }
}

/* ===== Копирование SHA-256 ===== */
async function copyHash() {
  if (!FILE.sha256) return;

  try {
    await navigator.clipboard.writeText(FILE.sha256);
  } catch {
    const area = document.createElement("textarea");
    area.value = FILE.sha256;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.append(area);
    area.select();
    document.execCommand("copy");
    area.remove();
  }

  const text = el.copyBtn.querySelector(".copy__text");
  const previous = text.textContent;
  el.copyBtn.classList.add("copy--done");
  text.textContent = "Скопировано";
  setStatus("SHA-256 скопирован в буфер обмена.", "success");

  setTimeout(() => {
    el.copyBtn.classList.remove("copy--done");
    text.textContent = previous;
  }, 2000);
}

/* ===== Инициализация ===== */
el.downloadBtn.addEventListener("click", download);
el.copyBtn.addEventListener("click", copyHash);

render();
loadMetadata();
