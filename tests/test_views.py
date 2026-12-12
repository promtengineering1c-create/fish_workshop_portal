"""Интеграционные тесты главной страницы витрины и эндпоинта скачивания прайса (/price/download/)."""

from pathlib import Path
from unittest.mock import patch

from django.test import Client
import pytest

from config import settings
from integrations.storage.local_fs import LocalFileSystemStorage

import json
import re

SCRIPT_BLOCK_RE = re.compile(r"<script\b([^>]*)>(.*?)</script>", re.IGNORECASE | re.DOTALL)
SCRIPT_OPEN_RE = re.compile(r"<script\b", re.IGNORECASE)
JSON_LD_TYPE_RE = re.compile(r"""\btype\s*=\s*["']application/ld\+json["']""", re.IGNORECASE)
SRC_ATTR_RE = re.compile(r"\bsrc\s*=", re.IGNORECASE)


@pytest.mark.django_db
def test_index_has_no_csrf_cookie_or_executable_scripts(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "csrftoken" not in response.cookies
    assert "sessionid" not in response.cookies
    assert "cookie" in response.get("Vary", "").lower()

    html = response.content.decode("utf-8")
    scripts = SCRIPT_BLOCK_RE.findall(html)
    assert len(scripts) == len(SCRIPT_OPEN_RE.findall(html))
    assert scripts, "Expected JSON-LD block on index"

    for attrs, body in scripts:
        assert not SRC_ATTR_RE.search(attrs), f"Disallowed external script: <script{attrs}>"
        assert JSON_LD_TYPE_RE.search(attrs), f"Disallowed executable script: <script{attrs}>"
        payload = json.loads(body)
        assert payload.get("@context") == "https://schema.org"


@pytest.fixture
def client() -> Client:
    return Client()


@pytest.mark.django_db
def test_index_view_renders_download_button_when_price_exists(
    client: Client,
    tmp_path: Path,
) -> None:
    storage = LocalFileSystemStorage(base_path=tmp_path)
    storage.save(settings.PRICE_XLSX_FILENAME, b"price content")

    with patch("web.views.get_storage", return_value=storage):
        response = client.get("/")

    assert response.status_code == 200
    assert response.context["price_download_available"] is True
    assert "/price/download/" in response.content.decode("utf-8")


@pytest.mark.django_db
def test_index_view_hides_download_button_when_price_missing(
    client: Client,
    tmp_path: Path,
) -> None:
    storage = LocalFileSystemStorage(base_path=tmp_path)

    with patch("web.views.get_storage", return_value=storage):
        response = client.get("/")

    assert response.status_code == 200
    assert response.context["price_download_available"] is False


def test_price_download_view_success(
    client: Client,
    tmp_path: Path,
) -> None:
    storage = LocalFileSystemStorage(base_path=tmp_path)
    content = b"fake binary xlsx content"
    storage.save(settings.PRICE_XLSX_FILENAME, content)

    with patch("web.views.get_storage", return_value=storage):
        response = client.get("/price/download/")

    assert response.status_code == 200
    assert (
        response["Content-Type"]
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert (
        response["Content-Disposition"]
        == 'attachment; filename="price_list.xlsx"'
    )
    assert response["Cache-Control"] == "no-cache"
    assert b"".join(response.streaming_content) == content


def test_price_download_view_returns_404_when_missing(
    client: Client,
    tmp_path: Path,
) -> None:
    storage = LocalFileSystemStorage(base_path=tmp_path)

    with patch("web.views.get_storage", return_value=storage):
        response = client.get("/price/download/")

    assert response.status_code == 404