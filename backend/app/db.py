"""Veritabanı bağlantı havuzu.

Uygulama genelinde tek bir SQLAlchemy Engine kullanılır. ORM yoktur: sorgular
`sqlalchemy.text()` ile açık SQL olarak yazılır ki kilit (FOR UPDATE),
ON CONFLICT ve indeks kullanımı kodda doğrudan görülebilsin.
"""
from sqlalchemy import create_engine

from app.config import DATABASE_URL

# pool_pre_ping: veritabanı yeniden başlarsa ölü bağlantıyı kullanmadan önce yakalar.
# Havuz boyutu küçük tutuldu: iki API kopyası x (10 + 10) bağlantı, PostgreSQL'in
# varsayılan 100 bağlantı sınırının altında kalır.
engine = create_engine(DATABASE_URL, pool_size=10, max_overflow=10, pool_pre_ping=True)


def psycopg_dsn() -> str:
    """LISTEN/NOTIFY için ham psycopg bağlantı adresi (SQLAlchemy sürücü öneki olmadan).

    LISTEN uzun ömürlü, havuz dışı ayrı bir bağlantı gerektirir; bu yüzden
    SQLAlchemy havuzu yerine doğrudan psycopg ile açılır.
    """
    return DATABASE_URL.replace("postgresql+psycopg://", "postgresql://", 1)
