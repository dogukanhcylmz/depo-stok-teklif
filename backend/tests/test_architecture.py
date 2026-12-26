"""Katmanlı monolit kuralını koruyan mimari testi.

Bağımlılık yönü: api -> services -> repositories -> (db), services -> domain.
Ters yön ve katman atlama yasaktır. Kural ihlal edilirse (ör. biri HTTP
katmanına SQL yazarsa ya da FIFO motoruna veritabanı import ederse) bu test
kırılır. Import'lar kaynak kod AST'si ile okunur; modül çalıştırılmaz.
"""
import ast
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1] / "app"

# katman klasörü -> import edilmesi yasak modül önekleri
FORBIDDEN: dict[str, tuple[str, ...]] = {
    # Saf iş kuralları: veritabanı, HTTP, yapılandırma bilmez -> tek başına test edilir.
    "domain": (
        "sqlalchemy", "psycopg", "fastapi", "starlette", "simplejson",
        "app.db", "app.config", "app.repositories", "app.services", "app.api",
    ),
    # SQL katmanı: HTTP ve üst katmanları bilmez.
    "repositories": ("fastapi", "starlette", "app.services", "app.api"),
    # Servisler: HTTP bilmez (hata türleriyle konuşur).
    "services": ("fastapi", "starlette", "app.api"),
    # HTTP katmanı: veritabanına doğrudan erişmez, servis çağırır.
    "api": ("sqlalchemy", "psycopg", "app.db", "app.repositories"),
}


def _imports(path: Path) -> list[tuple[str, list[str]]]:
    """Dosyadaki (modül, içe alınan isimler) çiftleri."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: list[tuple[str, list[str]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [(alias.name, []) for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.append((node.module, [alias.name for alias in node.names]))
    return found


def _layer_files(layer: str) -> list[Path]:
    return sorted((APP / layer).rglob("*.py"))


@pytest.mark.parametrize("layer", sorted(FORBIDDEN))
def test_layer_does_not_import_forbidden_modules(layer):
    """Her katman yalnızca izin verilen yöne bağımlıdır."""
    files = _layer_files(layer)
    assert files, f"{layer} katmanında dosya bulunamadı"
    violations = [
        f"{path.relative_to(APP)}: {module}"
        for path in files
        for module, _ in _imports(path)
        if any(module == p or module.startswith(p + ".") for p in FORBIDDEN[layer])
    ]
    assert not violations, "Katman ihlali:\n" + "\n".join(violations)


def test_services_do_not_write_sql():
    """SQL yalnızca repositories'te: servisler sqlalchemy.text kullanmaz."""
    violations = [
        str(path.relative_to(APP))
        for path in _layer_files("services")
        for module, names in _imports(path)
        if module.startswith("sqlalchemy") and "text" in names
    ]
    assert not violations, "Serviste SQL: " + ", ".join(violations)
