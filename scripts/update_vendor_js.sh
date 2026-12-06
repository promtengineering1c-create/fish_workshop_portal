#!/usr/bin/env bash
# Скачивает или верифицирует вендорные JS из scripts/vendor_manifest.txt в web/static/js/vendor/.
# Требует GNU coreutils (sha256sum) или shasum (macOS).
# Использование:
#   ./scripts/update_vendor_js.sh            # скачать во временный файл, сверить SHA-256, атомарно заменить
#   ./scripts/update_vendor_js.sh --verify   # офлайн-проверка уже закоммиченных файлов против манифеста
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MANIFEST="${ROOT_DIR}/scripts/vendor_manifest.txt"
DEST_DIR="${ROOT_DIR}/${STATIC_DIR:-web/static}/js/vendor"

MODE="fetch"
if [[ "${1:-}" == "--verify" ]]; then
    MODE="verify"
elif [[ -n "${1:-}" ]]; then
    echo "Usage: $0 [--verify]" >&2
    exit 2
fi

if [[ ! -f "${MANIFEST}" ]]; then
    echo "ERROR: manifest not found: ${MANIFEST}" >&2
    exit 1
fi

check_sha256() {
    local expected="$1"
    local filepath="$2"
    if command -v sha256sum >/dev/null 2>&1; then
        printf '%s  %s\n' "${expected}" "${filepath}" | sha256sum -c --status -
    elif command -v shasum >/dev/null 2>&1; then
        printf '%s  %s\n' "${expected}" "${filepath}" | shasum -a 256 -c --status -
    else
        echo "ERROR: neither sha256sum nor shasum found" >&2
        return 1
    fi
}

TMP_FILES=()
cleanup() {
    if (( ${#TMP_FILES[@]} > 0 )); then
        rm -f "${TMP_FILES[@]}"
    fi
}
trap cleanup EXIT

mkdir -p "${DEST_DIR}"

while read -r filename version expected_sha256 url extra; do
    [[ -z "${filename}" || "${filename}" == \#* ]] && continue

    if [[ -z "${url}" || -n "${extra:-}" ]]; then
        echo "ERROR: malformed manifest line for ${filename}" >&2
        exit 1
    fi

    if [[ ! "${expected_sha256}" =~ ^[0-9a-f]{64}$ ]]; then
        echo "ERROR: invalid or unpinned sha256 for ${filename} (${version}): ${expected_sha256}" >&2
        exit 1
    fi

    target="${DEST_DIR}/${filename}"

    if [[ "${MODE}" == "verify" ]]; then
        if [[ ! -f "${target}" ]]; then
            echo "FAIL: missing ${target}" >&2
            exit 1
        fi
        if ! check_sha256 "${expected_sha256}" "${target}"; then
            echo "FAIL: sha256 mismatch for ${target}" >&2
            exit 1
        fi
        echo "OK: ${filename} (${version})"
        continue
    fi

    tmp_file="$(mktemp "${DEST_DIR}/.${filename}.tmp.XXXXXX")"
    TMP_FILES+=("${tmp_file}")

    curl -fsSL \
        --retry 3 \
        --retry-delay 2 \
        --connect-timeout 10 \
        --max-time 60 \
        "${url}" -o "${tmp_file}"

    if ! check_sha256 "${expected_sha256}" "${tmp_file}"; then
        echo "ERROR: sha256 mismatch for downloaded ${filename} (${version}) from ${url}" >&2
        exit 1
    fi

    chmod 0644 "${tmp_file}"
    mv -f "${tmp_file}" "${target}"
    echo "UPDATED: ${filename} (${version})"
done < "${MANIFEST}"