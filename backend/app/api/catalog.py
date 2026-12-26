"""Ekranın ihtiyaç duyduğu salt-okunur ana veri uçları.

Görev "ekranın ihtiyaç duyduğu ek uçlar size ait" diyor: teklif formunda alıcı,
ürün ve depo seçmek için bu listeler gerekir. Bu modül yalnızca HTTP katmanıdır;
veri servis katmanından gelir, her okuma şirkete göre sınırlıdır.

Uçlar DecimalJSONResponse'u doğrudan döndürür (fiyat/indirim alanları JSON'da
sayı kalsın diye; ayrıntı app/api/json.py).
"""
from fastapi import APIRouter, Depends

from app.api.deps import current_company
from app.api.json import DecimalJSONResponse
from app.domain.company import Company
from app.services import catalog

router = APIRouter()


@router.get("/me")
def me(company: Company = Depends(current_company)) -> DecimalJSONResponse:
    """Anahtarın ait olduğu şirket; ekran giriş anahtarını doğrulamak için kullanır."""
    return DecimalJSONResponse(
        {
            "companyId": company.id,
            "name": company.name,
            "minMarginPercent": company.min_margin_percent,
        }
    )


@router.get("/warehouses")
def warehouses(company: Company = Depends(current_company)) -> DecimalJSONResponse:
    """Şirketin depoları (stok ekranındaki depo seçimi için)."""
    return DecimalJSONResponse(catalog.list_warehouses(company))


@router.get("/warehouses/{warehouse_id}")
def warehouse(
    warehouse_id: str, company: Company = Depends(current_company)
) -> DecimalJSONResponse:
    """Tek depo. Yoksa ya da başka şirkete aitse 404 (servisteki NotFound)."""
    return DecimalJSONResponse(catalog.get_warehouse(company, warehouse_id))


@router.get("/products")
def products(company: Company = Depends(current_company)) -> DecimalJSONResponse:
    """Şirketin ürünleri ve fiyat kademeleri (teklif formu için)."""
    return DecimalJSONResponse(catalog.list_products(company))


@router.get("/customers")
def customers(company: Company = Depends(current_company)) -> DecimalJSONResponse:
    """Şirketin alıcıları ve alıcı indirimleri (teklif formu için)."""
    return DecimalJSONResponse(catalog.list_customers(company))
