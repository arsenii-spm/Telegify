from __future__ import annotations

import re
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from telegify.config import AppConfig
from telegify.web import create_app


def extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert match, "CSRF token not found in HTML"
    return match.group(1)


@pytest.fixture()
def app(tmp_path: Path):
    config = AppConfig(
        data_dir=tmp_path,
        admin_password="correct-horse-battery",
        secret_key=Fernet.generate_key().decode(),
        public_base_url=None,
        secure_cookies=False,
        log_level="CRITICAL",
    )
    return create_app(config)


@pytest.fixture()
def client(app):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def logged_in_client(client: TestClient) -> TestClient:
    page = client.get("/login")
    token = extract_csrf(page.text)
    response = client.post(
        "/login",
        data={"password": "correct-horse-battery", "csrf_token": token},
        follow_redirects=False,
    )
    assert response.status_code == 303
    dashboard = client.get("/")
    assert dashboard.status_code == 200
    client.csrf_token = extract_csrf(dashboard.text)  # type: ignore[attr-defined]
    return client
