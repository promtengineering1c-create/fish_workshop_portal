"""Механическая проверка границ слоев и инвариантов backoffice/."""

from __future__ import annotations

import ast
from pathlib import Path

from django.contrib import admin
from django.contrib.auth.models import Group

from backoffice.registry import build_admin_site
from db.apiclient.models import ApiClient
from db.catalog.models import Product
from db.exchange.models import ExchangeInboundPacket, ExchangeOutboxEvent
from db.orders.models import Order
from db.tasks.models import BackgroundTask
from db.users.models import User

BASE_DIR = Path(__file__).resolve().parents[2]

PROJECT_PACKAGES = (
    "config",
    "core",
    "db",
    "integrations",
    "services",
    "api",
    "web",
    "backoffice",
    "cli",
)

FORBIDDEN_IMPORTS: dict[str, set[str]] = {
    "core": {"db", "integrations", "services", "web", "api", "backoffice", "cli", "config"},
    "db": {"services", "integrations", "web", "api", "backoffice", "cli", "config"},
    "services": {"integrations", "web", "api", "backoffice", "cli", "config"},
    "api": {"db", "web", "backoffice", "cli"},
    "backoffice": {"config"},
}


def _iter_python_files(package: str) -> list[Path]:
    pkg_dir = BASE_DIR / package
    if not pkg_dir.exists():
        return []
    return sorted(
        path
        for path in pkg_dir.rglob("*.py")
        if "__pycache__" not in path.parts
    )


def test_layer_import_boundaries() -> None:
    violations: list[str] = []
    for layer, forbidden in FORBIDDEN_IMPORTS.items():
        for path in _iter_python_files(layer):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            rel = path.relative_to(BASE_DIR)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        root = alias.name.split(".", 1)[0]
                        if root in forbidden:
                            violations.append(f"{rel}:{node.lineno} imports {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    root = node.module.split(".", 1)[0]
                    if root in forbidden:
                        violations.append(f"{rel}:{node.lineno} imports from {node.module}")
    assert violations == [], "Нарушение границ слоев:\n" + "\n".join(violations)


def test_no_admin_modules_inside_db_layer() -> None:
    found = [
        str(path.relative_to(BASE_DIR))
        for path in (BASE_DIR / "db").rglob("admin.py")
    ]
    assert found == [], f"Модули admin.py запрещены в db/: {found}"


def test_no_default_admin_site_or_register_decorator() -> None:
    violations: list[str] = []
    for package in PROJECT_PACKAGES:
        for path in _iter_python_files(package):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            rel = path.relative_to(BASE_DIR)
            admin_aliases: set[str] = set()

            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    if node.module == "django.contrib":
                        for alias in node.names:
                            if alias.name == "admin":
                                admin_aliases.add(alias.asname or alias.name)
                    elif node.module == "django.contrib.admin" or node.module.startswith(
                        "django.contrib.admin."
                    ):
                        for alias in node.names:
                            if alias.name in {"site", "register"}:
                                violations.append(
                                    f"{rel}:{node.lineno} imports {node.module}.{alias.name}"
                                )
                elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                    if node.value.id in admin_aliases and node.attr in {"site", "register"}:
                        violations.append(
                            f"{rel}:{node.lineno} uses {node.value.id}.{node.attr}"
                        )

    assert violations == [], (
        "Регистрация допускается только в backoffice/registry.py (WorkshopAdminSite):\n"
        + "\n".join(violations)
    )


def test_workshop_admin_site_registry_and_django_checks() -> None:
    # Импорт django.contrib.auth.admin регистрирует Group на дефолтном admin.site;
    # ни одна модель проекта на дефолтный admin.site попадать не должна.
    assert set(admin.site._registry.keys()) <= {Group}

    site = build_admin_site()
    errors = site.check(app_configs=None)
    assert errors == [], f"Ошибки системной проверки WorkshopAdminSite: {errors}"

    assert set(site._registry.keys()) == {
        Group,
        User,
        ApiClient,
        Product,
        Order,
        BackgroundTask,
        ExchangeInboundPacket,
        ExchangeOutboxEvent,
    }