# Telegify

**Spotify → Telegram bio.** Self-hosted Python-сервис, который раз в N секунд спрашивает Spotify Web API, какой трек играет, и обновляет описание вашего Telegram-профиля через MTProto.

- 🎧 **Официальный [Spotify Web API](https://developer.spotify.com/documentation/web-api)** — OAuth 2.0, scopes `user-read-currently-playing`, `user-read-playback-state`, `user-read-private`.
- ✈️ **Telegram через [Kurigram](https://pypi.org/project/Kurigram/)** — современный поддерживаемый форк Pyrogram (пакет `kurigram`, импорт остаётся `pyrogram`). Вход по номеру, коду и паролю 2FA прямо в веб-панели.
- 🖥 **Веб-панель** — авторизация администратора, подключение аккаунтов, кастомизация шаблона, живой предпросмотр, статус синхронизации.
- 🎨 **Шаблоны** — `{title}`, `{artist}`, `{album}`, `{duration}`, `{status}`, `{kind}`, `{source}`, `{url}`; отдельные тексты для паузы и простоя.
- 🔐 **Секреты зашифрованы** — Spotify-токены, Client Secret, Telegram session string и api_hash лежат в SQLite через Fernet. Ключ — в `data/secret.key` с правами `600`.
- 📉 **Экономный к Telegram** — описание обновляется только при смене трека/состояния, а не на каждом опросе Spotify. FloodWait обрабатывается с backoff.
- 🧱 **Проверенный стек** — FastAPI, Jinja2, SQLite, httpx, Kurigram. CSRF, CSP, rate limit на логин, один процесс.

![Веб-панель Telegify](docs/dashboard.png)


---

## Как это работает

```
┌────────────┐    OAuth     ┌──────────────┐
│  Spotify   │◄────────────►│              │
└─────┬──────┘              │   Telegify   │
      │ Web API             │  (FastAPI)   │
      │ currently-playing   │              │
      ▼                     │  SQLite +    │
   worker ─── render ──────►│  Fernet      │
      │                     └──────┬───────┘
      │ MTProto (Kurigram)         │ web UI
      ▼                            ▼
┌────────────┐              ┌──────────────┐
│  Telegram  │              │   Браузер    │
│  bio/about │              │  админа      │
└────────────┘              └──────────────┘
```

Веб-панель и фоновый воркер живут в одном процессе. **Не запускайте несколько Uvicorn-воркеров**: состояние входа в Telegram хранится в памяти, а обновлять bio должен только один процесс.

---

## Быстрый старт на VPS

Предполагается Ubuntu/Debian, домен уже указывает на VPS, порты 80/443 открыты.

### 1. Системные пакеты

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip git caddy
```

Если пакета `caddy` нет в репозитории дистрибутива, установите его по [официальной инструкции](https://caddyserver.com/docs/install). Вместо Caddy можно использовать nginx — приложению достаточно reverse proxy на `127.0.0.1:8080`.

### 2. Пользователь и код

```bash
sudo useradd --system --home /opt/telegify --shell /usr/sbin/nologin telegify || true
sudo mkdir -p /opt/telegify
sudo chown telegify:telegify /opt/telegify
sudo -u telegify git clone <URL-вашего-репозитория> /opt/telegify

cd /opt/telegify
sudo -u telegify python3 -m venv .venv
sudo -u telegify .venv/bin/pip install --upgrade pip
sudo -u telegify .venv/bin/pip install -r requirements.txt
```

Для ускорения MTProto на x86_64 можно отдельно поставить `kurigram[fast]` (Rust-криптография + uvloop), но это необязательно.

### 3. Конфигурация

```bash
sudo -u telegify cp .env.example .env
sudo -u telegify nano .env
```

Минимум, что нужно изменить:

```dotenv
TELEGIFY_ADMIN_PASSWORD=<длинный-случайный-пароль>
TELEGIFY_PUBLIC_BASE_URL=https://telegify.example.com
TELEGIFY_DATA_DIR=/opt/telegify/data
```

Пароль можно сгенерировать так:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(24))"
```

Ключ шифрования создастся сам в `data/secret.key` при первом запуске. Если хотите задать его вручную:

```bash
cd /opt/telegify
sudo -u telegify .venv/bin/python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

и положите в `TELEGIFY_SECRET_KEY`. **Не меняйте ключ после подключения аккаунтов** — иначе сохранённые токены и сессия Telegram станут нечитаемыми.

Права:

```bash
sudo -u telegify mkdir -p /opt/telegify/data
sudo chown -R telegify:telegify /opt/telegify/data
sudo chmod 700 /opt/telegify/data
sudo chmod 600 /opt/telegify/.env
```

### 4. systemd

```bash
sudo cp deploy/telegify.service /etc/systemd/system/telegify.service
sudo systemctl daemon-reload
sudo systemctl enable --now telegify
sudo systemctl status telegify --no-pager
```

Сервис слушает `127.0.0.1:8080`.

### 5. HTTPS через Caddy

```bash
sudo cp deploy/Caddyfile.example /etc/caddy/Caddyfile
sudo nano /etc/caddy/Caddyfile   # замените telegify.example.com
sudo systemctl reload caddy
```

Caddy сам получит сертификат Let's Encrypt. Проверьте:

```bash
curl https://telegify.example.com/healthz
```

Откройте `https://telegify.example.com`, войдите паролем из `TELEGIFY_ADMIN_PASSWORD`.

---

## Настройка Spotify

1. Откройте [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) → **Create app**.
2. В **Redirect URIs** добавьте **точный** адрес:
   ```
   https://telegify.example.com/auth/spotify/callback
   ```
   Он также показан в веб-панели с кнопкой «Скопировать». Если домен другой — адрес должен совпадать символ в символ.
3. Выберите **Web API** (не Android/iOS SDK).
4. Скопируйте **Client ID** и **Client Secret**.
5. В панели Telegify → «Подключения» → «Приложение Spotify» вставьте их и сохраните.
6. Нажмите **Подключить Spotify** и разрешите доступ.
7. Если приложение в Development Mode, добавьте свой Spotify-аккаунт в **User Management** этого приложения. Иначе API вернёт 403.

Scopes запрашиваются автоматически. Spotify отдаёт текущий трек только при активном воспроизведении и если не включён приватный режим. При отсутствии активного устройства API вернёт `204` — Telegify покажет текст простоя.

---

## Настройка Telegram

1. Откройте [my.telegram.org](https://my.telegram.org) → **API development tools**.
2. Создайте приложение, получите **api_id** и **api_hash**.
3. В панели Telegify → «Приложение Telegram» вставьте `api_id` и `api_hash`, сохраните.
4. Введите номер телефона в формате `+79991234567` и нажмите «Получить код».
5. Введите код из Telegram (или SMS/звонка).
6. Если включена двухэтапная аутентификация — введите пароль 2FA. Он не сохраняется.
7. Аккаунт подключён. Onboarding-сессия хранится зашифрованной; после перезапуска Telegify переподключится автоматически.

**Важно:**

- Для входа нужен существующий Telegram-аккаунт. Регистрацию нового номера через эту панель пройти нельзя.
- Это пользовательский аккаунт через MTProto, а не бот. Не запускайте массовую автоматизацию и не ставьте интервал в 10 секунд без необходимости — Telegram может ограничить аккаунт.
- Если сменить `api_id`/`api_hash`, Telegram-аккаунт нужно подключить заново.
- Кнопка «Отключить Telegram» удаляет сессию с сервера. Чекбокс «Очистить описание» дополнительно стирает bio. Без чекбокса описание остаётся последним.

---

## Оформление описания

В панели есть три шаблона:

| Поле | Когда применяется |
|---|---|
| **Когда играет музыка** | `is_playing: true` |
| **Когда музыка на паузе** | `is_playing: false`; пусто → основной шаблон |
| **Когда ничего не играет** | Spotify вернул `204`/пусто. Это обычный текст без плейсхолдеров |

Режим простоя:

- **Показывать текст** — записать `bio_idle_template`.
- **Оставить последнее описание** — ничего не менять.
- **Очистить описание** — записать пустую строку.

Плейсхолдеры:

| Плейсхолдер | Значение |
|---|---|
| `{title}` | название трека / эпизода |
| `{artist}` | исполнители; для подкаста — название шоу |
| `{album}` | альбом / шоу |
| `{duration}` | `3:45` |
| `{status}` | `▶` или `⏸` |
| `{kind}` | `трек` или `подкаст` |
| `{source}` | `Spotify` |
| `{url}` | ссылка на трек |

Ссылку можно добавить автоматически галочкой «Добавлять ссылку на Spotify»: она встанет с новой строки, а текст подстроится, чтобы полный URL не обрезался.

Лимит Telegram — **70 символов** для обычного аккаунта и **140** для Premium. Счётчик в панели считает UTF-16 code units (эмодзи = 2), как Telegram. Слишком длинный текст аккуратно обрезается с `…`.

---

## Переменные окружения

| Переменная | Обязательно | Описание |
|---|---|---|
| `TELEGIFY_ADMIN_PASSWORD` | да | Пароль входа в веб-панель, минимум 8 символов |
| `TELEGIFY_PUBLIC_BASE_URL` | рекомендуется | Внешний URL, например `https://telegify.example.com`; определяет OAuth redirect и Secure-cookie |
| `TELEGIFY_DATA_DIR` | нет | Каталог SQLite и ключа, по умолчанию `./data` |
| `TELEGIFY_SECRET_KEY` | нет | Fernet-ключ; если не задан, создаётся `data/secret.key` |
| `TELEGIFY_HOST` | нет | По умолчанию `127.0.0.1` |
| `TELEGIFY_PORT` | нет | По умолчанию `8080` |
| `TELEGIFY_SECURE_COOKIES` | нет | `true/false`; по умолчанию `true`, если public URL начинается с `https://` |
| `TELEGIFY_LOG_LEVEL` | нет | `INFO`, `DEBUG`, ... |
| `SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET` | нет | Начальные значения; можно задать в UI. UI имеет приоритет после сохранения |
| `TELEGRAM_API_ID` / `TELEGRAM_API_HASH` | нет | Начальные значения; можно задать в UI |

Переменные Spotify/Telegram — только для первого заполнения пустой БД. Дальше значения хранятся в SQLite (секреты — зашифрованно).

---

## Эксплуатация

```bash
sudo systemctl restart telegify
sudo journalctl -u telegify -f
```

Обновление:

```bash
cd /opt/telegify
sudo -u telegify git pull
sudo -u telegify .venv/bin/pip install -r requirements.txt
sudo systemctl restart telegify
```

Данные лежат в `data/`:

```
data/
├── telegify.sqlite3
├── telegify.sqlite3-wal
├── telegify.sqlite3-shm
└── secret.key
```

Бэкап — это копия всего `data/` **плюс** значение `TELEGIFY_SECRET_KEY`, если ключ задан в `.env`. Без ключа зашифрованные токены бесполезны.

**Не запускайте `uvicorn --workers N`.** Один процесс — обязательное условие. Горизонтальное масштабирование не поддерживается.

---

## Безопасность

- Панель закрыта паролем администратора; сессия — подписанная HttpOnly-cookie (`SameSite=Lax`, `Secure` при HTTPS).
- Все изменяющие запросы защищены CSRF-токеном.
- Логин ограничен 5 попытками за 5 минут с одного IP (in-memory).
- CSP запрещает сторонние скрипты; разрешены только свои JS/CSS и картинки Spotify по HTTPS.
- Секреты шифруются Fernet. Ключ и БД доступны только пользователю сервиса (`700`/`600`).
- В логах нет токенов, кодов и паролей Telegram.
- systemd-юнит использует `ProtectSystem=strict`, `PrivateTmp`, `NoNewPrivileges`; запись разрешена только в `data/`.
- Приложение не отдаёт OpenAPI-схему и не имеет публичных API, кроме `/healthz`.
- Если сервис стоит за прокси, Uvicorn доверяет `X-Forwarded-*` только с `127.0.0.1` (Caddy на том же хосте).
- При заданном `TELEGIFY_PUBLIC_BASE_URL` Host-заголовок ограничен этим доменом (плюс localhost) через TrustedHostMiddleware.

Остаточные риски, которые нельзя убрать кодом:

- Пароль администратора хранится в `.env` в открытом виде — это стандартный компромисс для small self-hosted. Ограничьте доступ к файлу.
- Компрометация VPS = компрометация Telegram-сессии и Spotify refresh token. Используйте отдельный Telegram-аккаунт, если это важно.
- Автоматизация пользовательского Telegram-аккаунта может привести к ограничениям со стороны Telegram. Не уменьшайте интервал без необходимости.

---

## Разработка и тесты

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
cp .env.example .env
# отредактируйте TELEGIFY_ADMIN_PASSWORD и TELEGIFY_PUBLIC_BASE_URL
.venv/bin/python -m telegify
```

Тесты:

```bash
.venv/bin/python -m pytest -q
.venv/bin/ruff check telegify tests
```

Проверка без реальных Spotify/Telegram аккаунтов: тесты используют SQLite во временном каталоге, `httpx.MockTransport` и fake-сервисы. Реальные OAuth/MTProto требуют ваших ключей и выполняются только на VPS.

---

## Troubleshooting

**`TELEGIFY_ADMIN_PASSWORD is required`** — нет `.env` или переменной. Проверьте `EnvironmentFile` в systemd и права.

**`Invalid encryption key` / `Could not decrypt a stored secret`** — изменился `data/secret.key` или `TELEGIFY_SECRET_KEY`. Верните старый ключ. Если он потерян, удалите `data/telegify.sqlite3` и подключите аккаунты заново.

**Spotify: `INVALID_CLIENT` / `redirect_uri mismatch`** — Redirect URI в Dashboard не совпадает с `TELEGIFY_PUBLIC_BASE_URL` + `/auth/spotify/callback`. Проверьте `http/https`, домен, порт и отсутствие слэша на конце.

**Spotify: 403** — приложение в Development Mode, а аккаунт не добавлен в User Management; либо аккаунт без активной подписки/воспроизведения.

**Spotify возвращает пусто** — нет активного устройства, включён приватный режим, играет реклама или подкаст без поддержки. Запустите трек на телефоне/компьютере.

**Telegram: `API_ID_INVALID`** — неверная пара api_id/api_hash. Создайте приложение на my.telegram.org и сохраните значения заново.

**Telegram: `FLOOD_WAIT`** — Telegram просит подождать. Воркер сам сделает backoff; не жмите «Обновить сейчас» много раз.

**Сессия Telegram отозвана** (`AUTH_KEY_UNREGISTERED`, `SESSION_REVOKED`) — нажмите «Отключить Telegram», затем подключите аккаунт заново по номеру и коду.

**Telegram: `ABOUT_TOO_LONG`** — выбран лимит 140 без Premium или шаблон не влезает. Поставьте 70/укоротите текст.

**Пауза синхронизации** — кнопка «Поставить на паузу» останавливает обновления описания Telegram, но панель продолжает опрашивать Spotify, чтобы показывать текущий трек. Чтобы прекратить и запросы к Spotify, отключите Spotify.

**Панель открывается, но стили не грузятся** — проверьте, что Caddy проксирует `/static/` и не блокирует ответы. В CSP разрешены только same-origin ассеты.

**OAuth возвращает на `http://`** — задайте `TELEGIFY_PUBLIC_BASE_URL=https://...` и перезапустите сервис.

---

## Структура проекта

```
telegify/
├── __main__.py          # uvicorn entrypoint
├── config.py            # env, ключ, настройки приложения
├── crypto.py            # Fernet
├── db.py                # SQLite-репозиторий
├── formatting.py        # шаблоны, UTF-16-лимиты, форматирование
├── models.py            # Track
├── security.py          # CSRF, rate limit, security headers
├── settings.py          # дефолты и BioConfig
├── spotify.py           # OAuth, refresh, currently-playing
├── telegram_service.py  # Kurigram: login, 2FA, update_profile
├── worker.py            # фоновый цикл синхронизации
├── web.py               # FastAPI routes
├── templates/           # Jinja2
└── static/              # CSS/JS/favicon

deploy/
├── telegify.service
└── Caddyfile.example
```

---

## Лицензия и дисклеймер

Проект использует публичные API Spotify и неофициальный MTProto-клиент Telegram. Spotify и Telegram — товарные знаки соответствующих владельцев. Используйте на свой риск и соблюдайте условия сервисов.
