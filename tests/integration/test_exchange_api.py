"""Интеграционные тесты REST API обмена 1С <-> Django (POST /api/v1/exchange/)."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from django.test import Client
import pytest

from db.exchange.models import (
    ExchangeInboundPacket,
    ExchangeOutboxEvent,
    OutboxStatus,
)
from db.exchange.repositories import ExchangeRepository
from db.users.models import OrderAccessStatus, User

_EXCHANGE_URL = "/api/v1/exchange/"
_TEST_API_TOKEN = "test-1c-bearer-token-secret"


def _post_exchange(
    client: Client,
    body: dict[str, Any] | str,
    *,
    token: str | None = _TEST_API_TOKEN,
) -> Any:
    headers: dict[str, str] = {}
    if token is not None:
        headers["HTTP_AUTHORIZATION"] = f"Bearer {token}"
    raw_body = body if isinstance(body, str) else json.dumps(body)
    return client.post(
        _EXCHANGE_URL,
        data=raw_body,
        content_type="application/json",
        **headers,
    )


@pytest.mark.django_db
def test_exchange_auth_rejects_missing_invalid_and_unconfigured_token(
    client: Client,
    settings: Any,
) -> None:
    settings.SECURITY_API_TOKEN = _TEST_API_TOKEN
    payload = {
        "packet_id": str(uuid4()),
        "event_type": "PULL",
        "schema_version": 1,
        "ack_ids": [],
        "payload": {},
    }

    assert _post_exchange(client, payload, token=None).status_code == 401
    assert _post_exchange(client, payload, token="wrong-token").status_code == 401

    settings.SECURITY_API_TOKEN = ""
    assert _post_exchange(client, payload, token=_TEST_API_TOKEN).status_code == 401


@pytest.mark.django_db
def test_exchange_pull_returns_ordered_outbox_and_acks_without_inbound_record(
    client: Client,
    settings: Any,
) -> None:
    settings.SECURITY_API_TOKEN = _TEST_API_TOKEN
    repo = ExchangeRepository()
    first = repo.enqueue_outbox("CLIENT_SYNC", {"user_id": 1, "order_access_status": "pending"})
    second = repo.enqueue_outbox("CLIENT_SYNC", {"user_id": 2, "order_access_status": "approved"})

    # 1. Первый PULL без ack_ids отдает оба события строго по возрастанию id
    pull_id_1 = str(uuid4())
    resp_1 = _post_exchange(
        client,
        {
            "packet_id": pull_id_1,
            "event_type": "PULL",
            "schema_version": 1,
            "ack_ids": [],
            "payload": {},
        },
    )
    assert resp_1.status_code == 200
    data_1 = resp_1.json()
    assert data_1["packet_id"] == pull_id_1
    assert data_1["status"] == "processed"
    assert data_1["acked_count"] == 0
    assert data_1["warnings"] == []
    assert [item["id"] for item in data_1["outgoing"]] == [first.id, second.id]
    assert ExchangeInboundPacket.objects.count() == 0

    # 2. Квитирование первого события (включая дубль id в ack_ids)
    resp_2 = _post_exchange(
        client,
        {
            "packet_id": str(uuid4()),
            "event_type": "PULL",
            "schema_version": 1,
            "ack_ids": [first.id, first.id],
            "payload": {},
        },
    )
    assert resp_2.status_code == 200
    data_2 = resp_2.json()
    assert data_2["acked_count"] == 1
    assert [item["id"] for item in data_2["outgoing"]] == [second.id]

    first.refresh_from_db()
    assert first.status == OutboxStatus.ACKED
    assert first.acked_at is not None
    assert ExchangeInboundPacket.objects.count() == 0

    # 3. Повторное квитирование уже ACKED события идемпотентно (acked_count=0)
    resp_3 = _post_exchange(
        client,
        {
            "packet_id": str(uuid4()),
            "event_type": "PULL",
            "schema_version": 1,
            "ack_ids": [first.id],
            "payload": {},
        },
    )
    assert resp_3.status_code == 200
    assert resp_3.json()["acked_count"] == 0


@pytest.mark.django_db
def test_exchange_client_sync_updates_user_without_echo_and_warns_missing_email(
    client: Client,
    settings: Any,
) -> None:
    settings.SECURITY_API_TOKEN = _TEST_API_TOKEN
    user = User.objects.create_user(
        email="buyer@example.com",
        password="StrongPassword123!",
        order_access_status=OrderAccessStatus.PENDING,
    )

    packet_id = str(uuid4())
    resp = _post_exchange(
        client,
        {
            "packet_id": packet_id,
            "event_type": "CLIENT_SYNC",
            "schema_version": 1,
            "ack_ids": [],
            "payload": {
                "items": [
                    {
                        "email": "BUYER@Example.com",
                        "order_access_status": "approved",
                    },
                    {
                        "email": "ghost@example.com",
                        "order_access_status": "rejected",
                    },
                ]
            },
        },
    )

    assert resp.status_code == 200
    data = resp.json()
    assert data["packet_id"] == packet_id
    assert data["status"] == "processed"
    assert data["acked_count"] == 0
    assert len(data["warnings"]) == 1
    assert "ghost@example.com" in data["warnings"][0]
    assert data["outgoing"] == []

    user.refresh_from_db()
    assert user.order_access_status == OrderAccessStatus.APPROVED
    # Изменение из 1С не порождает эхо-событие в outbox
    assert ExchangeOutboxEvent.objects.count() == 0

    inbound = ExchangeInboundPacket.objects.get(packet_id=packet_id)
    assert inbound.event_type == "CLIENT_SYNC"
    assert inbound.schema_version == 1
    assert inbound.warnings == data["warnings"]
    assert len(inbound.payload_sha256) == 64


@pytest.mark.django_db
def test_exchange_duplicate_packet_is_idempotent_and_still_acks_outbox(
    client: Client,
    settings: Any,
) -> None:
    settings.SECURITY_API_TOKEN = _TEST_API_TOKEN
    user = User.objects.create_user(
        email="repeat@example.com",
        password="StrongPassword123!",
        order_access_status=OrderAccessStatus.PENDING,
    )
    packet_id = str(uuid4())

    first_resp = _post_exchange(
        client,
        {
            "packet_id": packet_id,
            "event_type": "CLIENT_SYNC",
            "schema_version": 1,
            "ack_ids": [],
            "payload": {
                "items": [
                    {"email": "repeat@example.com", "order_access_status": "approved"},
                    {"email": "missing@example.com", "order_access_status": "rejected"},
                ]
            },
        },
    )
    assert first_resp.status_code == 200
    assert first_resp.json()["status"] == "processed"

    # Меняем статус в БД после обработки: повторный дубль не должен повторно запускать обработчик
    User.objects.filter(pk=user.pk).update(
        order_access_status=OrderAccessStatus.REJECTED
    )
    outbox_event = ExchangeRepository().enqueue_outbox(
        "CLIENT_SYNC",
        {"user_id": user.pk, "order_access_status": "rejected"},
    )

    # Отправляем тот же packet_id с иным порядком ключей JSON и новым ack_ids
    raw_duplicate = json.dumps(
        {
            "ack_ids": [outbox_event.id],
            "schema_version": 1,
            "event_type": "CLIENT_SYNC",
            "packet_id": packet_id,
            "payload": {
                "items": [
                    {"order_access_status": "approved", "email": "repeat@example.com"},
                    {"order_access_status": "rejected", "email": "missing@example.com"},
                ]
            },
        }
    )
    dup_resp = _post_exchange(client, raw_duplicate)

    assert dup_resp.status_code == 200
    dup_data = dup_resp.json()
    assert dup_data["status"] == "duplicate"
    assert dup_data["warnings"] == first_resp.json()["warnings"]
    assert dup_data["acked_count"] == 1
    assert dup_data["outgoing"] == []

    # Обработчик повторно не вызывался, журнал входящих не раздулся
    user.refresh_from_db()
    assert user.order_access_status == OrderAccessStatus.REJECTED
    assert ExchangeInboundPacket.objects.count() == 1

    outbox_event.refresh_from_db()
    assert outbox_event.status == OutboxStatus.ACKED


@pytest.mark.django_db
def test_exchange_packet_conflict_with_different_payload_returns_409(
    client: Client,
    settings: Any,
) -> None:
    settings.SECURITY_API_TOKEN = _TEST_API_TOKEN
    user = User.objects.create_user(
        email="conflict@example.com",
        password="StrongPassword123!",
        order_access_status=OrderAccessStatus.PENDING,
    )
    packet_id = str(uuid4())

    ok_resp = _post_exchange(
        client,
        {
            "packet_id": packet_id,
            "event_type": "CLIENT_SYNC",
            "schema_version": 1,
            "ack_ids": [],
            "payload": {
                "items": [
                    {"email": "conflict@example.com", "order_access_status": "approved"}
                ]
            },
        },
    )
    assert ok_resp.status_code == 200

    conflict_resp = _post_exchange(
        client,
        {
            "packet_id": packet_id,
            "event_type": "CLIENT_SYNC",
            "schema_version": 1,
            "ack_ids": [],
            "payload": {
                "items": [
                    {"email": "conflict@example.com", "order_access_status": "rejected"}
                ]
            },
        },
    )
    assert conflict_resp.status_code == 409
    assert "detail" in conflict_resp.json()

    user.refresh_from_db()
    assert user.order_access_status == OrderAccessStatus.APPROVED
    assert ExchangeInboundPacket.objects.count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    "invalid_body",
    [
        # Неподдерживаемая schema_version
        {
            "packet_id": str(uuid4()),
            "event_type": "PULL",
            "schema_version": 2,
            "ack_ids": [],
            "payload": {},
        },
        # Непустой payload в PULL
        {
            "packet_id": str(uuid4()),
            "event_type": "PULL",
            "schema_version": 1,
            "ack_ids": [],
            "payload": {"unexpected": True},
        },
        # Неизвестный event_type
        {
            "packet_id": str(uuid4()),
            "event_type": "UNKNOWN_EVENT",
            "schema_version": 1,
            "ack_ids": [],
            "payload": {},
        },
        # Пустой список items в CLIENT_SYNC
        {
            "packet_id": str(uuid4()),
            "event_type": "CLIENT_SYNC",
            "schema_version": 1,
            "ack_ids": [],
            "payload": {"items": []},
        },
        # Недопустимый статус в CLIENT_SYNC ('none' не принимается от 1С)
        {
            "packet_id": str(uuid4()),
            "event_type": "CLIENT_SYNC",
            "schema_version": 1,
            "ack_ids": [],
            "payload": {
                "items": [{"email": "a@example.com", "order_access_status": "none"}]
            },
        },
        # Лишнее поле в конверте (extra="forbid")
        {
            "packet_id": str(uuid4()),
            "event_type": "PULL",
            "schema_version": 1,
            "ack_ids": [],
            "payload": {},
            "extra_field": "forbidden",
        },
    ],
)
def test_exchange_validation_errors_return_422(
    client: Client,
    settings: Any,
    invalid_body: dict[str, Any],
) -> None:
    settings.SECURITY_API_TOKEN = _TEST_API_TOKEN
    resp = _post_exchange(client, invalid_body)
    assert resp.status_code == 422