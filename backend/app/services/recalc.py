"""Yeniden hesap: kuyruktaki (şirket, sku) işini FIFO motoruyla hesaplayıp yazar.

Akış (tek transaction):
    işi kilitle (SKIP LOCKED) -> o ürünün tüm hareketlerini oku -> fifo.replay
    -> stock_levels/stock_layers'ı yaz -> işi sil -> NOTIFY stock_changed -> commit
Çökme/hata olursa transaction geri alınır: eski stok değerleri ve iş yerinde
kalır, iş sonra tekrar denenir. Yarım yazılmış stok oluşmaz.

Kural: hareketler occurredAt sırasıyla değerlendirilir; geç gelen hareket sonucu
yeniden hesaplatır. -> Her iş ürünün bütün geçmişini baştan oynatır.
"""
from __future__ import annotations

import logging
from fractions import Fraction
from typing import Any, Iterable

from sqlalchemy import Connection

from app.db import engine
from app.domain import fifo
from app.domain.money import round_half_up, to_fraction
from app.repositories import events, movements, recalc_jobs, stock
from app.repositories.recalc_jobs import Job
from app.repositories.stock import LevelWrite

log = logging.getLogger(__name__)


def process_next() -> Job | None:
    """Kuyruktan bir iş alıp işler. İşlenen işi, kuyruk boşsa None döner.

    Hata olursa işin transaction'ı geri alınır, iş kuyruğun sonuna atılır ve
    hata yeniden fırlatılır (işleyici döngüsü loglar ve devam eder).
    """
    job: Job | None = None
    try:
        with engine.begin() as conn:
            job = recalc_jobs.claim_next(conn)
            if job is None:
                return None
            recalculate(conn, job.company_id, job.sku)
            recalc_jobs.delete(conn, job)
        return job
    except Exception:
        if job is not None:
            log.exception("Yeniden hesap başarısız: %s/%s", job.company_id, job.sku)
            with engine.begin() as conn:
                recalc_jobs.postpone(conn, job)
        raise


def process_pending_for(company_id: str, skus: Iterable[str]) -> None:
    """Verilen ürünlerin bekleyen işlerini hemen (çağıranın iş parçacığında) işler.

    Teklif hesabı gibi güncel stoğa ihtiyaç duyan yerler kullanır: hareket
    kaydedilmiş ama işleyici henüz hesaplamamışsa beklemek yerine kendisi hesaplar.
    İşleyici o işi o anda işliyorsa claim() onun bitmesini bekler; sonra iş
    silinmiş olacağı için tekrar hesap yapılmaz.
    """
    for sku in sorted(set(skus)):
        with engine.begin() as conn:
            if recalc_jobs.claim(conn, company_id, sku):
                recalculate(conn, company_id, sku)
                recalc_jobs.delete(conn, Job(company_id, sku))


def recalculate(conn: Connection, company_id: str, sku: str) -> None:
    """Bir ürünün tüm depolardaki stoğunu baştan hesaplayıp yazar (çağıranın transaction'ında)."""
    rows = movements.load_for_replay(conn, company_id, sku)
    result = fifo.replay(_to_domain(row) for row in rows)

    levels = [
        LevelWrite(
            warehouse_id=warehouse_id,
            on_hand=st.on_hand,
            # Kural: stok değeri yalnızca en sonda 2 haneye yuvarlanır.
            stock_value=round_half_up(st.value),
            movement_count=st.movement_count,
            # Kural (karantina): karantina hareketlerden türer; on_hand gibi her hesapta
            # baştan yazılır. Kullanılabilir stok okunurken bundan düşülür.
            quarantined=st.quarantined,
            # Birim maliyet kesin kesir olarak saklanır (pay/payda); teklif maliyeti
            # bu partilerden yuvarlama kaybı olmadan hesaplanır.
            layers=[(layer.quantity, layer.unit_cost.numerator, layer.unit_cost.denominator)
                    for layer in st.layers],
        )
        for warehouse_id, st in result.items()
    ]
    stock.write_recalculated(conn, company_id, sku, levels)

    # Ekranlar (hangi API kopyasına bağlı olursa olsun) commit'ten sonra haber alır.
    events.notify(conn, events.STOCK_CHANGED, {
        "companyId": company_id,
        "sku": sku,
        "warehouses": sorted(result),
    })


def _to_domain(row: dict[str, Any]) -> fifo.Movement:
    """Veritabanı satırını FIFO motorunun hareketine çevirir.

    Receipt maliyeti bildirilen birim (adet/koli) içindir; motor ADET başı
    maliyetle çalışır: toplam maliyet / adet = unit_cost x quantity / quantity_units.
    Ör. 17 koli x 33.63 TL, koli 12 adet -> adet başı 33.63/12 = 2.8025 (kesin kesir).
    """
    unit_cost: Fraction | None = None
    if row["type"] == fifo.RECEIPT:
        unit_cost = to_fraction(row["unit_cost"]) * row["quantity"] / row["quantity_units"]
    return fifo.Movement(
        movement_id=row["movement_id"],
        type=row["type"],
        warehouse_id=row["warehouse_id"],
        to_warehouse_id=row["to_warehouse_id"],
        quantity_units=int(row["quantity_units"]),
        occurred_at=row["occurred_at"],
        unit_cost=unit_cost,
    )
