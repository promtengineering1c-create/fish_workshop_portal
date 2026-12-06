import hashlib
import re
from pathlib import Path
from types import SimpleNamespace
from django.conf import settings
from django.core.management import call_command
from django.template.loader import render_to_string
from django.test import RequestFactory, override_settings


BASE_DIR = Path(settings.BASE_DIR)
MANIFEST_PATH = BASE_DIR / "scripts" / "vendor_manifest.txt"
VENDOR_JS_DIR = BASE_DIR / "web" / "static" / "js" / "vendor"
TEMPLATES_DIR = BASE_DIR / "web" / "templates"

# Единственный допустимый внешний скрипт в шаблонах (подключается точечно с Этапа 7)
ALLOWED_EXTERNAL_SCRIPT_HOSTS = {"smartcaptcha.yandexcloud.net"}
EXTERNAL_SCRIPT_RE = re.compile(
    r"""<script\b[^>]*\bsrc=["'](?:https?:)?//([^/"']+)""",
    re.IGNORECASE,
)


def _parse_vendor_manifest() -> list[tuple[str, str, str, str]]:
    entries = []
    for raw_line in MANIFEST_PATH.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        assert len(parts) == 4, f"Malformed vendor_manifest.txt line: {raw_line!r}"
        entries.append((parts[0], parts[1], parts[2], parts[3]))
    return entries


def test_vendor_js_matches_manifest_sha256():
    entries = _parse_vendor_manifest()
    assert entries, "vendor_manifest.txt must not be empty"

    manifest_files = set()
    for filename, version, expected_sha256, _url in entries:
        manifest_files.add(filename)
        assert re.fullmatch(r"[0-9a-f]{64}", expected_sha256), (
            f"Unpinned or invalid sha256 for {filename} ({version})"
        )
        asset_path = VENDOR_JS_DIR / filename
        assert asset_path.is_file(), f"Missing vendored asset: {asset_path}"
        actual_sha256 = hashlib.sha256(asset_path.read_bytes()).hexdigest()
        assert actual_sha256 == expected_sha256, (
            f"SHA-256 mismatch for {filename} ({version})"
        )

    actual_files = {p.name for p in VENDOR_JS_DIR.iterdir() if p.is_file()}
    assert actual_files == manifest_files, (
        f"Untracked files in {VENDOR_JS_DIR}: {actual_files - manifest_files}"
    )


def test_templates_have_no_unapproved_external_scripts():
    violations = []
    for tpl in sorted(TEMPLATES_DIR.rglob("*.html")):
        content = tpl.read_text(encoding="utf-8")
        for match in EXTERNAL_SCRIPT_RE.finditer(content):
            host = match.group(1).lower()
            if host not in ALLOWED_EXTERNAL_SCRIPT_HOSTS:
                violations.append(f"{tpl.relative_to(BASE_DIR)}: {host}")
    assert not violations, f"Disallowed external script hosts: {violations}"


def test_index_renders_with_manifest_staticfiles(tmp_path):
    storages = {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
        },
    }
    with override_settings(
        DEBUG=False,
        STATIC_ROOT=tmp_path,
        STORAGES=storages,
        ALLOWED_HOSTS=["testserver"],
    ):
        call_command("collectstatic", "--noinput", verbosity=0)
        html = render_to_string(
            "web/index.html",  # укажите "index.html", если файл лежит в корне web/templates/
            {
                "showcase": SimpleNamespace(
                    actual_date=None,
                    unfiltered_count=0,
                    total_count=0,
                    groups=[],
                ),
                "price_download_available": False,
                "q": "",
            },
            request=RequestFactory().get("/"),
        )
        assert re.search(r"static/css/main\.[0-9a-f]{12}\.css", html)