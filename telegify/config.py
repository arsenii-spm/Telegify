from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from dotenv import load_dotenv


def _env_bool(name: str, default: bool | None = None) -> bool | None:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean (1/0, true/false)")


def _load_or_create_secret(data_dir: Path) -> str:
    env_secret = os.getenv("TELEGIFY_SECRET_KEY", "").strip()
    if env_secret:
        try:
            Fernet(env_secret.encode())
        except (ValueError, TypeError) as exc:
            raise ValueError(
                "TELEGIFY_SECRET_KEY must be a 32-byte URL-safe base64 key. "
                'Generate one with: python -c "from cryptography.fernet import Fernet; '
                'print(Fernet.generate_key().decode())"'
            ) from exc
        return env_secret

    data_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(data_dir, 0o700)
    except OSError:
        pass

    key_path = data_dir / "secret.key"
    if key_path.exists():
        secret = key_path.read_text(encoding="ascii").strip()
        try:
            Fernet(secret.encode())
        except (ValueError, TypeError) as exc:
            raise ValueError(
                f"Invalid encryption key in {key_path}. "
                "Restore the file or remove it to generate a new one "
                "(existing encrypted tokens will be lost)."
            ) from exc
        return secret

    secret = Fernet.generate_key().decode()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(key_path, flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(secret + "\n")
    except Exception:
        key_path.unlink(missing_ok=True)
        raise
    return secret


@dataclass(frozen=True, slots=True)
class AppConfig:
    data_dir: Path
    admin_password: str
    secret_key: str
    host: str = "127.0.0.1"
    port: int = 8080
    public_base_url: str | None = None
    secure_cookies: bool = False
    log_level: str = "INFO"
    spotify_client_id: str = ""
    spotify_client_secret: str = ""
    telegram_api_id: str = ""
    telegram_api_hash: str = ""

    @property
    def db_path(self) -> Path:
        return self.data_dir / "telegify.sqlite3"

    @property
    def templates_dir(self) -> Path:
        return Path(__file__).resolve().parent / "templates"

    @property
    def static_dir(self) -> Path:
        return Path(__file__).resolve().parent / "static"

    @classmethod
    def from_env(cls) -> AppConfig:
        load_dotenv()

        admin_password = os.getenv("TELEGIFY_ADMIN_PASSWORD", "")
        if not admin_password.strip():
            raise ValueError(
                "TELEGIFY_ADMIN_PASSWORD is required. Copy .env.example to .env "
                "and set a strong password."
            )
        if len(admin_password) < 8:
            raise ValueError("TELEGIFY_ADMIN_PASSWORD must contain at least 8 characters.")

        raw_data_dir = os.getenv("TELEGIFY_DATA_DIR", "./data").strip() or "./data"
        data_dir = Path(raw_data_dir).expanduser().resolve()
        data_dir.mkdir(parents=True, exist_ok=True)

        public_base_url = os.getenv("TELEGIFY_PUBLIC_BASE_URL", "").strip().rstrip("/")
        if public_base_url:
            parsed_base = urlsplit(public_base_url)
            if parsed_base.scheme not in {"http", "https"} or not parsed_base.netloc:
                raise ValueError(
                    "TELEGIFY_PUBLIC_BASE_URL must be an absolute http:// or https:// URL"
                )
            if parsed_base.path not in {"", "/"} or parsed_base.query or parsed_base.fragment:
                raise ValueError(
                    "TELEGIFY_PUBLIC_BASE_URL must contain only scheme and host "
                    "(no path, query or fragment)"
                )

        default_secure = bool(public_base_url and urlsplit(public_base_url).scheme == "https")
        secure_cookies = _env_bool("TELEGIFY_SECURE_COOKIES", default_secure)
        assert secure_cookies is not None

        try:
            port = int(os.getenv("TELEGIFY_PORT", "8080"))
        except ValueError as exc:
            raise ValueError("TELEGIFY_PORT must be an integer") from exc
        if not 1 <= port <= 65535:
            raise ValueError("TELEGIFY_PORT must be between 1 and 65535")

        return cls(
            data_dir=data_dir,
            admin_password=admin_password,
            secret_key=_load_or_create_secret(data_dir),
            host=os.getenv("TELEGIFY_HOST", "127.0.0.1").strip() or "127.0.0.1",
            port=port,
            public_base_url=public_base_url or None,
            secure_cookies=secure_cookies,
            log_level=os.getenv("TELEGIFY_LOG_LEVEL", "INFO").strip().upper() or "INFO",
            spotify_client_id=os.getenv("SPOTIFY_CLIENT_ID", "").strip(),
            spotify_client_secret=os.getenv("SPOTIFY_CLIENT_SECRET", "").strip(),
            telegram_api_id=os.getenv("TELEGRAM_API_ID", "").strip(),
            telegram_api_hash=os.getenv("TELEGRAM_API_HASH", "").strip(),
        )
