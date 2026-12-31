"""
Тесты подсистемы сервисных API-клиентов (ADR-013):
- формат хеша HMAC-SHA256, привязка к pepper и ротация секрета;
- аутентификация, проверка scopes, anti-enumeration и защита от утечки секрета в логи;
- троттлинг обновления last_used_at (интервал 5 минут);
- защита истории пакетов от удаления ApiClient (on_delete=PROTECT);
- backoffice (ApiClientAdmin): одноразовый показ секрета без cookie/messages,
  Cache-Control: no-store, права доступа и перевыпуск секрета.
"""

from __future__ import annotations

import base64
from datetime import timedelta
import logging
import re
from typing import Any
from uuid import uuid4

from django.contrib.messages import get_messages
from django.db.models.deletion import ProtectedError
from django.test import Client
from django.urls import reverse
from django.utils import timezone
import pytest

from config.container import clear_caches, get_api_client_service
from core.exceptions import ApiClientNotFoundError, InsufficientScopeError
from db.apiclient.models import ApiClient, ApiScope
from db.exchange.repositories import ExchangeRepository
from db.users.models import User

_TEST_PEPPER = "test-api-client-secret-pepper-0123456789"
_ALT_PEPPER = "another-api-client-secret-pepper-9876543210"
_EXCHANGE_URL = "/api/v1/exchange/"
_HMAC_HASH_RE = re.compile(r"^hmac-sha256:[0-9a-f]{64}$")


def _basic_auth_header(username: str, secret: str) -> str:
    encoded = base64.b64encode(f"{username}:{secret}".encode("utf-8")).decode("ascii")
    return f"Basic {encoded}"


@pytest.fixture
def configured_pepper(settings: Any) -> str:
    settings.SECURITY_API_CLIENT_SECRET_PEPPER = _TEST_PEPPER
    clear_caches()
    return _TEST_PEPPER


@pytest.fixture
def staff_superuser() -> User:
    return User.objects.create_user(
        email="admin@example.com",
        password="StrongAdminPassword123!",
        is_staff=True,
        is_superuser=True,
    )


# ---------------------------------------------------------------------------
# Сервисный слой: хеширование, pepper, ротация, scopes, троттлинг, PROTECT
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_create_client_stores_hmac_hash_and_authenticates(
    configured_pepper: str,
) -> None:
    service = get_api_client_service()
    created, raw_secret = service.create_client(
        username="1c_main",
        name="1С Основная база",
        description="Регламентный обмен",
        scopes=("exchange:sync",),
    )

    assert "exchange:sync" in ApiScope.values
    assert len(raw_secret) >= 32
    assert _HMAC_HASH_RE.match(created.secret_hash)
    assert raw_secret not in created.secret_hash
    assert created.last_used_at is None

    authenticated = service.authenticate(
        "1c_main",
        raw_secret,
        required_scope="exchange:sync",
        remote_ip="10.0.0.10",
    )
    assert authenticated is not None
    assert authenticated.pk == created.pk

    created.refresh_from_db()
    assert created.last_used_at is not None


@pytest.mark.django_db
def test_pepper_change_invalidates_existing_secret_hashes(
    settings: Any,
    configured_pepper: str,
) -> None:
    service = get_api_client_service()
    created, raw_secret = service.create_client(
        username="1c_pepper_check",
        name="Проверка pepper",
        scopes=("exchange:sync",),
    )
    assert service.authenticate("1c_pepper_check", raw_secret, required_scope="exchange:sync") is not None

    settings.SECURITY_API_CLIENT_SECRET_PEPPER = _ALT_PEPPER
    clear_caches()

    assert (
        get_api_client_service().authenticate(
            "1c_pepper_check",
            raw_secret,
            required_scope="exchange:sync",
        )
        is None
    )
    assert created.secret_hash.startswith("hmac-sha256:")


@pytest.mark.django_db
def test_regenerate_secret_revokes_old_and_activates_new(
    configured_pepper: str,
) -> None:
    service = get_api_client_service()
    created, old_secret = service.create_client(
        username="1c_rotate",
        name="Клиент для ротации",
        scopes=("exchange:sync",),
    )

    updated, new_secret = service.regenerate_secret(created.pk)
    assert new_secret != old_secret
    assert updated.secret_hash != created.secret_hash
    assert _HMAC_HASH_RE.match(updated.secret_hash)

    assert service.authenticate("1c_rotate", old_secret, required_scope="exchange:sync") is None
    assert service.authenticate("1c_rotate", new_secret, required_scope="exchange:sync") is not None

    with pytest.raises(ApiClientNotFoundError):
        service.regenerate_secret(999_999)


@pytest.mark.django_db
def test_authenticate_checks_active_flag_and_required_scope(
    configured_pepper: str,
) -> None:
    service = get_api_client_service()
    created, raw_secret = service.create_client(
        username="limited_client",
        name="Клиент без прав",
        scopes=(),
    )

    with pytest.raises(InsufficientScopeError) as exc_info:
        service.authenticate("limited_client", raw_secret, required_scope="exchange:sync")
    assert exc_info.value.required_scope == "exchange:sync"

    # Неактивный клиент отклоняется как 401 (None), а не 403
    service.update_client(
        created.pk,
        name=created.name,
        scopes=(),
        is_active=False,
    )
    assert service.authenticate("limited_client", raw_secret, required_scope="exchange:sync") is None


@pytest.mark.django_db
def test_last_used_at_throttling_skips_writes_within_five_minutes(
    configured_pepper: str,
) -> None:
    service = get_api_client_service()
    created, raw_secret = service.create_client(
        username="1c_throttle",
        name="Проверка троттлинга",
        scopes=("exchange:sync",),
    )

    # 1. Первый вход записывает last_used_at (было None)
    assert service.authenticate("1c_throttle", raw_secret, required_scope="exchange:sync") is not None
    created.refresh_from_db()
    assert created.last_used_at is not None

    # 2. Меньше 5 минут с прошлого использования — запись в БД пропускается
    recent_ts = timezone.now() - timedelta(minutes=2)
    ApiClient.objects.filter(pk=created.pk).update(last_used_at=recent_ts)

    assert service.authenticate("1c_throttle", raw_secret, required_scope="exchange:sync") is not None
    created.refresh_from_db()
    assert created.last_used_at == recent_ts

    # 3. Больше 5 минут с прошлого использования — last_used_at обновляется
    stale_ts = timezone.now() - timedelta(minutes=6)
    ApiClient.objects.filter(pk=created.pk).update(last_used_at=stale_ts)

    assert service.authenticate("1c_throttle", raw_secret, required_scope="exchange:sync") is not None
    created.refresh_from_db()
    assert created.last_used_at is not None
    assert created.last_used_at > stale_ts


@pytest.mark.django_db
def test_api_client_with_inbound_packets_is_protected_from_delete(
    configured_pepper: str,
) -> None:
    created, _ = get_api_client_service().create_client(
        username="1c_protected",
        name="Клиент с историей пакетов",
        scopes=("exchange:sync",),
    )
    ExchangeRepository().create_inbound_packet(
        packet_id=uuid4(),
        event_type="CLIENT_SYNC",
        schema_version=1,
        payload={"items": []},
        payload_sha256="a" * 64,
        api_client_id=created.pk,
    )

    with pytest.raises(ProtectedError):
        created.delete()


# ---------------------------------------------------------------------------
# HTTP-слой: логирование отказов и отсутствие утечек секрета
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_auth_failure_logs_events_and_never_leaks_secret(
    client: Client,
    configured_pepper: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    created, raw_secret = get_api_client_service().create_client(
        username="1c_logging",
        name="Проверка логов",
        scopes=("exchange:sync",),
    )
    bad_secret = "super-sensitive-wrong-secret-value-999"
    body = (
        '{"packet_id": "' + str(uuid4()) + '", '
        '"event_type": "PULL", "schema_version": 1, "ack_ids": [], "payload": {}}'
    )

    with caplog.at_level(logging.WARNING):
        # 1. Отсутствует заголовок Authorization -> обрабатывается в api/routers.py
        resp_missing = client.post(_EXCHANGE_URL, data=body, content_type="application/json")
        # 2. Битый Base64 в Basic -> обрабатывается в api/routers.py
        resp_malformed = client.post(
            _EXCHANGE_URL,
            data=body,
            content_type="application/json",
            HTTP_AUTHORIZATION="Basic !!!invalid-base64!!!",
        )
        # 3. Неверный секрет -> обрабатывается в ApiClientService
        resp_bad_secret = client.post(
            _EXCHANGE_URL,
            data=body,
            content_type="application/json",
            HTTP_AUTHORIZATION=_basic_auth_header(created.username, bad_secret),
        )

    assert resp_missing.status_code == 401
    assert resp_malformed.status_code == 401
    assert resp_bad_secret.status_code == 401
    # Anti-enumeration: внешний ответ одинаков для всех причин 401
    assert resp_missing.json() == resp_malformed.json() == resp_bad_secret.json() == {
        "detail": "Unauthorized"
    }

    auth_failed_records = [
        rec for rec in caplog.records if getattr(rec, "event", None) == "api.auth.failed"
    ]
    assert len(auth_failed_records) >= 3
    reasons = [getattr(rec, "reason", None) for rec in auth_failed_records]
    assert reasons.count("missing_or_malformed_header") == 2

    # Ни правильный, ни переданный ошибочный секрет не должны попадать в логи
    assert raw_secret not in caplog.text
    assert bad_secret not in caplog.text


# ---------------------------------------------------------------------------
# Backoffice (ApiClientAdmin): создание, перевыпуск, Cache-Control, права
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_admin_add_renders_secret_once_without_messages_or_cookies(
    client: Client,
    configured_pepper: str,
    staff_superuser: User,
) -> None:
    client.force_login(staff_superuser)
    add_url = reverse("admin:apiclient_apiclient_add")

    resp = client.post(
        add_url,
        data={
            "username": "1c_admin_created",
            "name": "Создан в админке",
            "description": "Тестовое описание",
            "scopes": ["exchange:sync"],
            "is_active": "on",
        },
    )

    assert resp.status_code == 200
    assert "no-store" in {d.strip().lower() for d in resp["Cache-Control"].split(",")}

    raw_secret = resp.context["raw_secret"]
    body = resp.content.decode("utf-8")
    assert raw_secret in body
    assert "1c_admin_created" in body

    # Секрет не попадает ни в django.contrib.messages, ни в Set-Cookie
    assert list(get_messages(resp.wsgi_request)) == []
    assert raw_secret not in resp.cookies.output()

    created = ApiClient.objects.get(username="1c_admin_created")
    assert created.secret_hash not in body
    assert (
        get_api_client_service().authenticate(
            "1c_admin_created",
            raw_secret,
            required_scope="exchange:sync",
        )
        is not None
    )


@pytest.mark.django_db
def test_admin_change_keeps_username_readonly_and_hides_secret_hash(
    client: Client,
    configured_pepper: str,
    staff_superuser: User,
) -> None:
    created, raw_secret = get_api_client_service().create_client(
        username="1c_immutable_login",
        name="Старое имя",
        scopes=("exchange:sync",),
    )
    original_hash = created.secret_hash
    client.force_login(staff_superuser)

    change_url = reverse("admin:apiclient_apiclient_change", args=[created.pk])
    get_resp = client.get(change_url)
    assert get_resp.status_code == 200
    get_body = get_resp.content.decode("utf-8")
    assert original_hash not in get_body
    assert reverse("admin:apiclient_apiclient_regenerate_secret", args=[created.pk]) in get_body

    post_resp = client.post(
        change_url,
        data={
            "username": "attempted_rename",
            "name": "Новое имя",
            "description": "Обновлено",
            "scopes": ["exchange:sync"],
            "is_active": "on",
        },
    )
    assert post_resp.status_code == 302

    created.refresh_from_db()
    assert created.username == "1c_immutable_login"
    assert created.name == "Новое имя"
    assert created.secret_hash == original_hash
    assert (
        get_api_client_service().authenticate(
            "1c_immutable_login",
            raw_secret,
            required_scope="exchange:sync",
        )
        is not None
    )


@pytest.mark.django_db
def test_admin_regenerate_secret_permissions_method_and_rotation(
    client: Client,
    configured_pepper: str,
    staff_superuser: User,
) -> None:
    created, old_secret = get_api_client_service().create_client(
        username="1c_admin_rotate",
        name="Ротация из админки",
        scopes=("exchange:sync",),
    )
    regen_url = reverse("admin:apiclient_apiclient_regenerate_secret", args=[created.pk])

    # 1. Анонимный запрос редиректится на вход в админку (admin_view оборачивает require_POST)
    anon_resp = client.post(regen_url)
    assert anon_resp.status_code == 302
    assert "/admin/login/" in anon_resp["Location"]

    # 2. Сотрудник без права change_apiclient получает 403
    staff_without_perms = User.objects.create_user(
        email="staff_no_perms@example.com",
        password="StrongStaffPassword123!",
        is_staff=True,
        is_superuser=False,
    )
    client.force_login(staff_without_perms)
    assert client.post(regen_url).status_code == 403

    # 3. GET для суперпользователя запрещен (405 Method Not Allowed)
    client.force_login(staff_superuser)
    assert client.get(regen_url).status_code == 405

    # 4. POST перевыпускает секрет и отдает его один раз с Cache-Control: no-store
    post_resp = client.post(regen_url, data={"confirm_regenerate": "1"})
    assert post_resp.status_code == 200
    assert "no-store" in {d.strip().lower() for d in post_resp["Cache-Control"].split(",")}
    assert list(get_messages(post_resp.wsgi_request)) == []

    new_secret = post_resp.context["raw_secret"]
    assert new_secret != old_secret
    assert new_secret in post_resp.content.decode("utf-8")
    assert new_secret not in post_resp.cookies.output()

    service = get_api_client_service()
    assert service.authenticate("1c_admin_rotate", old_secret, required_scope="exchange:sync") is None
    assert service.authenticate("1c_admin_rotate", new_secret, required_scope="exchange:sync") is not None


@pytest.mark.django_db
def test_admin_delete_is_forbidden(
    client: Client,
    configured_pepper: str,
    staff_superuser: User,
) -> None:
    created, _ = get_api_client_service().create_client(
        username="1c_no_delete",
        name="Удаление запрещено",
        scopes=("exchange:sync",),
    )
    client.force_login(staff_superuser)
    delete_url = reverse("admin:apiclient_apiclient_delete", args=[created.pk])

    assert client.get(delete_url).status_code == 403
    assert client.post(delete_url, data={"post": "yes"}).status_code == 403
    assert ApiClient.objects.filter(pk=created.pk).exists()
