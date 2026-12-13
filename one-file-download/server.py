#!/usr/bin/env python3
"""
Сайт с одним файлом и админкой.

Запуск:
    python3 server.py                  # http://127.0.0.1:8080
    python3 server.py --host 0.0.0.0   # доступ из сети

Пароль администратора задаётся один раз:
    python3 server.py --set-password
или через переменную окружения ADMIN_PASSWORD.

Стандартная библиотека, без зависимостей.
"""

import argparse
import base64
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import sys
import threading
import time
import traceback
import urllib.parse
from datetime import datetime, timezone
from getpass import getpass
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
FILES_DIR = BASE_DIR / "files"
DATA_DIR = BASE_DIR / "data"
META_PATH = DATA_DIR / "meta.json"
AUTH_PATH = DATA_DIR / "auth.json"

COOKIE_NAME = "ofd_session"
SESSION_TTL = 12 * 60 * 60          # 12 часов
LOGIN_MAX_FAILS = 5                 # попыток за окно
LOGIN_WINDOW = 10 * 60              # окно, секунд
LOGIN_DELAY = 0.4                   # задержка при ошибке, секунд

STATIC_ROUTES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/admin": ("admin.html", "text/html; charset=utf-8"),
    "/admin.css": ("admin.css", "text/css; charset=utf-8"),
    "/admin.js": ("admin.js", "text/javascript; charset=utf-8"),
}

CSP = (
    "default-src 'self'; "
    "img-src 'self' data:; "
    "style-src 'self'; "
    "script-src 'self'; "
    "connect-src 'self'; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)

STORED_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


def valid_stored_name(name: str) -> bool:
    if not isinstance(name, str) or not 0 < len(name) <= 120:
        return False
    if name in (".", "..") or name.startswith("."):
        return False
    if "/" in name or "\\" in name or "\x00" in name:
        return False
    return all(ord(ch) >= 32 and ch != "\x7f" for ch in name)

MAX_UPLOAD = 2048 * 1024 * 1024     # переопределяется аргументом
TRUST_PROXY = False

META_LOCK = threading.RLock()
SESSIONS_LOCK = threading.Lock()
LOGIN_LOCK = threading.Lock()

SESSIONS = {}                       # token -> {"csrf", "expires"}
LOGIN_FAILS = {}                    # ip -> [timestamps]

META = None


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ===== Утилиты =====

def utc_now():
    return datetime.now(timezone.utc)


def iso_now():
    return utc_now().isoformat(timespec="seconds")


def write_atomic(path: Path, data: bytes, mode=0o644):
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        os.chmod(path, mode)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def b64e(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def b64d(value: str) -> bytes:
    return base64.b64decode(value.encode("ascii"))


def make_password_record(password: str) -> dict:
    salt = secrets.token_bytes(16)
    params = {"n": 2 ** 14, "r": 8, "p": 1}
    dk = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, dklen=32, maxmem=64 * 1024 * 1024, **params
    )
    return {
        "algo": "scrypt",
        "salt": b64e(salt),
        "hash": b64e(dk),
        "n": params["n"],
        "r": params["r"],
        "p": params["p"],
    }


def verify_password_record(password: str, record: dict) -> bool:
    try:
        expected = b64d(record["hash"])
        dk = hashlib.scrypt(
            password.encode("utf-8"),
            salt=b64d(record["salt"]),
            dklen=len(expected),
            n=int(record.get("n", 2 ** 14)),
            r=int(record.get("r", 8)),
            p=int(record.get("p", 1)),
            maxmem=64 * 1024 * 1024,
        )
        return hmac.compare_digest(dk, expected)
    except (KeyError, ValueError, TypeError):
        return False


def load_auth():
    try:
        return json.loads(AUTH_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_meta(meta: dict):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8")
    write_atomic(META_PATH, payload, mode=0o644)


def load_meta():
    try:
        meta = json.loads(META_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    required = {"display_name", "stored_name", "version", "date", "size", "sha256"}
    if not required.issubset(meta):
        return None
    return meta


def seed_meta():
    """Первый запуск: берём уже лежащий файл из files/ и описываем его."""
    if not FILES_DIR.is_dir():
        return None
    candidates = [
        path for path in FILES_DIR.iterdir()
        if path.is_file() and not path.name.startswith(".")
    ]
    if not candidates:
        return None

    path = next((p for p in candidates if p.name == "release.zip"), candidates[0])
    stat = path.stat()
    meta = {
        "display_name": path.name,
        "stored_name": path.name,
        "version": "1.0.0",
        "date": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).date().isoformat(),
        "size": stat.st_size,
        "sha256": sha256_file(path),
        "uploaded_at": iso_now(),
    }
    save_meta(meta)
    return meta


def meta_public(meta: dict) -> dict:
    return {
        "name": meta["display_name"],
        "url": "/download",
        "version": meta["version"],
        "date": meta["date"],
        "size": meta["size"],
        "sha256": meta["sha256"],
    }


def clean_display_name(raw: str | None, fallback: str) -> str:
    if not raw:
        return fallback
    name = raw.replace("\\", "/").split("/")[-1]
    name = "".join(ch for ch in name if ch >= " " and ch != "\x7f").strip().strip('"').strip()
    return (name or fallback)[:120]


def clean_version(raw: str | None, fallback: str) -> str:
    if not raw:
        return fallback
    version = "".join(ch for ch in raw if ch >= " " and ch != "\x7f").strip()
    return (version or fallback)[:32]


def sanitize_extension(filename: str) -> str:
    suffix = Path(filename).suffix
    if re.fullmatch(r"\.[A-Za-z0-9]{1,10}", suffix):
        return suffix.lower()
    return ".bin"


def content_disposition(name: str) -> str:
    fallback = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_" for ch in name)
    fallback = fallback or "download"
    encoded = urllib.parse.quote(name, safe="")
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{encoded}"


# ===== Сессии =====

def create_session() -> tuple[str, dict]:
    token = secrets.token_urlsafe(32)
    session = {"csrf": secrets.token_urlsafe(32), "expires": time.time() + SESSION_TTL}
    with SESSIONS_LOCK:
        SESSIONS[token] = session
    return token, session


def get_session(token: str | None):
    if not token:
        return None
    now = time.time()
    with SESSIONS_LOCK:
        session = SESSIONS.get(token)
        if not session:
            return None
        if session["expires"] <= now:
            SESSIONS.pop(token, None)
            return None
        return session


def drop_session(token: str | None):
    if not token:
        return
    with SESSIONS_LOCK:
        SESSIONS.pop(token, None)


def login_blocked(ip: str) -> bool:
    now = time.time()
    with LOGIN_LOCK:
        attempts = [t for t in LOGIN_FAILS.get(ip, []) if now - t < LOGIN_WINDOW]
        if attempts:
            LOGIN_FAILS[ip] = attempts
        else:
            LOGIN_FAILS.pop(ip, None)
        return len(attempts) >= LOGIN_MAX_FAILS


def login_failed(ip: str):
    with LOGIN_LOCK:
        LOGIN_FAILS.setdefault(ip, []).append(time.time())


def login_succeeded(ip: str):
    with LOGIN_LOCK:
        LOGIN_FAILS.pop(ip, None)


# ===== HTTP =====

class Handler(BaseHTTPRequestHandler):
    server_version = "OneFile/2.0"
    protocol_version = "HTTP/1.1"
    timeout = 30

    # --- общее ---

    def client_ip(self) -> str:
        if TRUST_PROXY:
            forwarded = self.headers.get("X-Forwarded-For", "")
            if forwarded:
                return forwarded.split(",")[0].strip()
        return self.client_address[0]

    def is_https(self) -> bool:
        return (
            TRUST_PROXY
            and self.headers.get("X-Forwarded-Proto", "").lower() == "https"
        )

    def security_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Permissions-Policy", "geolocation=(), microphone=(), camera=()")

    def send_payload(self, status, body=b"", content_type=None, cache="no-store",
                     extra=None, close=False):
        self.send_response(status)
        if content_type:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.security_headers()
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if self.command != "HEAD" and body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

    def send_json(self, status, payload, extra=None, close=False):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_payload(status, body, "application/json; charset=utf-8",
                          extra=extra, close=close)

    def send_page(self, status, title, text):
        body = (
            "<!doctype html><html lang=\"ru\"><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            f"<title>{status} — {title}</title>"
            "<style>body{background:#08090a;color:#f1f2f4;font:15px/1.6 system-ui;"
            "display:grid;place-items:center;min-height:100vh;margin:0}"
            "div{text-align:center}p{color:#83878f}b{display:block;font-size:48px;"
            "font-weight:500;margin-bottom:8px}</style>"
            f"<div><b>{status}</b><p>{text}</p></div></html>"
        ).encode("utf-8")
        self.send_payload(status, body, "text/html; charset=utf-8")

    def session_token(self):
        try:
            cookies = SimpleCookie(self.headers.get("Cookie", ""))
        except Exception:
            return None
        morsel = cookies.get(COOKIE_NAME)
        return morsel.value if morsel and morsel.value else None

    def require_admin(self):
        session = get_session(self.session_token())
        if not session:
            raise ApiError(401, "Требуется вход в админку.")
        csrf = self.headers.get("X-CSRF-Token", "")
        if not hmac.compare_digest(csrf.encode("utf-8"), session["csrf"].encode("utf-8")):
            raise ApiError(403, "Неверный CSRF-токен. Обновите страницу.")
        return session

    def check_origin(self):
        origin = self.headers.get("Origin")
        if not origin:
            return
        parsed = urllib.parse.urlsplit(origin)
        host = self.headers.get("Host", "")
        if parsed.netloc.lower() != host.lower():
            raise ApiError(403, "Запрос с чужого Origin.")

    def read_json(self, limit=4096):
        length = self.headers.get("Content-Length")
        if not length:
            raise ApiError(411, "Нужен Content-Length.")
        try:
            size = int(length)
        except ValueError:
            raise ApiError(400, "Некорректный Content-Length.")
        if size < 0 or size > limit:
            raise ApiError(413, "Тело запроса слишком большое.")
        raw = self.rfile.read(size)
        if len(raw) != size:
            raise ApiError(400, "Запрос оборван.")
        try:
            payload = json.loads(raw)
        except ValueError:
            raise ApiError(400, "Некорректный JSON.")
        if not isinstance(payload, dict):
            raise ApiError(400, "Ожидался объект JSON.")
        return payload

    # --- маршруты ---

    def do_GET(self):
        self.dispatch("GET")

    def do_HEAD(self):
        self.dispatch("HEAD")

    def do_POST(self):
        self.dispatch("POST")

    def dispatch(self, method):
        try:
            path = urllib.parse.urlsplit(self.path).path
            if method == "POST":
                self.route_post(path)
            else:
                self.route_get(path)
        except ApiError as error:
            close = self.command == "POST"
            if urllib.parse.urlsplit(self.path).path.startswith("/api/"):
                self.send_json(error.status, {"error": error.message}, close=close)
            else:
                self.send_page(error.status, "Ошибка", error.message)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception:
            traceback.print_exc()
            try:
                self.send_json(500, {"error": "Внутренняя ошибка сервера."}, close=True)
            except Exception:
                pass

    def route_get(self, path):
        if path == "/admin/":
            self.send_response(301)
            self.send_header("Location", "/admin")
            self.send_header("Content-Length", "0")
            self.security_headers()
            self.end_headers()
            return
        if path in STATIC_ROUTES:
            filename, content_type = STATIC_ROUTES[path]
            return self.serve_static(filename, content_type, admin=path.startswith("/admin"))
        if path == "/api/file":
            return self.api_file()
        if path == "/api/session":
            return self.api_session()
        if path == "/download":
            return self.serve_download()
        if path.startswith("/api/"):
            raise ApiError(404, "Неизвестный метод API.")
        self.send_page(404, "Не найдено", "Такой страницы нет.")

    def route_post(self, path):
        if path == "/api/login":
            return self.api_login()
        if path == "/api/logout":
            return self.api_logout()
        if path == "/api/upload":
            return self.api_upload()
        raise ApiError(404, "Неизвестный метод API.")

    # --- статика ---

    def serve_static(self, filename, content_type, admin=False):
        path = BASE_DIR / filename
        try:
            body = path.read_bytes()
        except OSError:
            raise ApiError(404, "Файл не найден.")
        extra = {"X-Robots-Tag": "noindex, nofollow"} if admin else None
        self.send_payload(200, body, content_type, cache="no-cache", extra=extra)

    # --- API ---

    def api_file(self):
        with META_LOCK:
            meta = dict(META) if META else None
        if not meta:
            raise ApiError(404, "Файл ещё не загружен.")
        self.send_json(200, meta_public(meta))

    def api_session(self):
        session = get_session(self.session_token())
        payload = {
            "authenticated": bool(session),
            "max_upload_mb": MAX_UPLOAD // (1024 * 1024),
        }
        if session:
            payload["csrf"] = session["csrf"]
        self.send_json(200, payload)

    def api_login(self):
        self.check_origin()
        ip = self.client_ip()
        if login_blocked(ip):
            raise ApiError(429, "Слишком много попыток. Подождите 10 минут.")

        payload = self.read_json()
        password = payload.get("password")
        if not isinstance(password, str) or not password:
            raise ApiError(400, "Введите пароль.")

        env_password = os.environ.get("ADMIN_PASSWORD")
        if env_password is not None:
            valid = hmac.compare_digest(password.encode("utf-8"), env_password.encode("utf-8"))
        else:
            auth = load_auth()
            valid = bool(auth) and verify_password_record(password, auth)

        if not valid:
            login_failed(ip)
            time.sleep(LOGIN_DELAY)
            raise ApiError(401, "Неверный пароль.")

        login_succeeded(ip)
        drop_session(self.session_token())
        token, session = create_session()

        cookie = (
            f"{COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Strict; "
            f"Max-Age={SESSION_TTL}"
        )
        if self.is_https():
            cookie += "; Secure"

        print(f"[admin] вход с {ip}")
        self.send_json(200, {"ok": True, "csrf": session["csrf"]},
                       extra={"Set-Cookie": cookie})

    def api_logout(self):
        self.check_origin()
        session = get_session(self.session_token())
        if session:
            csrf = self.headers.get("X-CSRF-Token", "")
            if not hmac.compare_digest(csrf.encode("utf-8"), session["csrf"].encode("utf-8")):
                raise ApiError(403, "Неверный CSRF-токен.")
            drop_session(self.session_token())

        cookie = f"{COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
        if self.is_https():
            cookie += "; Secure"
        self.send_json(200, {"ok": True}, extra={"Set-Cookie": cookie})

    def api_upload(self):
        global META

        self.check_origin()
        self.require_admin()

        length_header = self.headers.get("Content-Length")
        if not length_header:
            raise ApiError(411, "Нужен Content-Length.")
        try:
            length = int(length_header)
        except ValueError:
            raise ApiError(400, "Некорректный Content-Length.")
        if length <= 0:
            raise ApiError(400, "Пустой файл.")
        if length > MAX_UPLOAD:
            raise ApiError(
                413,
                f"Файл больше {MAX_UPLOAD // (1024 * 1024)} МБ.",
            )

        raw_name = urllib.parse.unquote(self.headers.get("X-Filename", ""))
        if raw_name:
            raw_name = raw_name.replace("\\", "/").split("/")[-1]
        stored_name = "current" + sanitize_extension(raw_name)
        if not STORED_NAME_RE.fullmatch(stored_name):
            stored_name = "current.bin"

        raw_display = self.headers.get("X-Display-Name")
        display_name = clean_display_name(
            urllib.parse.unquote(raw_display) if raw_display else None,
            clean_display_name(raw_name, "file" + sanitize_extension(raw_name)),
        )
        raw_version = self.headers.get("X-File-Version")
        with META_LOCK:
            old_meta = dict(META) if META else None
        version = clean_version(
            urllib.parse.unquote(raw_version) if raw_version else None,
            old_meta["version"] if old_meta else "1.0.0",
        )

        FILES_DIR.mkdir(parents=True, exist_ok=True)
        tmp_path = FILES_DIR / f".upload-{secrets.token_hex(8)}"
        digest = hashlib.sha256()
        received = 0

        try:
            with tmp_path.open("wb") as handle:
                remaining = length
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        raise ApiError(400, "Загрузка прервана.")
                    handle.write(chunk)
                    digest.update(chunk)
                    received += len(chunk)
                    remaining -= len(chunk)
                handle.flush()
                os.fsync(handle.fileno())

            target = FILES_DIR / stored_name
            sha = digest.hexdigest()

            with META_LOCK:
                previous = META.get("stored_name") if META else None
                os.replace(tmp_path, target)
                os.chmod(target, 0o644)
                meta = {
                    "display_name": display_name,
                    "stored_name": stored_name,
                    "version": version,
                    "date": utc_now().date().isoformat(),
                    "size": received,
                    "sha256": sha,
                    "uploaded_at": iso_now(),
                }
                save_meta(meta)
                META = meta
                if previous and previous != stored_name:
                    try:
                        (FILES_DIR / previous).unlink(missing_ok=True)
                    except OSError:
                        pass

            print(f"[admin] загружен {display_name} ({received} Б, {sha[:12]}…) "
                  f"с {self.client_ip()}")
            self.send_json(200, {"ok": True, "file": meta_public(meta)})
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    # --- скачивание ---

    def serve_download(self):
        with META_LOCK:
            meta = dict(META) if META else None
        if not meta:
            raise ApiError(404, "Файл ещё не загружен.")

        stored = meta.get("stored_name", "")
        if not valid_stored_name(stored):
            raise ApiError(500, "Некорректное имя файла.")

        path = FILES_DIR / stored
        try:
            handle = path.open("rb")
        except OSError:
            raise ApiError(404, "Файл не найден.")

        with handle:
            size = os.fstat(handle.fileno()).st_size
            etag = f'"{meta["sha256"]}"'

            if self.headers.get("If-None-Match", "") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                return

            start, end, status = 0, size - 1, 200
            range_header = self.headers.get("Range", "")
            if range_header and size > 0:
                parsed = self.parse_range(range_header, size)
                if parsed is None:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.security_headers()
                    self.end_headers()
                    return
                start, end = parsed
                status = 206

            length = max(0, end - start + 1)

            self.send_response(status)
            self.send_header("Content-Type",
                             mimetypes.guess_type(stored)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("ETag", etag)
            self.send_header("Content-Disposition", content_disposition(meta["display_name"]))
            self.send_header("Cache-Control", "no-cache")
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.security_headers()
            self.end_headers()

            if self.command == "HEAD" or length == 0:
                return

            try:
                handle.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = handle.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

    @staticmethod
    def parse_range(value: str, size: int):
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", value.strip())
        if not match:
            return None
        raw_start, raw_end = match.groups()
        if not raw_start and not raw_end:
            return None
        try:
            if not raw_start:
                suffix = int(raw_end)
                if suffix <= 0:
                    return None
                start = max(0, size - suffix)
                end = size - 1
            else:
                start = int(raw_start)
                end = int(raw_end) if raw_end else size - 1
                if start >= size:
                    return None
                end = min(end, size - 1)
            if start > end:
                return None
            return start, end
        except ValueError:
            return None


# ===== Запуск =====

def setup_auth(generated=False):
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    if "--set-password" in sys.argv:
        return

    if os.environ.get("ADMIN_PASSWORD"):
        print("Пароль администратора: из переменной ADMIN_PASSWORD")
        return

    if AUTH_PATH.exists():
        print(f"Пароль администратора: {AUTH_PATH}")
        return

    password = secrets.token_urlsafe(12)
    write_atomic(
        AUTH_PATH,
        json.dumps(make_password_record(password), indent=2).encode("utf-8"),
        mode=0o600,
    )
    banner = "=" * 52
    print(banner)
    print(" Пароль администратора сгенерирован:")
    print(f"     {password}")
    print()
    print(" Сохраните его. Вход: /admin")
    print(" Сменить: python3 server.py --set-password")
    print(banner)


def set_password_cli():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    while True:
        first = getpass("Новый пароль администратора: ")
        if len(first) < 8:
            print("Минимум 8 символов.")
            continue
        second = getpass("Повторите пароль: ")
        if first != second:
            print("Пароли не совпадают.")
            continue
        write_atomic(
            AUTH_PATH,
            json.dumps(make_password_record(first), indent=2).encode("utf-8"),
            mode=0o600,
        )
        print(f"Готово: {AUTH_PATH}")
        return


def main():
    global MAX_UPLOAD, TRUST_PROXY, META

    parser = argparse.ArgumentParser(description="Сайт с одним файлом и админкой")
    parser.add_argument("--host", default="127.0.0.1", help="адрес (по умолчанию 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8080, help="порт (по умолчанию 8080)")
    parser.add_argument("--set-password", action="store_true",
                        help="задать пароль администратора и выйти")
    parser.add_argument("--trust-proxy", action="store_true",
                        help="верить X-Forwarded-For/Proto (за nginx/Cloudflare)")
    parser.add_argument("--max-upload-mb", type=int, default=2048,
                        help="максимальный размер файла, МБ")
    args = parser.parse_args()

    if args.set_password:
        set_password_cli()
        return

    MAX_UPLOAD = max(1, args.max_upload_mb) * 1024 * 1024
    TRUST_PROXY = args.trust_proxy

    FILES_DIR.mkdir(parents=True, exist_ok=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(DATA_DIR, 0o700)
    except OSError:
        pass

    setup_auth()

    with META_LOCK:
        META = load_meta() or seed_meta()

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    shown_host = "localhost" if args.host in ("127.0.0.1", "localhost", "::1") else args.host

    print()
    print(f"Сайт:    http://{shown_host}:{args.port}/")
    print(f"Админка: http://{shown_host}:{args.port}/admin")
    print(f"Файл:    {FILES_DIR}")
    print(f"Лимит:   {MAX_UPLOAD // (1024 * 1024)} МБ")
    if META:
        print(f"Сейчас:  {META['display_name']} · v{META['version']}")
    else:
        print("Сейчас:  файла нет, загрузите через админку")
    print("Остановка: Ctrl+C")
    print()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановлено.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
