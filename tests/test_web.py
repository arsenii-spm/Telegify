from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import extract_csrf


def test_anonymous_user_is_redirected_to_login(client: TestClient) -> None:
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")


def test_login_page_has_csrf_and_security_headers(client: TestClient) -> None:
    response = client.get("/login")
    assert response.status_code == 200
    assert "Telegify" in response.text
    assert extract_csrf(response.text)
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert response.headers["x-frame-options"] == "DENY"


def test_wrong_password_is_rejected(client: TestClient) -> None:
    page = client.get("/login")
    token = extract_csrf(page.text)
    response = client.post(
        "/login",
        data={"password": "wrong", "csrf_token": token},
        follow_redirects=False,
    )
    assert response.status_code == 401
    assert "Неверный пароль" in response.text
    assert client.get("/", follow_redirects=False).status_code == 303


def test_login_requires_csrf(client: TestClient) -> None:
    response = client.post(
        "/login",
        data={"password": "correct-horse-battery"},
        follow_redirects=False,
    )
    assert response.status_code == 403


def test_dashboard_after_login(logged_in_client: TestClient) -> None:
    response = logged_in_client.get("/")
    assert response.status_code == 200
    assert "Оформление описания" in response.text
    assert "Spotify" in response.text
    assert "Telegram" in response.text
    status = logged_in_client.get("/api/status")
    assert status.status_code == 200
    assert status.json()["worker"]["running"] is True


def test_settings_save_and_preview(logged_in_client: TestClient) -> None:
    token = logged_in_client.csrf_token  # type: ignore[attr-defined]
    response = logged_in_client.post(
        "/settings/bio",
        data={
            "csrf_token": token,
            "bio_template": "🎧 {title} / {artist}",
            "bio_paused_template": "⏸ {title}",
            "bio_idle_template": "Тишина",
            "bio_idle_mode": "text",
            "bio_max_length": "70",
            "sync_interval": "15",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/#style"

    preview = logged_in_client.post(
        "/api/preview",
        json={
            "csrf_token": token,
            "bio_template": "🎧 {title} / {artist}",
            "bio_max_length": "70",
        },
    )
    assert preview.status_code == 200
    data = preview.json()
    assert data["ok"] is True
    assert data["text"] == "🎧 Midnight City / M83"


def test_invalid_template_rerenders_with_error(logged_in_client: TestClient) -> None:
    token = logged_in_client.csrf_token  # type: ignore[attr-defined]
    response = logged_in_client.post(
        "/settings/bio",
        data={
            "csrf_token": token,
            "bio_template": "{bogus}",
            "bio_paused_template": "",
            "bio_idle_template": "Тишина",
            "bio_idle_mode": "text",
            "bio_max_length": "70",
            "sync_interval": "20",
        },
        follow_redirects=False,
    )
    assert response.status_code == 400
    assert "Неизвестный плейсхолдер" in response.text


def test_preview_rejects_invalid_csrf(logged_in_client: TestClient) -> None:
    response = logged_in_client.post(
        "/api/preview",
        json={"csrf_token": "nope", "bio_template": "{title}"},
    )
    assert response.status_code == 403


def test_unauthenticated_api_returns_401(client: TestClient) -> None:
    response = client.get("/api/status", headers={"Accept": "application/json"})
    assert response.status_code == 401
    assert response.json()["detail"] == "Authentication required"


def test_logout(logged_in_client: TestClient) -> None:
    token = logged_in_client.csrf_token  # type: ignore[attr-defined]
    response = logged_in_client.post("/logout", data={"csrf_token": token}, follow_redirects=False)
    assert response.status_code == 303
    assert logged_in_client.get("/", follow_redirects=False).status_code == 303


def test_trusted_host_rejects_unknown_domains(tmp_path) -> None:
    from cryptography.fernet import Fernet

    from telegify.config import AppConfig
    from telegify.web import create_app

    config = AppConfig(
        data_dir=tmp_path,
        admin_password="correct-horse-battery",
        secret_key=Fernet.generate_key().decode(),
        public_base_url="https://telegify.example.com",
        secure_cookies=True,
        log_level="CRITICAL",
    )
    with TestClient(create_app(config)) as trusted_client:
        assert (
            trusted_client.get("/healthz", headers={"host": "telegify.example.com"}).status_code
            == 200
        )
        assert trusted_client.get("/healthz", headers={"host": "evil.example"}).status_code == 400


def test_spotify_oauth_redirect_after_configuration(logged_in_client: TestClient) -> None:
    token = logged_in_client.csrf_token  # type: ignore[attr-defined]
    logged_in_client.post(
        "/settings/spotify",
        data={
            "csrf_token": token,
            "spotify_client_id": "client-id",
            "spotify_client_secret": "client-secret",
        },
        follow_redirects=False,
    )
    response = logged_in_client.get("/auth/spotify", follow_redirects=False)
    assert response.status_code == 302
    location = response.headers["location"]
    assert location.startswith("https://accounts.spotify.com/authorize?")
    assert "client_id=client-id" in location
    assert "show_dialog=true" in location


def test_spotify_oauth_without_credentials_shows_error(logged_in_client: TestClient) -> None:
    response = logged_in_client.get("/auth/spotify", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/#connections"
