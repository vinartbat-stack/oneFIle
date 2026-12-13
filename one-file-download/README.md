# One-file download

Сайт, на котором можно скачать ровно один файл. Файл меняется через браузер в админке — править конфиги и перезапускать сервер не нужно.

## Возможности

- тёмная минималистичная страница с одним файлом;
- админка `/admin` со входом по паролю;
- замена файла перетаскиванием, опционально — версия и название;
- размер, дата и SHA-256 обновляются автоматически;
- скачивание с прогрессом, докачка (`Range`), ETag;
- старый файл удаляется, остаётся ровно один;
- Python + стандартная библиотека, без зависимостей.

## Быстрый старт

```bash
cd /home/s4al/Projects/one-file-download

python3 server.py --set-password   # один раз: задать пароль
python3 server.py                  # http://127.0.0.1:8080
```

Страницы:

- сайт — <http://localhost:8080/>
- админка — <http://localhost:8080/admin>

Если запустить без `--set-password` и без готового `data/auth.json`, сервер сам сгенерирует пароль и покажет его в консоли один раз. Хранится только scrypt-хэш в `data/auth.json`.

Пароль можно задать и переменной окружения:

```bash
ADMIN_PASSWORD='...' python3 server.py
```

Переменная имеет приоритет над файлом и удобна для systemd, но хранить секрет в юните не рекомендуется.

## Как заменить файл

1. Открыть `/admin` и войти.
2. Перетащить файл в область загрузки (или выбрать вручную).
3. При желании поправить «Версию» и «Название на сайте».
4. Нажать «Загрузить».

После ответа сервера сайт уже отдаёт новый файл, а на главной обновились имя, версия, размер, дата и SHA-256. Старая версия удаляется. Никакие файлы и конфиги руками править не нужно.

Ограничения:

- один файл за раз;
- лимит размера по умолчанию 2 ГБ (`--max-upload-mb`);
- название и версия — необязательные поля (по умолчанию берётся имя файла и текущая версия).

## Параметры запуска

| Параметр | По умолчанию | Назначение |
|---|---|---|
| `--host` | `127.0.0.1` | адрес прослушивания; `0.0.0.0` — доступ из сети |
| `--port` | `8080` | порт |
| `--set-password` | — | задать пароль и выйти |
| `--max-upload-mb` | `2048` | максимальный размер загружаемого файла |
| `--trust-proxy` | выкл. | доверять `X-Forwarded-For/Proto` (только за nginx!) |

Пример для локальной сети:

```bash
python3 server.py --host 0.0.0.0 --port 8080 --max-upload-mb 4096
```

## Как устроено

```
server.py          HTTP-сервер: сайт, API, админка, скачивание
index.html         главная страница
app.js             получает данные из /api/file (есть статический fallback)
styles.css         оформление
admin.html         админка
admin.css/admin.js вход, статус файла, загрузка
files/             текущий файл (current.<ext>)
data/meta.json     имя, версия, дата, размер, SHA-256
data/auth.json     scrypt-хэш пароля (chmod 600)
```

Ключевые маршруты:

- `GET /api/file` — публичные метаданные файла;
- `GET /download` — сам файл (с `Content-Disposition: attachment`);
- `POST /api/login`, `POST /api/logout`, `POST /api/upload` — админка.

`files/` и `data/` наружу не отдаются: сервер обслуживает только whitelisted-статику и `/download`.

При первом запуске сервер сам подхватывает уже лежащий `files/release.zip` и создаёт метаданные. После первой загрузки файл хранится как `files/current.<ext>`.

## Безопасность

- пароль хранится как scrypt-хэш (соль на файл), сравнение постоянное по времени;
- сессия — случайный токен в `HttpOnly` + `SameSite=Strict` cookie, 12 часов, `Secure` за HTTPS-прокси;
- у каждой сессии свой CSRF-токен, обязательный для загрузки и выхода;
- проверка `Origin` для POST;
- антибрутфорс: 5 неудачных попыток за 10 минут на IP;
- лимит размера загрузки и обязательный `Content-Length`;
- загруженный файл пишется во временный файл, затем атомарно подменяется;
- CSP, `nosniff`, `X-Frame-Options: DENY`, `noindex` для админки;
- админка и данные не попадают в статическую раздачу.

Для публичного доступа обязательно ставьте HTTPS (nginx/Caddy/Cloudflare) — пароль по открытому HTTP передаётся в plaintext.

## Nginx перед сервером

```nginx
server {
    listen 80;
    server_name example.com;

    client_max_body_size 2048m;   # не меньше --max-upload-mb

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;

        proxy_request_buffering off;   # стримим загрузку, не копим на диск
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
    }
}
```

Сервер запускайте с `--trust-proxy` только если nginx сам перезаписывает `X-Forwarded-*` (как выше). Иначе оставьте флаг выключенным.

## systemd

```ini
# /etc/systemd/system/one-file.service
[Unit]
Description=One-file download site
After=network.target

[Service]
User=s4al
WorkingDirectory=/home/s4al/Projects/one-file-download
ExecStart=/usr/bin/python3 server.py --host 127.0.0.1 --port 8080 --trust-proxy
Restart=on-failure
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ReadWritePaths=/home/s4al/Projects/one-file-download/files /home/s4al/Projects/one-file-download/data

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now one-file
```

Пароль задайте заранее (`python3 server.py --set-password`) или через `Environment=ADMIN_PASSWORD=...`.

## Cloudflare и большие файлы

Cloudflare проксирует тело запроса до 100 МБ на бесплатном тарифе — загрузка файла больше лимита через него не пройдёт. Варианты:

- загружать большие файлы через локальную сеть/SSH-туннель, минуя Cloudflare;
- держать `/admin` за Cloudflare Access/VPN, а сайт — за Cloudflare;
- использовать тариф с нужным лимитом.

Скачивание при этом кэшируется и защищается Cloudflare как обычная статика.

## Обслуживание

- Бэкап: `data/` и `files/` (метаданные + текущий файл).
- Сменить пароль: остановить сервер, `python3 server.py --set-password`, запустить снова. Все сессии при этом сбрасываются.
- Логи: stdout сервера / `journalctl -u one-file -f`.
- После смены файла ничего перезапускать не нужно.

## Статический режим

Без `server.py` главная страница продолжает работать как раньше: `app.js` использует значения из `DEFAULT_FILE` и качает `files/release.zip`. Админка в этом режиме, разумеется, недоступна.
