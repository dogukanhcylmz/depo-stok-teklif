"""Hareket kayıtları ve reddedilen hareketler."""
from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, text

from app.domain.movement_input import Rejection, ValidMovement
from app.domain.text import make_storable


def insert_if_new(conn: Connection, company_id: str, movement: ValidMovement) -> bool:
    """Hareketi yazar; aynı movementId daha önce kaydedildiyse hiçbir şey yapmaz.

    Kural: aynı movementId yalnızca bir kez işlenir. Koruma UNIQUE
    (company_id, movement_id) kısıtındadır: iki API kopyası aynı hareketi aynı
    anda yazmaya çalışsa bile yalnızca biri satır ekler, diğeri sessizce atlar.
    Varsayım: aynı id farklı içerikle gelirse ilk kaydedilen geçerli kalır.

    Dönüş: satır eklendiyse True, tekrar ise False.
    """
    row = conn.execute(
        text(
            """
            INSERT INTO movements (company_id, movement_id, type, warehouse_id, to_warehouse_id,
                                   sku, quantity, unit, quantity_units, unit_cost, occurred_at)
            VALUES (:company_id, :movement_id, :type, :warehouse_id, :to_warehouse_id,
                    :sku, :quantity, :unit, :quantity_units, :unit_cost, :occurred_at)
            ON CONFLICT (company_id, movement_id) DO NOTHING
            RETURNING id
            """
        ),
        {
            "company_id": company_id,
            "movement_id": movement.movement_id,
            "type": movement.type,
            "warehouse_id": movement.warehouse_id,
            "to_warehouse_id": movement.to_warehouse_id,
            "sku": movement.sku,
            "quantity": movement.quantity,
            "unit": movement.unit,
            "quantity_units": movement.quantity_units,
            "unit_cost": movement.unit_cost,
            "occurred_at": movement.occurred_at,
        },
    ).first()
    return row is not None


def insert_rejection(conn: Connection, company_id: str, rejection: Rejection) -> None:
    """İşlenemeyen hareketi denetim izi olarak saklar (stoğu etkilemez)."""
    conn.execute(
        text(
            """
            INSERT INTO rejected_movements (company_id, movement_id, reason, payload)
            VALUES (:company_id, :movement_id, :reason, CAST(:payload AS jsonb))
            """
        ),
        {
            "company_id": company_id,
            "movement_id": rejection.movement_id,
            "reason": _strip_nul(rejection.reason),
            "payload": json.dumps(_json_safe(rejection.payload), ensure_ascii=False),
        },
    )


def _json_safe(value: Any) -> Any:
    """Reddedilen ham yükü jsonb'ye yazılabilir hâle getirir.

    Neden: ham yük tam da bozuk olduğu için reddedildi; içinde NaN/Infinity
    (JSON standardı dışı, jsonb kabul etmez), NUL karakter (\\u0000) veya tek başına
    vekil karakter (\\ud800; UTF-8'e kodlanamaz) olabilir. Bunlar metne çevrilmezse denetim kaydını yazmak tüm
    transaction'ı düşürür ve dizideki geçerli hareketler de kaybolurdu.
    """
    if isinstance(value, dict):
        return {_strip_nul(str(k)): _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    if isinstance(value, str):
        return _strip_nul(value)
    if isinstance(value, bool) or value is None or isinstance(value, int):
        return value
    if isinstance(value, Decimal):
        return str(value)  # NaN/Infinity dahil kayıpsız metin
    if isinstance(value, float):
        return repr(value)  # nan/inf dahil hepsi metin; kayıpsız
    return str(value)


def _strip_nul(text_value: str) -> str:
    """PostgreSQL text/jsonb NUL ve tek başına vekil karakter saklayamaz; görünür kaçış
    dizisine çevrilir (bkz. domain/text.py)."""
    return make_storable(text_value)


def load_for_replay(conn: Connection, company_id: str, sku: str) -> list[dict[str, Any]]:
    """Bir şirketteki bir ürünün TÜM hareketleri, occurredAt + movementId sırasıyla.

    En sık çalışan sorgulardan biri (her yeniden hesapta). ix_movements_replay
    (company_id, sku, occurred_at, movement_id) indeksi hem filtreyi hem sıralamayı
    karşılar; PostgreSQL ayrıca sıralama yapmaz.
    """
    rows = conn.execute(
        text(
            """
            SELECT movement_id, type, warehouse_id, to_warehouse_id,
                   quantity, quantity_units, unit_cost, occurred_at
              FROM movements
             WHERE company_id = :c AND sku = :sku
             ORDER BY occurred_at, movement_id
            """
        ),
        {"c": company_id, "sku": sku},
    ).all()
    return [row._asdict() for row in rows]


def count_for(conn: Connection, company_id: str) -> int:
    """Şirketin kayıtlı hareket sayısı (teşhis/test amaçlı)."""
    return conn.execute(
        text("SELECT count(*) FROM movements WHERE company_id = :c"), {"c": company_id}
    ).scalar_one()
