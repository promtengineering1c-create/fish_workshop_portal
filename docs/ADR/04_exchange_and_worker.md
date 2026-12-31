# 04. Обмен с 1С, фоновый воркер и защита веб-форм

> Состав: раздел `2.3` (интеграционные протоколы `1С <-> Django`), `ADR-002`, `ADR-004`, `ADR-007`.

## 2.3. Интеграционные протоколы и контракты (`1С <-> Django`)

Взаимодействие строится на базе **единых транспортно-независимых контрактов (`services/exchange/contracts.py`)** через два взаимозаменяемых транспортных канала:

1. **REST JSON API (основной транспорт обмена):**
   * Единая точка входа `POST /api/v1/exchange/` (Django Ninja, HTTP Basic Auth `ApiBasicAuth(required_scope="exchange:sync")` с constant-time / anti-enumeration проверкой секрета через `ApiClientService`; `401` с `WWW-Authenticate: Basic realm="UralsFish API"` при невалидных или неактивных учётных данных и `403` с `code="insufficient_scope"` при нехватке scope).
   * Единый JSON-конверт запроса содержит `packet_id` (UUID), `event_type`, `schema_version`, `ack_ids` (подтверждение ранее полученных исходящих outbox-событий в любом запросе) и `payload`; маршрутизация выполняется в `services/exchange/` по паре `(event_type, schema_version)`:
     * `PULL` — поллинг батча исходящей очереди `ExchangeOutboxEvent` (`PENDING`) и/или квитирование `ack_ids` без записи в журнал входящих пакетов.
     * `PRICE_SYNC` — выгрузка товарной матрицы регулярного ассортимента из 1С на сайт.
     * `CLIENT_SYNC` — выгрузка в 1С новых клиентов с флагом заявки и двусторонняя синхронизация статуса модерации.
     * `ORDER_SYNC` — выгрузка оформленных (`SENT`) и подтвержденных (`IN_PROGRESS`) заявок в 1С и прием из 1С факта, цен, ожидаемого времени доставки в магазин и статусов принятия в работу/готовности/получения.
     * `SUB_SYNC` — передача подтвержденных профилей и анкет подписчиков из Django в 1С.
     * `UNSUB_EVENT` — передача событий отписки пользователей из Django в 1С.
     * `ORDER_CREATE` — передача B2B и групповых заказов (Релиз 2.0).
     * Единый ответ `ExchangeResponse` возвращает `packet_id`, `status` (`processed` | `duplicate`), `acked_count`, `warnings` и батч `outgoing` (`PENDING`-события outbox, упорядоченные по `id`).
   * Идемпотентность data-пакетов обеспечивается транзакционной сериализацией `pg_advisory_xact_lock(packet_id)` и сверкой `(event_type, schema_version, canonical payload_sha256)`: повтор идентичного пакета возвращает `200 duplicate` с сохраненными `warnings` без повторного запуска обработчика, а расхождение содержимого при том же `packet_id` отклоняется с `409 Conflict` (`code="packet_conflict"`). Для `ORDER_SYNC` несовпадение `base_revision` (включая гонку с клиентской отменой или подтверждением) отклоняется с `409 Conflict` (`code="revision_conflict"`) с откатом транзакции и без записи в `ExchangeInboundPacket`.

2. **Файлово-пакетный механизм обмена (Файловый шлюз `/exchange/`, резервный/отложенный контур):**
   * **Назначение:** зарезервирован для передачи тяжелых бинарных данных (заполненные файлы заказов `.xlsx`, шаблоны, медиа) и резервного транспорта при сбоях сети; реализация `integrations/file_gateway/` отложена до появления бинарного обмена (Релиз 2.0).
   * **Структура директорий:**
     * `/exchange/1c_to_web/` — входящие пакеты для сайта от 1С.
     * `/exchange/web_to_1c/` — исходящие пакеты сайта для 1С.
     * `/exchange/archive/` — успешно обработанные пакеты.
     * `/exchange/error/` — сбойные пакеты для ручного разбора администратором/менеджером.
   * **Именование и нумерация:** префиксы узлов (`1C`, `WEB`) и сквозные монотонные номера (`{SENDER}_{RECIPIENT}_{MSG_NO}`).
   * **Состав пакета:**
     * Файл-манифест `*_meta.json`: `sender`, `recipient`, `msg_no`, `received_no`, `timestamp`, `event_type`, список вложенных файлов с их контрольными суммами `sha256`.
     * Файлы полезной нагрузки: `*_payload.json` (данные) и/или `.xlsx` (файловые заявки, мастер-шаблоны).

---

## ADR-002: Транзакционная REST-шина обмена (`POST /api/v1/exchange/`), outbox и идемпотентность по `packet_id` + SHA-256

* **Контекст:** Требуется исключить Email-транспорт и обеспечить надежный двусторонний обмен с 1С поверх единых Pydantic v2 контрактов с защитой от дублирования при сетевых ретраях, без эхо-циклов и с заделом под будущий файловый шлюз для бинарных данных.
* **Решение:** Инициатором всех сеансов обмена выступает исключительно 1С; Django не выполняет исходящих push-вызовов, крон-опросов или ручных отправок в 1С, а обслуживает входящие запросы `POST /api/v1/exchange/` (Django Ninja + HTTP Basic Auth `ApiBasicAuth(required_scope="exchange:sync")` в `api/auth.py` поверх `ApiClientService`, заменившая исходную схему `ExchangeBearerAuth`). Транспортно-независимые схемы конвертов (дискриминированный union `PullRequest | ClientSyncRequest | OrderSyncRequest` с аддитивным расширением под `PRICE_SYNC`, `SUB_SYNC`, `UNSUB_EVENT`, `ORDER_CREATE`, а также `ExchangeResponse` с `extra="forbid"`) вынесены в `services/exchange/contracts.py`, транзакционный процессор — в `services/exchange/processor.py`, реестр обработчиков по `(event_type, schema_version)` — в `services/exchange/handlers.py`. Модель персистентности `db/exchange/` состоит из двух таблиц:
  1. `ExchangeOutboxEvent` (транзакционный outbox, статусы `PENDING` -> `ACKED`): прикладные сервисы пишут исходящие события в той же транзакции, что и бизнес-изменения. Любой входящий запрос от 1С может передать `ack_ids` для идемпотентного квитирования ранее прочитанных событий и получает очередной батч `PENDING`-событий в поле `outgoing` ответа. Изменения, пришедшие из 1С (`source="1c"`), не порождают эхо-событий в outbox; ручные изменения через `/admin/` (`source="admin"`) и действия пользователя — порождают.
   2. `ExchangeInboundPacket` (журнал дедупликации входящих пакетов): уникальность по `packet_id` (UUID), хранение `event_type`, `schema_version`, канонического `payload_sha256`, `warnings` и `api_client_id` (аудит учётной записи-инициатора из `request.auth`).

  Запросы `PULL` квитируют `ack_ids` и отдают `outgoing` в транзакции без записи в `ExchangeInboundPacket`. Обработка data-пакета внутри `transaction.atomic()` берет `pg_advisory_xact_lock(packet_id)` для сериализации конкурентных ретраев: при повторном `packet_id` с совпадением `(event_type, schema_version, payload_sha256)` возвращается `200` со `status="duplicate"` и сохраненными `warnings` (при этом `ack_ids` и `outgoing` отрабатывают штатно); при расхождении содержимого выбрасывается `ExchangePacketConflictError` (`409 Conflict`). Файловый шлюз `/exchange/` зарезервирован для будущей передачи тяжелых бинарных файлов (Релиз 2.0) и не усложняет REST-контур Этапа 6.
* **Контракт `ORDER_SYNC` (Этап 8.4):**
  * Атомарность на уровне одного заказа (`packet_id` = один заказ; batch-массивы заказов в одном пакете запрещены). Вся обработка data-пакета (включая `ack_ids`) остаётся в едином `transaction.atomic()`: при откате `409`/`422` 1С квитирует `ack_ids` следующим `PULL` или валидным пакетом.
  * Различение причин `409 Conflict`: `code="packet_conflict"` (повторный `packet_id` с иным SHA-256) и `code="revision_conflict"` (устаревший `base_revision` в `ORDER_SYNC`, включая случай клиентской отмены заказа; пакет не пишется в `ExchangeInboundPacket`, 1С обязана не ретраить такой пакет до вычитки актуального состояния из `outgoing`).
  * Матрица владения статусами: `SENT` — Django-mastered (обязательный outbox); `IN_PROGRESS` — двусторонний (клиент через `confirm_order` с обязательным outbox, либо `1c`/`admin` через `mark_in_progress` из `SENT`); `NEEDS_CONFIRMATION`, `READY`, `RECEIVED` — 1С-mastered (ручные переходы `source="admin"` из `/admin/` пишутся в outbox как информационный fallback, 1С не эхоит; `source="1c"` не порождает outbox); `CANCELLED` — двусторонний до `RECEIVED` (из `RECEIVED` — `422`). Перевод `IN_PROGRESS -> READY` допускается только с передачей факта и цен (`apply_facts()`); пересмотр условий `NEEDS_CONFIRMATION -> NEEDS_CONFIRMATION` и корректировка факта `READY -> READY` разрешены при совпадении `base_revision` (`revision++`). 1С применяет массив `outgoing` строго в порядке возрастания `id`.
* **Последствия:** Гарантированная идемпотентность при ретраях 1С без гонок и без отдельного RPC для `ACK_RECEIPT`; отсутствие эхо-циклов между 1С и Django; готовность к добавлению новых `event_type` и файлового транспорта поверх того же `ExchangeProcessor`.

---

## ADR-004: Персистентная очередь в PostgreSQL (`locked_until`), горизонтальное масштабирование `worker×N` и идемпотентность внешних вызовов

* **Контекст:** Требуется выполнять фоновые задачи без Celery с поддержкой горизонтального масштабирования (`--scale worker=N`) и независимого обновления воркеров, гарантировав восстановление задач после аварийного падения процесса (`SIGKILL`), совместимость контрактов в окне смешанных версий и защиту от дублей писем при ретраях.
* **Решение:** Таблица `BackgroundTask` в PostgreSQL включает поле времени аренды `locked_until` (lease timeout) и версию схемы полезной нагрузки `schema_version`. Инфраструктурный цикл опроса вынесен в `cli/worker_runner.py` (запускается из `cli/management/commands/run_worker.py`). Репозиторий `db/tasks/repositories.py` захватывает в короткой транзакции через `SELECT FOR UPDATE SKIP LOCKED` задачи в статусе `PENDING` или зависшие `PROCESSING` с истекшим `locked_until`, фильтруя выборку строго по поддерживаемым текущей версией кода `task_type` и `schema_version` (исключает захват задач нового формата старым воркером в окне rolling-обновления). Воркер обслуживает исключительно очередь `BackgroundTask`: отправку транзакционных писем через `("send_email", 1)` (с валидацией payload, отсечкой по `expires_at` и чтением `price.xlsx` из RO `/app/cache` в `EmailAttachment` на Этапе 7) и отправку уведомлений по B2C-заказам через `("send_order_email", 1)` (Этап 8.2: в `payload` передаются `order_id`, `revision`, `trigger`, `recipient_kind`; при необходимости вложения воркер рендерит `order_{id}_r{revision}.xlsx` строго в `BytesIO` без записи в `/app/cache`, проверяет актуальность настроек получателей/флагов в `SmtpSettings` и выполняет staleness-guard `order.revision == payload.revision` + соответствие ожидаемого `status`, завершая устаревшую задачу как `DONE` со skip-логом без ретрая). Поллинг `/exchange/1c_to_web/` и синхронная сборка `price.xlsx` в воркер не выносятся (`PRICE_SYNC` и обмен с 1С выполняются через REST API в `web`). Для задач с чувствительными секретами (OTP-коды, ссылки сброса пароля, флаг `_redact_on_finish: true`) при терминальных переходах (`DONE`/`FAILED`) `WorkerRunner` затирает `payload` на `{"_redacted": true}` (при `mark_retry` payload сохраняется для повтора), а `BackgroundTaskAdmin` (`backoffice/tasks.py`) маскирует такие задачи до и после завершения (сырое поле `payload` исключено из `fields`, отображается только `safe_payload`). Внешние I/O-вызовы (SMTP) выполняются строго вне транзакции БД. При штатной остановке (`SIGTERM` в пределах `stop_grace_period`) воркер прекращает захват новых задач, дорабатывает текущую операцию, фиксирует результат в БД и завершается; при аварийном `SIGKILL` задача перехватывается другим воркером после истечения `locked_until` по модели **At-least-once**. Для исключения дублей транзакционных писем на стороне почтовых серверов и клиентов заголовок `Message-ID` в `integrations/mailer/smtp_client.py` формируется детерминированно из уникального идентификатора задачи (`BackgroundTask.id`). Жизнеспособность процесса

### ADR-007: Эшелонированная защита веб-форм и декомпозиция примитивов безопасности
* **Контекст:** Защита публичных интерфейсов от спам-ботов и DoS-атак требует участия разных архитектурных слоев (веб-форм, инфраструктуры Redis, криптографии ядра и внешнего API капчи).
* **Решение:** Разделение ответственности по слоям:
  1. Проверка скрытых полей-ловушек (Honeypot) выполняется в `web/forms.py`.
  2. Скользящее окно Rate Limiting по IP и Email вынесено за интерфейс `IRateLimiter` с реализацией в `integrations/rate_limit/redis_limiter.py`.
  3. Серверная валидация токенов Yandex SmartCaptcha (`integrations/captcha/yandex.py`) и детерминированный `StubCaptchaProvider` (`integrations/captcha/stub.py`) вызываются через `ICaptchaProvider`.
  4. В `core/security.py` остаются исключительно чистые функции генерации и хеширования криптостойких токенов и OTP-кодов (`HMAC-SHA256` с доменным разделением по `user_id`/`purpose` и `SHA-256` для одноразовых ссылок).
* **Последствия:** Отсутствие инфраструктурных зависимостей (Redis, HTTP, Django Forms) внутри `core/security.py`; прозрачное тестирование каждого рубежа защиты.

