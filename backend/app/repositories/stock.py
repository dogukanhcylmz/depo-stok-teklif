"""Türetilmiş stok tabloları: stock_levels (özet) ve stock_layers (FIFO partileri).

Bu tablolar hareketlerden yeniden üretilebilir; asıl kaynak `movements`'tır.
İstisna: `stock_levels.reserved` hareketlerden türemez, yalnızca teklif kabul/iptal
ile değişir; bu yüzden yeniden hesap onu ASLA ezmez.
`stock_levels.quarantined` (karantina, migration 0005) ise on_hand gibi hareketlerden
(Hold/Release) türer ve her yeniden hesapta yazılır.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import Connection, text


@dataclass(frozen=True)
class LevelWrite:
    """Bir depodaki bir ürünün yeniden hesaplanmış durumu (yazılmaya hazır)."""

    warehouse_id: str
    on_hand: int
    stock_value: Decimal                   # en sonda 2 haneye yuvarlanmış
    movement_count: int
    layers: list[tuple[int, int, int]]     # (adet, birim maliyet payı, paydası), eskiden yeniye
    quarantined: int = 0                   # karantinadaki adet (Hold/Release'ten türer)


def write_recalculated(conn: Connection, company_id: str, sku: str, levels: list[LevelWrite]) -> None:
    """Bir ürünün tüm depolardaki sonucunu yazar.

    - stock_levels upsert edilir; `reserved` sütunu korunur, `quarantined` yazılır.
    - O ürünün partileri silinip yeniden yazılır (sonuç her seferinde baştan hesaplanır).
    - Satırlar warehouse_id SIRASIYLA kilitlenir: aynı satırları kilitleyen teklif
      kabulüyle aynı sırayı izlemek kilitlenmeyi (deadlock) önler.
    """
    ordered = sorted(levels, key=lambda lv: lv.warehouse_id)
    for lv in ordered:
        conn.execute(
            text(
                """
                INSERT INTO stock_levels (company_id, warehouse_id, sku, on_hand,
                                          stock_value, movement_count, quarantined, updated_at)
                VALUES (:c, :w, :sku, :on_hand, :value, :count, :quarantined, now())
                ON CONFLICT (company_id, warehouse_id, sku) DO UPDATE
                   SET on_hand = EXCLUDED.on_hand,
                       stock_value = EXCLUDED.stock_value,
                       movement_count = EXCLUDED.movement_count,
                       quarantined = EXCLUDED.quarantined,
                       updated_at = now()
                   -- reserved bilerek güncellenmiyor: yalnızca kabul/iptal değiştirir.
                """
            ),
            {
                "c": company_id,
                "w": lv.warehouse_id,
                "sku": sku,
                "on_hand": lv.on_hand,
                "value": lv.stock_value,
                "count": lv.movement_count,
                "quarantined": lv.quarantined,
            },
        )

    conn.execute(
        text("DELETE FROM stock_layers WHERE company_id = :c AND sku = :sku"),
        {"c": company_id, "sku": sku},
    )
    for lv in ordered:
        for seq, (quantity, num, den) in enumerate(lv.layers, start=1):
            conn.execute(
                text(
                    """
                    INSERT INTO stock_layers (company_id, warehouse_id, sku, seq,
                                              quantity, unit_cost_num, unit_cost_den)
                    VALUES (:c, :w, :sku, :seq, :q, :num, :den)
                    """
                ),
                {"c": company_id, "w": lv.warehouse_id, "sku": sku, "seq": seq,
                 "q": quantity, "num": num, "den": den},
            )


def get_level(conn: Connection, company_id: str, warehouse_id: str, sku: str) -> dict | None:
    """Tek stok kaydı (GET /stock/{warehouseId}/{sku}). Birincil anahtarla tek satır."""
    row = conn.execute(
        text(
            """
            SELECT warehouse_id, sku, on_hand, reserved, quarantined, stock_value, movement_count
              FROM stock_levels
             WHERE company_id = :c AND warehouse_id = :w AND sku = :sku
            """
        ),
        {"c": company_id, "w": warehouse_id, "sku": sku},
    ).first()
    return None if row is None else row._asdict()


def list_for_warehouse(conn: Connection, company_id: str, warehouse_id: str) -> list[dict]:
    """Depodaki bütün ürünler; hiç hareketi olmayan ürün de 0 ile listelenir (stok ekranı).

    products'tan LEFT JOIN: ekran, henüz stoğu olmayan ürünü de görebilsin.
    """
    rows = conn.execute(
        text(
            """
            SELECT p.sku, p.name,
                   COALESCE(s.on_hand, 0)        AS on_hand,
                   COALESCE(s.reserved, 0)       AS reserved,
                   COALESCE(s.quarantined, 0)    AS quarantined,
                   COALESCE(s.stock_value, 0)    AS stock_value,
                   COALESCE(s.movement_count, 0) AS movement_count
              FROM products p
              LEFT JOIN stock_levels s
                     ON s.company_id = p.company_id AND s.sku = p.sku
                    AND s.warehouse_id = :w
             WHERE p.company_id = :c
             ORDER BY p.sku
            """
        ),
        {"c": company_id, "w": warehouse_id},
    ).all()
    return [row._asdict() for row in rows]


def get_layers(conn: Connection, company_id: str, warehouse_id: str, sku: str) -> list[tuple[int, int, int]]:
    """Depoda kalan FIFO partileri, eskiden yeniye: (adet, maliyet payı, paydası)."""
    rows = conn.execute(
        text(
            """
            SELECT quantity, unit_cost_num, unit_cost_den
              FROM stock_layers
             WHERE company_id = :c AND warehouse_id = :w AND sku = :sku
             ORDER BY seq
            """
        ),
        {"c": company_id, "w": warehouse_id, "sku": sku},
    ).all()
    return [(int(r.quantity), int(r.unit_cost_num), int(r.unit_cost_den)) for r in rows]


def lock_levels(conn: Connection, company_id: str, warehouse_id: str, skus: list[str]) -> dict[str, dict]:
    """Bir depodaki verilen ürünlerin stok satırlarını kilitler ve okur (sku -> satır).

    Teklif kabulü ve iptali kullanır. Neden kilit: iki teklif aynı ürünü aynı anda
    kabul ederse ikisi de "yeterli" görüp kullanılabilir stoğu aşabilirdi. FOR UPDATE
    ile ikinci kabul birincinin commit'ini bekler ve güncel `reserved` değerini görür.

    Kilit sırası: satırlar sku SIRASIYLA kilitlenir (ORDER BY ... FOR UPDATE satırları
    sırayla kilitler). Yeniden hesap aynı ürünün satırlarını warehouse_id sırasıyla
    kilitler; ikisi birlikte genel (sku, warehouse_id) sırasını izler, bu yüzden
    kabul-kabul ve kabul-yeniden hesap arasında kilitlenme (deadlock) oluşmaz.

    Hiç hareketi olmayan ürünün satırı yoktur; sözlükte bulunmaz (eldeki = 0).
    Karantina da döner: kabul, kullanılabilir stoğu karantinayı düşerek hesaplar.
    """
    rows = conn.execute(
        text(
            """
            SELECT sku, on_hand, reserved, quarantined
              FROM stock_levels
             WHERE company_id = :c AND warehouse_id = :w AND sku = ANY(:skus)
             ORDER BY sku
               FOR UPDATE
            """
        ),
        {"c": company_id, "w": warehouse_id, "skus": sorted(set(skus))},
    ).all()
    return {r.sku: {"on_hand": int(r.on_hand), "reserved": int(r.reserved),
                    "quarantined": int(r.quarantined)} for r in rows}


def add_reserved(conn: Connection, company_id: str, warehouse_id: str, sku: str, delta: int) -> None:
    """Rezerve miktarını `delta` kadar değiştirir (kabulde +, iptalde -).

    Çağıran satırı lock_levels ile kilitlemiş olmalı. `reserved >= 0` CHECK kısıtı
    hatalı bir iptalin rezervi eksiye düşürmesini veritabanı düzeyinde engeller.
    """
    conn.execute(
        text(
            """
            UPDATE stock_levels
               SET reserved = reserved + :d, updated_at = now()
             WHERE company_id = :c AND warehouse_id = :w AND sku = :sku
            """
        ),
        {"d": delta, "c": company_id, "w": warehouse_id, "sku": sku},
    )


def get_positions(conn: Connection, company_id: str, warehouse_id: str,
                  skus: list[str]) -> dict[str, tuple[int, list[tuple[int, int, int]]]]:
    """Teklif hesabı için: sku -> (eldeki, FIFO partileri [(adet, pay, payda)], eskiden yeniye).

    İki sorgu (özet + partiler) aynı anlık görüntüden okunmalıdır; çağıran bunu
    REPEATABLE READ transaction'ında çalıştırır (bkz. services/quotes.py).
    """
    levels = conn.execute(
        text(
            """
            SELECT sku, on_hand FROM stock_levels
             WHERE company_id = :c AND warehouse_id = :w AND sku = ANY(:skus)
            """
        ),
        {"c": company_id, "w": warehouse_id, "skus": list(skus)},
    ).all()
    layers = conn.execute(
        text(
            """
            SELECT sku, quantity, unit_cost_num, unit_cost_den
              FROM stock_layers
             WHERE company_id = :c AND warehouse_id = :w AND sku = ANY(:skus)
             ORDER BY sku, seq
            """
        ),
        {"c": company_id, "w": warehouse_id, "skus": list(skus)},
    ).all()
    result: dict[str, tuple[int, list[tuple[int, int, int]]]] = {
        r.sku: (int(r.on_hand), []) for r in levels
    }
    for layer in layers:
        result.setdefault(layer.sku, (0, []))[1].append(
            (int(layer.quantity), int(layer.unit_cost_num), int(layer.unit_cost_den))
        )
    return result
