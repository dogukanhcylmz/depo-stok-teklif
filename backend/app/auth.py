"""Kimlik doğrulama ve şirket ayrımı.

Kural: her istek X-Api-Key taşır; geçersiz anahtar 401 alır.
Anahtardan bulunan şirket (Company) her uca bağımlılık olarak verilir ve
bütün sorgular bu şirketin id'si ile sınırlanır. Böylece bir şirket başka
şirketin verisini göremez.
"""
from dataclasses import dataclass
from decimal import Decimal

from fastapi import Header, HTTPException
from sqlalchemy import text

from app.db import engine
from app.security import hash_api_key


@dataclass(frozen=True)
class Company:
    """İsteği yapan şirket. Uçlar yalnızca bu şirketin verisine erişir."""

    id: str
    name: str
    min_margin_percent: Decimal


def current_company(x_api_key: str | None = Header(default=None)) -> Company:
    """X-Api-Key başlığından şirketi bulur; bulamazsa 401 fırlatır.

    FastAPI bağımlılığı olarak kullanılır: `company: Company = Depends(current_company)`.
    """
    if not x_api_key:
        raise HTTPException(status_code=401, detail="X-Api-Key eksik")

    # Anahtarın kendisi değil özeti aranır (DB'de düz metin anahtar yok).
    # api_key_hash UNIQUE olduğu için bu arama indeksle tek satır döner.
    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT id, name, min_margin_percent FROM companies WHERE api_key_hash = :h"
            ),
            {"h": hash_api_key(x_api_key)},
        ).one_or_none()

    if row is None:
        raise HTTPException(status_code=401, detail="Geçersiz API anahtarı")
    return Company(id=row.id, name=row.name, min_margin_percent=row.min_margin_percent)
