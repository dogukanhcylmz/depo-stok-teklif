"""Ekranın ihtiyaç duyduğu salt-okunur ana veri uçları.

Görev "ekranın ihtiyaç duyduğu ek uçlar size ait" diyor: teklif formunda alıcı,
ürün ve depo seçmek için bu listeler gerekir. Her sorgu `company_id = :c` ile
sınırlıdır; bir şirket yalnızca kendi ana verisini görür.
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text

from app.auth import Company, current_company
from app.db import engine


router = APIRouter()


@router.get("/me")
def me(company: Company = Depends(current_company)) -> dict:
    """Anahtarın ait olduğu şirket; ekran giriş anahtarını doğrulamak için kullanır."""
    return {
        "companyId": company.id,
        "name": company.name,
        "minMarginPercent": company.min_margin_percent,
    }


@router.get("/warehouses")
def warehouses(company: Company = Depends(current_company)) -> list[dict]:
    """Şirketin depoları (stok ekranındaki depo seçimi için)."""
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT id, name FROM warehouses WHERE company_id = :c ORDER BY id"),
            {"c": company.id},
        ).all()
    return [{"id": r.id, "name": r.name} for r in rows]


@router.get("/warehouses/{warehouse_id}")
def warehouse(warehouse_id: str, company: Company = Depends(current_company)) -> dict:
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT id, name FROM warehouses WHERE company_id = :c AND id = :id"),
            {"c": company.id, "id": warehouse_id},
        ).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Depo bulunamadı")
    return {"id": row.id, "name": row.name}


@router.get("/products")
def products(company: Company = Depends(current_company)) -> list[dict]:
    """Şirketin ürünleri ve fiyat kademeleri.

    Ürün ve kademe iki ayrı sorguyla okunup bellekte birleştirilir; JOIN ile
    her kademe için ürün satırını tekrar etmekten daha sade.
    """
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT sku, name, pack_size, list_price, vat_percent
                  FROM products WHERE company_id = :c ORDER BY sku
                """
            ),
            {"c": company.id},
        ).all()
        tiers = conn.execute(
            text(
                """
                SELECT sku, min_quantity, discount_percent
                  FROM price_tiers WHERE company_id = :c ORDER BY sku, min_quantity
                """
            ),
            {"c": company.id},
        ).all()
    by_sku: dict[str, list] = {}
    for t in tiers:
        by_sku.setdefault(t.sku, []).append(
            {"minQuantity": t.min_quantity, "discountPercent": t.discount_percent}
        )
    return [
        {
            "sku": r.sku,
            "name": r.name,
            "packSize": r.pack_size,
            "listPrice": r.list_price,
            "vatPercent": r.vat_percent,
            "priceTiers": by_sku.get(r.sku, []),
        }
        for r in rows
    ]


@router.get("/customers")
def customers(company: Company = Depends(current_company)) -> list[dict]:
    """Şirketin alıcıları ve alıcı indirimleri (teklif formu için)."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT id, name, discount_percent FROM customers WHERE company_id = :c ORDER BY id"
            ),
            {"c": company.id},
        ).all()
    return [{"id": r.id, "name": r.name, "discountPercent": r.discount_percent} for r in rows]
