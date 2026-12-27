"""Ortak test ayarları.

- Testler çalışan uygulamanın verisine dokunmaz: ayrı `depo_test` veritabanı kullanılır
  (docker compose'daki PostgreSQL üzerinde, localhost:5433). Yoksa oluşturulur,
  migration'lar uygulanır ve seed.json yüklenir.
- Arka plan işleyicisi testlerde kapalıdır (WORKER_ENABLED=0): testler yeniden
  hesabı `recalc.process_next()` ile senkron ve öngörülebilir biçimde çalıştırır.
- Veritabanı ayakta değilse DB gerektiren testler gerekçesiyle ATLANIR; saf birim
  testleri (FIFO, yuvarlama, mimari) her koşulda çalışır.

Bu dosya test modüllerinden önce yüklenir; ortam değişkenleri `app` içe
aktarılmadan ayarlanmalıdır (app.config değerleri içe aktarım anında okur).
"""
import os

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://depo:depo@localhost:5433/depo_test")
os.environ.setdefault("WORKER_ENABLED", "0")
os.environ.setdefault("LIVE_ENABLED", "0")  # canlı yayın testleri merkezi kendisi başlatır

from pathlib import Path  # noqa: E402

import psycopg  # noqa: E402
import pytest  # noqa: E402

PAKET = Path(__file__).resolve().parents[2] / "baslangic-paketi"

# Her testten önce boşaltılan, hareketlerden/tekliflerden türeyen tablolar.
# Ana veri (şirket, depo, ürün, alıcı) seed'den gelir ve korunur.
VOLATILE_TABLES = (
    "quote_lines", "quotes", "stock_layers", "stock_levels",
    "recalc_jobs", "rejected_movements", "movements",
)


def _ensure_database(url: str) -> None:
    """Test veritabanını yoksa oluşturur (sunucudaki 'postgres' veritabanına bağlanarak)."""
    dsn = url.replace("postgresql+psycopg://", "postgresql://", 1)
    base, name = dsn.rsplit("/", 1)
    with psycopg.connect(f"{base}/postgres", autocommit=True, connect_timeout=3) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        if not exists:
            conn.execute(f'CREATE DATABASE "{name}"')


@pytest.fixture(scope="session")
def database():
    """Oturum başında bir kez: test DB'si + migration + seed."""
    url = os.environ["DATABASE_URL"]
    try:
        _ensure_database(url)
    except psycopg.OperationalError as exc:
        pytest.skip(f"PostgreSQL'e ulaşılamadı ({exc.__class__.__name__}); "
                    f"önce `docker compose up -d db` çalıştırın.")

    from alembic import command
    from alembic.config import Config

    from app import seed

    backend = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend / "migrations"))
    command.upgrade(cfg, "head")
    seed.load(PAKET / "seed.json")

    from app.db import engine
    return engine


@pytest.fixture
def db(database):
    """Her test temiz türetilmiş tablolarla başlar."""
    from sqlalchemy import text

    with database.begin() as conn:
        conn.execute(text(f"TRUNCATE {', '.join(VOLATILE_TABLES)} RESTART IDENTITY"))
    return database
