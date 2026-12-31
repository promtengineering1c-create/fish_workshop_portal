# 1. Создаем файл и вставляем код
cat << 'EOF' > check_me.sh 
[Код]
EOF

# 2. Проверяем синтаксис
bash -n check_me.sh

# 3. Удаляем временный файл
rm check_me.sh


# GitHub

sudo apt update
sudo apt install git -y
sudo apt install gh -y

git config --global user.name ""
git config --global user.email ""

curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg | sudo dd of=/usr/share/keyrings/githubcli-archive-keyring.gpg
echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" | sudo tee /etc/apt/sources.list.d/github-cli.list > /dev/null

sudo apt install gh -y

gh auth login

gh repo create <depository_name> --public --source=. --remote=origin --push

# Создание сетевой папки 
sudo apt update && sudo apt install samba -y
sudo mkdir -p /srv/samba/share
sudo chmod -R 0777 /srv/samba/share
Конфигурация (/etc/samba/smb.conf):
Добавить в конец файла: sudo nano /etc/samba/smb.conf
ls -la /srv/samba/share  
```` code
[share]
   path = /srv/samba/share
   browsable = yes
   writable = yes
   read only = no
   guest ok = yes
   create mask = 0777
   directory mask = 0777
   change notify = yes
   stat cache = no
````
sudo systemctl restart smbd

sudo systemctl enable smbd добавить в автозагрузку

# Установка uv
which uv или uv --version
curl -LsSf https://astral.sh/uv/install.sh | sh

files: 
pyproject.toml: 
```` code
[project]
name = "name"
version = "0.1.0"
description = ""
readme = "README.md"
requires-python = ">=3.12"
dependencies = [
    "pyyaml>=6.0.0,<7.0.0",
]
````
.python-version:
```` code
3.12
````
uv sync

source .venv/bin/activate

uv add "django~=5.2" "pydantic-settings~=2.16" "whitenoise~=6.12"

uv add "psycopg[binary]~=3.3"

uv add --dev pytest pytest-django pytest-cov ruff




python manage.py runserver 0.0.0.0:8000

ln -sf .env.development .env семилинк?

docker compose up --build
docker compose down

# первый запуск

Проверка установки
docker --version && docker compose version && ls -la && ls -la scripts/ nginx/ 2>/dev/null

docker volume inspect pgdata >/dev/null 2>&1 && echo "pgdata: OK" || echo "pgdata: MISSING"
если MISSING
    docker volume create pgdata

# Для первого локального запуска использована тестовая пара admin:admin и прямое перенаправление >
python3 -c 'import crypt; print("admin:" + crypt.crypt("admin", crypt.mksalt(crypt.METHOD_SHA512)))' > data/nginx-dynamic/.htpasswd


# ПРОВЕРКИ
python3 -m py_compile config/settings.py && echo "syntax: OK"
/scripts/cc.sh config --quiet && echo "cc.sh config: OK"

chmod +x scripts/deploy.sh
bash -n scripts/deploy.sh && echo "syntax OK"      # синтаксис sh
shellcheck -x scripts/*.sh  

## подозрительные пробелы (удаилил лишний +)
.venv/bin/python -m compileall -q tests
git diff | grep -nE '^\+.*[a-zA-Z0-9_"'\''\)]  [a-zA-Z0-9_"'\''\(]'

APP_ENV=development .venv/bin/python manage.py showmigrations <app_label>

при внесении изменений в модель
ls -la db/users/migrations/

## Поиск по вложению
grep -rnI --exclude-dir={.git,.venv,__pycache__} "ExchangeBearerAuth"

## Исправление ошибок с помощью ruff

ruff check //--fix // --select // --ignore // --extend-select // --extend-select //core/security.py
ruff format //core/security.py

# ЗАПУСК

# Проверка запуска 
docker ps --format "table {{.Names}}\t{{.Status}}\t{{.RunningFor}}"
docker ps --format "table {{.Names}}\t{{.Image}}\t{{.Status}}"

docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' fish_workshop_portal-web-15 | grep '^APP_ENV=0.1.17'


# Генерация миграций (users, catalog или без указания имени — для всех apps)
export APP_ENV=development
DB_HOST=127.0.0.1 .venv/bin/python manage.py makemigrations
ls -la db/*/migrations/

# Первый запуск (чистый стенд)Предполагается, что внешний том pgdata и обязательные bind-файлы для preflight cc.sh (nginx/nginx.conf, data/nginx-dynamic/.htpasswd, certbot/cli.ini, scripts/certbot_deploy_hook.sh) уже созданы на хосте.   

# Получить хэши (и заодно перекрёстно сверить оба CDN — unpkg и jsdelivr раздают идентичный артефакт из npm, хэши обязаны совпасть):

curl -fsSL "https://unpkg.com/htmx.org@2.0.3/dist/htmx.min.js" | sha256sum
curl -fsSL "https://cdn.jsdelivr.net/npm/htmx.org@2.0.3/dist/htmx.min.js" | sha256sum

curl -fsSL "https://cdn.jsdelivr.net/npm/alpinejs@3.14.3/dist/cdn.min.js" | sha256sum
curl -fsSL "https://unpkg.com/alpinejs@3.14.3/dist/cdn.min.js" | sha256sum

# Вписать 64-символьные хэши в scripts/vendor_manifest.txt.

# Скачать файлы в web/static/js/vendor/ с проверкой:
chmod +x scripts/update_vendor_js.sh
./scripts/update_vendor_js.sh

# Не работают Прогнать локально pytest tests/test_static.py.
## Только новый тест статики
uv run pytest tests/test_static.py

## Весь набор тестов
uv run pytest

## Только тесты без БД (манифест + проверка шаблонов, если PostgreSQL не запущен)
uv run pytest tests/test_static.py -m "not django_db"

# Тесты

## 1. Поднять только БД и Redis с loopback-портами (глобальные -f строго ДО субкоманды)
./scripts/cc.sh -f docker-compose.yml -f docker-compose.dev.yml up -d postgres redis

## 2. Генерация и применение миграций на хосте (без RuntimeWarning и без пересборки образа)
./scripts/dev_host.sh manage.py makemigrations
./scripts/dev_host.sh manage.py migrate

## 3. Прогон pytest (в т.ч. @pytest.mark.django_db и тесты RedisRateLimiter)
./scripts/dev_host.sh -m pytest // tests/test_env.py tests/unit/test_security.py tests/integration/test_architecture_boundaries.py tests/integration/test_exchange_api.py tests/test_apiclient.py

./scripts/dev_host.sh -m pytest --reuse-db   # ускоренный повторный прогон

## 4. Закрыть порты
./scripts/cc.sh up -d postgres redis
ss -tlnp | grep -E ":(15432|16379)\b" || echo "Closed"

# Проверерка попал ли новый код в контейнер
./scripts/cc.sh exec web python -c 'import inspect, config.env; print("before _validate_plain_email" in inspect.getsource(config.env.SmtpSettings.parse_orders_notify_emails))'
# Вывод логов
import logging
logger = logging.getLogger(__name__)
logger.warning("before _validate_plain_email: raw=%r", raw)
./scripts/cc.sh logs --tail=100 web worker migrate-job



export APP_ENV=development
## 1. Сборка единого образа (web / migrate-job / static-publish-job)
./scripts/cc.sh build
## 2. Запуск БД и Redis с ожиданием healthcheck
./scripts/cc.sh up -d --wait postgres redis
## 3. Одноразовые задачи: миграции, публикация статики в static_volume, TLS-заглушка
./scripts/cc.sh run --rm migrate-job
./scripts/cc.sh run --rm static-publish-job
./scripts/cc.sh run --rm cert-init
## 4. Запуск web и nginx с ожиданием healthcheck
./scripts/cc.sh up -d --wait web nginx
## 5. Проверка состояния стека
./scripts/cc.sh ps -a

#? 1. Проверка системного резолвинга и доступности витрины по имени домена
getent hosts uralsfish.ru
curl -Iks https://uralsfish.ru/ | head -n 1

#? 2. Создание суперпользователя для входа в https://uralsfish.ru/admin/
cd ~/ai-system/fish_workshop_portal && \
APP_ENV=development ./scripts/cc.sh exec web python manage.py createsuperuser

./scripts/cc.sh exec web python manage.py changepassword admin@example.com

## Список администраторов Django
./scripts/cc.sh exec web python manage.py shell -c \
  "from django.contrib.auth import get_user_model; U = get_user_model(); print(list(U.objects.filter(is_staff=True).values_list('email', 'is_superuser', 'is_active')))"

# Запуск после обновлений (повседневный цикл)
## А. Стандартный цикл (правился Python-код, модели, шаблоны или статика)
postgres, redis и cert-init повторно трогать не нужно.

export APP_ENV=development
### 1. Сборка общего образа (web/worker/migrate-job/static-publish-job)
./scripts/cc.sh build web && \
### 2. Миграции БД (появятся таблицы db.exchange и поля/UserActionToken в db.users)
./scripts/cc.sh run --rm migrate-job && \
### 3. Публикация статики (на Этапе 6 добавлялись шаблоны/ассеты)
./scripts/cc.sh run --rm static-publish-job && \
### 4. Перезапуск web И worker на новом образе
./scripts/cc.sh up -d --no-deps --wait web worker && \
### 5. Проверка статуса
./scripts/cc.sh ps -a

# Б. Если правился nginx/nginx.conf
Простого reload недостаточно: файл смонтирован как одиночный bind, при атомарном сохранении редактором меняется inode, и контейнер продолжит читать старый файл.

export APP_ENV=development
# 1. Проверка синтаксиса конфига до рестарта
./scripts/cc.sh run --rm --no-deps nginx nginx -t
# 2/ Принудительное пересоздание для перемонтирования файла
./scripts/cc.sh up -d --no-deps --force-recreate nginx

# В. Если правились .env / .env.development (без правки кода)

export APP_ENV=development
./scripts/cc.sh up -d --wait --force-recreate web

# Быстрая проверка после запускаИз-за ssl_reject_handshake on на default_server (ADR-012) прямые запросы по IP рвутся — проверка идёт строго со SNI, а -k нужен для self-signed заглушки от cert-init в development.   Bash# Логи при сбое старта или миграций
./scripts/cc.sh logs --tail=100 web
./scripts/cc.sh logs --tail=100 migrate-job

# Smoke-тест через Nginx (подставить свой CANONICAL_HOST, например uralsfish.ru)
curl -kI --resolve "uralsfish.ru:443:127.0.0.1" https://uralsfish.ru/
curl -kI --resolve "uralsfish.ru:443:127.0.0.1" https://uralsfish.ru/admin/      # ожидается 401
curl -kI --resolve "uralsfish.ru:443:127.0.0.1" https://uralsfish.ru/healthz/    # ожидается 404

---

# Просто запуск
./scripts/cc.sh up -d --wait postgres redis
./scripts/cc.sh run --rm migrate-job
./scripts/cc.sh up -d --wait web nginx

или ./scripts/cc.sh up -d --wait

./scripts/cc.sh stop

# Deploy mode:ininitial

# 1. Удаляем тег локально
git tag -d 0.1.0

# 2. Переходим на нужный коммит (где код рабочий)
git checkout main  # или нужный коммит

# 3. Создаем тег заново
git tag 0.1.0

# 4. Удаляем старый тег на сервере (в origin)
git push origin :refs/tags/0.1.0

# 5. Пушим новый тег на сервер
git push origin 0.1.0

или 

## Установка/свиг тега (релиза)
git tag -f 0.2.0
git push origin 0.2.0 -f

git fetch
git log origin/main --oneline --decorate -10

## Удаление файла из git
git rm --cached brief.md

## Восстановление файла с git
git diff .gitignore
git restore --staged --worktree .gitignore

cd /srv/apps/fish_workshop_portal
git fetch --prune --tags --force origin
git checkout -q --detach "refs/tags/0.1.0^{commit}"
chmod +x scripts/*.sh

На **исходном сервере (`kali`)** вывести существующий публичный ключ (или создать новый, если `~/.ssh/*.pub` отсутствует):
ls -la ~/.ssh/*.pub 2>/dev/null || ssh-keygen -t ed25519 -N "" -f ~/.ssh/id_ed25519
     cat ~/.ssh/id_ed25519.pub

На **целевом сервере (`uralsfish.ru`)** в вашей текущей сессии с машины оператора добавить скопированную строку `ssh-ed25519 ...` в `/home/uralsfish/.ssh/authorized_keys` с обязательными правами `700` на `~/.ssh` и `600` на `authorized_keys`:
mkdir -p ~/.ssh && chmod 700 ~/.ssh
        printf '%s\n' 'ВСТАВЬТЕ_СЮДА_СТРОКУ_ИЗ_id_ed25519.pub' >> ~/.ssh/authorized_keys
        chmod 600 ~/.ssh/authorized_keys

sudo apt-get update && sudo apt-get install -y apache2-utils
command -v htpasswd  

3.0 → 3.1 → 3.2: проверка конфликтов, бэкап конфигов с фиксацией PREV_IMAGE_TAG=0.1.1, онлайн-дамп БД.

4.1 → 4.2 (Вариант А): проверка чистоты .git, checkout тега 0.1.2.
4.3.1.Б → 4.3.2: сверка .env* с обновлённым .env.example, валидация Compose.
4.4 (Вариант Б): сборка fish-workshop:0.1.2.

6.1: запуск deploy.sh с APP_IMAGE_TAG=0.1.2 и MIGRATION_MODE=update (выполнит AppConfig-чек, start-first замену web 0.1.1 → 0.1.2, --force-recreate nginx, wait_healthy nginx).

7.1 → 7.2 → 7.3 с APP_IMAGE_TAG="0.1.2" и MIGRATION_MODE="update" — проверка контейнеров, периметра Nginx/TLS и фиксация тега 
7.4 с APP_IMAGE_TAG="0.1.2", MIGRATION_MODE="update", APP_ENV="production" — прогонит исправленный scripts/update_cf_ips.sh под root (без SIGPIPE), создаст управляемый блок в пользовательском crontab с тегом 0.1.2 и установит /etc/cron.d/fish-workshop-cf-ips

APP_ENV=production APP_IMAGE_TAG=0.1.3 ./scripts/cc.sh exec web python manage.py createsuperuser
./scripts/cc.sh exec web python manage.py changepassword <user_email>
python3 -c 'import secrets, string; alphabet = string.ascii_letters + string.digits; print("".join(secrets.choice(alphabet) for _ in range(12)))'

# Настройка ipset
sudo ipset add cf_ips_v4 95.82.244.64/32
sudo ipset test cf_ips_v4 95.82.244.64

https://yandex.ru/maps/?um=constructor%3A4fe4f2dbd7c0f3899be23d3db94bd4b4aa635058bc5ad8e2c3334df3440a8f28&source=constructorLink