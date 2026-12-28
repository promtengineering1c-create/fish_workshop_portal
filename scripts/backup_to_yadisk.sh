#!/usr/bin/env bash
set -euo pipefail
umask 077

TARGET_DIR="${TARGET_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
: "${BACKUP_CONFIG_DIR:?ERROR: переменная BACKUP_CONFIG_DIR не задана}"
: "${RCLONE_REMOTE:?ERROR: переменная RCLONE_REMOTE не задана}"
: "${RETENTION_DAYS:?ERROR: переменная RETENTION_DAYS не задана}"

[[ "$RETENTION_DAYS" =~ ^[0-9]+$ ]] \
    || { echo "ERROR: RETENTION_DAYS должен быть целым числом: '$RETENTION_DAYS'" >&2; exit 2; }

[[ "$RCLONE_REMOTE" == *: || "$RCLONE_REMOTE" == */ ]] \
    || { echo "ERROR: RCLONE_REMOTE должен оканчиваться на ':' или '/': '$RCLONE_REMOTE'" >&2; exit 2; }

for bin in rclone 7z; do
    command -v "$bin" >/dev/null 2>&1 \
        || { echo "ERROR: утилита '$bin' не найдена в PATH" >&2; exit 2; }
done

RCLONE_CONF="${BACKUP_CONFIG_DIR}/rclone.conf"
PASS_FILE="${BACKUP_CONFIG_DIR}/archive.pass"
[[ -r "$RCLONE_CONF" ]] \
    || { echo "ERROR: конфиг rclone недоступен на чтение: '$RCLONE_CONF'" >&2; exit 2; }
[[ -r "$PASS_FILE" ]] \
    || { echo "ERROR: файл пароля архива недоступен на чтение: '$PASS_FILE'" >&2; exit 2; }

ARCHIVE_PASS="$(awk 'NR==1 {sub(/\r$/, ""); print}' "$PASS_FILE")"
[[ -n "$ARCHIVE_PASS" ]] \
    || { echo "ERROR: файл пароля архива пуст: '$PASS_FILE'" >&2; exit 2; }

DB_BACKUP_DIR="${TARGET_DIR}/data/backups"
WORK_DIR="${TARGET_DIR}/data/backup_yadisk"
STAGING_ROOT="${WORK_DIR}/tmp"
LIST_FILE="${WORK_DIR}/backup_files.list"

[[ -d "$DB_BACKUP_DIR" ]] \
    || { echo "ERROR: каталог дампов БД не найден: '$DB_BACKUP_DIR'" >&2; exit 2; }

LATEST_DUMP="$(
    find "$DB_BACKUP_DIR" -maxdepth 1 -type f -name '*.dump' -size +0c -printf '%T@ %p\n' \
        | sort -nr \
        | awk 'NR==1 {sub(/^[^ ]+ /, ""); print}'
)"
[[ -n "$LATEST_DUMP" ]] \
    || { echo "ERROR: в '$DB_BACKUP_DIR' не найден непустой дамп *.dump" >&2; exit 2; }

install -d -m 700 "$WORK_DIR" "$STAGING_ROOT"
RUN_DIR="$(mktemp -d "${STAGING_ROOT}/run.XXXXXX")"
STAGE_DIR="${RUN_DIR}/stage"
trap 'chmod -R u+w "$RUN_DIR" 2>/dev/null || true; rm -rf "$RUN_DIR"' EXIT

mkdir -p "${STAGE_DIR}/db" "${STAGE_DIR}/files"

# 1. Подготовка свежего дампа БД (жёсткая ссылка без дублирования места, с fallback на cp)
DUMP_NAME="$(basename "$LATEST_DUMP")"
ln "$LATEST_DUMP" "${STAGE_DIR}/db/${DUMP_NAME}" 2>/dev/null \
    || cp -- "$LATEST_DUMP" "${STAGE_DIR}/db/${DUMP_NAME}"

# 2. Сбор доступных абсолютных путей из реестра backup_files.list
COPIED_FILES=0
if [[ -r "$LIST_FILE" ]]; then
    while IFS= read -r raw_line || [[ -n "$raw_line" ]]; do
        line="${raw_line%$'\r'}"
        line="${line#"${line%%[![:space:]]*}"}"
        line="${line%"${line##*[![:space:]]}"}"
        [[ -z "$line" || "$line" == \#* ]] && continue
        if [[ "$line" != /* ]]; then
            echo "WARNING: пропущен неабсолютный путь в $LIST_FILE: '$line'" >&2
            continue
        fi
        if [[ ! -r "$line" ]]; then
            echo "WARNING: путь отсутствует или недоступен на чтение, пропущен: '$line'" >&2
            continue
        fi
        cp -RL --parents -- "$line" "${STAGE_DIR}/files/"
        COPIED_FILES=$((COPIED_FILES + 1))
    done < "$LIST_FILE"
else
    echo "WARNING: реестр файлов не найден, в архив включён только дамп БД: '$LIST_FILE'" >&2
fi

# 3. Упаковка в единый запароленный .7z (AES-256 + шифрование заголовков) и проверка целостности
DATE="$(date -u +%F)"
ARCHIVE_NAME="uralsfish_${DATE}.7z"
TMP_ARCHIVE="${RUN_DIR}/${ARCHIVE_NAME}"

(
    cd "$STAGE_DIR"
    7z a -t7z -mhe=on -mx=0 -bd -y -p"$ARCHIVE_PASS" "$TMP_ARCHIVE" . >/dev/null
)
7z t -bd -y -p"$ARCHIVE_PASS" "$TMP_ARCHIVE" >/dev/null

# 4. Выгрузка на Яндекс.Диск (перезаписывает архив за текущую дату при повторном прогоне)
rclone copy "$TMP_ARCHIVE" "$RCLONE_REMOTE" \
    --config "$RCLONE_CONF" \
    --retries 3 \
    --stats-one-line \
    --log-level NOTICE

# 5. Ротация старых архивов на Яндекс.Диске (только после успешного rclone copy)
rclone delete "$RCLONE_REMOTE" \
    --include "uralsfish_*.7z" \
    --min-age "${RETENTION_DAYS}d" \
    --config "$RCLONE_CONF" \
    --log-level NOTICE

echo "OK: archive=${ARCHIVE_NAME}; dump=${DUMP_NAME}; extra_paths=${COPIED_FILES}; remote=${RCLONE_REMOTE}"
