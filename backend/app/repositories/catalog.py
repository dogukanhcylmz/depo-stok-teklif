"""Ana veri (depo, ürün, fiyat kademesi, alıcı) okumaları.

Dönüş değerleri SQLAlchemy satırları değil sade sözlüklerdir; üst katmanlar
veritabanı tiplerine bağımlı kalmaz.
"""
from sqlalchemy import Connection, text


def list_warehouses(conn: Connection, company_id: str) -> list[dict]:
    """Şirketin depoları, id sırasıyla."""
    rows = conn.execute(
        text("SELECT id, name FROM warehouses WHERE company_id = :c ORDER BY id"),
        {"c": company_id},
    ).all()
    return [{"id": r.id, "name": r.name} for r in rows]


def get_warehouse(conn: Connection, company_id: str, warehouse_id: str) -> dict | None:
    """Tek depo; başka şirketin deposu da "yok" sayılır (None)."""
    # Birincil anahtar (company_id, id) ile arama: indeksle tek satır.
    row = conn.execute(
        text("SELECT id, name FROM warehouses WHERE company_id = :c AND id = :id"),
        {"c": company_id, "id": warehouse_id},
    ).one_or_none()
    return None if row is None else {"id": row.id, "name": row.name}


def warehouse_ids(conn: Connection, company_id: str) -> set[str]:
    """Şirketin depo id'leri (hareket doğrulamasında: başka şirketin deposu burada yoktur)."""
    rows = conn.execute(
        text("SELECT id FROM warehouses WHERE company_id = :c"), {"c": company_id}
    ).all()
    return {r.id for r in rows}


def pack_sizes(conn: Connection, company_id: str) -> dict[str, int]:
    """Şirketin ürünleri -> koli içi adet (KOLI'yi adede çevirmek için)."""
    rows = conn.execute(
        text("SELECT sku, pack_size FROM products WHERE company_id = :c"), {"c": company_id}
    ).all()
    return {r.sku: r.pack_size for r in rows}


def product_exists(conn: Connection, company_id: str, sku: str) -> bool:
    """Ürün bu şirkete ait mi (başka şirketin ürünü de "yok" sayılır)."""
    return conn.execute(
        text("SELECT 1 FROM products WHERE company_id = :c AND sku = :sku"),
        {"c": company_id, "sku": sku},
    ).first() is not None


def list_products(conn: Connection, company_id: str) -> list[dict]:
    """Şirketin ürünleri ve her ürünün fiyat kademeleri (minQuantity artan sırada).

    Ürün ve kademe iki ayrı sorguyla okunup bellekte birleştirilir; JOIN ile
    her kademe için ürün satırını tekrar etmekten daha sade.
    """
    rows = conn.execute(
        text(
            """
            SELECT sku, name, pack_size, list_price, vat_percent
              FROM products WHERE company_id = :c ORDER BY sku
            """
        ),
        {"c": company_id},
    ).all()
    tiers = conn.execute(
        text(
            """
            SELECT sku, min_quantity, discount_percent
              FROM price_tiers WHERE company_id = :c ORDER BY sku, min_quantity
            """
        ),
        {"c": company_id},
    ).all()

    by_sku: dict[str, list[dict]] = {}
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


def list_customers(conn: Connection, company_id: str) -> list[dict]:
    """Şirketin alıcıları ve alıcı indirimleri."""
    rows = conn.execute(
        text(
            "SELECT id, name, discount_percent FROM customers WHERE company_id = :c ORDER BY id"
        ),
        {"c": company_id},
    ).all()
    return [{"id": r.id, "name": r.name, "discountPercent": r.discount_percent} for r in rows]


def get_customer(conn: Connection, company_id: str, customer_id: str) -> dict | None:
    """Tek alıcı ve indirimi; başka şirketin alıcısı da "yok" sayılır (None)."""
    row = conn.execute(
        text(
            "SELECT id, name, discount_percent FROM customers WHERE company_id = :c AND id = :id"
        ),
        {"c": company_id, "id": customer_id},
    ).one_or_none()
    return None if row is None else row._asdict()


def get_prices(conn: Connection, company_id: str, skus: list[str]) -> dict[str, dict]:
    """Teklif hesabı için ürünlerin fiyat bilgisi ve kademeleri (sku -> sözlük).

    Yalnızca istenen ve bu şirkete ait ürünler döner; listede olmayan sku
    "bilinmeyen ürün"dür. Kademeler minQuantity artan sırada.
    """
    rows = conn.execute(
        text(
            """
            SELECT sku, pack_size, list_price, vat_percent
              FROM products
             WHERE company_id = :c AND sku = ANY(:skus)
            """
        ),
        {"c": company_id, "skus": list(skus)},
    ).all()
    tiers = conn.execute(
        text(
            """
            SELECT sku, min_quantity, discount_percent
              FROM price_tiers
             WHERE company_id = :c AND sku = ANY(:skus)
             ORDER BY sku, min_quantity
            """
        ),
        {"c": company_id, "skus": list(skus)},
    ).all()
    result = {r.sku: {**r._asdict(), "tiers": []} for r in rows}
    for t in tiers:
        result[t.sku]["tiers"].append((t.min_quantity, t.discount_percent))
    return result
