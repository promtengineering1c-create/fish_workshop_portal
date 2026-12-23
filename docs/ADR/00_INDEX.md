# Архитектура: Цех рыбопереработки (`uralsfish.ru`) — навигатор

**Правило работы в чате:** этот документ — карта архитектуры. Если для ответа не хватает деталей из файлов ниже, сначала назови 1–2 нужных файла из таблицы и дождись, пока пользователь их прикрепит. Файлы из `archive/` в активную работу не брать.

## Карта документов

| Файл | Содержимое | Ключевые темы и сущности |
|---|---|---|
| `01_overview_and_domain.md` | Цели, домен, границы систем | 152-ФЗ, ФЗ-38, роли 1С / «Толстый Django» / MAX, стек, общие контуры |
| `02_project_structure.md` | Концептуальная структура слоёв | Ответственность и правила слоёв `config/`, `core/`, `db/`, `backoffice/`, `integrations/`, `services/`, `api/`, `web/`, `cli/`, `nginx/`, `scripts/` |
| `03_adr_domain_and_app.md` | ADR прикладного слоя (`001, 003, 005, 006, 013`) | `Product`, `price.xlsx`, `openpyxl`/XXE, `User`/OTP/подписка, MAX, разделение прайса/B2C/B2B, `order_template.xlsx`, `backoffice/` |
| `04_exchange_and_worker.md` | Протоколы 1С (`2.3`) + ADR (`002, 004, 007`) | `POST /api/v1/exchange/`, `ExchangeOutboxEvent`, `packet_id`+SHA-256, `ORDER_SYNC`, `/exchange/`, `BackgroundTask`, `worker×N`, SMTP, `IRateLimiter`, SmartCaptcha |
| `05_infra_and_deploy.md` | ADR инфраструктуры (`008, 009, 011, 012`) | `pydantic-settings` (11 классов), `STORAGES`, Docker Compose, `upstream resolve`, `migrate-job`, `cc.sh`, `DB_*`, Nginx, DNS-only, Let's Encrypt, fail-closed SNI, `.htpasswd` |
| `06_roadmap_1_0_core.md` | План Релиза 1.0: Этапы 1–7 | Каркас, каталог, витрина, генерация `price.xlsx`, воркер, регистрация/OTP, `CLIENT_SYNC`, отправка прайса на Email |
| `07_roadmap_1_0_orders.md` | План Релиза 1.0: Этапы 8–9 | B2C-заявки (`8.1` цикл, `8.2` Email/XLSX, `8.3` загрузка факта в `/admin/`, `8.4` `ORDER_SYNC`), HTMX + Alpine на витрине |
| `08_roadmap_future.md` | План Релизов 1.1, 1.2, 2.0 (Этапы 10–14) | 3-шаговая подписка (`SUB_SYNC`/`UNSUB_EVENT`), `PRICE_SYNC`, MAX Mini App, B2B-портал и `ORDER_CREATE` |
| `09_repo_tree.md` | Фактическая карта файлов репозитория | Конкретные пути модулей, шаблонов, скриптов, миграций и тестов `fish_workshop_portal` |
| `archive/adr-010-superseded-cf-proxy.md` | Архив (`ADR-010`, отменён `ADR-012`) | Старая схема Cloudflare proxy (`CF-Connecting-IP`, `ipset`) — **не использовать** |

## Шпаргалка: что прикрепить к чату под задачу

* **Новая фича / сервис / модель / рефакторинг кода:** `09_repo_tree.md` + `03_adr_domain_and_app.md` *(добавить `02_project_structure.md`, если важны границы слоёв и DI)*
* **Написание тестов или поиск нужного модуля/шаблона/скрипта:** `09_repo_tree.md`
* **Работа с каталогом, `price.xlsx` или `/admin/`:** `03_adr_domain_and_app.md` + `06_roadmap_1_0_core.md`
* **B2C-заявки (8.1–8.4), round-trip `.xlsx` или уведомления по заказам:** `07_roadmap_1_0_orders.md` + `03_adr_domain_and_app.md` *(для `8.4` добавить `04_exchange_and_worker.md`)*
* **Обмен с 1С, воркер, Email, капча или rate limit:** `04_exchange_and_worker.md` + `09_repo_tree.md`
* **Docker, Nginx, TLS, `.env`, деплой, `cc.sh`, миграции:** `05_infra_and_deploy.md` + `09_repo_tree.md`
* **Обсуждение продукта, границ с 1С или будущих релизов:** `01_overview_and_domain.md` + `08_roadmap_future.md`
