# Развёртывание и обновление приложения на Ubuntu (DJANGO + DOCKER COMPOSE + NGINX + POSTGRESQL)

## 1. Назначение, границы и правила выполнения

Инструкция описывает первичное развёртывание приложения на чистом целевом сервере (`initial`), выкатку новых релизов (`update`), подготовку отката и проверку готовности до переключения трафика.

В процедуру входят:
- проверка готовности исходного и целевого серверов;
- доставка и сборка заранее зафиксированной версии кода и Docker-образов;
- подготовка точки отката и условий отмены (при `update`);
- доставка файлов окружения и секретов, а также выбранных файловых хранилищ и Docker-томов;
- подготовка проектных каталогов, томов и прав доступа;
- инициализация или миграция БД (Expand/Contract) и проверка готовности приложения.

Вне процедуры:
- разработка, изменение кода и создание коммитов;
- установка и первоначальная настройка ОС, Docker, Compose, пользователей, межсетевого экрана хоста и DNS;
- определение состава и значений переменных файлов окружения и секретов;
- перенос (перелив) данных БД между серверами;
- переключение трафика и выполнение отката после переключения.

### Входные данные

`migration.config.yaml` в этой директории — единственный источник проектных параметров. Он должен быть заполнен до начала выполнения инструкции. Правила заполнения, определения полей и допустимые значения находятся внутри YAML.

YAML содержит входные параметры и заранее выбранные варианты действий. Результаты выполнения — время операций, фактические контрольные суммы, теги образов и статусы проверок — фиксируются в отдельном журнале миграции, а не в YAML.

Секреты в YAML не записываются. Для файлов окружения и секретов указываются только исходный и целевой пути; их содержимое не выводится в команды или журнал.

### Режимы работы (`migration.mode`)

- **`initial`** — первичное развёртывание на чистом сервере: шаги подготовки отката (3.x) пропускаются, создаётся пустой внешний том `pgdata`, доставляются код, конфигурация и образы, инициализируется БД и входной периметр.
- **`update`** — выкатка релиза без простоя: фиксируется предыдущий `APP_IMAGE_TAG`, при необходимости снимается страховочный онлайн-дамп БД и копия конфигов, применяются обратно совместимые миграции (Expand/Contract), выполняется параллельный запуск новой версии `web` (`start-first`) с сохранением `pgdata`.

### Правила выполнения

- Каждая развилка ссылается на определяющий её ключ: например, `migration.config.yaml: code_delivery.method`.
- Каждый переносимый объект имеет стабильный `id`. Ссылка на файловый объект: `migration.config.yaml: storage.items[id=application_cache]`.
- Проектные параметры не задаются повторно в тексте инструкции или командах: значения берутся из YAML.
- YAML сам ничего не выполняет. Способ передачи его значений в команды указывается явно перед первым использованием.
- Для каждого действия указывается место выполнения: исходный сервер, целевой сервер или машина оператора.
- Для каждого шага определяются ожидаемый результат, способ проверки и условие остановки.
- При отсутствии необходимого значения или несоответствии предусловий выполнение останавливается. Исполнитель указывает конкретный ключ YAML или неуспешную проверку, не подставляя предположения.
- Заполненный YAML сам по себе не разрешает удаление или перезапись данных: такие действия допускаются только на предусмотренном инструкцией шаге.

### Журнал оператора

- Ручные записи о ходе миграции, не привязанные к автоматическим шагам, ведутся в файле `migration-operator.log` на машине оператора.
- Файл создаётся до шага 2.1, ведётся сквозным образом до завершения миграции или отката, на исходный и целевой серверы не передаётся и артефактом отката не является.
- Формат строки: `<Шаг>\<Время>\<Сервер>\<Запись>`.
- Журнал оператора не заменяет `journal.path` на целевом сервере и не дублирует его.

## 2. Проверка готовности

### 2.1. Подключение к исходному серверу

**Место выполнения:** машина оператора, Bash.

Подключение к исходному серверу по параметрам `migration.config:source.ssh.*`.

```bash
SOURCE_SSH_PORT=22
SOURCE_SSH_USER=kali
SOURCE_SSH_HOST=192.168.22.136

ssh -p "$SOURCE_SSH_PORT" "$SOURCE_SSH_USER"@"$SOURCE_SSH_HOST"
```

**Ожидаемый результат:** открыта сессия на исходном сервере.

### 2.2. Подтверждение исходного сервера

**Место выполнения:** исходный сервер, Bash.

Вывод имени хоста и пользователя сессии.

```bash
HOST_NAME="$(hostname)"
USER_SESSION="$(id -un)"

STEP=2.2; 
DATE_UTC="$(date -u +%FT%T)"
NOTE='подтверждён исходный сервер'; 
OUTPUT="$HOST_NAME; $USER_SESSION"

printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
```

**Ожидаемый результат:** получен фактический вывод имени хоста; вывод `id -un` соответствует `source.ssh.user`.

### 2.3. Подключение к целевому серверу

**Место выполнения:** машина оператора, новый Bash-терминал.

Подключение к целевому серверу по параметрам `migration.config:target.ssh.*`.

```bash
TARGET_SSH_PORT=22
TARGET_SSH_USER=uralsfish
TARGET_SSH_HOST=uralsfish.ru

ssh -p "$TARGET_SSH_PORT" "$TARGET_SSH_USER"@"$TARGET_SSH_HOST"
```

**Ожидаемый результат:** открыта сессия на целевом сервере.

### 2.4. Подтверждение целевого сервера

**Место выполнения:** целевой сервер, Bash.

Вывод имени хоста и пользователя сессии.

```bash
HOST_NAME="$(hostname)"
USER_SESSION="$(id -un)"

STEP=2.4; 
DATE_UTC="$(date -u +%FT%T)"
NOTE='подтверждён целевой сервер'; 
OUTPUT="$HOST_NAME; $USER_SESSION"

printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
```

**Ожидаемый результат:** получен фактический вывод имени хоста; вывод `id -un` соответствует `target.ssh.user`.

### 2.4.1. Проверка неинтерактивного доступа `sudo -n` на целевом сервере

**Место выполнения:** целевой сервер, Bash.

```bash
(
set -euo pipefail

if [[ "${EUID}" -eq 0 ]]; then
    SUDO_MODE="root"
else
    command -v sudo >/dev/null 2>&1 || { echo "STOP: утилита sudo не найдена для пользователя $(id -un)" >&2; exit 1; }
    sudo -n true >/dev/null 2>&1 || { echo "STOP: не настроен NOPASSWD sudo для пользователя $(id -un); настройте правило в /etc/sudoers.d/ и повторите шаг" >&2; exit 1; }
    SUDO_MODE="nopasswd"
fi

STEP=2.4.1
DATE_UTC="$(date -u +%FT%T)"
NOTE="Неинтерактивный доступ sudo на целевом сервере подтверждён"
OUTPUT="user=$(id -un); sudo=${SUDO_MODE}"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

**Ожидаемый результат:** Пользователь работает от `root` либо имеет рабочий неинтерактивный `sudo -n` (`NOPASSWD`) для выполнения привилегированных проверок и операций без запроса пароля.

**Условия остановки:** Отсутствует утилита `sudo` либо `sudo -n true` завершается с ошибкой (требуется ввод пароля или отсутствует право `sudo`).

### 2.5. Проверка директории исходного проекта

**Место выполнения:** исходный сервер, Bash.

```bash
SOURCE_PROJECT_DIR=/home/kali/projects/fish_workshop_portal

cd "$SOURCE_PROJECT_DIR" && \
ls -la docker-compose.yml

STEP=2.5; 
DATE_UTC="$(date -u +%FT%T)"
NOTE="docker-compose.yml существует на исходном сервере" 
OUTPUT=""

printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
```

**Ожидаемый результат:** Выведены атрибуты файла `docker-compose.yml`. Директория существует и содержит конфигурацию проекта.

### 2.6. Проверка ПО, инструментария и прав целевого сервера

**Место выполнения:** целевой сервер, Bash.

```bash
(
set -euo pipefail

TARGET_DIR="/srv/apps/fish_workshop_portal"
MIGRATION_MODE="initial"
APP_ENV="production"
CODE_DELIVERY_METHOD="remote_git"
BACKUP_REMOTE_TYPE="yandex"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    MIGRATION_MODE "$MIGRATION_MODE" \
    APP_ENV "$APP_ENV" \
    CODE_DELIVERY_METHOD "$CODE_DELIVERY_METHOD" \
    BACKUP_REMOTE_TYPE "$BACKUP_REMOTE_TYPE"

[[ "$TARGET_DIR" == /* ]] \
    || { echo "STOP: TARGET_DIR должна быть абсолютным путём: '$TARGET_DIR'" >&2; exit 26; }

case "$MIGRATION_MODE" in
    initial|update) ;;
    *) echo "STOP: MIGRATION_MODE='$MIGRATION_MODE', ожидается 'initial' или 'update'" >&2; exit 25 ;;
esac

case "$CODE_DELIVERY_METHOD" in
    remote_git|local_git|no_git) ;;
    *) echo "STOP: CODE_DELIVERY_METHOD='$CODE_DELIVERY_METHOD', ожидается 'remote_git', 'local_git' или 'no_git'" >&2; exit 25 ;;
esac

case "$BACKUP_REMOTE_TYPE" in
    none|yandex) ;;
    *) echo "STOP: BACKUP_REMOTE_TYPE='$BACKUP_REMOTE_TYPE', ожидается 'none' или 'yandex'" >&2; exit 25 ;;
esac

BASE_BINS=(python3 rsync tar gzip curl openssl sha256sum)
if [[ "$CODE_DELIVERY_METHOD" == "remote_git" || "$CODE_DELIVERY_METHOD" == "local_git" ]]; then
    BASE_BINS+=(git)
fi
if [[ "$BACKUP_REMOTE_TYPE" == "yandex" ]]; then
    BASE_BINS+=(flock)
fi

MISSING_BASE=()
for bin in "${BASE_BINS[@]}"; do
    command -v "$bin" >/dev/null 2>&1 || MISSING_BASE+=("$bin")
done
[[ "${#MISSING_BASE[@]}" -eq 0 ]] \
    || { echo "STOP: на целевом сервере отсутствуют обязательные утилиты: ${MISSING_BASE[*]}" >&2; exit 1; }

command -v docker >/dev/null 2>&1 || { echo "STOP: утилита docker не найдена" >&2; exit 1; }
docker info >/dev/null 2>&1 || { echo "STOP: docker daemon недоступен для пользователя $(id -un)" >&2; exit 1; }

DOCKER_VER="$(docker --version)"
COMPOSE_SHORT="$(docker compose version --short 2>/dev/null | sed 's/^v//')" \
    || { echo "STOP: плагин docker compose не установлен" >&2; exit 1; }

python3 - "$COMPOSE_SHORT" <<'PY' || { echo "STOP: требуется docker compose >= 2.24 (ADR-011), установлено: '$COMPOSE_SHORT'" >&2; exit 1; }
import re, sys
m = re.match(r'^(\d+)\.(\d+)', sys.argv[1].strip())
if not m or (int(m.group(1)), int(m.group(2))) < (2, 24):
    sys.exit(1)
PY

if command -v docker-rollout >/dev/null 2>&1 \
    || docker info --format '{{range .ClientInfo.Plugins}}{{.Name}} {{end}}' 2>/dev/null | grep -qw rollout; then
    ROLLOUT_STATUS="ok"
else
    ROLLOUT_STATUS="absent(fallback up -d)"
fi

HTPASSWD_STATUS="ok"
if ! command -v htpasswd >/dev/null 2>&1; then
    if [[ "$MIGRATION_MODE" == "initial" ]]; then
        echo "STOP: утилита htpasswd (пакет apache2-utils) не найдена — требуется для генерации .htpasswd на шаге 4.3.2 (ADR-012)" >&2
        exit 1
    elif [[ -s "$TARGET_DIR/data/nginx-dynamic/.htpasswd" ]]; then
        HTPASSWD_STATUS="absent(existing .htpasswd)"
    else
        echo "STOP: утилита htpasswd не найдена, а файл '$TARGET_DIR/data/nginx-dynamic/.htpasswd' отсутствует или пуст" >&2
        exit 1
    fi
fi

CHGRP_STATUS="ok(root)"
if [[ "${EUID}" -ne 0 ]]; then
    if [[ "$MIGRATION_MODE" == "initial" || ! -s "$TARGET_DIR/data/nginx-dynamic/.htpasswd" ]]; then
        NGINX_GID="${NGINX_WORKER_GID:-101}"
        CHGRP_PROBE="$(mktemp /tmp/htpasswd.probe.XXXXXX)"
        trap 'rm -f "${CHGRP_PROBE:-}"' EXIT
        if sudo -n chgrp "${NGINX_GID}" "$CHGRP_PROBE" >/dev/null 2>&1; then
            CHGRP_STATUS="ok(sudo)"
        else
            echo "STOP: требуется NOPASSWD sudo для 'chgrp ${NGINX_GID}' при генерации .htpasswd на шаге 4.3.2 (ADR-012)" >&2
            exit 1
        fi
        rm -f "$CHGRP_PROBE"
        trap - EXIT
    else
        CHGRP_STATUS="skipped(existing .htpasswd)"
    fi
fi

RCLONE_STATUS="skipped(type=none)"
SEVENZIP_STATUS="skipped(type=none)"
if [[ "$BACKUP_REMOTE_TYPE" == "yandex" ]]; then
    MISSING_PKGS=()
    RCLONE_TAG="ok"
    SEVENZIP_TAG="ok"
    if ! command -v rclone >/dev/null 2>&1; then
        MISSING_PKGS+=(rclone)
        RCLONE_TAG="installed"
    fi
    if ! command -v 7z >/dev/null 2>&1; then
        MISSING_PKGS+=(7zip)
        SEVENZIP_TAG="installed"
    fi

    if (( ${#MISSING_PKGS[@]} > 0 )); then
        echo "=== Отсутствуют пакеты бэкапа (${MISSING_PKGS[*]}), выполняется установка из репозитория Ubuntu ==="
        if [[ "${EUID}" -eq 0 ]]; then
            apt-get update -qq && apt-get install -y "${MISSING_PKGS[@]}" \
                || { echo "STOP: не удалось установить пакеты (${MISSING_PKGS[*]}) через apt-get" >&2; exit 1; }
        else
            sudo apt-get update -qq && sudo apt-get install -y "${MISSING_PKGS[@]}" \
                || { echo "STOP: не удалось установить (${MISSING_PKGS[*]}) автоматически — выполните от root/sudo: apt-get update && apt-get install -y ${MISSING_PKGS[*]}" >&2; exit 1; }
        fi
    fi

    RCLONE_VER="$(rclone version 2>/dev/null | awk 'NR==1 {v=$2} END {print v}')"
    [[ -n "$RCLONE_VER" ]] \
        || { echo "STOP: утилита rclone найдена, но не удалось определить её версию" >&2; exit 1; }
    RCLONE_STATUS="${RCLONE_TAG}(${RCLONE_VER})"

    SEVENZIP_VER="$(7z i 2>/dev/null | awk '/7-Zip/ && !v {for (i=1; i<=NF; i++) if ($i ~ /^[0-9]+\.[0-9]+/) {v=$i; break}} END {print v}')"
    [[ -n "$SEVENZIP_VER" ]] \
        || { echo "STOP: утилита 7z найдена, но не удалось определить её версию" >&2; exit 1; }
    SEVENZIP_STATUS="${SEVENZIP_TAG}(${SEVENZIP_VER})"
fi

STEP=2.6
DATE_UTC="$(date -u +%FT%T)"
NOTE="ПО, инструментарий и права целевого сервера проверены"
OUTPUT="docker=${DOCKER_VER}; compose=${COMPOSE_SHORT}; rollout=${ROLLOUT_STATUS}; base=ok; htpasswd=${HTPASSWD_STATUS}; chgrp=${CHGRP_STATUS}; rclone=${RCLONE_STATUS}; 7z=${SEVENZIP_STATUS}"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

**Ожидаемый результат:** Установлены Docker, `docker compose` версии не ниже `2.24` (ADR-011), базовые утилиты (`python3`, `rsync`, `tar`, `gzip`, `curl`, `openssl`, `sha256sum`, при `remote_git`/`local_git` — `git`, при `backup_remote.type=yandex` — `flock`, `rclone` и `7z`); зафиксировано наличие `docker-rollout` (при отсутствии допускается fallback `up -d` с окном 5–15 с); при `initial` или отсутствии `.htpasswd` доступны `htpasswd` и право `chgrp` на группу worker-процесса Nginx; при `backup_remote.type=yandex` зафиксированы версии `rclone` и `7z` (`ok(...)` или `installed(...)`).

**Условия остановки:** Неподставленные параметры, версия `docker compose` ниже `2.24`, отсутствие обязательной утилиты, отсутствие `htpasswd` или прав `sudo -n chgrp`, неуспешная установка или неработоспособность `rclone`/`7z` при `backup_remote.type=yandex`.

### 2.7. Подготовка целевой директории

**Место выполнения:** целевой сервер, Bash.

```bash
(
require_value() {
    local name="$1" val="$2" kind="${3:-plain}"

    [[ -n "$val" ]] || {
        echo "STOP: $name пуста" >&2
        return 26
    }

    case "$val" in
        *'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
            echo "STOP: $name не подставлена: '$val'" >&2
            return 26
            ;;
    esac

    case "$kind" in
        path)
            [[ "$val" == /* ]] || {
                echo "STOP: $name должна быть абсолютным путём: '$val'" >&2
                return 26
            }
            ;;
        rel_path)
            [[ "$val" != /* && "$val" != *..* ]] || {
                echo "STOP: $name должна быть относительным путём без '..': '$val'" >&2
                return 26
            }
            ;;
    esac

    return 0
}

set -euo pipefail

TARGET_DIR="/srv/apps/fish_workshop_portal"
TARGET_USER="uralsfish"
ROLLBACK_DIR="/srv/backups/fish_workshop_portal/rollback"
JOURNAL="/srv/deploy_tmp/fish_workshop_portal/migration.log"
MIGRATION_MODE="initial"
BACKUP_REMOTE_TYPE="yandex"
BACKUP_CONFIG_REL_DIR=".config/uralsfish"

require_value TARGET_DIR "$TARGET_DIR" path || exit 26
require_value TARGET_USER "$TARGET_USER" plain || exit 26
require_value JOURNAL "$JOURNAL" path || exit 26
require_value MIGRATION_MODE "$MIGRATION_MODE" plain || exit 26
require_value ROLLBACK_DIR "$ROLLBACK_DIR" path || exit 26
require_value BACKUP_REMOTE_TYPE "$BACKUP_REMOTE_TYPE" plain || exit 26

case "$MIGRATION_MODE" in
    initial|update) ;;
    *)
        echo "STOP: MIGRATION_MODE='$MIGRATION_MODE', ожидается 'initial' или 'update'" >&2
        exit 25
        ;;
esac

case "$BACKUP_REMOTE_TYPE" in
    none|yandex) ;;
    *)
        echo "STOP: BACKUP_REMOTE_TYPE='$BACKUP_REMOTE_TYPE', ожидается 'none' или 'yandex'" >&2
        exit 25
        ;;
esac

TARGET_DIR="${TARGET_DIR%/}"

DIRS_TO_CREATE=("$TARGET_DIR" "$(dirname -- "$JOURNAL")" "$ROLLBACK_DIR")

for d in "${DIRS_TO_CREATE[@]}"; do
    mkdir -p "$d" 2>/dev/null \
        || { echo "STOP: нет прав на создание каталога '$d' для пользователя $(id -un); создайте родительский каталог с правами записи или смените путь в YAML" >&2; exit 1; }
    [[ -w "$d" ]] \
        || { echo "STOP: нет прав записи в каталог '$d' для пользователя $(id -un)" >&2; exit 1; }
done

mkdir -p "$TARGET_DIR/data/nginx-dynamic" \
         "$TARGET_DIR/data/ssl" \
         "$TARGET_DIR/data/letsencrypt"

if [[ "$BACKUP_REMOTE_TYPE" == "yandex" ]]; then
    require_value BACKUP_CONFIG_REL_DIR "$BACKUP_CONFIG_REL_DIR" rel_path || exit 26
    [[ "$(id -un)" == "$TARGET_USER" ]] \
        || { echo "STOP: при BACKUP_REMOTE_TYPE=yandex шаг должен выполняться от '$TARGET_USER', текущий пользователь: '$(id -un)'" >&2; exit 1; }

    BACKUP_SECRET_DIRS=(
        "/home/${TARGET_USER}/${BACKUP_CONFIG_REL_DIR%/}"
        "$TARGET_DIR/data/backup_yadisk"
        "$TARGET_DIR/data/backup_yadisk/tmp"
    )
    for d in "${BACKUP_SECRET_DIRS[@]}"; do
        install -d -m 700 "$d" 2>/dev/null \
            || { echo "STOP: нет прав на создание каталога '$d' (права 700) для пользователя $(id -un)" >&2; exit 1; }
        [[ -w "$d" ]] \
            || { echo "STOP: нет прав записи в каталог '$d' для пользователя $(id -un)" >&2; exit 1; }
    done
fi

case "$MIGRATION_MODE" in
    initial)
        docker volume inspect pgdata >/dev/null 2>&1 || docker volume create pgdata
        ;;
    update)
        docker volume inspect pgdata >/dev/null 2>&1 \
            || { echo "STOP: внешний том pgdata отсутствует при mode=update" >&2; exit 27; }
        ;;
    *)
        echo "STOP: MIGRATION_MODE='$MIGRATION_MODE', ожидается 'initial' или 'update'" >&2
        exit 25
        ;;
esac
)
TARGET_DIR="/srv/apps/fish_workshop_portal"

cd "$TARGET_DIR"
pwd
```

**Ожидаемый результат:** Директории проекта, bind-маунтов (`data/nginx-dynamic`, `data/ssl`, `data/letsencrypt`), отката и каталога журнала созданы; при `backup_remote.type=yandex` созданы каталоги `/home/<target.ssh.user>/<config_relative_dir>`, `data/backup_yadisk` и `data/backup_yadisk/tmp` с правами `700`; внешний том `pgdata` создан (при `initial`) или подтверждён (при `update`). Осуществлён переход в целевую директорию, вывод `pwd` совпадает с `target.project_dir`.

### 2.9. Проверка прямого доступа «исходный → целевой» (Push)

**Место выполнения:** исходный сервер, Bash.

*(Выполняется, если задействован перенос с исходного сервера: `code_delivery.method` ∈ `{local_git, no_git}`, `migration.mode = initial` для `4.3.1.А`, `images.method = transfer` или `storage.items` с `transfer: true`. В `update` при `remote_git` + `build`/`registry` и `storage.items: []` шаг пропускается)*

Шаги 4.2 (варианты Б и В), 4.3.1.А, 4.4 (вариант В) и 5.1 отправляют данные с исходного сервера на целевой по SSH. Ключевая аутентификация должна работать без запроса пароля (по ключу либо через `ssh -A` на время сессии).

```bash
(
set -euo pipefail

TARGET_SSH_PORT=22
TARGET_SSH_USER=uralsfish
TARGET_SSH_HOST=95.181.154.236

command -v rsync >/dev/null 2>&1 || { echo "STOP: rsync не найден на исходном сервере" >&2; exit 1; }
REMOTE_INFO="$(ssh -p "$TARGET_SSH_PORT" -o BatchMode=yes -o ConnectTimeout=5 \
    "$TARGET_SSH_USER"@"$TARGET_SSH_HOST" \
    'command -v rsync >/dev/null 2>&1 || { echo "STOP: rsync не найден на целевом сервере" >&2; exit 1; }; printf "user=%s; rsync=ok" "$(id -un)"')"

STEP=2.9
DATE_UTC="$(date -u +%FT%T)"
NOTE="Прямой доступ исходный -> целевой по SSH и rsync проверен"
OUTPUT="target=${TARGET_SSH_USER}@${TARGET_SSH_HOST}:${TARGET_SSH_PORT};${REMOTE_INFO}"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

**Ожидаемый результат:** `PUSH_OK`, имя пользователя совпадает с `target.ssh.user`, `rsync` присутствует на обоих серверах.

**Условия остановки:** `Permission denied`, `Host key verification failed`, таймаут, отсутствие `rsync` на исходном или целевом сервере.

### 2.11. Проверка синхронизации времени

Место выполнения целевой серверы, Bash.

Имена артефактов (TS, db_rollback_<TS>.dump), порядок записей в журнале и сравнение mtime при сверке бэкапов опираются на системные часы.

```bash 
timedatectl | sed -n '1,6p' 
date -u +'%s %FT%TZ' 
```

Ожидаемый результат: System clock synchronized: yes, NTP service: active. 

### 2.12. Проверка свободного места на дисках и размера БД

**Место выполнения:** целевой сервер, Bash.

```bash
(
set -euo pipefail

TARGET_DIR="/srv/apps/fish_workshop_portal"
ROLLBACK_DIR="/srv/backups/fish_workshop_portal/rollback"
MIGRATION_MODE="initial"
APP_ENV="production"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    ROLLBACK_DIR "$ROLLBACK_DIR" \
    MIGRATION_MODE "$MIGRATION_MODE" \
    APP_ENV "$APP_ENV"

DOCKER_ROOT="$(docker info --format '{{.DockerRootDir}}')"
df -Ph "$TARGET_DIR" "$ROLLBACK_DIR" "$DOCKER_ROOT" | awk 'NR==1 || !seen[$0]++'

TGT_AVAIL="$(df -Ph "$TARGET_DIR" | awk 'NR==2 {print $4}')"
RB_AVAIL="$(df -Ph "$ROLLBACK_DIR" | awk 'NR==2 {print $4}')"
DKR_AVAIL="$(df -Ph "$DOCKER_ROOT" | awk 'NR==2 {print $4}')"

DB_SIZE="n/a (initial)"
if [[ "$MIGRATION_MODE" == "update" ]]; then
    cd "$TARGET_DIR"
    DB_SIZE="$(APP_ENV="$APP_ENV" APP_IMAGE_TAG="${APP_IMAGE_TAG:-check}" \
        ./scripts/cc.sh exec -T postgres sh -c \
        'psql -U "${POSTGRES_USER:-postgres}" -d "${POSTGRES_DB:-postgres}" -tAc "SELECT pg_size_pretty(pg_database_size(current_database()));"' \
        | tr -d '[:space:]')"
    [[ -n "$DB_SIZE" ]] \
        || { echo "STOP: не удалось получить размер текущей БД на целевом сервере" >&2; exit 1; }
fi

STEP=2.12
DATE_UTC="$(date -u +%FT%T)"
NOTE="Свободное место на целевом сервере проверено"
OUTPUT="tgt_avail=${TGT_AVAIL}; rb_avail=${RB_AVAIL}; docker_avail=${DKR_AVAIL}; db_size=${DB_SIZE}"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

**Ожидаемый результат:** На исходном сервере достаточно свободного места в каталоге проекта и `/tmp` для сборки `repo.bundle` и/или архива образов. На целевом сервере достаточно места в `target.project_dir`, `journal.rollback_dir` (при `update` — с запасом под страховочный дамп БД относительно `db_size`) и `DockerRootDir` (под образы и именованные тома `pgdata`, `redisdata`, `static_volume`, `cache_volume`, `exchange_volume`).

**Условия остановки:** Недостаток свободного места на любом из разделов; при `mode = update` — невозможность определить размер БД или нехватка свободного места в `journal.rollback_dir` под страховочный дамп.

## 3. Резервное копирование текущего состояния (только для `update`)

*(Выполняется только при `migration.config.yaml: migration.mode` — `update`. При `initial` весь раздел 3 пропускается — переход сразу к разделу 4. Остановка контейнеров не выполняется: резервное копирование конфигурации и онлайн-дамп БД проходят без прерывания работы стека)*

### 3.0. Проверка отсутствия фоновых конфликтов

**Место выполнения:** целевой сервер, Bash.

```bash
(
set -euo pipefail

MIGRATION_MODE="update"

[[ -n "$MIGRATION_MODE" && "$MIGRATION_MODE" != *'⚠️'* && "$MIGRATION_MODE" != *'<'* && "$MIGRATION_MODE" != *'>'* && "$MIGRATION_MODE" != *'['* && "$MIGRATION_MODE" != *']'* && "$MIGRATION_MODE" != *'**'* ]] \
    || { echo "STOP: MIGRATION_MODE не подставлена: '$MIGRATION_MODE'" >&2; exit 26; }

case "$MIGRATION_MODE" in
    initial)
        echo "3.0: mode=initial — раздел 3 пропускается."
        exit 0
        ;;
    update) ;;
    *)
        echo "STOP: MIGRATION_MODE='$MIGRATION_MODE', ожидается 'initial' или 'update'" >&2
        exit 25
        ;;
esac

CONFLICTS="$(pgrep -af '[p]g_dump|[c]ertbot|[d]eploy\.sh' || true)"
[[ -z "$CONFLICTS" ]] \
    || { echo "STOP: обнаружены активные фоновые процессы, дождитесь их завершения:"$'\n'"$CONFLICTS" >&2; exit 1; }

echo "=== Текущий crontab ($(id -un)) ==="
crontab -l 2>/dev/null || echo "(crontab пуст)"

STEP=3.0
DATE_UTC="$(date -u +%FT%T)"
NOTE="Фоновые конфликты отсутствуют, стек продолжает работу"
OUTPUT="conflicts=0"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

**Ожидаемый результат:** Конкурирующие фоновые задачи (`pg_dump`, `certbot`, `deploy.sh`) не выполняются; текущий `crontab` выведен для контроля времени ближайших плановых запусков; рабочие контейнеры продолжают обслуживание запросов.

**Условия остановки:** Обнаружен активный конкурирующий процесс или не подставлен параметр `migration.mode`.

### 3.1. Резервное копирование конфигурации, сертификатов и фиксация текущего релиза

**Место выполнения:** целевой сервер, Bash.

```bash
(
set -euo pipefail

TARGET_DIR="/srv/apps/fish_workshop_portal"
ROLLBACK_DIR="/srv/backups/fish_workshop_portal/rollback"
APP_ENV="production"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    ROLLBACK_DIR "$ROLLBACK_DIR" \
    APP_ENV "$APP_ENV"

cd "$TARGET_DIR"

WEB_CID="$(APP_ENV="$APP_ENV" APP_IMAGE_TAG="${APP_IMAGE_TAG:-current}" ./scripts/cc.sh ps -q web | head -n 1)"
[[ -n "$WEB_CID" ]] \
    || { echo "STOP: запущенный контейнер web не найден" >&2; exit 1; }

PREV_IMAGE="$(docker inspect --format '{{.Config.Image}}' "$WEB_CID")"
PREV_IMAGE_TAG="${PREV_IMAGE##*:}"
[[ -n "$PREV_IMAGE" && -n "$PREV_IMAGE_TAG" ]] \
    || { echo "STOP: не удалось определить текущий образ/тег контейнера web" >&2; exit 1; }

ITEMS=()
shopt -s nullglob
for f in .env*; do
    ITEMS+=("$f")
done
shopt -u nullglob

for p in docker-compose.yml nginx scripts data/nginx-dynamic data/ssl data/letsencrypt; do
    [[ -e "$p" ]] && ITEMS+=("$p")
done

[[ "${#ITEMS[@]}" -gt 0 ]] \
    || { echo "STOP: не найдены файлы конфигурации для резервного копирования" >&2; exit 1; }

TS="$(date -u +%Y%m%dT%H%M%SZ)"
SAFE_TAG="${PREV_IMAGE_TAG//[^A-Za-z0-9._-]/_}"
ARCHIVE="$ROLLBACK_DIR/config_backup_${TS}_${SAFE_TAG}.tar.gz"

TAR_CMD=(tar)
NEED_CHOWN=0
if [[ "${EUID}" -ne 0 ]] && [[ -n "$(find "${ITEMS[@]}" ! -readable 2>/dev/null | head -n 1)" ]]; then
    TAR_CMD=(sudo -n tar)
    NEED_CHOWN=1
fi

"${TAR_CMD[@]}" -czf "$ARCHIVE" "${ITEMS[@]}"
if [[ "$NEED_CHOWN" -eq 1 ]]; then
    sudo -n chown "$(id -u):$(id -g)" "$ARCHIVE"
fi

chmod 600 "$ARCHIVE"
sha256sum "$ARCHIVE" > "${ARCHIVE}.sha256"
chmod 600 "${ARCHIVE}.sha256"

cat > "$ROLLBACK_DIR/prev_release.env" <<EOF
PREV_IMAGE=$PREV_IMAGE
PREV_IMAGE_TAG=$PREV_IMAGE_TAG
CONFIG_BACKUP_ARCHIVE=$ARCHIVE
BACKUP_TIMESTAMP_UTC=$TS
EOF
chmod 600 "$ROLLBACK_DIR/prev_release.env"

ARCHIVE_SIZE="$(du -h "$ARCHIVE" | cut -f1)"

STEP=3.1
DATE_UTC="$(date -u +%FT%T)"
NOTE="Конфигурация и сертификаты заархивированы, текущий тег зафиксирован"
OUTPUT="prev_tag=${PREV_IMAGE_TAG}; archive=$(basename -- "$ARCHIVE"); size=${ARCHIVE_SIZE}"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

**Ожидаемый результат:** В `journal.rollback_dir` создан архив `config_backup_<timestamp>_<prev_tag>.tar.gz` (права `0600`) с контрольной суммой `.sha256`, включающий `.env*`, `docker-compose.yml`, `nginx/`, `scripts/`, `data/nginx-dynamic/`, `data/ssl/` и `data/letsencrypt/`; в `prev_release.env` сохранены текущий образ и тег контейнера `web` для быстрого отката.

**Условия остановки:** Отсутствие запущенного контейнера `web`, невозможность определить текущий тег образа или ошибка чтения/упаковки файлов конфигурации и сертификатов.

### 3.2. Страховочный онлайн-дамп БД PostgreSQL на целевом сервере

**Место выполнения:** целевой сервер, Bash.

```bash
(
set -euo pipefail

TARGET_DIR="/srv/apps/fish_workshop_portal"
ROLLBACK_DIR="/srv/backups/fish_workshop_portal/rollback"
APP_ENV="production"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    ROLLBACK_DIR "$ROLLBACK_DIR" \
    APP_ENV "$APP_ENV"

cd "$TARGET_DIR"

PG_CID="$(APP_ENV="$APP_ENV" APP_IMAGE_TAG="${APP_IMAGE_TAG:-current}" ./scripts/cc.sh ps -q postgres | head -n 1)"
[[ -n "$PG_CID" ]] \
    || { echo "STOP: запущенный контейнер postgres не найден" >&2; exit 1; }

PREV_IMAGE_TAG="$(awk -F= '$1=="PREV_IMAGE_TAG"{print $2; exit}' "$ROLLBACK_DIR/prev_release.env" 2>/dev/null || true)"
[[ -n "$PREV_IMAGE_TAG" ]] \
    || { echo "STOP: PREV_IMAGE_TAG не найден в '$ROLLBACK_DIR/prev_release.env' (сначала выполните шаг 3.1)" >&2; exit 1; }

TS="$(date -u +%Y%m%dT%H%M%SZ)"
SAFE_TAG="${PREV_IMAGE_TAG//[^A-Za-z0-9._-]/_}"
DUMP_FILE="$ROLLBACK_DIR/db_backup_${TS}_${SAFE_TAG}.dump"

APP_ENV="$APP_ENV" APP_IMAGE_TAG="${APP_IMAGE_TAG:-current}" \
    ./scripts/cc.sh exec -T postgres sh -c \
    'pg_dump -Fc -U "${POSTGRES_USER:-postgres}" -d "${POSTGRES_DB:-postgres}"' > "$DUMP_FILE"

[[ -s "$DUMP_FILE" ]] \
    || { rm -f "$DUMP_FILE"; echo "STOP: файл дампа БД пуст" >&2; exit 1; }

APP_ENV="$APP_ENV" APP_IMAGE_TAG="${APP_IMAGE_TAG:-current}" \
    ./scripts/cc.sh exec -T postgres pg_restore -l < "$DUMP_FILE" >/dev/null \
    || { echo "STOP: дамп БД '$DUMP_FILE' не прошёл проверку чтения pg_restore -l" >&2; exit 1; }

chmod 600 "$DUMP_FILE"
sha256sum "$DUMP_FILE" > "${DUMP_FILE}.sha256"
chmod 600 "${DUMP_FILE}.sha256"

touch "$ROLLBACK_DIR/prev_release.env"
grep -v '^DB_BACKUP_FILE=' "$ROLLBACK_DIR/prev_release.env" > "$ROLLBACK_DIR/prev_release.env.tmp" || true
printf 'DB_BACKUP_FILE=%s\n' "$DUMP_FILE" >> "$ROLLBACK_DIR/prev_release.env.tmp"
mv "$ROLLBACK_DIR/prev_release.env.tmp" "$ROLLBACK_DIR/prev_release.env"
chmod 600 "$ROLLBACK_DIR/prev_release.env"

DUMP_SIZE="$(du -h "$DUMP_FILE" | cut -f1)"

STEP=3.2
DATE_UTC="$(date -u +%FT%T)"
NOTE="Страховочный онлайн-дамп БД создан и проверен"
OUTPUT="dump=$(basename -- "$DUMP_FILE"); size=${DUMP_SIZE}"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

**Ожидаемый результат:** Без остановки контейнеров в `journal.rollback_dir` создан непустой custom-дамп `db_backup_<timestamp>_<prev_tag>.dump` (права `0600`) с контрольной суммой `.sha256`; целостность оглавления подтверждена через `pg_restore -l`; путь к дампу зафиксирован в `prev_release.env` (`DB_BACKUP_FILE`) для раздела 8.

**Условия остановки:** Отсутствие запущенного контейнера `postgres`, ошибка `pg_dump`, нулевой размер файла дампа или сбой проверки `pg_restore -l`.

## 4. Доставка кода, конфигурации и образов

### 4.1. Подготовка рабочего дерева на целевом сервере

**Место выполнения:** целевой сервер, Bash.

```bash
(
set -euo pipefail

TARGET_DIR="/srv/apps/fish_workshop_portal"
ROLLBACK_DIR="/srv/backups/fish_workshop_portal/rollback"
MIGRATION_MODE="update"
CODE_DELIVERY_METHOD="remote_git"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    ROLLBACK_DIR "$ROLLBACK_DIR" \
    MIGRATION_MODE "$MIGRATION_MODE" \
    CODE_DELIVERY_METHOD "$CODE_DELIVERY_METHOD"

[[ "$TARGET_DIR" == /* ]] \
    || { echo "STOP: TARGET_DIR должна быть абсолютным путём: '$TARGET_DIR'" >&2; exit 26; }

case "$MIGRATION_MODE" in
    initial|update) ;;
    *) echo "STOP: MIGRATION_MODE='$MIGRATION_MODE', ожидается 'initial' или 'update'" >&2; exit 25 ;;
esac

case "$CODE_DELIVERY_METHOD" in
    remote_git|local_git|no_git) ;;
    *) echo "STOP: CODE_DELIVERY_METHOD='$CODE_DELIVERY_METHOD', ожидается 'remote_git', 'local_git' или 'no_git'" >&2; exit 25 ;;
esac

cd "$TARGET_DIR"

if [[ "$MIGRATION_MODE" == "initial" ]]; then
    EXTRA_ITEMS="$(find . -mindepth 1 -maxdepth 1 ! -name 'data' ! -name '.git' | sed 's|^\./||' || true)"
    [[ -z "$EXTRA_ITEMS" ]] \
        || { echo "STOP: целевой каталог '$TARGET_DIR' содержит посторонние файлы при mode=initial:"$'\n'"$EXTRA_ITEMS" >&2; exit 1; }

    case "$CODE_DELIVERY_METHOD" in
        remote_git|local_git)
            command -v git >/dev/null 2>&1 || { echo "STOP: утилита git не найдена на целевом сервере" >&2; exit 1; }
            [[ -d .git ]] || git init -q
            TREE_STATE="initialized (.git)"
            ;;
        no_git)
            TREE_STATE="ready (no_git)"
            ;;
    esac
else
    case "$CODE_DELIVERY_METHOD" in
        remote_git|local_git)
            command -v git >/dev/null 2>&1 || { echo "STOP: утилита git не найдена на целевом сервере" >&2; exit 1; }
            [[ -d .git ]] || { echo "STOP: в '$TARGET_DIR' отсутствует .git при mode=update и method=$CODE_DELIVERY_METHOD" >&2; exit 1; }

            DIRTY="$(git status --porcelain --untracked-files=no)"
            [[ -z "$DIRTY" ]] \
                || { echo "STOP: в '$TARGET_DIR' есть незакоммиченные изменения в отслеживаемых файлах:"$'\n'"$DIRTY" >&2; exit 1; }

            PREV_GIT_COMMIT="$(git rev-parse HEAD)"
            touch "$ROLLBACK_DIR/prev_release.env"
            grep -v '^PREV_GIT_COMMIT=' "$ROLLBACK_DIR/prev_release.env" > "$ROLLBACK_DIR/prev_release.env.tmp" || true
            printf 'PREV_GIT_COMMIT=%s\n' "$PREV_GIT_COMMIT" >> "$ROLLBACK_DIR/prev_release.env.tmp"
            mv "$ROLLBACK_DIR/prev_release.env.tmp" "$ROLLBACK_DIR/prev_release.env"
            chmod 600 "$ROLLBACK_DIR/prev_release.env"

            TREE_STATE="clean (prev_commit=${PREV_GIT_COMMIT:0:12})"
            ;;
        no_git)
            [[ -f docker-compose.yml ]] \
                || { echo "STOP: в '$TARGET_DIR' отсутствует docker-compose.yml при mode=update и method=no_git" >&2; exit 1; }
            TREE_STATE="ready (no_git, existing project)"
            ;;
    esac
fi

STEP=4.1
DATE_UTC="$(date -u +%FT%T)"
NOTE="Рабочее дерево целевого каталога подготовлено"
OUTPUT="mode=${MIGRATION_MODE}; method=${CODE_DELIVERY_METHOD}; state=${TREE_STATE}"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

**Ожидаемый результат:** Целевой каталог готов к приёму кода согласно `migration.mode` и `code_delivery.method`: при `initial` проверено отсутствие посторонних файлов (кроме `data/`) и при необходимости инициализирован `.git`; при `update` подтверждена чистота рабочего дерева и зафиксирован `PREV_GIT_COMMIT` в `prev_release.env`.

**Условия остановки:** Неподставленные параметры, наличие посторонних файлов при `initial`, отсутствие `.git` / `docker-compose.yml` или наличие локальных правок в отслеживаемых файлах при `update`.

### 4.2. Доставка кода проекта

*(Выполняется строго один вариант в соответствии со значением `migration.config.yaml: code_delivery.method` — `remote_git`, `local_git` или `no_git`)*

#### Вариант А (`code_delivery.method = remote_git`)

**Место выполнения:** целевой сервер, Bash.

```bash
(
set -euo pipefail

TARGET_DIR="/srv/apps/fish_workshop_portal"
CODE_DELIVERY_METHOD="remote_git"
REMOTE_URL="https://github.com/promtengineering1c-create/fish_workshop_portal.git"
CODE_REF="0.1.18"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    CODE_DELIVERY_METHOD "$CODE_DELIVERY_METHOD" \
    REMOTE_URL "$REMOTE_URL" \
    CODE_REF "$CODE_REF"

[[ "$CODE_DELIVERY_METHOD" == "remote_git" ]] \
    || { echo "STOP: выбран Вариант А (remote_git), но CODE_DELIVERY_METHOD='$CODE_DELIVERY_METHOD'" >&2; exit 25; }

cd "$TARGET_DIR"

if git remote get-url origin >/dev/null 2>&1; then
    git remote set-url origin "$REMOTE_URL"
else
    git remote add origin "$REMOTE_URL"
fi

git fetch --prune --tags origin

if git rev-parse --verify --quiet "refs/remotes/origin/${CODE_REF}^{commit}" >/dev/null; then
    TARGET_COMMIT="$(git rev-parse "refs/remotes/origin/${CODE_REF}^{commit}")"
elif git rev-parse --verify --quiet "refs/tags/${CODE_REF}^{commit}" >/dev/null; then
    TARGET_COMMIT="$(git rev-parse "refs/tags/${CODE_REF}^{commit}")"
elif git rev-parse --verify --quiet "${CODE_REF}^{commit}" >/dev/null; then
    TARGET_COMMIT="$(git rev-parse "${CODE_REF}^{commit}")"
else
    echo "STOP: ссылка code_delivery.ref='$CODE_REF' не найдена в origin" >&2
    exit 1
fi

git checkout -q --detach "$TARGET_COMMIT"

for req in docker-compose.yml scripts/deploy.sh scripts/cc.sh; do
    [[ -f "$req" ]] || { echo "STOP: в доставленном коде отсутствует обязательный файл '$req'" >&2; exit 1; }
done
chmod +x scripts/*.sh

STEP=4.2
DATE_UTC="$(date -u +%FT%T)"
NOTE="Код доставлен из удалённого Git-репозитория"
OUTPUT="method=remote_git; ref=${CODE_REF}; commit=${TARGET_COMMIT:0:12}"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

#### Вариант Б (`code_delivery.method = local_git`)

**Место выполнения:** исходный сервер, Bash.

```bash
(
set -euo pipefail

TARGET_DIR="⚠️**<target.project_dir>**"
SOURCE_PROJECT_DIR="⚠️**<source.project_dir>**"
CODE_DELIVERY_METHOD="⚠️**<code_delivery.method>**"
CODE_REF="⚠️**<code_delivery.ref>**"
TARGET_SSH_PORT="⚠️**<target.ssh.port>**"
TARGET_SSH_USER="⚠️**<target.ssh.user>**"
TARGET_SSH_HOST="⚠️**<target.ssh.host>**"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    SOURCE_PROJECT_DIR "$SOURCE_PROJECT_DIR" \
    CODE_DELIVERY_METHOD "$CODE_DELIVERY_METHOD" \
    CODE_REF "$CODE_REF" \
    TARGET_SSH_PORT "$TARGET_SSH_PORT" \
    TARGET_SSH_USER "$TARGET_SSH_USER" \
    TARGET_SSH_HOST "$TARGET_SSH_HOST"

[[ "$CODE_DELIVERY_METHOD" == "local_git" ]] \
    || { echo "STOP: выбран Вариант Б (local_git), но CODE_DELIVERY_METHOD='$CODE_DELIVERY_METHOD'" >&2; exit 25; }

TS="$(date -u +%Y%m%dT%H%M%SZ)_$$"
SRC_BUNDLE="/tmp/repo_${TS}.bundle"
TGT_BUNDLE="/tmp/repo_${TS}.bundle"
BUNDLE_REF="refs/tmp/bundle_${TS}"

cleanup() {
    rm -f "${SRC_BUNDLE:-}"
    git -C "${SOURCE_PROJECT_DIR}" update-ref -d "${BUNDLE_REF}" >/dev/null 2>&1 || true
    ssh -p "$TARGET_SSH_PORT" -o BatchMode=yes -o ConnectTimeout=5 \
        "${TARGET_SSH_USER}@${TARGET_SSH_HOST}" "rm -f '${TGT_BUNDLE:-}'" >/dev/null 2>&1 || true
}
trap cleanup EXIT

cd "$SOURCE_PROJECT_DIR"
[[ -d .git ]] || { echo "STOP: на исходном сервере в '$SOURCE_PROJECT_DIR' отсутствует .git" >&2; exit 1; }

if git rev-parse --verify --quiet "refs/heads/${CODE_REF}^{commit}" >/dev/null; then
    TARGET_COMMIT="$(git rev-parse "refs/heads/${CODE_REF}^{commit}")"
elif git rev-parse --verify --quiet "refs/tags/${CODE_REF}^{commit}" >/dev/null; then
    TARGET_COMMIT="$(git rev-parse "refs/tags/${CODE_REF}^{commit}")"
elif git rev-parse --verify --quiet "${CODE_REF}^{commit}" >/dev/null; then
    TARGET_COMMIT="$(git rev-parse "${CODE_REF}^{commit}")"
else
    echo "STOP: ссылка code_delivery.ref='$CODE_REF' не найдена в репозитории источника" >&2
    exit 1
fi

git update-ref "$BUNDLE_REF" "$TARGET_COMMIT"
git bundle create "$SRC_BUNDLE" "$BUNDLE_REF" >/dev/null

rsync -az -e "ssh -p $TARGET_SSH_PORT -o BatchMode=yes -o ConnectTimeout=10" \
    "$SRC_BUNDLE" "${TARGET_SSH_USER}@${TARGET_SSH_HOST}:${TGT_BUNDLE}"

ssh -p "$TARGET_SSH_PORT" -o BatchMode=yes -o ConnectTimeout=10 \
    "${TARGET_SSH_USER}@${TARGET_SSH_HOST}" bash -s -- "$TARGET_DIR" "$TGT_BUNDLE" "$BUNDLE_REF" "$TARGET_COMMIT" <<'EOF'
set -euo pipefail
TGT_DIR="$1"
BUNDLE_PATH="$2"
REF_NAME="$3"
COMMIT="$4"

cd "$TGT_DIR"
git bundle verify "$BUNDLE_PATH" >/dev/null
git fetch -q "$BUNDLE_PATH" "$REF_NAME"
git checkout -q --detach "$COMMIT"

for req in docker-compose.yml scripts/deploy.sh scripts/cc.sh; do
    [[ -f "$req" ]] || { echo "STOP: в доставленном коде отсутствует обязательный файл '$req'" >&2; exit 1; }
done
chmod +x scripts/*.sh
EOF

STEP=4.2
DATE_UTC="$(date -u +%FT%T)"
NOTE="Код доставлен через git bundle с исходного сервера"
OUTPUT="method=local_git; ref=${CODE_REF}; commit=${TARGET_COMMIT:0:12}"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

#### Вариант В (`code_delivery.method = no_git`)

**Место выполнения:** исходный сервер, Bash.

```bash
(
set -euo pipefail

TARGET_DIR="⚠️**<target.project_dir>**"
SOURCE_PROJECT_DIR="⚠️**<source.project_dir>**"
CODE_DELIVERY_METHOD="⚠️**<code_delivery.method>**"
TARGET_SSH_PORT="⚠️**<target.ssh.port>**"
TARGET_SSH_USER="⚠️**<target.ssh.user>**"
TARGET_SSH_HOST="⚠️**<target.ssh.host>**"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    SOURCE_PROJECT_DIR "$SOURCE_PROJECT_DIR" \
    CODE_DELIVERY_METHOD "$CODE_DELIVERY_METHOD" \
    TARGET_SSH_PORT "$TARGET_SSH_PORT" \
    TARGET_SSH_USER "$TARGET_SSH_USER" \
    TARGET_SSH_HOST "$TARGET_SSH_HOST"

[[ "$CODE_DELIVERY_METHOD" == "no_git" ]] \
    || { echo "STOP: выбран Вариант В (no_git), но CODE_DELIVERY_METHOD='$CODE_DELIVERY_METHOD'" >&2; exit 25; }

rsync -az --delete \
    --include='.env.example' \
    --exclude='.git/' \
    --exclude='.env*' \
    --exclude='data/' \
    --exclude='.venv/' \
    --exclude='venv/' \
    --exclude='__pycache__/' \
    --exclude='*.pyc' \
    -e "ssh -p $TARGET_SSH_PORT -o BatchMode=yes -o ConnectTimeout=10" \
    "${SOURCE_PROJECT_DIR\%/}/" "${TARGET_SSH_USER}@${TARGET_SSH_HOST}:${TARGET_DIR%/}/"

ssh -p "$TARGET_SSH_PORT" -o BatchMode=yes -o ConnectTimeout=10 \
    "${TARGET_SSH_USER}@${TARGET_SSH_HOST}" bash -s -- "$TARGET_DIR" <<'EOF'
set -euo pipefail
cd "$1"
for req in docker-compose.yml scripts/deploy.sh scripts/cc.sh; do
    [[ -f "$req" ]] || { echo "STOP: в доставленном коде отсутствует обязательный файл '$req'" >&2; exit 1; }
done
chmod +x scripts/*.sh
EOF

STEP=4.2
DATE_UTC="$(date -u +%FT%T)"
NOTE="Код синхронизирован с исходного сервера через rsync"
OUTPUT="method=no_git; target=${TARGET_SSH_HOST}:${TARGET_DIR}"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

**Ожидаемый результат:** Код проекта целевой версии развёрнут в `target.project_dir` (для `remote_git` и `local_git` — в состоянии `detached HEAD` на точном коммите `code_delivery.ref`; для `no_git` — синхронизирован без перезаписи целевых `.env*` и каталога `data/`), подтверждено наличие `docker-compose.yml`, `scripts/deploy.sh`, `scripts/cc.sh` и выставлены права `+x` на `scripts/*.sh`.

**Условия остановки:** Несоответствие выбранного варианта значению `code_delivery.method`, недоступность удалённого репозитория или исходного сервера по SSH, отсутствие ветки/тега/коммита `code_delivery.ref`, повреждение `git bundle` либо отсутствие обязательных файлов стека (`docker-compose.yml`, `scripts/deploy.sh`, `scripts/cc.sh`).

### 4.3. Доставка и настройка конфигурации окружения (`.env` и `.htpasswd`)

#### 4.3.1.А. Доставка файлов `.env*` (`migration.mode = initial`)

**Место выполнения:** исходный сервер, Bash.

```bash
(
set -euo pipefail

TARGET_DIR="/srv/apps/fish_workshop_portal"
SOURCE_PROJECT_DIR="/home/kali/projects/fish_workshop_portal"
MIGRATION_MODE="initial"
APP_ENV="production"
TARGET_SSH_PORT="22"
TARGET_SSH_USER="uralsfish"
TARGET_SSH_HOST="95.181.154.236"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    SOURCE_PROJECT_DIR "$SOURCE_PROJECT_DIR" \
    MIGRATION_MODE "$MIGRATION_MODE" \
    APP_ENV "$APP_ENV" \
    TARGET_SSH_PORT "$TARGET_SSH_PORT" \
    TARGET_SSH_USER "$TARGET_SSH_USER" \
    TARGET_SSH_HOST "$TARGET_SSH_HOST"

if [ "$MIGRATION_MODE" != "initial" ]; then
    echo "STOP: выбран шаг 4.3.1.А (initial), но MIGRATION_MODE='$MIGRATION_MODE'" >&2
    exit 25
fi

case "$APP_ENV" in
    development|staging|production) ;;
    *) echo "STOP: APP_ENV='$APP_ENV', ожидается 'development', 'staging' или 'production'" >&2; exit 25 ;;
esac

cd "$SOURCE_PROJECT_DIR"
if [ ! -f ".env" ] || [ ! -f ".env.${APP_ENV}" ]; then
    echo "STOP: на исходном сервере требуются оба файла: .env и .env.${APP_ENV} (ADR-011)" >&2
    exit 1
fi

rsync -az --chmod=F600 \
    --include='.env' \
    --include=".env.${APP_ENV}" \
    --exclude='*' \
    -e "ssh -p $TARGET_SSH_PORT -o BatchMode=yes -o ConnectTimeout=10" \
    "${SOURCE_PROJECT_DIR%/}/" "${TARGET_SSH_USER}@${TARGET_SSH_HOST}:${TARGET_DIR%/}/"

ssh -p "$TARGET_SSH_PORT" -o BatchMode=yes -o ConnectTimeout=10 \
    "${TARGET_SSH_USER}@${TARGET_SSH_HOST}" bash -s -- "$TARGET_DIR" "$APP_ENV" <<'EOF'
set -euo pipefail
cd "$1"
APP_ENV="$2"
[[ -f ".env" && -f ".env.${APP_ENV}" ]] \
    || { echo "STOP: на целевой сервер должны быть доставлены оба файла: .env и .env.${APP_ENV} (ADR-011)" >&2; exit 1; }
shopt -s nullglob
for f in .env .env.*; do
    [[ "$f" == ".env.example" ]] && continue
    chmod 600 "$f"
done
shopt -u nullglob
EOF

STEP=4.3.1
DATE_UTC="$(date -u +%FT%T)"
NOTE="Файлы окружения доставлены на целевой сервер"
OUTPUT="mode=initial; app_env=${APP_ENV}; state=pushed from source (edit target-specific values before 4.3.2)"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

#### 4.3.1.Б. Сверка ключей файлов `.env*` (`migration.mode = update`)

**Место выполнения:** целевой сервер, Bash.

```bash
(
set -euo pipefail

TARGET_DIR="/srv/apps/fish_workshop_portal"
MIGRATION_MODE="update"
APP_ENV="production"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    MIGRATION_MODE "$MIGRATION_MODE" \
    APP_ENV "$APP_ENV"

[[ "$MIGRATION_MODE" == "update" ]] \
    || { echo "STOP: выбран шаг 4.3.1.Б (update), но MIGRATION_MODE='$MIGRATION_MODE'" >&2; exit 25; }

case "$APP_ENV" in
    development|staging|production) ;;
    *) echo "STOP: APP_ENV='$APP_ENV', ожидается 'development', 'staging' или 'production'" >&2; exit 25 ;;
esac

cd "$TARGET_DIR"
[[ -f ".env" && -f ".env.${APP_ENV}" ]] \
    || { echo "STOP: на целевом сервере должны существовать оба файла: .env и .env.${APP_ENV} при mode=update (ADR-011)" >&2; exit 1; }

shopt -s nullglob
for f in .env .env.*; do
    [[ "$f" == ".env.example" ]] && continue
    chmod 600 "$f"
done
shopt -u nullglob

if [[ -f ".env.example" ]]; then
    MISSING_KEYS="$(python3 - "$APP_ENV" <<'PY'
import re, sys
from pathlib import Path

app_env = sys.argv[1]
key_re = re.compile(r'^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=')

def read_keys(path: Path) -> set[str]:
    keys = set()
    if not path.is_file():
        return keys
    for line in path.read_text(encoding='utf-8').splitlines():
        s = line.strip()
        if not s or s.startswith('#'):
            continue
        m = key_re.match(s)
        if m:
            keys.add(m.group(1))
    return keys

example_keys = read_keys(Path('.env.example'))
present_keys = read_keys(Path('.env')) | read_keys(Path(f'.env.{app_env}'))
missing = sorted(example_keys - present_keys)
if missing:
    print('\n'.join(missing))
PY
)"
[[ -z "$MISSING_KEYS" ]] \
        || { echo "STOP: в целевых .env / .env.${APP_ENV} отсутствуют новые ключи из .env.example:"$'\n'"$MISSING_KEYS" >&2; exit 1; }
fi

STEP=4.3.1
DATE_UTC="$(date -u +%FT%T)"
NOTE="Файлы окружения подготовлены"
OUTPUT="mode=update; app_env=${APP_ENV}; state=preserved and verified against .env.example"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

*(При `migration.mode = initial` перед запуском `4.3.2` проверьте целевые значения с соблюдением ADR-011: в базовом `.env` — креды и адрес БД (`DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`, без `POSTGRES_*`); в `.env.<APP_ENV>` — `APP_ENV`, `CANONICAL_HOST`, `LE_EMAIL`, секреты приложения и `BASIC_AUTH_USER` / `BASIC_AUTH_PASSWORD` для закрытых зон Nginx, без кредов БД и `POSTGRES_*`)*

#### 4.3.2. Генерация `.htpasswd` из `.env*` и валидация конфигурации стека

**Место выполнения:** целевой сервер, Bash / Zsh.

```bash
(
set -euo pipefail

TARGET_DIR="/srv/apps/fish_workshop_portal"
MIGRATION_MODE="update"
APP_ENV="production"

FORCE_HTPASSWD="${FORCE_HTPASSWD:-0}"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    MIGRATION_MODE "$MIGRATION_MODE" \
    APP_ENV "$APP_ENV"

cd "$TARGET_DIR"

HTPASSWD_FILE="$TARGET_DIR/data/nginx-dynamic/.htpasswd"
HTPASSWD_STATE="preserved"

if [[ "$MIGRATION_MODE" == "initial" || ! -s "$HTPASSWD_FILE" || "$FORCE_HTPASSWD" == "1" ]]; then
    command -v htpasswd >/dev/null 2>&1 \
        || { echo "STOP: утилита htpasswd не найдена (пакет apache2-utils)" >&2; exit 1; }

    CREDS="$(python3 - "$APP_ENV" <<'PY'
import re, sys
from pathlib import Path

app_env = sys.argv[1]
kv_re = re.compile(r'^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$')
env_map: dict[str, str] = {}

for fname in ('.env', f'.env.{app_env}'):
    p = Path(fname)
    if not p.is_file():
        continue
    for line in p.read_text(encoding='utf-8').splitlines():
        s = line.strip()
        if not s or s.startswith('#'):
            continue
        m = kv_re.match(s)
        if not m:
            continue
        k, v = m.group(1), m.group(2).strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        env_map[k] = v

user = env_map.get('BASIC_AUTH_USER', '')
pwd = env_map.get('BASIC_AUTH_PASSWORD', '')
if not user or not pwd:
    sys.exit(2)
sys.stdout.write(f"{user}\n{pwd}")
PY
)" || { echo "STOP: в .env или .env.${APP_ENV} не заданы BASIC_AUTH_USER и BASIC_AUTH_PASSWORD" >&2; exit 1; }

    AUTH_USER="$(printf '%s' "$CREDS" | sed -n '1p')"
    AUTH_PASS="$(printf '%s' "$CREDS" | sed -n '2p')"

    HTPASSWD_TMP="$(mktemp "${HTPASSWD_FILE}.tmp.XXXXXX")"
    trap 'rm -f "${HTPASSWD_TMP:-}"' EXIT
    printf '%s\n' "$AUTH_PASS" | htpasswd -ciB "$HTPASSWD_TMP" "$AUTH_USER" >/dev/null
    NGINX_GID="${NGINX_WORKER_GID:-101}"
    if [[ "${EUID}" -eq 0 ]]; then
        chown "0:${NGINX_GID}" "$HTPASSWD_TMP"
    else
        sudo -n chgrp "${NGINX_GID}" "$HTPASSWD_TMP" \
            || { echo "STOP: не удалось назначить группу GID=${NGINX_GID} для .htpasswd (ADR-012)" >&2; exit 1; }
    fi
    chmod 640 "$HTPASSWD_TMP"
    mv -f "$HTPASSWD_TMP" "$HTPASSWD_FILE"
    trap - EXIT
    unset CREDS AUTH_USER AUTH_PASS HTPASSWD_TMP
    HTPASSWD_STATE="generated"
fi

APP_ENV="$APP_ENV" APP_IMAGE_TAG="${APP_IMAGE_TAG:-check}" ./scripts/cc.sh config -q

STEP=4.3.2
DATE_UTC="$(date -u +%FT%T)"
NOTE="Файл .htpasswd готов, конфигурация Compose и Nginx провалидирована"
OUTPUT="htpasswd=${HTPASSWD_STATE}; config=ok"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

**Ожидаемый результат:** Файлы `.env` и `.env.<APP_ENV>` имеют права `0600` (при `initial` скопированы с исходного сервера и адаптированы под целевое окружение; при `update` сохранены без перезаписи и сверены с `.env.example`); файл `data/nginx-dynamic/.htpasswd` атомарно сгенерирован из `BASIC_AUTH_USER` / `BASIC_AUTH_PASSWORD` (права `0640`, группа worker-процесса Nginx); команда `./scripts/cc.sh config -q` завершилась без ошибок.

**Условия остановки:** Отсутствие `.env*` на исходном (при `initial`) или целевом (при `update`) сервере; наличие незаполненных новых ключей из `.env.example` при `update`; отсутствие `BASIC_AUTH_USER` / `BASIC_AUTH_PASSWORD` при генерации `.htpasswd` или ошибка валидации `./scripts/cc.sh config -q`.

### 4.4. Доставка или сборка Docker-образов

*(Выполняется строго один вариант в соответствии со значением `migration.config.yaml: images.method` — `registry`, `build` или `transfer`. Во всех вариантах инфраструктурные образы стека подтягиваются из registry через `./scripts/cc.sh pull`, чтобы к моменту cutover все образы находились в локальном кэше Docker)*

#### Вариант А (`images.method = registry`)

**Место выполнения:** целевой сервер, Bash.

```bash
(
set -euo pipefail

TARGET_DIR="⚠️**<target.project_dir>**"
APP_ENV="⚠️**<application.app_env>**"
IMAGES_METHOD="⚠️**<images.method>**"
APP_IMAGE_TAG="⚠️**<images.app_tag>**"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    APP_ENV "$APP_ENV" \
    IMAGES_METHOD "$IMAGES_METHOD" \
    APP_IMAGE_TAG "$APP_IMAGE_TAG"

[[ "$IMAGES_METHOD" == "registry" ]] \
    || { echo "STOP: выбран Вариант А (registry), но IMAGES_METHOD='$IMAGES_METHOD'" >&2; exit 25; }

cd "$TARGET_DIR"

APP_IMAGE="$(APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" ./scripts/cc.sh config --images \
    | awk -v tag=":${APP_IMAGE_TAG}" 'length($0) >= length(tag) && substr($0, length($0)-length(tag)+1) == tag {print; exit}')"
[[ -n "$APP_IMAGE" ]] \
    || { echo "STOP: не удалось определить образ приложения с тегом ':${APP_IMAGE_TAG}' из docker-compose.yml" >&2; exit 1; }

APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" ./scripts/cc.sh pull

while IFS= read -r img; do
    [[ -z "$img" ]] && continue
    docker image inspect "$img" >/dev/null 2>&1 \
        || { echo "STOP: обязательный образ стека '$img' отсутствует в локальном Docker" >&2; exit 1; }
done < <(APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" ./scripts/cc.sh config --images)

APP_IMAGE_ID="$(docker image inspect --format '{{.Id}}' "$APP_IMAGE")"

STEP=4.4
DATE_UTC="$(date -u +%FT%T)"
NOTE="Образ приложения и базовые образы стека загружены из registry"
OUTPUT="method=registry; app_image=${APP_IMAGE}; id=${APP_IMAGE_ID:0:19}"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

#### Вариант Б (`images.method = build`)

**Место выполнения:** целевой сервер, Bash.

```bash
(
set -euo pipefail

TARGET_DIR="/srv/apps/fish_workshop_portal"
APP_ENV="production"
IMAGES_METHOD="build"
APP_IMAGE_TAG="0.1.18"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    APP_ENV "$APP_ENV" \
    IMAGES_METHOD "$IMAGES_METHOD" \
    APP_IMAGE_TAG "$APP_IMAGE_TAG"

[[ "$IMAGES_METHOD" == "build" ]] \
    || { echo "STOP: выбран Вариант Б (build), но IMAGES_METHOD='$IMAGES_METHOD'" >&2; exit 25; }

cd "$TARGET_DIR"

APP_IMAGE="$(APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" ./scripts/cc.sh config --images \
    | awk -v tag=":${APP_IMAGE_TAG}" 'length($0) >= length(tag) && substr($0, length($0)-length(tag)+1) == tag {print; exit}')"
[[ -n "$APP_IMAGE" ]] \
    || { echo "STOP: не удалось определить образ приложения с тегом ':${APP_IMAGE_TAG}' из docker-compose.yml" >&2; exit 1; }

APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" ./scripts/cc.sh build
APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" ./scripts/cc.sh pull --ignore-buildable --policy missing
if [[ "$APP_ENV" == "production" ]]; then
    APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" ./scripts/cc.sh --profile tls pull --policy missing certbot
fi

CONFIG_ARGS=(config --images)
[[ "$APP_ENV" == "production" ]] && CONFIG_ARGS=(--profile tls config --images)

while IFS= read -r img; do
    [[ -z "$img" ]] && continue
    docker image inspect "$img" >/dev/null 2>&1 \
        || { echo "STOP: обязательный образ стека '$img' отсутствует в локальном Docker" >&2; exit 1; }
done < <(APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" ./scripts/cc.sh "${CONFIG_ARGS[@]}")

APP_IMAGE_ID="$(docker image inspect --format '{{.Id}}' "$APP_IMAGE")"

STEP=4.4
DATE_UTC="$(date -u +%FT%T)"
NOTE="Базовые образы загружены, образ приложения собран на целевом сервере"
OUTPUT="method=build; app_image=${APP_IMAGE}; id=${APP_IMAGE_ID:0:19}"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

#### Вариант В (`images.method = transfer`)

**Место выполнения:** исходный сервер, Bash.

```bash
(
set -euo pipefail

TARGET_DIR="⚠️**<target.project_dir>**"
APP_ENV="⚠️**<application.app_env>**"
IMAGES_METHOD="⚠️**<images.method>**"
APP_IMAGE_TAG="⚠️**<images.app_tag>**"
TARGET_SSH_PORT="⚠️**<target.ssh.port>**"
TARGET_SSH_USER="⚠️**<target.ssh.user>**"
TARGET_SSH_HOST="⚠️**<target.ssh.host>**"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    APP_ENV "$APP_ENV" \
    IMAGES_METHOD "$IMAGES_METHOD" \
    APP_IMAGE_TAG "$APP_IMAGE_TAG" \
    TARGET_SSH_PORT "$TARGET_SSH_PORT" \
    TARGET_SSH_USER "$TARGET_SSH_USER" \
    TARGET_SSH_HOST "$TARGET_SSH_HOST"

[[ "$IMAGES_METHOD" == "transfer" ]] \
    || { echo "STOP: выбран Вариант В (transfer), но IMAGES_METHOD='$IMAGES_METHOD'" >&2; exit 25; }

APP_IMAGE="$(
    ssh -p "$TARGET_SSH_PORT" -o BatchMode=yes -o ConnectTimeout=10 \
        "${TARGET_SSH_USER}@${TARGET_SSH_HOST}" bash -s -- "$TARGET_DIR" "$APP_ENV" "$APP_IMAGE_TAG" <<'EOF'
set -euo pipefail
cd "$1"
APP_ENV="$2" APP_IMAGE_TAG="$3" ./scripts/cc.sh config --images \
    | awk -v tag=":${3}" 'length($0) >= length(tag) && substr($0, length($0)-length(tag)+1) == tag {print; exit}'
EOF
)"

[[ -n "$APP_IMAGE" ]] \
    || { echo "STOP: не удалось определить образ приложения с тегом ':${APP_IMAGE_TAG}' из docker-compose.yml" >&2; exit 1; }

docker image inspect "$APP_IMAGE" >/dev/null 2>&1 \
    || { echo "STOP: образ '$APP_IMAGE' не найден в Docker на исходном сервере" >&2; exit 1; }

TS="$(date -u +%Y%m%dT%H%M%SZ)_$$"
SRC_ARCHIVE="/tmp/app_image_${TS}.tar.gz"
TGT_ARCHIVE="/tmp/app_image_${TS}.tar.gz"

cleanup() {
    rm -f "${SRC_ARCHIVE:-}"
    ssh -p "$TARGET_SSH_PORT" -o BatchMode=yes -o ConnectTimeout=5 \
        "${TARGET_SSH_USER}@${TARGET_SSH_HOST}" "rm -f '${TGT_ARCHIVE:-}'" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker save "$APP_IMAGE" | gzip -1 > "$SRC_ARCHIVE"
SRC_SHA256="$(sha256sum "$SRC_ARCHIVE" | awk '{print $1}')"

rsync -az -e "ssh -p $TARGET_SSH_PORT -o BatchMode=yes -o ConnectTimeout=10" \
    "$SRC_ARCHIVE" "${TARGET_SSH_USER}@${TARGET_SSH_HOST}:${TGT_ARCHIVE}"

APP_IMAGE_ID="$(
    ssh -p "$TARGET_SSH_PORT" -o BatchMode=yes -o ConnectTimeout=10 \
        "${TARGET_SSH_USER}@${TARGET_SSH_HOST}" bash -s -- "$TARGET_DIR" "$APP_ENV" "$APP_IMAGE_TAG" "$APP_IMAGE" "$TGT_ARCHIVE" "$SRC_SHA256" <<'EOF'
set -euo pipefail
TGT_DIR="$1"
APP_ENV="$2"
APP_IMAGE_TAG="$3"
APP_IMAGE="$4"
TGT_ARCHIVE="$5"
SRC_SHA256="$6"

TGT_SHA256="$(sha256sum "$TGT_ARCHIVE" | awk '{print $1}')"
[[ "$SRC_SHA256" == "$TGT_SHA256" ]] \
    || { echo "STOP: не совпала контрольная сумма архива образа (src=$SRC_SHA256, tgt=$TGT_SHA256)" >&2; exit 1; }

gunzip -c "$TGT_ARCHIVE" | docker load >/dev/null
rm -f "$TGT_ARCHIVE"

cd "$TGT_DIR"
APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" ./scripts/cc.sh build cert-init
APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" ./scripts/cc.sh pull --ignore-buildable --policy missing
if [[ "$APP_ENV" == "production" ]]; then
    APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" ./scripts/cc.sh --profile tls pull --policy missing certbot
fi

CONFIG_ARGS=(config --images)
[[ "$APP_ENV" == "production" ]] && CONFIG_ARGS=(--profile tls config --images)

while IFS= read -r img; do
    [[ -z "$img" ]] && continue
    docker image inspect "$img" >/dev/null 2>&1 \
        || { echo "STOP: обязательный образ стека '$img' отсутствует в локальном Docker" >&2; exit 1; }
done < <(APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" ./scripts/cc.sh "${CONFIG_ARGS[@]}")

docker image inspect --format '{{.Id}}' "$APP_IMAGE"
EOF
)"

STEP=4.4
DATE_UTC="$(date -u +%FT%T)"
NOTE="Образ приложения перенесён с источника, базовые образы загружены из registry"
OUTPUT="method=transfer; app_image=${APP_IMAGE}; id=${APP_IMAGE_ID:0:19}"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

**Ожидаемый результат:** Образ приложения с тегом `images.app_tag` и все инфраструктурные образы из `docker-compose.yml` (`postgres`, `redis`, `nginx`, `certbot` и др.) присутствуют в локальном кэше Docker на целевом сервере; при `method = transfer` контрольная сумма архива совпала, а временные файлы `.tar.gz` удалены на обоих серверах.

**Условия остановки:** Несоответствие выбранного варианта значению `images.method`, отсутствие авторизации/доступа к container registry (для `registry` или базовых образов), ошибка сборки (`build`), отсутствие образа `images.app_tag` на исходном сервере или несовпадение `sha256sum` при переносе (`transfer`).

## 5. Перенос файловых хранилищ

*(Перенос данных БД между серверами выведен за рамки процедуры согласно разделу 1, поэтому шаги блокировки записи и снятия дампа БД на исходном сервере исключены. Если в `migration.config.yaml` отсутствуют элементы `storage.items` с `transfer: true`, раздел 5 пропускается полностью)*

### 5.1. Перенос выбранных файловых хранилищ

**Место выполнения:** исходный сервер, Bash.

*(Выполняется по одному запуску на каждый элемент `migration.config.yaml: storage.items[id=...]`, у которого `transfer: true`, например `data/ssl` или `data/letsencrypt`. При отсутствии элементов с `transfer: true` шаг пропускается)*

```bash
(
set -euo pipefail

TARGET_DIR="⚠️**<target.project_dir>**"
SOURCE_PROJECT_DIR="⚠️**<source.project_dir>**"
TARGET_SSH_PORT="⚠️**<target.ssh.port>**"
TARGET_SSH_USER="⚠️**<target.ssh.user>**"
TARGET_SSH_HOST="⚠️**<target.ssh.host>**"
ITEM_ID="⚠️**<storage.items[id=...].id>**"
ITEM_TRANSFER="⚠️**<storage.items[id=...].transfer>**"
SRC_REL_PATH="⚠️**<storage.items[id=...].source_relative_path>**"
TGT_REL_PATH="⚠️**<storage.items[id=...].target_relative_path>**"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    SOURCE_PROJECT_DIR "$SOURCE_PROJECT_DIR" \
    TARGET_SSH_PORT "$TARGET_SSH_PORT" \
    TARGET_SSH_USER "$TARGET_SSH_USER" \
    TARGET_SSH_HOST "$TARGET_SSH_HOST" \
    ITEM_ID "$ITEM_ID" \
    ITEM_TRANSFER "$ITEM_TRANSFER" \
    SRC_REL_PATH "$SRC_REL_PATH" \
    TGT_REL_PATH "$TGT_REL_PATH"

case "$ITEM_TRANSFER" in
    true) ;;
    false)
        echo "5.1: для элемента '${ITEM_ID}' задано transfer=false — перенос пропускается."
        exit 0
        ;;
    *)
        echo "STOP: ITEM_TRANSFER='$ITEM_TRANSFER' для '${ITEM_ID}', ожидается 'true' или 'false'" >&2
        exit 25
        ;;
esac

[[ "$TARGET_DIR" == /* && "$SOURCE_PROJECT_DIR" == /* ]] \
    || { echo "STOP: TARGET_DIR и SOURCE_PROJECT_DIR должны быть абсолютными путями" >&2; exit 26; }

TARGET_DIR="${TARGET_DIR%/}"
SOURCE_PROJECT_DIR="${SOURCE_PROJECT_DIR%/}"
SRC_REL_PATH="${SRC_REL_PATH#./}"; SRC_REL_PATH="${SRC_REL_PATH%/}"
TGT_REL_PATH="${TGT_REL_PATH#./}"; TGT_REL_PATH="${TGT_REL_PATH%/}"

for rel in "$SRC_REL_PATH" "$TGT_REL_PATH"; do
    [[ -n "$rel" && "$rel" != /* && "$rel" != "." && ! "$rel" =~ (^|/)\.\.(/|$) ]] \
        || { echo "STOP: недопустимый относительный путь хранилища: '$rel'" >&2; exit 26; }
done

SRC_FULL_PATH="${SOURCE_PROJECT_DIR}/${SRC_REL_PATH}"
TGT_FULL_PATH="${TARGET_DIR}/${TGT_REL_PATH}"

SRC_TAR=(tar)
if [[ "${EUID}" -ne 0 ]]; then
    SRC_TAR=(sudo -n tar)
    sudo -n test -d "$SRC_FULL_PATH" \
        || { echo "STOP: исходный каталог '$SRC_FULL_PATH' отсутствует или недоступен через sudo -n" >&2; exit 1; }
else
    [[ -d "$SRC_FULL_PATH" ]] \
        || { echo "STOP: исходный каталог '$SRC_FULL_PATH' отсутствует" >&2; exit 1; }
fi

ssh -p "$TARGET_SSH_PORT" -o BatchMode=yes -o ConnectTimeout=10 \
    "${TARGET_SSH_USER}@${TARGET_SSH_HOST}" bash -s -- "$TGT_FULL_PATH" "$ITEM_ID" <<'EOF'
set -euo pipefail
TGT_PATH="$1"
ITEM_ID="$2"

if [[ -d "$TGT_PATH" ]]; then
    if ! EXISTING_FILES="$(find "$TGT_PATH" -mindepth 1 -printf '%TY-%Tm-%Td %TH:%TM:%.2TS %TZ\t%y\t%s\t%P\n' 2>/dev/null)"; then
        if [[ "${EUID}" -ne 0 ]]; then
            EXISTING_FILES="$(sudo -n find "$TGT_PATH" -mindepth 1 -printf '%TY-%Tm-%Td %TH:%TM:%.2TS %TZ\t%y\t%s\t%P\n')"
        else
            echo "STOP: не удалось просканировать целевой каталог '$TGT_PATH'" >&2
            exit 1
        fi
    fi

    if [[ -n "$EXISTING_FILES" ]]; then
        echo "STOP: целевой каталог '$TGT_PATH' не пуст. Перенос элемента '${ITEM_ID}' остановлен во избежание перезаписи:" >&2
        printf '%s\n' "$EXISTING_FILES" >&2
        echo "Проверьте даты файлов. Для выполнения переноса предварительно очистите '$TGT_PATH' вручную либо установите transfer=false." >&2
        exit 1
    fi
elif [[ -e "$TGT_PATH" ]]; then
    echo "STOP: целевой путь '$TGT_PATH' существует и не является каталогом" >&2
    exit 1
fi

mkdir -p "$TGT_PATH"
EOF

TGT_QUOTED="$(printf '%q' "$TGT_FULL_PATH")"
"${SRC_TAR[@]}" --numeric-owner -cpf - -C "$SRC_FULL_PATH" . \
    | ssh -p "$TARGET_SSH_PORT" -o BatchMode=yes -o ConnectTimeout=10 \
        "${TARGET_SSH_USER}@${TARGET_SSH_HOST}" \
        "sh -c 'if [ \"\$(id -u)\" -eq 0 ]; then exec tar --numeric-owner -xpf - -C \"\$1\"; else exec sudo -n tar --numeric-owner -xpf - -C \"\$1\"; fi' _ ${TGT_QUOTED}"

STEP=5.1
DATE_UTC="$(date -u +%FT%T)"
NOTE="Файловое хранилище перенесено с исходного сервера"
OUTPUT="id=${ITEM_ID}; src=${SRC_REL_PATH}; tgt=${TGT_REL_PATH}"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

**Ожидаемый результат:** Содержимое каталога `source_relative_path` перенесено в `target_relative_path` с сохранением владельцев и прав доступа (`UID`/`GID`, режимы `0600`/`0644`).

**Условия остановки:** Неподставленные или некорректные параметры пути, отсутствие исходного каталога, наличие существующих файлов в целевом каталоге (выводится список с датами модификации), ошибка SSH-доступа или отсутствие прав чтения/записи через `sudo -n tar`.

## 6. Применение миграций и запуск стека

*(Шаги `6.1`, `6.2` и `6.2.1` предыдущей редакции исключены: подготовка каталогов и тома `pgdata` выполняется на шаге `2.7`, проверка конфигурации — на `4.3.2`, а оркестрация сервисов БД, кэша, миграций, статики, TLS и приложения делегирована в `scripts/deploy.sh`)*

### 6.1. Применение миграций и запуск стека (`deploy.sh`)

**Место выполнения:** целевой сервер, Bash.

*(Рекомендуется выполнять внутри `tmux`, чтобы обрыв SSH не прервал деплой. При `migration.mode = initial` и `app_env = production`: убедитесь, что в DNS настроены прямые A-записи (`DNS only`, без проксирования) для `<CANONICAL_HOST>` и `www.<CANONICAL_HOST>`, указывающие на внешний IPv4 целевого сервера, чтобы Let's Encrypt прошёл HTTP-01 challenge по `/.well-known/acme-challenge/*`.)*

```bash
(
set -euo pipefail

TARGET_DIR="/srv/apps/fish_workshop_portal"
MIGRATION_MODE="update"
APP_ENV="production"
APP_IMAGE_TAG="0.1.18"
IMAGES_METHOD="build"
ENABLE_WORKER="1"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    MIGRATION_MODE "$MIGRATION_MODE" \
    APP_ENV "$APP_ENV" \
    APP_IMAGE_TAG "$APP_IMAGE_TAG" \
    IMAGES_METHOD "$IMAGES_METHOD" \
    ENABLE_WORKER "$ENABLE_WORKER"

case "$MIGRATION_MODE" in
    initial|update) ;;
    *) echo "STOP: MIGRATION_MODE='$MIGRATION_MODE', ожидается 'initial' или 'update'" >&2; exit 25 ;;
esac

case "$APP_ENV" in
    development|staging|production) ;;
    *) echo "STOP: APP_ENV='$APP_ENV', ожидается 'development', 'staging' или 'production'" >&2; exit 25 ;;
esac

case "$IMAGES_METHOD" in
    registry|build|transfer) ;;
    *) echo "STOP: IMAGES_METHOD='$IMAGES_METHOD', ожидается 'registry', 'build' или 'transfer'" >&2; exit 25 ;;
esac

case "$ENABLE_WORKER" in
    0|1) ;;
    *) echo "STOP: ENABLE_WORKER='$ENABLE_WORKER', ожидается '0' или '1'" >&2; exit 25 ;;
esac

[[ "$TARGET_DIR" == /* ]] \
    || { echo "STOP: TARGET_DIR должен быть абсолютным путём: '$TARGET_DIR'" >&2; exit 26; }

cd "$TARGET_DIR"

# Очистка shell-переменных БД/Compose перед вызовом deploy.sh (ADR-011).
# CANONICAL_HOST и LE_EMAIL читаются скриптом из окружения / .env.<APP_ENV>.
clean_env_cmd=(
    env
    -u DB_NAME -u DB_USER -u DB_PASSWORD -u DB_HOST
    -u POSTGRES_DB -u POSTGRES_USER -u POSTGRES_PASSWORD
    -u COMPOSE_ENV_FILES -u COMPOSE_FILE
)

# Защита от смены мажора PostgreSQL при update до остановки живой СУБД.
if [[ "$MIGRATION_MODE" == "update" ]]; then
    PG_CID="$("${clean_env_cmd[@]}" APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" \
        ./scripts/cc.sh ps -q postgres | head -n 1)"
    if [[ -n "$PG_CID" ]]; then
        CUR_PG_IMG="$(docker inspect --format '{{.Config.Image}}' "$PG_CID")"
        CUR_PG_VER="$(docker run --rm --entrypoint postgres "$CUR_PG_IMG" --version \
            | tr -d '\r' | sed -E 's/^[^0-9]*([0-9]+).*/\1/')"
        TGT_PG_IMG="$("${clean_env_cmd[@]}" APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" \
            ./scripts/cc.sh config --images | grep -E '(^|/)postgres(:|$)' | head -n 1)"
        [[ -n "$TGT_PG_IMG" ]] \
            || { echo "STOP: не удалось определить целевой образ postgres из compose" >&2; exit 1; }
        TGT_PG_VER="$(docker run --rm --entrypoint postgres "$TGT_PG_IMG" --version \
            | tr -d '\r' | sed -E 's/^[^0-9]*([0-9]+).*/\1/')"
        [[ "$CUR_PG_VER" == "$TGT_PG_VER" ]] \
            || { echo "STOP: при mode=update смена мажора PostgreSQL ($CUR_PG_VER -> $TGT_PG_VER) запрещена" >&2; exit 1; }
    fi
fi

NGINX_WAS_RUNNING=0
HOST_NGINX_HASH=""
if [[ -f nginx/nginx.conf ]] && "${clean_env_cmd[@]}" APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" \
    ./scripts/cc.sh ps --status running --services | grep -qx nginx; then
    NGINX_WAS_RUNNING=1
    HOST_NGINX_HASH="$(sha256sum nginx/nginx.conf | awk '{print $1}')"
fi

BUILD_LOCAL_FLAG="0"
[[ "$IMAGES_METHOD" == "build" ]] && BUILD_LOCAL_FLAG="1"

"${clean_env_cmd[@]}" \
    APP_ENV="$APP_ENV" \
    APP_IMAGE_TAG="$APP_IMAGE_TAG" \
    BUILD_LOCAL="$BUILD_LOCAL_FLAG" \
    ENABLE_WORKER="$ENABLE_WORKER" \
    ./scripts/deploy.sh

# ADR-012: если nginx уже работал и nginx/nginx.conf сменил inode, пересоздаём контейнер,
# чтобы смонтировать актуальный файл (nginx -s reload перечитывает старый inode).
if [[ "$NGINX_WAS_RUNNING" -eq 1 && -n "$HOST_NGINX_HASH" ]]; then
    CTR_NGINX_HASH="$("${clean_env_cmd[@]}" APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" \
        ./scripts/cc.sh exec -T nginx sha256sum /etc/nginx/nginx.conf | awk '{print $1}')"
    if [[ "$HOST_NGINX_HASH" != "$CTR_NGINX_HASH" ]]; then
        "${clean_env_cmd[@]}" APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" \
            ./scripts/cc.sh run --rm --no-deps --entrypoint nginx nginx -t
        "${clean_env_cmd[@]}" APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" \
            ./scripts/cc.sh up -d --no-deps --force-recreate nginx

        nginx_ready=0
        for _ in $(seq 1 60); do
            NGINX_CID="$("${clean_env_cmd[@]}" APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" \
                ./scripts/cc.sh ps -q nginx | head -n 1)"
            if [[ -n "$NGINX_CID" ]] && [[ "$(docker inspect --format '{{.State.Health.Status}}' "$NGINX_CID" 2>/dev/null || true)" == "healthy" ]]; then
                nginx_ready=1
                break
            fi
            sleep 2
        done
        [[ "$nginx_ready" -eq 1 ]] \
            || { echo "STOP: контейнер nginx не перешёл в статус healthy после пересоздания" >&2; exit 1; } 
    fi
fi

STEP=6.1
DATE_UTC="$(date -u +%FT%T)"
NOTE="Миграции применены и стек запущен через deploy.sh"
OUTPUT="mode=${MIGRATION_MODE}; env=${APP_ENV}; tag=${APP_IMAGE_TAG}; worker=${ENABLE_WORKER}"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

**Ожидаемый результат:** Выполнены `migrate-job`, `static-publish-job` и `cert-init`, запущены/обновлены `postgres`, `redis`, `web` (по схеме `start-first`), опционально `worker` (`ENABLE_WORKER=1`) и `nginx` (с выпуском LE-сертификата в `production` и пересозданием `nginx` при изменении `nginx/nginx.conf`).

**Условия остановки:** Неподставленные параметры, несовпадение мажора PostgreSQL при `update`, сбой `preflight` или `deploy.sh`, либо ошибка валидации/здоровья `nginx` при обновлении `nginx.conf`.

## 7. Проверка готовности

### 7.1. Проверка статуса сервисов, одноразовых джобов и логов стека

**Место выполнения:** целевой сервер, Bash.

```bash
(
set -euo pipefail

TARGET_DIR="/srv/apps/fish_workshop_portal"
APP_ENV="production"
APP_IMAGE_TAG="0.1.18"
ENABLE_WORKER="1"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    APP_ENV "$APP_ENV" \
    APP_IMAGE_TAG "$APP_IMAGE_TAG" \
    ENABLE_WORKER "$ENABLE_WORKER"

case "$ENABLE_WORKER" in
    0|1) ;;
    *) echo "STOP: ENABLE_WORKER='$ENABLE_WORKER', ожидается '0' или '1'" >&2; exit 25 ;;
esac

[[ "$TARGET_DIR" == /* ]] \
    || { echo "STOP: TARGET_DIR должен быть абсолютным путём: '$TARGET_DIR'" >&2; exit 26; }

cd "$TARGET_DIR"

cc_cmd=(
    env
    -u DB_NAME -u DB_USER -u DB_PASSWORD -u DB_HOST
    -u POSTGRES_DB -u POSTGRES_USER -u POSTGRES_PASSWORD
    -u COMPOSE_ENV_FILES -u COMPOSE_FILE
    APP_ENV="$APP_ENV"
    APP_IMAGE_TAG="$APP_IMAGE_TAG"
    ./scripts/cc.sh
)

"${cc_cmd[@]}" ps -a

for svc in postgres redis web nginx; do
    cid="$("${cc_cmd[@]}" ps -q "$svc" | head -n 1)"
    [[ -n "$cid" ]] || { echo "STOP: отсутствует контейнер сервиса '$svc'" >&2; exit 1; }
    running="$(docker inspect --format '{{.State.Running}}' "$cid")"
    health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$cid")"
    [[ "$running" == "true" && "$health" == "healthy" ]] \
        || { echo "STOP: сервис '$svc' не готов (running=$running, health=$health)" >&2; exit 1; }
done

if [[ "$ENABLE_WORKER" == "1" ]]; then
    cid="$("${cc_cmd[@]}" ps -q worker | head -n 1)"
    [[ -n "$cid" ]] || { echo "STOP: отсутствует контейнер сервиса 'worker' при ENABLE_WORKER=1" >&2; exit 1; }
    running="$(docker inspect --format '{{.State.Running}}' "$cid")"
    health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$cid")"
    [[ "$running" == "true" && "$health" == "healthy" ]] \
        || { echo "STOP: сервис 'worker' не готов (running=$running, health=$health)" >&2; exit 1; }
    worker_state="healthy"
else
    worker_state="disabled"
fi

# Одноразовые джобы в deploy.sh запускаются с --rm, поэтому проверяем их артефакты/постусловия.
"${cc_cmd[@]}" exec -T web python manage.py migrate --check >/dev/null \
    || { echo "STOP: обнаружены неприменённые миграции БД (migrate-job)" >&2; exit 1; }
"${cc_cmd[@]}" exec -T nginx test -s /app/staticfiles/staticfiles.json \
    || { echo "STOP: отсутствует манифест статики /app/staticfiles/staticfiles.json (static-publish-job)" >&2; exit 1; }
"${cc_cmd[@]}" exec -T nginx sh -c 'test -s /etc/nginx/ssl/fullchain.pem && test -s /etc/nginx/ssl/privkey.pem' \
    || { echo "STOP: отсутствуют TLS-файлы в /etc/nginx/ssl/ (cert-init/certbot)" >&2; exit 1; }

LOG_SERVICES=(web nginx)
if [[ "$ENABLE_WORKER" == "1" ]]; then
    LOG_SERVICES+=(worker)
fi

"${cc_cmd[@]}" logs --no-color --tail=25 "${LOG_SERVICES[@]}"

STEP=7.1
DATE_UTC="$(date -u +%FT%T)"
NOTE="Статус сервисов, одноразовых джобов и логи проверены"
OUTPUT="env=${APP_ENV}; tag=${APP_IMAGE_TAG}; worker=${worker_state}; jobs=ok"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

**Ожидаемый результат:** Сервисы `postgres`, `redis`, `web`, `nginx` (и `worker` при `ENABLE_WORKER=1`) находятся в статусе `running` и `healthy`; подтверждены постусловия одноразовых джобов (нет неприменённых миграций, присутствует `staticfiles.json` и TLS-файлы в `/etc/nginx/ssl/`); выведены хвостовые логи ключевых сервисов.

**Условия остановки:** Неподставленные параметры, отсутствие контейнера, статус отличного от `healthy` у долгоживущего сервиса либо невыполнение постусловий миграций, статики или TLS.

### 7.2. Проверка внутреннего `/healthz/` и smoke-теста периметра Nginx/TLS

**Место выполнения:** целевой сервер, Bash.

```bash
(
set -euo pipefail

TARGET_DIR="/srv/apps/fish_workshop_portal"
APP_ENV="production"
APP_IMAGE_TAG="0.1.18"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    APP_ENV "$APP_ENV" \
    APP_IMAGE_TAG "$APP_IMAGE_TAG"

[[ "$TARGET_DIR" == /* ]] \
    || { echo "STOP: TARGET_DIR должен быть абсолютным путём: '$TARGET_DIR'" >&2; exit 26; }

cd "$TARGET_DIR"

ENV_FILE=".env.${APP_ENV}"
[[ -f "$ENV_FILE" ]] \
    || { echo "STOP: файл окружения '$ENV_FILE' не найден" >&2; exit 1; }

CANONICAL_HOST="$(
    python3 - "$ENV_FILE" <<'PY'
import re, sys
from pathlib import Path

kv_re = re.compile(r'^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$')
val = ""
for line in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines():
    s = line.strip()
    if not s or s.startswith("#"):
        continue
    m = kv_re.match(s)
    if m and m.group(1) == "CANONICAL_HOST":
        v = m.group(2).strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        val = v
sys.stdout.write(val)
PY
)"
: "${CANONICAL_HOST:=uralsfish.ru}"

cc_cmd=(
    env
    -u DB_NAME -u DB_USER -u DB_PASSWORD -u DB_HOST
    -u POSTGRES_DB -u POSTGRES_USER -u POSTGRES_PASSWORD
    -u COMPOSE_ENV_FILES -u COMPOSE_FILE
    APP_ENV="$APP_ENV"
    APP_IMAGE_TAG="$APP_IMAGE_TAG"
    ./scripts/cc.sh
)

# 1. Внутренняя проверка /healthz/ внутри контейнера web (без редиректов и внешнего прокси)
"${cc_cmd[@]}" exec -T web python - "http://127.0.0.1:8000/healthz/" "$CANONICAL_HOST" <<'PY'
import sys
import urllib.error
import urllib.request

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

url, host = sys.argv[1:]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
request = urllib.request.Request(url, headers={"Host": host})
try:
    with opener.open(request, timeout=5) as response:
        status = response.status
except urllib.error.HTTPError as exc:
    status = exc.code
    exc.close()
except (urllib.error.URLError, OSError, ValueError) as exc:
    print(f"STOP 7.2: транспортная ошибка /healthz/: {exc}", file=sys.stderr)
    sys.exit(70)

if status != 200:
    print(f"STOP 7.2: ожидался HTTP 200 на /healthz/, получено {status}", file=sys.stderr)
    sys.exit(71)
PY

# 2. Внешний smoke-тест периметра Nginx/TLS через SNI (--resolve на loopback)
(
unset HTTP_PROXY HTTPS_PROXY http_proxy https_proxy

code="$(curl -ksS --resolve "${CANONICAL_HOST}:443:127.0.0.1" -o /dev/null -w '%{http_code}' \
    "https://${CANONICAL_HOST}/healthz/")"
[[ "$code" == "404" ]] \
    || { echo "STOP 7.2: внешний /healthz/ вернул $code (ожидалось 404)" >&2; exit 71; }

code="$(curl -ksS --resolve "${CANONICAL_HOST}:443:127.0.0.1" -o /dev/null -w '%{http_code}' \
    "https://${CANONICAL_HOST}/exchange/")"
[[ "$code" == "404" ]] \
    || { echo "STOP 7.2: внешний /exchange/ вернул $code (ожидалось 404)" >&2; exit 71; }

hdrs="$(curl -ksS -D - --resolve "${CANONICAL_HOST}:443:127.0.0.1" -o /dev/null \
    "https://${CANONICAL_HOST}/admin/")"
code="$(printf '%s\n' "$hdrs" | awk 'NR==1 {sub(/\r$/, ""); print $2}')"
[[ "$code" == "401" ]] \
    || { echo "STOP 7.2: /admin/ без credentials вернул $code (ожидалось 401 Basic Auth)" >&2; exit 71; }
printf '%s\n' "$hdrs" | grep -qi '^www-authenticate:.*basic' \
    || { echo "STOP 7.2: /admin/ вернул 401 без WWW-Authenticate: Basic (ADR-012)" >&2; exit 71; }

BASIC_CREDS="$(
    python3 - "$APP_ENV" <<'PY'
import re, sys
from pathlib import Path

app_env = sys.argv[1]
kv_re = re.compile(r'^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$')
env_map: dict[str, str] = {}
for fname in (".env", f".env.{app_env}"):
    p = Path(fname)
    if not p.is_file():
        continue
    for line in p.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = kv_re.match(s)
        if not m:
            continue
        k, v = m.group(1), m.group(2).strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        env_map[k] = v
u, pw = env_map.get("BASIC_AUTH_USER", ""), env_map.get("BASIC_AUTH_PASSWORD", "")
if not u or not pw:
    sys.exit(2)
esc = f"{u}:{pw}".replace("\\", "\\\\").replace('"', '\\"')
sys.stdout.write(f'user = "{esc}"\n')
PY
)" || { echo "STOP 7.2: не найдены BASIC_AUTH_USER/BASIC_AUTH_PASSWORD для проверки /admin/ (ADR-012)" >&2; exit 71; }

code="$(printf '%s' "$BASIC_CREDS" | curl -ksS -K - --resolve "${CANONICAL_HOST}:443:127.0.0.1" -o /dev/null -w '%{http_code}' \
    "https://${CANONICAL_HOST}/admin/")"
unset BASIC_CREDS
[[ "$code" =~ ^(200|301|302)$ ]] \
    || { echo "STOP 7.2: /admin/ с валидными credentials вернул $code (ожидалось 200/301/302; проверьте права .htpasswd)" >&2; exit 71; }

code="$(curl -ksS --resolve "${CANONICAL_HOST}:443:127.0.0.1" -o /dev/null -w '%{http_code}' \
    "https://${CANONICAL_HOST}/")"
[[ "$code" =~ ^(200|301|302)$ ]] \
    || { echo "STOP 7.2: корневой / вернул $code (ожидалось 200/301/302)" >&2; exit 71; }
)

STEP=7.2
DATE_UTC="$(date -u +%FT%T)"
NOTE="Внутренний /healthz/ и периметр Nginx/TLS проверены"
OUTPUT="host=${CANONICAL_HOST}; healthz=200(in)/404(out); exchange=404; admin=401+auth_ok"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

**Ожидаемый результат:** Внутри контейнера `web` эндпоинт `/healthz/` возвращает `200`; снаружи через `nginx` по `https://<CANONICAL_HOST>` с SNI закрыты `/healthz/` (`404`) и `/exchange/` (`404`), `/admin/` требует Basic Auth (`401`), а `/` отвечает `200`, `301` или `302`.

**Условия остановки:** Неподставленные параметры, отсутствие `.env.<APP_ENV>`, транспортная ошибка или код отличного от `200` внутри `web` по `/healthz/`, либо несоответствие ожидаемым HTTP-кодам на периметре `nginx`.

### 7.3. Ввод в эксплуатацию `worker` и фиксация тега релиза

**Место выполнения:** целевой сервер, Bash.

(Выполняется после успешного прохождения шагов `7.1` и `7.2`. Проверка и настройка регламентных задач `cron` выполняются на шаге `7.4`.)*

```bash
(
set -euo pipefail

TARGET_DIR="/srv/apps/fish_workshop_portal"
APP_ENV="production"
APP_IMAGE_TAG="0.1.18"
ENABLE_WORKER="1"
MIGRATION_MODE="update"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    MIGRATION_MODE "$MIGRATION_MODE" \
    APP_ENV "$APP_ENV" \
    APP_IMAGE_TAG "$APP_IMAGE_TAG" \
    ENABLE_WORKER "$ENABLE_WORKER"

case "$MIGRATION_MODE" in
    initial|update) ;;
    *) echo "STOP: MIGRATION_MODE='$MIGRATION_MODE', ожидается 'initial' или 'update'" >&2; exit 25 ;;
esac

case "$ENABLE_WORKER" in
    0|1) ;;
    *) echo "STOP: ENABLE_WORKER='$ENABLE_WORKER', ожидается '0' или '1'" >&2; exit 25 ;;
esac

[[ "$TARGET_DIR" == /* ]] \
    || { echo "STOP: TARGET_DIR должен быть абсолютным путём: '$TARGET_DIR'" >&2; exit 26; }

cd "$TARGET_DIR"

cc_cmd=(
    env
    -u DB_NAME -u DB_USER -u DB_PASSWORD -u DB_HOST
    -u POSTGRES_DB -u POSTGRES_USER -u POSTGRES_PASSWORD
    -u COMPOSE_ENV_FILES -u COMPOSE_FILE
    APP_ENV="$APP_ENV"
    APP_IMAGE_TAG="$APP_IMAGE_TAG"
    ./scripts/cc.sh
)

if [[ "$ENABLE_WORKER" == "1" ]]; then
    cid="$("${cc_cmd[@]}" ps -q worker | head -n 1)"
    [[ -n "$cid" ]] || { echo "STOP 7.3: контейнер 'worker' не найден при ENABLE_WORKER=1" >&2; exit 1; }
    running="$(docker inspect --format '{{.State.Running}}' "$cid")"
    health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$cid")"
    [[ "$running" == "true" && "$health" == "healthy" ]] \
        || { echo "STOP 7.3: 'worker' не готов (running=$running, health=$health)" >&2; exit 1; }
    "${cc_cmd[@]}" logs --no-color --tail=15 worker
    worker_status="active(healthy)"
else
    worker_status="disabled"
fi

STEP=7.3
DATE_UTC="$(date -u +%FT%T)"
NOTE="Релиз введён в эксплуатацию, тег зафиксирован как точка отката"
OUTPUT="mode=${MIGRATION_MODE}; env=${APP_ENV}; tag=${APP_IMAGE_TAG}; worker=${worker_status}"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

**Ожидаемый результат:** Состояние `worker` проверено согласно `ENABLE_WORKER`; в журнале зафиксирован активный `APP_IMAGE_TAG` для последующих обновлений и откатов.

**Условия остановки:** Неподставленные параметры или неготовый/отсутствующий контейнер `worker` при `ENABLE_WORKER=1`.

### 7.3.5. Подготовка резервного копирования на Яндекс.Диск (`rclone` + `7z`)

**Место выполнения:** целевой сервер, Bash (под пользователем `target.ssh.user`).

*(Выполняется после шага `7.3` и перед `7.4` в обоих режимах `initial` и `update`. При `backup_remote.type=none` шаг пропускается с записью в журнал. При `backup_remote.type=yandex`: проверяет наличие `rclone` и `7z` из шага `2.6`, проверяет `rclone.conf` и `archive.pass` в каталоге `backup_remote.config_relative_dir`, инициализирует целевой каталог на Яндекс.Диске и при отсутствии создаёт первичный реестр `data/backup_yadisk/backup_files.list`.)*

#### Одноразовая настройка `rclone.conf` и `archive.pass` (только при первом подключении)

Выполняется, если на сервере отсутствуют `rclone.conf` или `archive.pass`. Установка `rclone` на локальной машине **не требуется** — используется SSH-туннель до целевого сервера.

**Предусловия:**
* У целевого аккаунта Яндекса активированы **Яндекс Почта** и **Яндекс.Диск** (без почтового ящика API Диска вернёт `403`).
* В `/etc/ssh/sshd_config` на целевом сервере не запрещён локальный проброс портов (`AllowTcpForwarding` не равен `no`; по умолчанию в Ubuntu разрешён).

**Порядок действий:**

#### 1А. **Место выполнения:** исходный сервер, Bash.

```bash
(
set -euo pipefail

TARGET_HOST="95.181.154.236"
TARGET_PORT="22"
TARGET_USER="uralsfish"
RCLONE_AUTH_PORT="53682"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_HOST "$TARGET_HOST" \
    TARGET_PORT "$TARGET_PORT" \
    TARGET_USER "$TARGET_USER" \
    RCLONE_AUTH_PORT "$RCLONE_AUTH_PORT"

[[ "$TARGET_PORT" =~ ^[0-9]+$ ]] \
    || { echo "STOP 7.3.5: TARGET_PORT должен быть целым числом: '$TARGET_PORT'" >&2; exit 26; }
[[ "$RCLONE_AUTH_PORT" =~ ^[0-9]+$ ]] \
    || { echo "STOP 7.3.5: RCLONE_AUTH_PORT должен быть целым числом: '$RCLONE_AUTH_PORT'" >&2; exit 26; }

ssh -o ExitOnForwardFailure=yes \
    -p "$TARGET_PORT" \
    -L "${RCLONE_AUTH_PORT}:127.0.0.1:${RCLONE_AUTH_PORT}" \
    "${TARGET_USER}@${TARGET_HOST}"
)
```
*(Флаг `-L 53682:127.0.0.1:53682` перенаправляет обращение локального браузера к `127.0.0.1:53682` по SSH-каналу в процесс `rclone` на сервере.)*

#### 1Б. **Место выполнения:** машнина оператора, PowerShell.

```
PowerShell
& {
    Set-StrictMode -Version Latest
    $ErrorActionPreference = 'Stop'

    $TARGET_HOST      = "95.181.154.236"
    $TARGET_PORT      = "22"
    $TARGET_USER      = "uralsfish"
    $RCLONE_AUTH_PORT = "53682"
    $PROXY_JUMP       = "" # пусто = прямое подключение; или "user@source_host" (при доступе только через исходный сервер)

    function Assert-Vars {
        param([System.Collections.IDictionary]$Vars)
        foreach ($k in $Vars.Keys) {
            $val = [string]$Vars[$k]
            if ([string]::IsNullOrWhiteSpace($val) -or $val -match '⚠️|<|>|\[|\]|\*\*') {
                throw "STOP 7.3.5 (code 26): $k не подставлена: '$val'"
            }
        }
    }

    Assert-Vars ([ordered]@{
        TARGET_HOST      = $TARGET_HOST
        TARGET_PORT      = $TARGET_PORT
        TARGET_USER      = $TARGET_USER
        RCLONE_AUTH_PORT = $RCLONE_AUTH_PORT
    })

    if ($PROXY_JUMP -match '⚠️|<|>|\[|\]|\*\*') {
        throw "STOP 7.3.5 (code 26): PROXY_JUMP содержит плейсхолдер: '$PROXY_JUMP'"
    }
    if ($TARGET_PORT -notmatch '^\d+$') {
        throw "STOP 7.3.5 (code 26): TARGET_PORT должен быть целым числом: '$TARGET_PORT'"
    }
    if ($RCLONE_AUTH_PORT -notmatch '^\d+$') {
        throw "STOP 7.3.5 (code 26): RCLONE_AUTH_PORT должен быть целым числом: '$RCLONE_AUTH_PORT'"
    }
    if (-not (Get-Command ssh -ErrorAction SilentlyContinue)) {
        throw "STOP 7.3.5 (code 73): OpenSSH-клиент (ssh) не найден в PATH"
    }

    $sshArgs = @(
        '-o', 'ExitOnForwardFailure=yes',
        '-p', $TARGET_PORT,
        '-L', "${RCLONE_AUTH_PORT}:127.0.0.1:${RCLONE_AUTH_PORT}"
    )
    if (-not [string]::IsNullOrWhiteSpace($PROXY_JUMP)) {
        $sshArgs += @('-J', $PROXY_JUMP)
    }
    $sshArgs += "${TARGET_USER}@${TARGET_HOST}"

    & ssh @sshArgs
}
```

2. **В этой SSH-сессии на целевом сервере** создайте каталог секретов и запустите мастер настройки `rclone` (подставьте `backup_remote.config_relative_dir`):

```bash
(
set -euo pipefail

TARGET_USER="uralsfish"
BACKUP_CONFIG_REL_DIR=".config/uralsfish"

[[ "$(id -un)" == "$TARGET_USER" ]] \
    || { echo "STOP 7.3.5: выполните под пользователем '$TARGET_USER'" >&2; exit 73; }

BACKUP_CONFIG_DIR="/home/${TARGET_USER}/${BACKUP_CONFIG_REL_DIR%/}"
[[ -d "$BACKUP_CONFIG_DIR" && -w "$BACKUP_CONFIG_DIR" ]] \
    || { echo "STOP 7.3.5: каталог '$BACKUP_CONFIG_DIR' отсутствует — выполните шаг 2.7" >&2; exit 73; }

rclone config --config "${BACKUP_CONFIG_DIR}/rclone.conf"
)
```
   В интерактивном меню создайте один remote `yandex`:
   * `n` (New remote) → `name>`: `yandex`
   * `Storage>`: `yandex`
   * `client_id>`: *Enter* (оставить пустым)
   * `client_secret>`: *Enter* (оставить пустым)
   * `Edit advanced config?`: `n`
   * `Use web browser to automatically authenticate rclone with remote?`: `y`

   Сервер напечатает ссылку вида `http://127.0.0.1:53682/auth?state=...` и будет ждать отклика.

3. **В локальном браузере** (предпочтительно в окне инкогнито, чтобы не привязать личный аккаунт):
   * Откройте скопированную ссылку `http://127.0.0.1:53682/auth?state=...`.
   * Войдите в целевой аккаунт Яндекса и нажмите **«Разрешить»**.
   * В терминале сервера появится `Got code`, затем завершите мастер: `Keep this "yandex" remote?`: `y` → `q` (Quit config).

4. **На целевом сервере** сгенерируйте пароль для `.7z`-архивов (если `archive.pass` ещё не создан) и проверьте доступ к Яндекс.Диску:
```bash
(
set -euo pipefail

TARGET_USER="uralsfish"
BACKUP_CONFIG_REL_DIR=".config/uralsfish"

[[ "$(id -un)" == "$TARGET_USER" ]] \
    || { echo "STOP 7.3.5: выполните под пользователем '$TARGET_USER'" >&2; exit 73; }

BACKUP_CONFIG_DIR="/home/${TARGET_USER}/${BACKUP_CONFIG_REL_DIR%/}"
RCLONE_CONF="${BACKUP_CONFIG_DIR}/rclone.conf"
PASS_FILE="${BACKUP_CONFIG_DIR}/archive.pass"

[[ -d "$BACKUP_CONFIG_DIR" && -w "$BACKUP_CONFIG_DIR" ]] \
    || { echo "STOP 7.3.5: каталог '$BACKUP_CONFIG_DIR' отсутствует — выполните шаг 2.7" >&2; exit 73; }

chmod 600 "$RCLONE_CONF"
rclone about yandex: --config "$RCLONE_CONF"

if [[ ! -f "$PASS_FILE" ]]; then
    (umask 077 && openssl rand -hex 24 > "$PASS_FILE")
    echo "=== СОХРАНИТЕ ПАРОЛЬ В МЕНЕДЖЕР ПАРОЛЕЙ (больше не выводится) ==="
    cat "$PASS_FILE"
fi
chmod 600 "$PASS_FILE"
)
```
*(Команда `openssl rand -hex 24` генерирует 48 случайных hex-символов без спецсимволов оболочки. Без этого пароля распаковать архивы с Яндекс.Диска при аварии невозможно — обязательно сохраните его локально вне сервера.)*

*Проверка:* `rclone about yandex:` вывел квоту `Total / Used / Free` без ошибок `401`/`403`; оба файла в `${HOME}/.config/uralsfish/` имеют права `600`. После настройки эту туннельную SSH-сессию можно закрыть.

#### Основная процедура шага `7.3.5`

```bash
(
set -euo pipefail

TARGET_DIR="/srv/apps/fish_workshop_portal"
TARGET_USER="uralsfish"
MIGRATION_MODE="update"
BACKUP_REMOTE_TYPE="yandex"
BACKUP_CONFIG_REL_DIR=".config/uralsfish"
RCLONE_REMOTE="yandex:uralsfish-backups/"
RETENTION_DAYS="30"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    TARGET_USER "$TARGET_USER" \
    MIGRATION_MODE "$MIGRATION_MODE" \
    BACKUP_REMOTE_TYPE "$BACKUP_REMOTE_TYPE"

case "$MIGRATION_MODE" in
    initial|update) ;;
    *) echo "STOP: MIGRATION_MODE='$MIGRATION_MODE', ожидается 'initial' или 'update'" >&2; exit 25 ;;
esac

case "$BACKUP_REMOTE_TYPE" in
    none|yandex) ;;
    *) echo "STOP: BACKUP_REMOTE_TYPE='$BACKUP_REMOTE_TYPE', ожидается 'none' или 'yandex'" >&2; exit 25 ;;
esac

[[ "$(id -un)" == "$TARGET_USER" ]] \
    || { echo "STOP 7.3.5: шаг должен выполняться от '$TARGET_USER', текущий пользователь: '$(id -un)'" >&2; exit 73; }

if [[ "$BACKUP_REMOTE_TYPE" == "none" ]]; then
    STEP=7.3.5
    DATE_UTC="$(date -u +%FT%T)"
    NOTE="Внешнее резервное копирование отключено (backup_remote.type=none), шаг пропущен"
    OUTPUT="mode=${MIGRATION_MODE}; backup_remote=none; skipped=true"
    printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
    exit 0
fi

check_vars \
    BACKUP_CONFIG_REL_DIR "$BACKUP_CONFIG_REL_DIR" \
    RCLONE_REMOTE "$RCLONE_REMOTE" \
    RETENTION_DAYS "$RETENTION_DAYS"

[[ "$BACKUP_CONFIG_REL_DIR" != /* && "$BACKUP_CONFIG_REL_DIR" != *..* ]] \
    || { echo "STOP 7.3.5: BACKUP_CONFIG_REL_DIR должен быть относительным путём без '..': '$BACKUP_CONFIG_REL_DIR'" >&2; exit 26; }

[[ "$RCLONE_REMOTE" == *: || "$RCLONE_REMOTE" == */ ]] \
    || { echo "STOP 7.3.5: RCLONE_REMOTE должен оканчиваться на ':' или '/': '$RCLONE_REMOTE'" >&2; exit 26; }

[[ "$RETENTION_DAYS" =~ ^[0-9]+$ ]] \
    || { echo "STOP 7.3.5: RETENTION_DAYS должен быть целым числом: '$RETENTION_DAYS'" >&2; exit 26; }

BACKUP_CONFIG_DIR="/home/${TARGET_USER}/${BACKUP_CONFIG_REL_DIR%/}"
RCLONE_CONF="${BACKUP_CONFIG_DIR}/rclone.conf"
PASS_FILE="${BACKUP_CONFIG_DIR}/archive.pass"

# 1. Проверка наличия rclone и 7z (устанавливаются на шаге 2.6)
for bin in rclone 7z; do
    command -v "$bin" >/dev/null 2>&1 \
        || { echo "STOP 7.3.5: утилита '$bin' не найдена — выполните шаг 2.6" >&2; exit 73; }
done

# 2. Проверка наличия и прав файлов секретов
[[ -d "$BACKUP_CONFIG_DIR" && -w "$BACKUP_CONFIG_DIR" ]] \
    || { echo "STOP 7.3.5: каталог '$BACKUP_CONFIG_DIR' отсутствует — выполните шаг 2.7" >&2; exit 73; }
[[ -f "$RCLONE_CONF" && -r "$RCLONE_CONF" ]] \
    || { echo "STOP 7.3.5: не найден конфиг '$RCLONE_CONF' — выполните одноразовую настройку выше и повторите шаг" >&2; exit 73; }
[[ -f "$PASS_FILE" && -r "$PASS_FILE" ]] \
    || { echo "STOP 7.3.5: не найден файл пароля '$PASS_FILE' — выполните одноразовую настройку выше и повторите шаг" >&2; exit 73; }

PASS_LINE="$(awk 'NR==1 {sub(/\r$/, ""); print}' "$PASS_FILE")"
[[ -n "$PASS_LINE" ]] \
    || { echo "STOP 7.3.5: файл пароля '$PASS_FILE' пуст" >&2; exit 73; }

chmod 700 "$BACKUP_CONFIG_DIR"
chmod 600 "$RCLONE_CONF" "$PASS_FILE"

# 3. Проверка подключения к Яндекс.Диску и инициализация каталога архивов
rclone mkdir "$RCLONE_REMOTE" --config "$RCLONE_CONF"
rclone lsf "$RCLONE_REMOTE" --config "$RCLONE_CONF" >/dev/null

# 4. Проверка рабочей директории (из шага 2.7) и создание первичного реестра файлов (только при отсутствии)
WORK_DIR="${TARGET_DIR}/data/backup_yadisk"
STAGING_DIR="${WORK_DIR}/tmp"
LIST_FILE="${WORK_DIR}/backup_files.list"
for d in "$WORK_DIR" "$STAGING_DIR"; do
    [[ -d "$d" && -w "$d" ]] \
        || { echo "STOP 7.3.5: каталог '$d' отсутствует или недоступен на запись — выполните шаг 2.7" >&2; exit 73; }
done

LIST_STATE="kept_existing"
if [[ ! -f "$LIST_FILE" ]]; then
    # Вставьте блок backup_remote.initial_files из docs/migration/migration.config.yaml между строками LIST
    cat > "$LIST_FILE" <<'LIST'
# Реестр абсолютных путей для включения в архив .7z (по одному пути на строку).
# Файл не перезаписывается при повторных прогонах update; отсутствующие пути пропускаются с WARNING.
/srv/apps/fish_workshop_portal/.env
/srv/apps/fish_workshop_portal/.env.production
/srv/apps/fish_workshop_portal/data/nginx-dynamic/.htpasswd
LIST
    chmod 600 "$LIST_FILE"
    LIST_STATE="created_initial"
fi

# 5. Аудит доступности путей из реестра (нечитаемые отмечаются предупреждением)
READABLE_COUNT=0
WARN_COUNT=0
while IFS= read -r raw_line || [[ -n "$raw_line" ]]; do
    line=${raw_line%$'\r'}
    line="${line#"${line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"
    [[ -z "$line" || "$line" == \#* ]] && continue
    if [[ "$line" == /* && -r "$line" ]]; then
        READABLE_COUNT=$((READABLE_COUNT + 1))
    else
        echo "WARNING 7.3.5: путь в $LIST_FILE некорректен или недоступен на чтение: '$line'" >&2
        WARN_COUNT=$((WARN_COUNT + 1))
    fi
done < "$LIST_FILE"

STEP=7.3.5
DATE_UTC="$(date -u +%FT%T)"
NOTE="Хранилище Яндекс.Диск (rclone + 7z) проверено, реестр файлов бэкапа готов"
OUTPUT="mode=${MIGRATION_MODE}; backup_remote=${BACKUP_REMOTE_TYPE}; remote=${RCLONE_REMOTE}; retention=${RETENTION_DAYS}d; list=${LIST_STATE}; readable=${READABLE_COUNT}; warnings=${WARN_COUNT}"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

**Ожидаемый результат:** При `backup_remote.type=none` в журнале зафиксирован штатный пропуск шага `7.3.5`. При `backup_remote.type=yandex` утилиты `rclone` и `7z` доступны, каталог секретов имеет права `700`, файлы `rclone.conf` и непустой `archive.pass` имеют права `600`, целевая папка `RCLONE_REMOTE` доступна на Яндекс.Диске, файл `${TARGET_DIR}/data/backup_yadisk/backup_files.list` существует (создан при первом запуске или сохранён при `update`), в журнале зафиксирована строка шага `7.3.5`.

**Условия остановки:** Неподставленные или некорректные параметры, запуск не от `target.ssh.user`, отсутствие `rclone`/`7z` (не пройден шаг `2.6`), отсутствие/пустота `rclone.conf` или `archive.pass`, ошибка доступа к `RCLONE_REMOTE`.

### 7.4. Проверка и настройка регламентных задач (`cron`)

**Место выполнения:** целевой сервер, Bash.

*(Выполняется после шага `7.3.5` в обоих режимах `initial` и `update`: проверяет активность `cron`, тестирует `./scripts/backup_db.sh`, при `backup_remote.type=yandex` тестирует `./scripts/backup_to_yadisk.sh` с подтверждением свежего `.7z`-архива на Яндекс.Диске, проверяет продление `certbot` + `./scripts/cc.sh reload-nginx` и `purge_unverified_users` в очищенном окружении `env -i`, а затем устанавливает или актуализирует управляемый блок в пользовательском `crontab`.)*

```bash
(
set -euo pipefail

TARGET_DIR="/srv/apps/fish_workshop_portal"
TARGET_USER="uralsfish"
APP_ENV="production"
APP_IMAGE_TAG="0.1.18"
MIGRATION_MODE="update"
BACKUP_REMOTE_TYPE="yandex"
BACKUP_CONFIG_REL_DIR=".config/uralsfish"
RCLONE_REMOTE="yandex:uralsfish-backups/"
RETENTION_DAYS="30"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    TARGET_USER "$TARGET_USER" \
    MIGRATION_MODE "$MIGRATION_MODE" \
    APP_ENV "$APP_ENV" \
    APP_IMAGE_TAG "$APP_IMAGE_TAG" \
    BACKUP_REMOTE_TYPE "$BACKUP_REMOTE_TYPE"

case "$MIGRATION_MODE" in
    initial|update) ;;
    *) echo "STOP: MIGRATION_MODE='$MIGRATION_MODE', ожидается 'initial' или 'update'" >&2; exit 25 ;;
esac

case "$APP_ENV" in
    development|staging|production) ;;
    *) echo "STOP: APP_ENV='$APP_ENV', ожидается 'development', 'staging' или 'production'" >&2; exit 25 ;;
esac

case "$BACKUP_REMOTE_TYPE" in
    none|yandex) ;;
    *) echo "STOP: BACKUP_REMOTE_TYPE='$BACKUP_REMOTE_TYPE', ожидается 'none' или 'yandex'" >&2; exit 25 ;;
esac

[[ "$TARGET_DIR" == /* ]] \
    || { echo "STOP: TARGET_DIR должен быть абсолютным путём: '$TARGET_DIR'" >&2; exit 26; }

[[ "$(id -un)" == "$TARGET_USER" ]] \
    || { echo "STOP 7.4: шаг должен выполняться от '$TARGET_USER', текущий пользователь: '$(id -un)'" >&2; exit 74; }

BACKUP_CONFIG_DIR=""
if [[ "$BACKUP_REMOTE_TYPE" == "yandex" ]]; then
    check_vars \
        BACKUP_CONFIG_REL_DIR "$BACKUP_CONFIG_REL_DIR" \
        RCLONE_REMOTE "$RCLONE_REMOTE" \
        RETENTION_DAYS "$RETENTION_DAYS"
    [[ "$BACKUP_CONFIG_REL_DIR" != /* && "$BACKUP_CONFIG_REL_DIR" != *..* ]] \
        || { echo "STOP 7.4: BACKUP_CONFIG_REL_DIR должен быть относительным путём без '..': '$BACKUP_CONFIG_REL_DIR'" >&2; exit 26; }
    [[ "$RCLONE_REMOTE" == *: || "$RCLONE_REMOTE" == */ ]] \
        || { echo "STOP 7.4: RCLONE_REMOTE должен оканчиваться на ':' или '/': '$RCLONE_REMOTE'" >&2; exit 26; }
    [[ "$RETENTION_DAYS" =~ ^[0-9]+$ ]] \
        || { echo "STOP 7.4: RETENTION_DAYS должен быть целым числом: '$RETENTION_DAYS'" >&2; exit 26; }
    BACKUP_CONFIG_DIR="/home/${TARGET_USER}/${BACKUP_CONFIG_REL_DIR%/}"
fi

cd "$TARGET_DIR"

# 1. Проверка системной службы cron и часового пояса хоста
systemctl is-active --quiet cron \
    || { echo "STOP 7.4: служба cron не активна (проверьте systemctl status cron)" >&2; exit 74; }
echo "=== Часовой пояс хоста: $(date) ==="

# 2. Проверка наличия и прав исполнения регламентных скриптов
REQUIRED_SCRIPTS=(scripts/cc.sh scripts/backup_db.sh)
if [[ "$BACKUP_REMOTE_TYPE" == "yandex" ]]; then
    REQUIRED_SCRIPTS+=(scripts/backup_to_yadisk.sh)
fi
for job_script in "${REQUIRED_SCRIPTS[@]}"; do
    [[ -x "$job_script" ]] \
        || { echo "STOP 7.4: скрипт '$job_script' отсутствует или не исполняемый" >&2; exit 74; }
done

CRON_PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

# 3. Контрольный запуск в очищенном окружении cron (env -i)
echo "=== Проверка scripts/backup_db.sh ==="
env -i HOME="$HOME" PATH="$CRON_PATH" \
    APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" \
    "${TARGET_DIR}/scripts/backup_db.sh"
[[ -n "$(find "${TARGET_DIR}/data/backups" -maxdepth 1 -type f -name '*.dump' -mmin -5 -size +0c -print -quit)" ]] \
    || { echo "STOP 7.4: не найден свежий непустой дамп БД в ${TARGET_DIR}/data/backups" >&2; exit 74; }

if [[ "$BACKUP_REMOTE_TYPE" == "yandex" ]]; then
    echo "=== Проверка scripts/backup_to_yadisk.sh ==="
    env -i HOME="$HOME" PATH="$CRON_PATH" \
        TARGET_DIR="$TARGET_DIR" \
        BACKUP_CONFIG_DIR="$BACKUP_CONFIG_DIR" \
        RCLONE_REMOTE="$RCLONE_REMOTE" \
        RETENTION_DAYS="$RETENTION_DAYS" \
        "${TARGET_DIR}/scripts/backup_to_yadisk.sh"

    TODAY_ARCHIVE="uralsfish_$(date -u +%F).7z"
    rclone lsf "$RCLONE_REMOTE" --config "${BACKUP_CONFIG_DIR}/rclone.conf" \
        | grep -Fxq "$TODAY_ARCHIVE" \
        || { echo "STOP 7.4: архив '${TODAY_ARCHIVE}' не подтверждён в '${RCLONE_REMOTE}'" >&2; exit 74; }
fi

echo "=== Проверка продления TLS (--dry-run) и reload-nginx ==="
env -i HOME="$HOME" PATH="$CRON_PATH" \
    APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" \
    "${TARGET_DIR}/scripts/cc.sh" --profile tls run --rm certbot renew --dry-run
env -i HOME="$HOME" PATH="$CRON_PATH" \
    APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" \
    "${TARGET_DIR}/scripts/cc.sh" reload-nginx

echo "=== Проверка очистки неподтвержденных пользователей (purge_unverified_users) ==="
env -i HOME="$HOME" PATH="$CRON_PATH" \
    APP_ENV="$APP_ENV" APP_IMAGE_TAG="$APP_IMAGE_TAG" \
    "${TARGET_DIR}/scripts/cc.sh" --profile worker exec -T worker python manage.py purge_unverified_users

# 4. Идемпотентная установка/обновление управляемого блока в пользовательском crontab
EXISTING_CRON="$(crontab -l 2>/dev/null || true)"
UPDATED_CRON="$(
    EXISTING_CRON="$EXISTING_CRON" python3 - \
        "$TARGET_DIR" "$APP_ENV" "$APP_IMAGE_TAG" "$CRON_PATH" \
        "$BACKUP_REMOTE_TYPE" "$BACKUP_CONFIG_DIR" "$RCLONE_REMOTE" "$RETENTION_DAYS" <<'PY'
import os
import shlex
import sys

(
    target_dir,
    app_env,
    app_tag,
    cron_path,
    backup_remote_type,
    backup_config_dir,
    rclone_remote,
    retention_days,
) = sys.argv[1:9]

begin = "# BEGIN fish_workshop_portal"
end = "# END fish_workshop_portal"

lines = os.environ.get("EXISTING_CRON", "").splitlines()
kept = []
inside = False
for line in lines:
    if line.strip() == begin:
        inside = True
        continue
    if line.strip() == end:
        inside = False
        continue
    if not inside:
        kept.append(line)

while kept and not kept[-1].strip():
    kept.pop()

if backup_remote_type == "yandex":
    lock_file = shlex.quote(f"{target_dir}/data/backup_yadisk/backup.lock")
    backup_job = (
        f'15 3 * * * /usr/bin/flock -n {lock_file} '
        f'/usr/bin/env PATH="{cron_path}" '
        f'APP_ENV={shlex.quote(app_env)} '
        f'APP_IMAGE_TAG={shlex.quote(app_tag)} '
        f'TARGET_DIR={shlex.quote(target_dir)} '
        f'BACKUP_CONFIG_DIR={shlex.quote(backup_config_dir)} '
        f'RCLONE_REMOTE={shlex.quote(rclone_remote)} '
        f'RETENTION_DAYS={shlex.quote(retention_days)} '
        f'/bin/bash -c \'set -euo pipefail; "$1/scripts/backup_db.sh" && "$1/scripts/backup_to_yadisk.sh"\' '
        f'_ {shlex.quote(target_dir)} 2>&1 | logger -t fish-backup'
    )
else:
    backup_job = (
        f'15 3 * * * /usr/bin/env PATH="{cron_path}" '
        f'APP_ENV={shlex.quote(app_env)} APP_IMAGE_TAG={shlex.quote(app_tag)} '
        f'{shlex.quote(target_dir)}/scripts/backup_db.sh 2>&1 | logger -t fish-backup'
    )

block = [
    begin,
    backup_job,
    f'20 4,16 * * * /usr/bin/env PATH="{cron_path}" APP_ENV={app_env} APP_IMAGE_TAG={app_tag} /bin/bash -c \'cd "$1" && ./scripts/cc.sh --profile tls run --rm certbot renew --quiet && ./scripts/cc.sh reload-nginx\' _ {target_dir} 2>&1 | logger -t fish-tls-renew',
    f'35 * * * * /usr/bin/env PATH="{cron_path}" APP_ENV={app_env} APP_IMAGE_TAG={app_tag} /bin/bash -c \'cd "$1" && ./scripts/cc.sh --profile worker exec -T worker python manage.py purge_unverified_users\' _ {target_dir} 2>&1 | logger -t fish-purge-unverified',
    end,
]

if kept:
    kept.append("")
kept.extend(block)
sys.stdout.write("\n".join(kept) + "\n")
PY
)"
printf '%s\n' "$UPDATED_CRON" | crontab -

echo "=== Пользовательский crontab ($(id -un)) ==="
crontab -l

STEP=7.4
DATE_UTC="$(date -u +%FT%T)"
NOTE="Регламентные задачи (бэкап БД, выгрузка backup_remote=${BACKUP_REMOTE_TYPE}, TLS renew, очистка неподтвержденных пользователей) проверены и настроены в cron"
OUTPUT="mode=${MIGRATION_MODE}; env=${APP_ENV}; tag=${APP_IMAGE_TAG}; cron=active; user_cron=ok; backup_remote=${BACKUP_REMOTE_TYPE}; purge_job=ok"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

**Ожидаемый результат:** Служба `cron` активна; контрольные прогоны `backup_db.sh`, (при `yandex`) `backup_to_yadisk.sh` с подтверждением `uralsfish_YYYY-MM-DD.7z` в `RCLONE_REMOTE`, `--dry-run` продления TLS с `reload-nginx` и `purge_unverified_users` завершились без ошибок; в пользовательском `crontab` прописаны актуальный `APP_IMAGE_TAG` и цепочка бэкапа под `flock`; в журнале зафиксирована строка шага `7.4`.

**Условия остановки:** Неподставленные или некорректные параметры, запуск не от `target.ssh.user`, неактивная служба `cron`, отсутствие прав исполнения у регламентных скриптов, ошибка любого контрольного прогона в `env -i` или отсутствие сегодняшнего `.7z` на Яндекс.Диске при `backup_remote.type=yandex`.

## 8. Подтверждение или отказ релиза

*(Раздел применяется только при `migration.mode = update` после проверок Раздела 7. При `migration.mode = initial` процедура отката не применяется: при обнаружении проблемы устраняется её причина и повторно выполняется соответствующий шаг развёртывания.)*

### 8.1. Подтверждение релиза

**Место выполнения:** целевой сервер, Bash.

*(Выполняется, если проверки Раздела 7 пройдены успешно и решено закрепить новый релиз `APP_IMAGE_TAG` в эксплуатации.)*

```bash
(
set -euo pipefail

TARGET_DIR="/srv/apps/fish_workshop_portal"
APP_ENV="production"
APP_IMAGE_TAG="0.1.18"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    APP_ENV "$APP_ENV" \
    APP_IMAGE_TAG "$APP_IMAGE_TAG"

[[ "$TARGET_DIR" == /* ]] \
    || { echo "STOP: TARGET_DIR должен быть абсолютным путём: '$TARGET_DIR'" >&2; exit 26; }

cd "$TARGET_DIR"

STEP=8.1
DATE_UTC="$(date -u +%FT%T)"
NOTE="Релиз подтверждён и закреплён в эксплуатации"
OUTPUT="decision=confirmed; env=${APP_ENV}; tag=${APP_IMAGE_TAG}"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

**Ожидаемый результат:** В журнале зафиксировано подтверждение релиза `APP_IMAGE_TAG`; возврат к предыдущей версии не требуется.

**Условия остановки:** Неподставленные параметры.

---

### 8.2. Отказ от релиза: остановка новой версии и возврат на `PREV_IMAGE_TAG`

**Место выполнения:** целевой сервер, Bash.

*(Выполняется только при `migration.mode = update`, если принято решение отклонить новый релиз. Схема БД (Expand/Contract), тома данных и хешированная статика в `static_volume` сохраняются; контейнеры `web` и `worker` (если включён) переключаются на `PREV_IMAGE_TAG` из `$ROLLBACK_DIR/prev_release.env`.)*

```bash
(
set -euo pipefail

TARGET_DIR="⚠️**<target.project_dir>**"
ROLLBACK_DIR="⚠️**<journal.rollback_dir>**"
MIGRATION_MODE="⚠️**<migration.mode>**"
APP_ENV="⚠️**<application.app_env>**"
ENABLE_WORKER="⚠️**<application.enable_worker>**"

check_vars() {
    while [ "$#" -ge 2 ]; do
        v="$1"
        val="$2"
        shift 2
        case "$val" in
            ""|*'⚠️'*|*'<'*|*'>'*|*'['*|*']'*|*'**'*)
                echo "STOP: $v не подставлена: '$val'" >&2
                exit 26
                ;;
        esac
    done
}

check_vars \
    TARGET_DIR "$TARGET_DIR" \
    ROLLBACK_DIR "$ROLLBACK_DIR" \
    MIGRATION_MODE "$MIGRATION_MODE" \
    APP_ENV "$APP_ENV" \
    ENABLE_WORKER "$ENABLE_WORKER"

case "$MIGRATION_MODE" in
    update) ;;
    *) echo "STOP: шаг 8.2 выполняется только при MIGRATION_MODE='update' (получено '$MIGRATION_MODE')" >&2; exit 25 ;;
esac

case "$ENABLE_WORKER" in
    0|1) ;;
    *) echo "STOP: ENABLE_WORKER='$ENABLE_WORKER', ожидается '0' или '1'" >&2; exit 25 ;;
esac

[[ "$TARGET_DIR" == /* && "$ROLLBACK_DIR" == /* ]] \
    || { echo "STOP: TARGET_DIR и ROLLBACK_DIR должны быть абсолютными путями" >&2; exit 26; }

PREV_RELEASE_FILE="${ROLLBACK_DIR}/prev_release.env"
[[ -f "$PREV_RELEASE_FILE" ]] \
    || { echo "STOP: не найден файл предыдущего релиза '$PREV_RELEASE_FILE'" >&2; exit 1; }

PREV_IMAGE_TAG="$(
    python3 - "$PREV_RELEASE_FILE" <<'PY'
import re, sys
from pathlib import Path

kv_re = re.compile(r'^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$')
val = ""
for line in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines():
    s = line.strip()
    if not s or s.startswith("#"):
        continue
    m = kv_re.match(s)
    if m and m.group(1) == "PREV_IMAGE_TAG":
        v = m.group(2).strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        val = v
sys.stdout.write(val)
PY
)"

[[ -n "$PREV_IMAGE_TAG" ]] \
    || { echo "STOP: PREV_IMAGE_TAG не задан или пуст в '$PREV_RELEASE_FILE'" >&2; exit 1; }

cd "$TARGET_DIR"

cc_cmd=(
    env
    -u DB_NAME -u DB_USER -u DB_PASSWORD -u DB_HOST
    -u POSTGRES_DB -u POSTGRES_USER -u POSTGRES_PASSWORD
    -u COMPOSE_ENV_FILES -u COMPOSE_FILE
    ./scripts/cc.sh
)

# 1. Остановка и удаление контейнеров отклонённой версии
STOP_SERVICES=(web)
if [[ "$ENABLE_WORKER" == "1" ]]; then
    STOP_SERVICES+=(worker)
fi
APP_ENV="$APP_ENV" APP_IMAGE_TAG="$PREV_IMAGE_TAG" "${cc_cmd[@]}" stop "${STOP_SERVICES[@]}" || true
APP_ENV="$APP_ENV" APP_IMAGE_TAG="$PREV_IMAGE_TAG" "${cc_cmd[@]}" rm -f "${STOP_SERVICES[@]}" || true

# 2. Запуск предыдущей версии (PREV_IMAGE_TAG) и перечитывание апстримов в nginx
APP_ENV="$APP_ENV" APP_IMAGE_TAG="$PREV_IMAGE_TAG" "${cc_cmd[@]}" up -d --no-deps "${STOP_SERVICES[@]}"
APP_ENV="$APP_ENV" APP_IMAGE_TAG="$PREV_IMAGE_TAG" "${cc_cmd[@]}" reload-nginx

for svc in "${STOP_SERVICES[@]}"; do
    ready=0
    for _ in $(seq 1 60); do
        cid="$(APP_ENV="$APP_ENV" APP_IMAGE_TAG="$PREV_IMAGE_TAG" "${cc_cmd[@]}" ps -q "$svc" | head -n 1)"
        if [[ -n "$cid" ]]; then
            running="$(docker inspect --format '{{.State.Running}}' "$cid")"
            health="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$cid")"
            if [[ "$running" == "true" && "$health" == "healthy" ]]; then
                ready=1
                break
            fi
        fi
        sleep 2
    done
    [[ "$ready" -eq 1 ]] \
        || { echo "STOP 8.2: сервис '$svc' на теге '$PREV_IMAGE_TAG' не перешёл в healthy" >&2; exit 1; }
done

STEP=8.2
DATE_UTC="$(date -u +%FT%T)"
NOTE="Релиз отклонён; выполнен возврат на предыдущий тег образа"
OUTPUT="decision=rejected; env=${APP_ENV}; restored_tag=${PREV_IMAGE_TAG}; worker=${ENABLE_WORKER}"
printf '%s | %s | %s | %s\n' "$STEP" "$DATE_UTC" "$OUTPUT" "$NOTE"
)
```

**Ожидаемый результат:** Контейнеры отклонённой версии остановлены; сервисы `web` (и `worker` при `ENABLE_WORKER=1`) запущены на теге `PREV_IMAGE_TAG` и перешли в статус `healthy`; конфигурация `nginx` перечитана без перезапуска контейнера; при необходимости повторите проверки шагов `7.1` и `7.2`.

**Условия остановки:** Неподставленные параметры, запуск при `MIGRATION_MODE != update`, отсутствие файла `prev_release.env` или пустой `PREV_IMAGE_TAG`, либо непереход `web`/`worker` на старом теге в статус `healthy`.