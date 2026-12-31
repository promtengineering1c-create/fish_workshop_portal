# 09. Фактическая карта файлов репозитория (`fish_workshop_portal`)

> Живое дерево файлов проекта. Концептуальные правила слоёв и границы зависимостей — в `02_project_structure.md`.

## Корень репозитория

* `manage.py` — стандартная точка входа CLI Django.
* `pyproject.toml` / `uv.lock` / `.python-version` — зависимости (`uv`), версия Python и настройки инструментов.
* `Dockerfile` — многоступенчатая сборка единого образа `web`/`worker`/`migrate-job` (`uv`, `gunicorn`, `collectstatic`).
* `Dockerfile.cert-init` — образ одноразового контейнера `cert-init` для генерации placeholder-сертификата TLS.
* `docker-compose.yml` — оркестрация `nginx`, `web`, `worker`, `postgres`, `redis` и служебных джобов (ADR-009, ADR-011).
* `.env.example` — шаблон переменных окружения.
* `.gitignore` / `.dockerignore` — исключения Git и контекста сборки Docker.
* `README.md` — вводная документация проекта.
* `project_scanner.py` / `project_builder.py` / `architecture.yaml` / `architecture_template.yaml` — локальные утилиты сканирования и генерации структуры проекта.

## Ядро и конфигурация (`config/`, `core/`)

* `config/`
  * `env.py` — каскадная загрузка `.env` + `.env.{APP_ENV}`, 11 классов `BaseSettings` и агрегатор `AppConfig` (ADR-008).
  * `settings.py` — настройки Django 5.1 строго из `AppConfig` без прямых `os.getenv`.
  * `container.py` — Composition Root (DI-фабрики `@lru_cache` сервисов, репозиториев и адаптеров).
  * `urls.py` — корневой роутинг (`web`, `/api/v1/`, `/admin/`).
  * `wsgi.py` / `asgi.py` — точки входа WSGI (`gunicorn`) и ASGI.
* `core/`
  * `models.py` — абстрактный `TimeStampedModel` (`created_at`, `updated_at`).
  * `dto.py` — неизменяемые DTO ядра (прайс, B2C-заявки, вложения и письма, контекст задач).
  * `exceptions.py` — иерархия доменных исключений (`FishWorkshopError` и наследники).
  * `interfaces.py` — протоколы/ABC (`IStorage`, `ICatalogXlsxParser`, `IXlsxRenderer`, `IOrderXlsxRenderer`, `IOrderFactXlsxParser`, `IRateLimiter`, `ICaptchaProvider`, `IMailer`, `IExchangeGateway`, `IChannelAdapter`).
  * `phones.py` — валидация и нормализация телефонов РФ в `+7XXXXXXXXXX`.
  * `http.py` — извлечение реального клиентского IP за Nginx (`get_client_ip`).
  * `security.py` — чистые криптопримитивы генерации/хеширования OTP, токенов и секретов API-клиентов (ADR-007).

## Слой данных (`db/`)

* `db/users/` — `apps.py`, `models.py` (кастомный `User`, `UserActionToken`), `repositories.py`, `migrations/` (`0001`–`0005`).
* `db/catalog/` — `apps.py`, `models.py` (плоский `Product`), `repositories.py`, `migrations/` (`0001`).
* `db/orders/` — `apps.py`, `models.py` (`Order`, `OrderItem` с `revision` и `line_id`), `repositories.py`, `migrations/` (`0001`–`0002`).
* `db/exchange/` — `apps.py`, `models.py` (`ExchangeInboundPacket`, `ExchangeOutboxEvent`), `repositories.py`, `migrations/` (`0001`).
* `db/apiclient/` — `apps.py`, `models.py` (`ApiClient`, `ApiScope`), `repositories.py`, `migrations/`.
* `db/tasks/` — `apps.py`, `models.py` (`BackgroundTask`), `repositories.py` (`SKIP LOCKED`, `locked_until`), `README.md`, `migrations/` (`0001`).

## Прикладные сервисы (`services/`)

* `account_service.py` — регистрация, OTP, аутентификация, сброс пароля, запрос и модерация допуска к B2C-заявкам (ADR-003).
* `catalog_service.py` — валидация и транзакционная замена каталога `.xlsx` / `PRICE_SYNC`, сборка среза витрины (ADR-001).
* `xlsx_generator.py` — сборка `PriceDocument`, публикация `price.xlsx` в `IStorage`, регламентный `rebuild_from_db()`.
* `price_delivery_service.py` — выдача прайса и постановка задач разовой отправки на Email (лимиты, капча, Honeypot).
* `order_service.py` — жизненный цикл B2C-заявок, черновики `DRAFT`, `apply_facts()`, round-trip `.xlsx`, контроль `revision`.
* `subscription_service.py` — 3-шаговая подписка (`JSONField`-анкета, согласие 152-ФЗ/ФЗ-38, `SUB_SYNC`/`UNSUB_EVENT`).
* `apiclient_service.py` — аутентификация сервисных API-клиентов по HTTP Basic Auth, anti-enumeration, `scopes`, троттлинг `last_used_at` и управление секретами.
* `exchange/`
  * `contracts.py` — Pydantic v2 контракты обмена 1С <-> Django (ADR-002).
  * `processor.py` — транзакционный процессор `PULL`, `pg_advisory_xact_lock`, SHA-256 дедупликация, `ack_ids` и outbox.
  * `handlers.py` — реестр обработчиков входящих пакетов по `(event_type, schema_version)`.

## Интеграции и адаптеры (`integrations/`)

* `storage/local_fs.py` — `LocalFileSystemStorage` (атомарная запись, `fsync`, защита от Path Traversal).
* `xlsx/`
  * `openpyxl_parser.py` — потоковый парсер каталога `.xlsx` (`read_only=True`, защита XXE/ZIP-bomb).
  * `openpyxl_renderer.py` — рендерер розничного `price.xlsx` по `price_master_template.xlsx`.
  * `openpyxl_order_renderer.py` — рендерер round-trip бланка B2C-заказа по `order_template.xlsx` (защита от Formula Injection).
  * `openpyxl_order_parser.py` — потоковый парсер обратной загрузки факта/цен по скрытым техническим осям.
* `mailer/smtp_client.py` — SMTP-клиент на stdlib `smtplib` с детерминированным `Message-ID` из `BackgroundTask.id` (ADR-004).
* `rate_limit/`
  * `redis_limiter.py` — скользящее окно Rate Limiting (Redis ZSET + Lua, ADR-007).
  * `redis_login_lockout.py` — временная блокировка входа после серии неверных паролей (Redis + Lua, fail-open).
* `captcha/`
  * `yandex.py` — серверная валидация Yandex SmartCaptcha (`httpx.Client`).
  * `stub.py` — детерминированная заглушка `ICaptchaProvider` для dev/тестов.
* `file_gateway/`
  * `gateway.py` / `schemas.py` — реализация `IExchangeGateway` и схемы манифеста `*_meta.json` (задел под бинарный обмен).

## Входные интерфейсы (`web/`, `api/`, `backoffice/`, `cli/`)

* `api/`
  * `routers.py` — конфигурация `NinjaAPI`, обработчики ошибок `401`/`403`/`409`/`422` и роутеры.
  * `auth.py` — HTTP Basic Auth `ApiBasicAuth` с проверкой `scopes` и передачей IP в аудит.
  * `exchange.py` — эндпоинт `POST /api/v1/exchange/` (scope `exchange:sync`).
* `backoffice/` *(изолированный слой Django Admin, ADR-013)*
  * `site.py` / `registry.py` — явный `WorkshopAdminSite` с DI-фабриками и регистрация моделей без `autodiscover`.
  * `users.py` — `UserAdmin` (без `username`, модерация `order_access_status` через `AccountService`).
  * `apiclient.py` — `ApiClientAdmin` (выбор `scopes`, перевыпуск секрета через `ApiClientService`, одноразовый показ с `Cache-Control: no-store`, запрет удаления).
  * `catalog.py` — read-only `Product` + маршрут `import-xlsx/`.
  * `orders.py` — read-only `Order`/`OrderItem` + кастомные маршруты `mark_in_progress`, `set_facts`, `upload_facts`, `set_delivery`, `download-xlsx`, `mark_received`, `cancel`.
  * `exchange.py` / `tasks.py` — read-only диагностика шины обмена и очереди `BackgroundTask` (с маскированием `payload`).
  * `templates/admin/apiclient/apiclient/` — `change_form.html`, `secret_once.html`.
  * `templates/admin/catalog/product/` — `change_list.html`, `import_xlsx.html`.
  * `templates/admin/orders/order/` — `change_form.html`, `set_facts.html`, `upload_facts.html`.
* `web/`
  * `apps.py` / `urls.py` / `http.py` (извлечение реального IP за Nginx по ADR-012) / `forms.py` (формы + Honeypot/Captcha).
  * `views.py` — витрина, `/price/download/`, `/healthz/`.
  * `views_auth.py` — регистрация, вход/выход, OTP-верификация, сброс пароля через session-PRG.
  * `views_account.py` — личный кабинет и запрос допуска к B2C-заявкам.
  * `views_orders.py` — список, черновики `DRAFT`, оформление, подтверждение, отмена и скачивание заказа.
  * `static/css/main.css`, `static/js/order_draft.js`, `static/js/vendor/{htmx.min.js, alpine.min.js}`.
  * `templates/` — `base.html`, `web/index.html`, `web/account/dashboard.html`, `web/auth/{login, register, verify_email, password_reset_request, password_reset_confirm, onboarding_wizard, unsubscribe}.html`, `web/orders/{list, detail}.html`, `web/partials/{price_table, email_price_form, onboarding_step}.html`.
* `cli/`
  * `apps.py` / `handlers.py` (реестр `(task_type, schema_version)`) / `worker_runner.py` (цикл воркера, backoff, heartbeat, `SIGTERM`).
  * `preflight_migrate.py` — L3-диагностика кредов БД перед миграциями (ADR-011).
  * `management/commands/` — `run_worker.py`, `rebuild_price_xlsx.py`, `purge_unverified_users.py` (крон-очистка просроченных неподтверждённых аккаунтов).

## Инфраструктура, скрипты, ресурсы и документация

* `nginx/nginx.conf` — reverse proxy (TLS, fail-closed SNI, `upstream resolve`, Basic Auth на `/admin/`, раздача `/static/`).
* `certbot/cli.ini` — конфигурация Certbot для Let's Encrypt HTTP-01.
* `scripts/`
  * `cc.sh` — единственный санкционированный wrapper над `docker compose` (preflight, `render_check.py`, `reload-nginx`, ADR-011).
  * `render_check.py` — L2-проверка совпадения `POSTGRES_*` и `DB_*` в рендере compose (ADR-011).
  * `deploy.sh` / `rollback.sh` — деплой (`start-first`, миграции, LE-сертификат, smoke-test) и независимый откат `web`/`worker`.
  * `backup_db.sh` — ежесуточный `pg_dump -Fc` на хосте с ротацией.
  * `cert_init.sh` / `certbot_deploy_hook.sh` — инициализация placeholder TLS и атомарная публикация сертификата LE.
  * `build_price_template.py` / `build_order_template.py` — генераторы build-time шаблонов `.xlsx`.
  * `update_vendor_js.sh` / `vendor_manifest.txt` — обновление и фиксация версий вендорного JS (`htmx`, `alpine`).
* `assets/templates_xlsx/` — `price_master_template.xlsx`, `order_template.xlsx`, `.gitkeep`.
* `exchange/` — директории файлового шлюза (`1c_to_web/`, `web_to_1c/`, `archive/`, `error/`).
* `docs/` — `ADR.md`, `RUNBOOK_DB_CREDS.md`, `migration/{migration.md, migration.example.md, migration.config.yaml, migration.config.example.yaml}`.

## Тесты (`tests/`)

* `conftest.py` — общие фикстуры (`StubCaptchaProvider`, временный `IStorage`, сброс кэша DI-контейнера).
* Корневые модули (Этапы 1–5 и инфра): `test_env.py`, `test_storage.py`, `test_views.py`, `test_static.py`, `test_xlsx_renderer.py`, `test_xlsx_generator.py`, `test_tasks_repository.py`, `test_worker_runner.py`, `test_integrations_security_mailer.py`, `test_exchange.py`, `test_render_check.py`.
* `unit/`: `test_security.py`, `test_phones.py`, `test_email_handler_and_redaction.py`, `test_order_email_handler.py`, `test_order_xlsx_renderer.py`, `test_order_xlsx_parser.py`.
* `integration/`: `test_architecture_boundaries.py`, `test_account_service.py`, `test_web_auth_and_account.py`, `test_exchange_api.py`, `test_orders.py`, `test_order_xlsx_roundtrip.py`, `test_order_email_notifications.py`.
