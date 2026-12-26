"""API anahtarıyla şirket doğrulama."""
from app.db import engine
from app.domain.company import Company
from app.repositories import companies
from app.security import hash_api_key


def authenticate(api_key: str | None) -> Company | None:
    """Anahtar geçerliyse şirketi, değilse None döner.

    Anahtarın kendisi değil SHA-256 özeti aranır; DB'de düz metin anahtar yoktur.
    """
    if not api_key:
        return None
    with engine.connect() as conn:
        return companies.find_by_api_key_hash(conn, hash_api_key(api_key))
