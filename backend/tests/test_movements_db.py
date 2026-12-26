"""Hareket alımı ve yeniden hesap: veritabanıyla entegrasyon testleri.

En riskli davranışlar: tekrar, kalıcılık (2xx = kayıp yok), çökmede tutarlılık,
eşzamanlılık (iki kopya), şirket ayrımı ve geç gelen hareket.
"""
import json
import threading
from decimal import Decimal

import pytest
from sqlalchemy import text

from app.domain.company import Company
from app.repositories import recalc_jobs
from app.services import movements, recalc, stock
from tests.conftest import PAKET

SIRKET_A = Company(id="sirket-a", name="Örnek Elektrik A.Ş.", min_margin_percent=Decimal("15"))
SIRKET_B = Company(id="sirket-b", name="Deneme Ticaret", min_margin_percent=Decimal("10"))


def receipt(mid, wh, qty, cost, at, sku="CVT-100", unit="ADET"):
    return {"movementId": mid, "type": "Receipt", "warehouseId": wh, "sku": sku,
            "quantity": qty, "unit": unit, "unitCost": Decimal(str(cost)), "occurredAt": at}


def issue(mid, wh, qty, at, sku="CVT-100"):
    return {"movementId": mid, "type": "Issue", "warehouseId": wh, "sku": sku,
            "quantity": qty, "unit": "ADET", "occurredAt": at}


def drain() -> int:
    """Kuyruktaki bütün işleri senkron işler (testte işleyici kapalı)."""
    n = 0
    while recalc.process_next() is not None:
        n += 1
    return n


def scalar(db, sql, **params):
    with db.connect() as conn:
        return conn.execute(text(sql), params).scalar_one()


# ------------------------------------------------------------- kalıcılık

def test_ingest_persists_movement_and_job_before_any_processing(db):
    """Kural: 2xx = hareket kalıcı. Yanıt döndüğünde hareket ve hesap işi DB'de,
    işleyici hiç çalışmasa (ya da hemen çökse) bile kaybolmaz."""
    result = movements.ingest(SIRKET_A, [receipt("m1", "ank", 10, 4, "2026-11-01T08:00:00Z")])
    assert result.accepted == 1
    assert scalar(db, "SELECT count(*) FROM movements") == 1
    assert scalar(db, "SELECT count(*) FROM recalc_jobs WHERE sku = 'CVT-100'") == 1
    # Stok henüz hesaplanmadı (asenkron); servis sıfır döner, hata vermez.
    assert stock.get_stock(SIRKET_A, "ank", "CVT-100")["onHand"] == 0
    drain()
    assert stock.get_stock(SIRKET_A, "ank", "CVT-100")["onHand"] == 10


def test_worker_crash_mid_recalculation_keeps_job_and_old_stock(db, monkeypatch):
    """Çökme: yeniden hesap yazarken hata olursa transaction geri alınır; eski stok
    bozulmaz, iş kuyrukta kalır ve sonra başarıyla işlenir."""
    movements.ingest(SIRKET_A, [receipt("m1", "ank", 10, 4, "2026-11-01T08:00:00Z")])
    drain()
    movements.ingest(SIRKET_A, [receipt("m2", "ank", 5, 6, "2026-11-02T08:00:00Z")])

    def boom(*args, **kwargs):
        raise RuntimeError("yazma sırasında çökme")

    monkeypatch.setattr(recalc.stock, "write_recalculated", boom)
    with pytest.raises(RuntimeError):
        recalc.process_next()
    assert stock.get_stock(SIRKET_A, "ank", "CVT-100")["onHand"] == 10  # eski değer duruyor
    assert scalar(db, "SELECT count(*) FROM recalc_jobs") == 1          # iş kaybolmadı

    monkeypatch.undo()
    drain()
    assert stock.get_stock(SIRKET_A, "ank", "CVT-100")["onHand"] == 15


# ----------------------------------------------------------------- tekrar

def test_same_movement_id_is_processed_once_across_requests(db):
    """Kural: aynı movementId yalnızca bir kez işlenir (istek içinde ve istekler arasında)."""
    m = receipt("m1", "ank", 10, 4, "2026-11-01T08:00:00Z")
    first = movements.ingest(SIRKET_A, [m, m])
    second = movements.ingest(SIRKET_A, [m])
    assert (first.accepted, first.duplicates) == (1, 1)
    assert (second.accepted, second.duplicates) == (0, 1)
    drain()
    st = stock.get_stock(SIRKET_A, "ank", "CVT-100")
    assert (st["onHand"], st["movementCount"]) == (10, 1)


def test_duplicate_id_with_different_content_keeps_first(db):
    """Varsayım: aynı id farklı içerikle gelirse ilk kaydedilen geçerli kalır."""
    movements.ingest(SIRKET_A, [receipt("m1", "ank", 10, 4, "2026-11-01T08:00:00Z")])
    movements.ingest(SIRKET_A, [receipt("m1", "ank", 999, 4, "2026-11-01T08:00:00Z")])
    drain()
    assert stock.get_stock(SIRKET_A, "ank", "CVT-100")["onHand"] == 10


def test_concurrent_requests_with_overlapping_movements_no_error_no_double(db):
    """Eşzamanlılık: aynı hareketleri FARKLI sırada içeren paralel istekler (iki API
    kopyası gibi) hata/deadlock üretmez ve her hareket bir kez kaydedilir."""
    batch = [receipt(f"m{i:02d}", "ank", 1, 4, f"2026-11-01T08:{i:02d}:00Z") for i in range(20)]
    errors: list[Exception] = []

    def send(items):
        try:
            movements.ingest(SIRKET_A, items)
        except Exception as exc:  # noqa: BLE001 - testte her hatayı topla
            errors.append(exc)

    threads = [threading.Thread(target=send, args=(batch if i % 2 else list(reversed(batch)),))
               for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert scalar(db, "SELECT count(*) FROM movements") == 20
    drain()
    assert stock.get_stock(SIRKET_A, "ank", "CVT-100")["onHand"] == 20


def test_two_workers_in_parallel_process_queue_without_error(db):
    """İki kopyanın işleyicileri aynı kuyruğu paralel boşaltır (SKIP LOCKED): hata yok,
    kuyruk boşalır, sonuç doğru."""
    items = []
    for sku in ("CVT-100", "KBL-110", "KLM-025"):
        items += [receipt(f"{sku}-{i}", "ank", 2, 3, f"2026-11-01T08:{i:02d}:00Z", sku=sku)
                  for i in range(5)]
    movements.ingest(SIRKET_A, items)
    errors: list[Exception] = []

    def work():
        try:
            drain()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    with db.connect() as conn:
        assert recalc_jobs.pending_count(conn) == 0
    for sku in ("CVT-100", "KBL-110", "KLM-025"):
        assert stock.get_stock(SIRKET_A, "ank", sku)["onHand"] == 10


# --------------------------------------------------------------- sıralama

def test_late_movement_triggers_recalculation_by_occurred_at(db):
    """Kural: geç gelen hareket sonucu yeniden hesaplatır (occurredAt sırası)."""
    movements.ingest(SIRKET_A, [
        receipt("r2", "ank", 10, 6, "2026-11-02T08:00:00Z"),
        issue("i1", "ank", 5, "2026-11-03T08:00:00Z"),
    ])
    drain()
    assert stock.get_stock(SIRKET_A, "ank", "CVT-100")["stockValue"] == Decimal("30.00")  # 5 x 6

    # 48 saat gecikmeyle gelen, daha önce olmuş giriş: çıkış artık 4 TL'lik partiden düşer.
    movements.ingest(SIRKET_A, [receipt("r1", "ank", 10, 4, "2026-11-01T08:00:00Z")])
    drain()
    st = stock.get_stock(SIRKET_A, "ank", "CVT-100")
    assert st["onHand"] == 15
    assert st["stockValue"] == Decimal("80.00")  # 5 x 4 + 10 x 6


def test_sample_package_through_database(db):
    """Örnek paket: karışık sıralı ve tekrarlı hareketler DB üzerinden expected-stock.json'u verir."""
    items = json.loads((PAKET / "ornek" / "movements.json").read_text(encoding="utf-8"),
                       parse_float=Decimal)
    for i in range(0, len(items), 4):  # ornek_kontrol.py gibi 4'erli gönder
        movements.ingest(SIRKET_A, items[i:i + 4])
    drain()
    expected = json.loads((PAKET / "ornek" / "expected-stock.json").read_text(encoding="utf-8"),
                          parse_float=Decimal)
    for e in expected:
        got = stock.get_stock(SIRKET_A, e["warehouseId"], e["sku"])
        assert {k: got[k] for k in e} == e


def test_recalculation_never_overwrites_reserved(db):
    """`reserved` hareketlerden türemez; yeniden hesap onu ezmemeli."""
    movements.ingest(SIRKET_A, [receipt("m1", "ank", 10, 4, "2026-11-01T08:00:00Z")])
    drain()
    with db.begin() as conn:
        conn.execute(text("UPDATE stock_levels SET reserved = 3 WHERE warehouse_id = 'ank'"))
    movements.ingest(SIRKET_A, [receipt("m2", "ank", 5, 4, "2026-11-02T08:00:00Z")])
    drain()
    st = stock.get_stock(SIRKET_A, "ank", "CVT-100")
    assert (st["onHand"], st["reserved"], st["available"]) == (15, 3, 12)


# ---------------------------------------------------------- şirket ayrımı

def test_movement_for_other_company_warehouse_is_skipped_rest_processed(db):
    """Kural: başka şirkete ait depo için gelen hareket işlenmez, hiçbir stoğu etkilemez;
    dizideki diğer hareketler işlenir."""
    result = movements.ingest(SIRKET_A, [
        receipt("x1", "izm", 50, 4, "2026-11-01T08:00:00Z"),  # izm, sirket-b'nin deposu
        receipt("ok1", "ank", 10, 4, "2026-11-01T08:00:00Z"),
    ])
    assert result.accepted == 1
    assert [r["movementId"] for r in result.rejected] == ["x1"]
    drain()
    assert stock.get_stock(SIRKET_A, "ank", "CVT-100")["onHand"] == 10
    assert stock.get_stock(SIRKET_B, "izm", "CVT-100")["onHand"] == 0
    assert scalar(db, "SELECT count(*) FROM stock_levels WHERE company_id = 'sirket-b'") == 0
    assert scalar(db, "SELECT count(*) FROM rejected_movements") == 1


def test_same_movement_id_in_two_companies_is_independent(db):
    """movementId tekilliği şirket bazındadır."""
    movements.ingest(SIRKET_A, [receipt("ortak", "ank", 10, 4, "2026-11-01T08:00:00Z")])
    result = movements.ingest(SIRKET_B, [receipt("ortak", "izm", 7, 4, "2026-11-01T08:00:00Z")])
    assert result.accepted == 1
    drain()
    assert stock.get_stock(SIRKET_B, "izm", "CVT-100")["onHand"] == 7


def test_koli_converted_with_company_specific_pack_size(db):
    """Kural: KOLI, ürünün packSize'ıyla adede çevrilir. Aynı sku iki şirkette farklı
    packSize'a sahip (A: 12, B: 20)."""
    movements.ingest(SIRKET_A, [receipt("a1", "ank", 2, 24, "2026-11-01T08:00:00Z", unit="KOLI")])
    movements.ingest(SIRKET_B, [receipt("b1", "izm", 2, 40, "2026-11-01T08:00:00Z", unit="KOLI")])
    drain()
    a = stock.get_stock(SIRKET_A, "ank", "CVT-100")
    b = stock.get_stock(SIRKET_B, "izm", "CVT-100")
    assert (a["onHand"], a["stockValue"]) == (24, Decimal("48.00"))  # 2 koli x 24 TL
    assert (b["onHand"], b["stockValue"]) == (40, Decimal("80.00"))  # 2 koli x 40 TL
