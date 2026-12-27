"""Stok uçları.

GET /stock/{warehouseId}/{sku}  — API sözleşmesindeki tek kayıt
GET /stock/{warehouseId}        — depodaki tüm ürünler (stok ekranı için ek uç)
GET /stock/{warehouseId}/{sku}/movements — ürünün o depodaki hareket özeti (stok ekranı için ek uç)
"""
from fastapi import APIRouter, Depends

from app.api.deps import current_company
from app.api.json import DecimalJSONResponse
from app.domain.company import Company
from app.services import stock

router = APIRouter()


@router.get("/stock/{warehouse_id}/{sku}")
def get_stock(warehouse_id: str, sku: str, company: Company = Depends(current_company)) -> DecimalJSONResponse:
    """Eldeki, rezerve, kullanılabilir miktar, değer ve hareket sayısı. Başka şirketinse 404."""
    return DecimalJSONResponse(stock.get_stock(company, warehouse_id, sku))


@router.get("/stock/{warehouse_id}")
def list_stock(warehouse_id: str, company: Company = Depends(current_company)) -> DecimalJSONResponse:
    """Seçilen depodaki ürünlerin stok listesi."""
    return DecimalJSONResponse(stock.list_stock(company, warehouse_id))


@router.get("/stock/{warehouse_id}/{sku}/movements")
def movement_history(warehouse_id: str, sku: str,
                     company: Company = Depends(current_company)) -> DecimalJSONResponse:
    """Hareket sayısının ayrıntısı: türe göre sayılar ve en yeni hareketler. Başka şirketinse 404."""
    return DecimalJSONResponse(stock.movement_history(company, warehouse_id, sku))
