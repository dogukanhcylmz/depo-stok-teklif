"""Stok okuma senaryoları (GET /stock/...)."""
from __future__ import annotations

from app.db import engine
from app.domain.availability import available_units
from app.domain.company import Company
from app.repositories import catalog, movements, stock
from app.services.errors import NotFound


def get_stock(company: Company, warehouse_id: str, sku: str) -> dict:
    """Bir depodaki bir ürünün stoğu.

    Kural: bir şirket başka şirketin stoğunu göremez -> depo ya da ürün bu şirkete
    ait değilse 404 (varlığı da sızdırılmaz).
    Ürün geçerli ama henüz hiç hareketi yoksa (ya da hareketi işlenmeyi bekliyorsa)
    sıfır değerlerle döner.
    Kural (karantina talebi): kullanılabilir = eldeki − rezerve − karantina; eksiyse 0.
    """
    with engine.connect() as conn:
        if catalog.get_warehouse(conn, company.id, warehouse_id) is None:
            raise NotFound("Depo bulunamadı", warehouseId=warehouse_id)
        if not catalog.product_exists(conn, company.id, sku):
            raise NotFound("Ürün bulunamadı", sku=sku)
        level = stock.get_level(conn, company.id, warehouse_id, sku)

    if level is None:
        level = {"on_hand": 0, "reserved": 0, "quarantined": 0, "stock_value": 0, "movement_count": 0}
    return _present(warehouse_id, sku, level)


def list_stock(company: Company, warehouse_id: str) -> list[dict]:
    """Seçilen depodaki bütün ürünler (stok ekranı)."""
    with engine.connect() as conn:
        if catalog.get_warehouse(conn, company.id, warehouse_id) is None:
            raise NotFound("Depo bulunamadı", warehouseId=warehouse_id)
        rows = stock.list_for_warehouse(conn, company.id, warehouse_id)
    return [{**_present(warehouse_id, r["sku"], r), "name": r["name"]} for r in rows]


def _present(warehouse_id: str, sku: str, level: dict) -> dict:
    """API sözleşmesindeki alan adlarıyla stok kaydı (karantina talebiyle `quarantined` eklendi)."""
    on_hand = int(level["on_hand"])
    reserved = int(level["reserved"])
    quarantined = int(level["quarantined"])
    return {
        "warehouseId": warehouse_id,
        "sku": sku,
        "onHand": on_hand,
        "reserved": reserved,
        "quarantined": quarantined,
        "available": available_units(on_hand, reserved, quarantined),
        "stockValue": level["stock_value"],
        "movementCount": int(level["movement_count"]),
    }


MOVEMENT_HISTORY_LIMIT = 200   # ekranda gösterilen en yeni hareket sayısı (özet sayılar tümünü kapsar)


def movement_history(company: Company, warehouse_id: str, sku: str) -> dict:
    """Bir depodaki bir ürünün hareket özeti: türe göre sayılar + en yeni hareketler.

    Stok ekranındaki "Hareket" sayısının ayrıntısıdır (aynı tanım: deponun kendi hareketleri
    ve bu depoya gelen transferler; aynı movementId zaten tek kayıttır).
    Kural: başka şirketin deposu/ürünü 404 (varlığı sızdırılmaz).
    Transferin yönü bu depoya göre verilir: "out" bu depodan çıkış, "in" bu depoya giriş.
    """
    with engine.connect() as conn:
        if catalog.get_warehouse(conn, company.id, warehouse_id) is None:
            raise NotFound("Depo bulunamadı", warehouseId=warehouse_id)
        if not catalog.product_exists(conn, company.id, sku):
            raise NotFound("Ürün bulunamadı", sku=sku)
        rows = movements.list_for_warehouse_sku(conn, company.id, warehouse_id, sku,
                                                MOVEMENT_HISTORY_LIMIT)
        by_kind = movements.count_by_type_for_warehouse_sku(conn, company.id, warehouse_id, sku)

    items = []
    for r in rows:
        direction = None
        if r["type"] == "Transfer":
            direction = "in" if r["to_warehouse_id"] == warehouse_id else "out"
        items.append({
            "movementId": r["movement_id"],
            "type": r["type"],
            "direction": direction,
            "warehouseId": r["warehouse_id"],
            "toWarehouseId": r["to_warehouse_id"],
            "quantity": int(r["quantity"]),
            "unit": r["unit"],
            "quantityUnits": int(r["quantity_units"]),
            "unitCost": r["unit_cost"],          # yalnızca Receipt; bildirilen birimin maliyeti
            "occurredAt": r["occurred_at"].isoformat(),
        })
    return {
        "warehouseId": warehouse_id,
        "sku": sku,
        "total": sum(by_kind.values()),
        "byType": by_kind,
        "limit": MOVEMENT_HISTORY_LIMIT,
        "movements": items,
    }
