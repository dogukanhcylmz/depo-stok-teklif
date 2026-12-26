"""seed.json'u veritabanına yükler.

Kural: sistem boş veritabanı ve seed.json ile açılır. Bu modülü compose'daki
`migrate` servisi (app/bootstrap.py) migration'lardan hemen sonra çağırır.

Tekrar çalıştırılabilir (idempotent): her kayıt `ON CONFLICT ... DO UPDATE`
ile yazılır; migrate servisi yeniden başlasa bile kayıt çoğalmaz.
Tamamı tek transaction'dır: yarıda hata olursa hiçbir şey yazılmaz.
"""
import json
from decimal import Decimal
from pathlib import Path

from sqlalchemy import text

from app.db import engine
from app.security import hash_api_key


def load(path: Path) -> None:
    """seed.json'daki şirket, depo, ürün, fiyat kademesi ve alıcıları yazar."""
    # parse_float=Decimal: 5.19 gibi fiyatlar float'a hiç dönüşmeden okunur
    # (float'a çevrilse 5.19 ikili sistemde tam ifade edilemez).
    with open(path, encoding="utf-8") as f:
        data = json.load(f, parse_float=Decimal)

    # engine.begin(): blok sonunda commit, hata olursa otomatik rollback.
    with engine.begin() as conn:
        for c in data["companies"]:
            # Şirket: API anahtarı düz metin değil özet olarak saklanır.
            conn.execute(
                text(
                    """
                    INSERT INTO companies (id, name, api_key_hash, min_margin_percent)
                    VALUES (:id, :name, :hash, :margin)
                    ON CONFLICT (id) DO UPDATE
                       SET name = EXCLUDED.name,
                           api_key_hash = EXCLUDED.api_key_hash,
                           min_margin_percent = EXCLUDED.min_margin_percent
                    """
                ),
                {
                    "id": c["id"],
                    "name": c["name"],
                    "hash": hash_api_key(c["apiKey"]),
                    "margin": c["minMarginPercent"],
                },
            )
            for w in c["warehouses"]:
                conn.execute(
                    text(
                        """
                        INSERT INTO warehouses (company_id, id, name)
                        VALUES (:cid, :id, :name)
                        ON CONFLICT (company_id, id) DO UPDATE SET name = EXCLUDED.name
                        """
                    ),
                    {"cid": c["id"], "id": w["id"], "name": w["name"]},
                )
            for p in c["products"]:
                conn.execute(
                    text(
                        """
                        INSERT INTO products (company_id, sku, name, pack_size, list_price, vat_percent)
                        VALUES (:cid, :sku, :name, :pack, :price, :vat)
                        ON CONFLICT (company_id, sku) DO UPDATE
                           SET name = EXCLUDED.name,
                               pack_size = EXCLUDED.pack_size,
                               list_price = EXCLUDED.list_price,
                               vat_percent = EXCLUDED.vat_percent
                        """
                    ),
                    {
                        "cid": c["id"],
                        "sku": p["sku"],
                        "name": p["name"],
                        "pack": p["packSize"],
                        "price": p["listPrice"],
                        "vat": p["vatPercent"],
                    },
                )
                # Kademeler önce silinip yeniden yazılır: seed'den çıkarılmış bir
                # kademe upsert ile silinmezdi, eski indirim geçerli kalırdı.
                conn.execute(
                    text("DELETE FROM price_tiers WHERE company_id = :cid AND sku = :sku"),
                    {"cid": c["id"], "sku": p["sku"]},
                )
                for t in p["priceTiers"]:
                    conn.execute(
                        text(
                            """
                            INSERT INTO price_tiers (company_id, sku, min_quantity, discount_percent)
                            VALUES (:cid, :sku, :minq, :disc)
                            """
                        ),
                        {
                            "cid": c["id"],
                            "sku": p["sku"],
                            "minq": t["minQuantity"],
                            "disc": t["discountPercent"],
                        },
                    )
            for cu in c["customers"]:
                conn.execute(
                    text(
                        """
                        INSERT INTO customers (company_id, id, name, discount_percent)
                        VALUES (:cid, :id, :name, :disc)
                        ON CONFLICT (company_id, id) DO UPDATE
                           SET name = EXCLUDED.name,
                               discount_percent = EXCLUDED.discount_percent
                        """
                    ),
                    {
                        "cid": c["id"],
                        "id": cu["id"],
                        "name": cu["name"],
                        "disc": cu["discountPercent"],
                    },
                )
