"""Şirket kayıtlarına erişim."""
from sqlalchemy import Connection, text

from app.domain.company import Company


def find_by_api_key_hash(conn: Connection, api_key_hash: str) -> Company | None:
    """API anahtarının özetine göre şirketi bulur; yoksa None.

    api_key_hash UNIQUE olduğundan bu arama indeksle en fazla tek satır döner.
    """
    row = conn.execute(
        text("SELECT id, name, min_margin_percent FROM companies WHERE api_key_hash = :h"),
        {"h": api_key_hash},
    ).one_or_none()
    if row is None:
        return None
    return Company(id=row.id, name=row.name, min_margin_percent=row.min_margin_percent)
