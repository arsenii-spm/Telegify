from __future__ import annotations

import logging
import secrets
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import httpx
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__
from .config import AppConfig
from .crypto import Vault
from .db import Database
from .formatting import (
    PLACEHOLDERS,
    TemplateError,
    format_duration,
    render_bio,
    sample_track,
    tg_len,
    validate_template,
)
from .security import (
    LoginRateLimiter,
    SecurityHeadersMiddleware,
    ensure_csrf,
    is_admin,
    password_matches,
    require_admin,
    require_csrf,
)
from .settings import (
    DEFAULT_SETTINGS,
    IDLE_MODES,
    BioConfig,
    load_bio_config,
    parse_bool,
    parse_int,
)
from .spotify import SpotifyError, SpotifyService
from .telegram_service import TelegramError, TelegramLoginError, TelegramService
from .worker import SyncWorker

logger = logging.getLogger(__name__)

ACTION_LABELS = {
    "starting": "Запуск",
    "updated": "Описание обновлено",
    "cleared": "Описание очищено",
    "no_change": "Без изменений",
    "paused": "Синхронизация на паузе",
    "idle_kept": "Простой: описание сохранено",
    "spotify_not_connected": "Spotify не подключён",
    "telegram_not_connected": "Telegram не подключён",
    "error": "Ошибка",
}


def _seed_env_defaults(db: Database, vault: Vault, config: AppConfig) -> None:
    settings = db.get_settings()
    values: dict[str, str] = {}
    if not settings.get("spotify_client_id") and config.spotify_client_id:
        values["spotify_client_id"] = config.spotify_client_id
    if not settings.get("spotify_client_secret") and config.spotify_client_secret:
        values["spotify_client_secret"] = vault.encrypt(config.spotify_client_secret)
    if not settings.get("telegram_api_id") and config.telegram_api_id:
        values["telegram_api_id"] = config.telegram_api_id
    if not settings.get("telegram_api_hash") and config.telegram_api_hash:
        values["telegram_api_hash"] = vault.encrypt(config.telegram_api_hash)
    if values:
        db.set_settings(values)


def _safe_next(value: str | None) -> str:
    if not value:
        return "/"
    decoded = unquote(value)
    parsed = urlsplit(decoded)
    if parsed.scheme or parsed.netloc:
        return "/"
    if not decoded.startswith("/") or decoded.startswith("//") or "\\" in decoded:
        return "/"
    return value


def _client_key(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _flash(request: Request, message: str, level: str = "ok") -> None:
    queue = list(request.session.get("flash") or [])
    queue.append({"message": message, "level": level})
    request.session["flash"] = queue[-4:]


def _take_flash(request: Request) -> list[dict[str, str]]:
    return list(request.session.pop("flash", []) or [])


def _redirect(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)


def _form_text(form: Any, key: str) -> str:
    return str(form.get(key) or "").strip()


def _form_flag(form: Any, key: str) -> bool:
    return parse_bool(form.get(key))


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def create_app(config: AppConfig | None = None) -> FastAPI:
    cfg = config or AppConfig.from_env()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("pyrogram").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)

    db = Database(cfg.db_path)
    vault = Vault(cfg.secret_key)
    _seed_env_defaults(db, vault, cfg)

    http = httpx.AsyncClient(
        timeout=httpx.Timeout(15.0, connect=10.0),
        headers={"User-Agent": f"Telegify/{__version__} (+self-hosted)"},
    )
    spotify = SpotifyService(db, vault, http)
    telegram = TelegramService(db, vault)
    worker = SyncWorker(db, spotify, telegram)
    limiter = LoginRateLimiter(max_attempts=5, window_seconds=300)

    templates = Jinja2Templates(directory=str(cfg.templates_dir))
    templates.env.filters["tg_len"] = tg_len
    templates.env.globals["format_duration"] = format_duration
    templates.env.globals["ACTION_LABELS"] = ACTION_LABELS
    templates.env.globals["PLACEHOLDERS"] = PLACEHOLDERS
    templates.env.globals["app_version"] = __version__

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await worker.start()
        try:
            yield
        finally:
            await worker.stop()
            await telegram.close()
            await http.aclose()
            db.close()

    app = FastAPI(
        title="Telegify",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.config = cfg
    app.state.db = db
    app.state.vault = vault
    app.state.spotify = spotify
    app.state.telegram = telegram
    app.state.worker = worker

    app.mount("/static", StaticFiles(directory=str(cfg.static_dir)), name="static")

    def redirect_uri(request: Request) -> str:
        path = str(request.app.url_path_for("spotify_callback"))
        if cfg.public_base_url:
            return f"{cfg.public_base_url}{path}"
        return str(request.url_for("spotify_callback"))

    def base_context(request: Request) -> dict[str, Any]:
        return {
            "csrf_token": ensure_csrf(request),
            "flash": _take_flash(request),
            "version": __version__,
            "path": request.url.path,
        }

    def form_values_from_settings(settings: dict[str, str]) -> dict[str, Any]:
        return {
            "bio_template": settings.get("bio_template", DEFAULT_SETTINGS["bio_template"]),
            "bio_paused_template": settings.get(
                "bio_paused_template", DEFAULT_SETTINGS["bio_paused_template"]
            ),
            "bio_idle_template": settings.get(
                "bio_idle_template", DEFAULT_SETTINGS["bio_idle_template"]
            ),
            "bio_idle_mode": settings.get("bio_idle_mode", "text"),
            "bio_append_url": parse_bool(settings.get("bio_append_url")),
            "bio_max_length": parse_int(settings.get("bio_max_length"), 70),
            "sync_interval": parse_int(settings.get("sync_interval"), 20),
        }

    def dashboard_context(
        request: Request,
        *,
        form_values: dict[str, Any] | None = None,
        preview_error: str | None = None,
    ) -> dict[str, Any]:
        settings = {**DEFAULT_SETTINGS, **db.get_settings()}
        form = form_values_from_settings(settings)
        if form_values:
            form.update(form_values)

        preview_settings = {
            "bio_template": str(form["bio_template"]),
            "bio_paused_template": str(form["bio_paused_template"]),
            "bio_idle_template": str(form["bio_idle_template"]),
            "bio_idle_mode": str(form["bio_idle_mode"]),
            "bio_append_url": "1" if form["bio_append_url"] else "0",
            "bio_max_length": str(form["bio_max_length"]),
        }
        preview_config = BioConfig.from_settings(preview_settings)
        preview_text = ""
        if preview_error is None:
            try:
                preview_text = render_bio(preview_config, sample_track()) or ""
            except TemplateError as exc:
                preview_error = str(exc)

        try:
            spotify_status = spotify.status()
        except Exception as exc:
            logger.exception("Could not build Spotify status")
            spotify_status = {
                "configured": False,
                "connected": False,
                "display_name": None,
                "account_id": None,
                "image_url": None,
                "scope": [],
                "token_expires_at": None,
                "connected_at": None,
                "error": str(exc),
            }

        telegram_status = telegram.status()

        context = {
            **base_context(request),
            "settings": settings,
            "form": form,
            "bio": load_bio_config(db),
            "spotify": spotify_status,
            "telegram": telegram_status,
            "pending": None,
            "redirect_uri": redirect_uri(request),
            "snapshot": worker.snapshot(),
            "preview_text": preview_text,
            "preview_error": preview_error,
            "preview_sample": sample_track().public_dict(),
            "placeholders": PLACEHOLDERS,
            "idle_modes": IDLE_MODES,
            "has_spotify_secret": bool(settings.get("spotify_client_secret")),
            "has_telegram_hash": bool(settings.get("telegram_api_hash")),
            "sync_interval": parse_int(settings.get("sync_interval"), 20),
        }
        return context

    async def render_dashboard(
        request: Request,
        *,
        form_values: dict[str, Any] | None = None,
        status_code: int = 200,
    ):
        flow_id = request.session.get("tg_flow")
        pending = await telegram.pending_info(flow_id)
        if flow_id and pending is None:
            request.session.pop("tg_flow", None)
            _flash(
                request,
                "Сессия входа в Telegram истекла. Запросите код заново.",
                "warning",
            )
        ctx = dashboard_context(request, form_values=form_values)
        ctx["pending"] = pending
        return templates.TemplateResponse(
            request=request,
            name="dashboard.html",
            context=ctx,
            status_code=status_code,
        )

    # Routes -----------------------------------------------------------------
    @app.api_route("/healthz", methods=["GET", "HEAD"])
    async def healthz() -> JSONResponse:
        return JSONResponse({"status": "ok", "version": __version__})

    @app.get("/robots.txt", response_class=PlainTextResponse)
    async def robots() -> str:
        return "User-agent: *\nDisallow: /\n"

    @app.get("/login", response_class=HTMLResponse)
    async def login_page(request: Request):
        if is_admin(request):
            return _redirect("/")
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={
                **base_context(request),
                "next": _safe_next(request.query_params.get("next")),
                "error": None,
            },
        )

    @app.post("/login", response_class=HTMLResponse, dependencies=[Depends(require_csrf)])
    async def login_submit(request: Request):
        form = await request.form()
        next_path = _safe_next(str(form.get("next") or request.query_params.get("next") or "/"))
        key = _client_key(request)
        retry_after = limiter.retry_after(key)
        if retry_after:
            response = templates.TemplateResponse(
                request=request,
                name="login.html",
                context={
                    **base_context(request),
                    "next": next_path,
                    "error": f"Слишком много попыток. Повторите через {retry_after} сек.",
                },
                status_code=429,
            )
            response.headers["Retry-After"] = str(retry_after)
            return response

        password = str(form.get("password") or "")
        if not password_matches(password, cfg.admin_password):
            limiter.fail(key)
            logger.warning("Failed admin login from %s", _client_ip(request))
            return templates.TemplateResponse(
                request=request,
                name="login.html",
                context={
                    **base_context(request),
                    "next": next_path,
                    "error": "Неверный пароль.",
                },
                status_code=401,
            )

        limiter.success(key)
        request.session.clear()
        request.session["admin"] = True
        request.session["csrf"] = secrets.token_urlsafe(32)
        logger.info("Admin logged in from %s", _client_ip(request))
        return _redirect(next_path)

    @app.post("/logout", dependencies=[Depends(require_admin), Depends(require_csrf)])
    async def logout(request: Request):
        request.session.clear()
        return _redirect("/login")

    @app.get("/", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
    async def dashboard(request: Request):
        return await render_dashboard(request)

    @app.get("/api/status", dependencies=[Depends(require_admin)])
    async def api_status():
        try:
            spotify_status = spotify.status()
        except Exception as exc:
            spotify_status = {"configured": False, "connected": False, "error": str(exc)}
        return JSONResponse(
            {
                "worker": worker.snapshot(),
                "spotify": spotify_status,
                "telegram": telegram.status(),
            }
        )

    @app.get("/auth/spotify", dependencies=[Depends(require_admin)])
    async def spotify_authorize(request: Request):
        state = secrets.token_urlsafe(32)
        request.session["spotify_state"] = state
        try:
            url = spotify.authorize_url(redirect_uri(request), state)
        except SpotifyError as exc:
            _flash(request, str(exc), "error")
            return _redirect("/#connections")
        return RedirectResponse(url, status_code=302)

    @app.get("/auth/spotify/callback", name="spotify_callback")
    async def spotify_callback(request: Request):
        if not is_admin(request):
            _flash(request, "Сессия истекла. Войдите и повторите подключение Spotify.", "error")
            return _redirect("/login")

        if request.query_params.get("error"):
            _flash(request, "Доступ к Spotify не был предоставлен.", "error")
            return _redirect("/#connections")

        expected_state = request.session.pop("spotify_state", None)
        state = request.query_params.get("state", "")
        if not expected_state or not state or not secrets.compare_digest(expected_state, state):
            _flash(request, "Неверный OAuth state. Начните подключение Spotify заново.", "error")
            return _redirect("/#connections")

        code = request.query_params.get("code", "")
        if not code:
            _flash(request, "Spotify не вернул код авторизации.", "error")
            return _redirect("/#connections")

        try:
            await spotify.exchange_code(code, redirect_uri(request))
        except SpotifyError as exc:
            _flash(request, str(exc), "error")
            return _redirect("/#connections")
        except Exception:
            logger.exception("Unexpected Spotify OAuth error")
            _flash(request, "Не удалось завершить подключение Spotify.", "error")
            return _redirect("/#connections")

        worker.reset_applied()
        status = spotify.status()
        name = status.get("display_name") or status.get("account_id") or "Spotify"
        _flash(request, f"Spotify подключён: {name}. Синхронизация начнётся автоматически.")
        return _redirect("/#connections")

    @app.post(
        "/spotify/disconnect",
        dependencies=[Depends(require_admin), Depends(require_csrf)],
    )
    async def spotify_disconnect(request: Request):
        await spotify.disconnect()
        _flash(request, "Spotify отключён. Текущее описание Telegram не изменено.")
        return _redirect("/#connections")

    action_router = APIRouter(dependencies=[Depends(require_admin), Depends(require_csrf)])

    @action_router.post("/settings/spotify")
    async def settings_spotify(request: Request):
        form = await request.form()
        client_id = _form_text(form, "spotify_client_id")
        client_secret = _form_text(form, "spotify_client_secret")
        current = db.get_settings()
        if not client_id:
            _flash(request, "Spotify Client ID не может быть пустым.", "error")
            return _redirect("/#spotify")
        if len(client_id) > 200 or len(client_secret) > 300:
            _flash(request, "Слишком длинные значения Spotify.", "error")
            return _redirect("/#spotify")

        changed = client_id != current.get("spotify_client_id", "")
        values = {"spotify_client_id": client_id}
        if client_secret:
            values["spotify_client_secret"] = vault.encrypt(client_secret)
            changed = True
        db.set_settings(values)
        _flash(request, "Настройки Spotify-приложения сохранены.")
        if changed and db.get_spotify_account() is not None:
            _flash(request, "Данные приложения изменились — переподключите Spotify.", "warning")
        return _redirect("/#spotify")

    @action_router.post("/settings/telegram")
    async def settings_telegram(request: Request):
        form = await request.form()
        api_id_raw = _form_text(form, "telegram_api_id")
        api_hash = _form_text(form, "telegram_api_hash")
        current = db.get_settings()
        try:
            api_id = int(api_id_raw)
        except ValueError:
            _flash(request, "Telegram api_id должен быть числом.", "error")
            return _redirect("/#telegram")
        if not 1 <= api_id <= 2_147_483_647:
            _flash(request, "Telegram api_id вне допустимого диапазона.", "error")
            return _redirect("/#telegram")
        if not api_hash and not current.get("telegram_api_hash"):
            _flash(request, "Укажите Telegram api_hash.", "error")
            return _redirect("/#telegram")
        if len(api_hash) > 200:
            _flash(request, "Telegram api_hash слишком длинный.", "error")
            return _redirect("/#telegram")

        values = {"telegram_api_id": str(api_id)}
        if api_hash:
            values["telegram_api_hash"] = vault.encrypt(api_hash)
        db.set_settings(values)
        _flash(request, "Данные Telegram-приложения сохранены.")
        if telegram.connected:
            _flash(
                request,
                "Новые api_id/api_hash применятся после переподключения Telegram.",
                "warning",
            )
        return _redirect("/#telegram")

    @action_router.post("/telegram/send-code")
    async def telegram_send_code(request: Request):
        if telegram.connected:
            _flash(request, "Telegram уже подключён. Сначала отключите аккаунт.", "error")
            return _redirect("/#telegram")
        form = await request.form()
        phone = _form_text(form, "phone")
        try:
            flow_id = await telegram.send_code(phone)
        except TelegramError as exc:
            _flash(request, str(exc), "error")
            return _redirect("/#telegram")
        except Exception:
            logger.exception("Unexpected Telegram send-code error")
            _flash(request, "Не удалось отправить код Telegram.", "error")
            return _redirect("/#telegram")

        request.session["tg_flow"] = flow_id
        _flash(request, "Код отправлен в Telegram. Введите его в течение 10 минут.")
        return _redirect("/#telegram")

    @action_router.post("/telegram/verify")
    async def telegram_verify(request: Request):
        flow_id = request.session.get("tg_flow")
        if not flow_id:
            _flash(request, "Сессия входа не найдена. Запросите новый код.", "error")
            return _redirect("/#telegram")

        pending = await telegram.pending_info(flow_id)
        if pending is None:
            request.session.pop("tg_flow", None)
            _flash(request, "Сессия входа истекла. Запросите новый код.", "error")
            return _redirect("/#telegram")

        form = await request.form()
        try:
            if pending["step"] == "password":
                password = str(form.get("password") or "")
                result = await telegram.submit_password(str(flow_id), password)
            else:
                code = str(form.get("code") or "")
                result = await telegram.submit_code(str(flow_id), code)
        except TelegramLoginError as exc:
            _flash(request, str(exc), "error")
            return _redirect("/#telegram")
        except TelegramError as exc:
            _flash(request, str(exc), "error")
            return _redirect("/#telegram")
        except Exception:
            logger.exception("Unexpected Telegram verify error")
            _flash(request, "Не удалось проверить данные Telegram.", "error")
            return _redirect("/#telegram")

        if result == "password":
            _flash(
                request,
                "Аккаунт защищён паролем. Введите пароль двухэтапной аутентификации.",
                "warning",
            )
            return _redirect("/#telegram")

        request.session.pop("tg_flow", None)
        worker.reset_applied()
        _flash(request, "Telegram подключён. Описание обновится при следующей синхронизации.")
        return _redirect("/#telegram")

    @action_router.post("/telegram/cancel")
    async def telegram_cancel(request: Request):
        flow_id = request.session.pop("tg_flow", None)
        if flow_id:
            await telegram.cancel(str(flow_id))
        _flash(request, "Вход в Telegram отменён.")
        return _redirect("/#telegram")

    @action_router.post("/telegram/logout")
    async def telegram_logout(request: Request):
        form = await request.form()
        clear_bio = _form_flag(form, "clear_bio")
        clear_failed = False
        if clear_bio and telegram.connected:
            try:
                await telegram.update_bio("")
            except TelegramError as exc:
                clear_failed = True
                _flash(
                    request,
                    f"Не удалось очистить описание: {exc}",
                    "warning",
                )

        try:
            await telegram.disconnect()
        except TelegramError as exc:
            _flash(request, f"Не удалось отключить Telegram: {exc}", "error")
            return _redirect("/#telegram")

        worker.reset_applied()
        if not clear_failed:
            _flash(request, "Telegram отключён, сессия удалена с сервера.")
        return _redirect("/#telegram")

    @action_router.post("/settings/bio")
    async def settings_bio(request: Request):
        form = await request.form()
        values: dict[str, Any] = {
            "bio_template": str(form.get("bio_template") or "").strip(),
            "bio_paused_template": str(form.get("bio_paused_template") or "").strip(),
            "bio_idle_template": str(form.get("bio_idle_template") or "").strip(),
            "bio_idle_mode": str(form.get("bio_idle_mode") or "text"),
            "bio_append_url": _form_flag(form, "bio_append_url"),
            "bio_max_length": parse_int(form.get("bio_max_length"), 70),
            "sync_interval": parse_int(form.get("sync_interval"), 20),
        }

        error: str | None = None
        try:
            validate_template(values["bio_template"])
            validate_template(values["bio_paused_template"], allow_empty=True)
            if len(values["bio_idle_template"]) > 500:
                raise TemplateError("Текст простоя слишком длинный (максимум 500 символов).")
            if values["bio_idle_mode"] not in IDLE_MODES:
                raise TemplateError("Неизвестный режим простоя.")
            if values["bio_max_length"] not in {70, 140}:
                raise TemplateError("Лимит описания должен быть 70 или 140 символов.")
            if not 10 <= values["sync_interval"] <= 300:
                raise TemplateError("Интервал синхронизации должен быть от 10 до 300 секунд.")
        except TemplateError as exc:
            error = str(exc)

        if error:
            _flash(request, error, "error")
            return await render_dashboard(request, form_values=values, status_code=400)

        db.set_settings(
            {
                "bio_template": values["bio_template"],
                "bio_paused_template": values["bio_paused_template"],
                "bio_idle_template": values["bio_idle_template"],
                "bio_idle_mode": values["bio_idle_mode"],
                "bio_append_url": "1" if values["bio_append_url"] else "0",
                "bio_max_length": str(values["bio_max_length"]),
                "sync_interval": str(values["sync_interval"]),
            }
        )
        _flash(request, "Оформление сохранено. Новое описание применится при следующем обновлении.")
        return _redirect("/#style")

    @action_router.post("/sync")
    async def sync_now(request: Request):
        snapshot = await worker.sync_now()
        action = str(snapshot.get("last_action") or "")
        if action == "updated":
            _flash(request, "Описание Telegram обновлено.")
        elif action == "cleared":
            _flash(request, "Описание Telegram очищено.")
        elif action == "no_change":
            _flash(request, "Описание уже актуально.")
        elif action == "spotify_not_connected":
            _flash(request, "Сначала подключите Spotify.", "error")
        elif action == "telegram_not_connected":
            _flash(request, "Сначала подключите Telegram.", "error")
        elif action == "error":
            _flash(request, str(snapshot.get("last_error") or "Ошибка синхронизации."), "error")
        else:
            _flash(
                request,
                f"Готово: {ACTION_LABELS.get(action, action)}.",
            )
        return _redirect("/#now")

    @action_router.post("/sync/toggle")
    async def sync_toggle(request: Request):
        current = load_bio_config(db)
        new_value = not current.enabled
        db.set_setting("sync_enabled", "1" if new_value else "0")
        if new_value:
            worker.reset_applied()
        _flash(
            request,
            "Синхронизация включена." if new_value else "Синхронизация приостановлена.",
        )
        return _redirect("/#now")

    @action_router.post("/api/preview")
    async def api_preview(request: Request):
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"ok": False, "error": "Некорректный JSON."}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "Некорректный запрос."}, status_code=400)

        values = {
            "bio_template": str(body.get("bio_template") or ""),
            "bio_paused_template": str(body.get("bio_paused_template") or ""),
            "bio_idle_template": str(body.get("bio_idle_template") or ""),
            "bio_idle_mode": str(body.get("bio_idle_mode") or "text"),
            "bio_append_url": "1" if parse_bool(body.get("bio_append_url")) else "0",
            "bio_max_length": str(parse_int(body.get("bio_max_length"), 70)),
        }
        if len(values["bio_template"]) > 1000 or len(values["bio_paused_template"]) > 1000:
            return JSONResponse(
                {"ok": False, "error": "Шаблон слишком длинный (максимум 1000 символов)."},
                status_code=200,
            )

        config = BioConfig.from_settings(values)
        try:
            text = render_bio(config, sample_track()) or ""
        except TemplateError as exc:
            return JSONResponse({"ok": False, "error": str(exc), "length": 0})
        return JSONResponse(
            {
                "ok": True,
                "text": text,
                "length": tg_len(text),
                "max_length": config.max_length,
            }
        )

    app.include_router(action_router)

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException):
        wants_json = request.url.path.startswith("/api/") or (
            "application/json" in request.headers.get("accept", "")
        )
        if exc.status_code == 401:
            if wants_json:
                return JSONResponse({"detail": "Authentication required"}, status_code=401)
            target = request.url.path if request.method == "GET" else "/"
            if request.method == "GET" and request.url.query:
                target += f"?{request.url.query}"
            return RedirectResponse(f"/login?next={quote(target, safe='')}", status_code=303)

        detail = str(exc.detail)
        if exc.status_code == 403 and "CSRF" in detail:
            message = "Форма устарела или недействительна. Обновите страницу и повторите."
        elif exc.status_code == 404:
            message = "Страница не найдена."
        elif exc.status_code == 403:
            message = "Доступ запрещён."
        else:
            message = detail or "Ошибка запроса."

        if wants_json:
            return JSONResponse({"detail": message}, status_code=exc.status_code)
        return templates.TemplateResponse(
            request=request,
            name="error.html",
            context={
                **base_context(request),
                "status_code": exc.status_code,
                "message": message,
            },
            status_code=exc.status_code,
        )

    # Order matters: SessionMiddleware must wrap the CSRF/admin dependencies.
    app.add_middleware(
        SessionMiddleware,
        secret_key=cfg.secret_key,
        session_cookie="telegify_session",
        max_age=14 * 24 * 60 * 60,
        same_site="lax",
        https_only=cfg.secure_cookies,
        path="/",
    )
    if cfg.public_base_url:
        hostname = urlsplit(cfg.public_base_url).hostname
        if hostname:
            app.add_middleware(
                TrustedHostMiddleware,
                allowed_hosts=[hostname, "127.0.0.1", "localhost"],
            )
    app.add_middleware(SecurityHeadersMiddleware)

    return app
