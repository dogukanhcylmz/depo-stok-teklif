"""HTTP bağımlılıkları (FastAPI Depends)."""
from fastapi import Header, HTTPException

from app.domain.company import Company
from app.services import auth


def current_company(x_api_key: str | None = Header(default=None)) -> Company:
    """X-Api-Key başlığından şirketi bulur.

    Kural: her istek X-Api-Key taşır; geçersiz ya da eksik anahtar 401 alır.
    Kullanım: `company: Company = Depends(current_company)`.
    """
    company = auth.authenticate(x_api_key)
    if company is None:
        raise HTTPException(status_code=401, detail="Geçersiz veya eksik API anahtarı")
    return company
