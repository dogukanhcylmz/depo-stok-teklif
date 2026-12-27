"""Karantina (değişiklik talebi, 27.12) — veritabanı ve HTTP ile entegrasyon testleri.

Talep: degisiklik-talebi/KARANTINA.md.
Saf motor/doğrulama testleri test_karantina.py'de; burada uçtan uca yol sınanır:
hareket kaydı -> kuyruk -> yeniden hesap -> stock_levels.quarantined -> GET /stock ve kabul.
"""
import json
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.main import app
from app.services import movements, quotes
from app.services.errors import Conflict
from tests.conftest import PAKET
from tests.test_movements_db import SIRKET_A, drain, issue
from tests.test_quotes_db import KEY_A, create, level, load_samples, stock_with


def hold(mid, wh, qty, at, sku="CVT-100", unit="ADET"):
    return {"movementId": mid, "type": "Hold", "warehouseId": wh, "sku": sku,
            "quantity": qty, "unit": unit, "occurredAt": at}


def release(mid, wh, qty, at, sku="CVT-100", unit="ADET"):
    return {"movementId": mid, "type": "Release", "warehouseId": wh, "sku": sku,
            "quantity": qty, "unit": unit, "occurredAt": at}


def ingest(*items):
    movements.ingest(SIRKET_A, list(items))
    drain()


@pytest.fixture
def client(db):
    return TestClient(app)


# ------------------------------------------------------ belge örnekleri

def test_document_example_100_on_hand_20_reserved_30_quarantined(db):
    """Belgedeki örnek birebir: depoda 100 adet, 20 rezerve; 30 karantinaya alınırsa
    kullanılabilir 50 olur. 60 adetlik teklifin kabulü 409, 50 adetlik teklif kabul edilir."""
    stock_with(100)
    create("q-20", [("CVT-100", 20, "ADET")])
    quotes.accept(SIRKET_A, "q-20")
    ingest(hold("h-30", "ist", 30, "2026-11-02T08:00:00Z"))

    s = level()
    # 100 − 20 − 30 = 50
    assert (s["onHand"], s["reserved"], s["quarantined"], s["available"]) == (100, 20, 30, 50)

    create("q-60", [("CVT-100", 60, "ADET")])
    create("q-50", [("CVT-100", 50, "ADET")])
    with pytest.raises(Conflict) as exc:
        quotes.accept(SIRKET_A, "q-60")
    # Gerekçe yetmezliğin karantinadan geldiğini gösterir.
    assert exc.value.details["shortages"] == [
        {"sku": "CVT-100", "requested": 60, "available": 50, "onHand": 100, "reserved": 20,
         "quarantined": 30}
    ]
    assert quotes.get_quote(SIRKET_A, "q-60")["status"] == "Open"
    assert level()["reserved"] == 20          # 409'da hiçbir şey ayrılmadı

    assert quotes.accept(SIRKET_A, "q-50")["status"] == "Accepted"
    s = level()
    assert (s["reserved"], s["quarantined"], s["available"]) == (70, 30, 0)


def test_document_get_stock_response_with_sample_package_over_http(client):
    """Belgedeki yanıt birebir: başlangıç paketi + orn-CVT-100-900 (ank, 1 KOLI Hold) ->
    {onHand 44, reserved 0, quarantined 12, available 32, stockValue 123.31, movementCount 6}.
    1 KOLI x 12 = 12 adet; 44 − 0 − 12 = 32. Hold değeri değiştirmez, hareket sayısı 5 -> 6."""
    load_samples()
    body = [{"movementId": "orn-CVT-100-900", "type": "Hold", "warehouseId": "ank",
             "sku": "CVT-100", "quantity": 1, "unit": "KOLI", "occurredAt": "2026-11-05T08:00:00Z"}]
    r = client.post("/movements", json=body, headers=KEY_A)
    assert r.status_code == 202
    assert r.json() == {"accepted": 1, "duplicates": 0, "rejected": []}
    drain()

    resp = client.get("/stock/ank/CVT-100", headers=KEY_A)
    assert resp.status_code == 200
    assert json.loads(resp.text, parse_float=Decimal) == {
        "warehouseId": "ank", "sku": "CVT-100", "onHand": 44, "reserved": 0,
        "quarantined": 12, "available": 32, "stockValue": Decimal("123.31"), "movementCount": 6,
    }
    assert '"stockValue":123.31' in resp.text     # sayı, metin değil


def test_sample_package_unchanged_without_quarantine_movements(client):
    """Kural: başlangıç paketindeki örnekler aynı sonucu vermeye devam eder (karantina 0,
    kullanılabilir = eldeki − rezerve)."""
    load_samples()
    expected = json.loads((PAKET / "ornek" / "expected-stock.json").read_text(encoding="utf-8"),
                          parse_float=Decimal)
    for e in expected:
        got = json.loads(client.get(f"/stock/{e['warehouseId']}/{e['sku']}", headers=KEY_A).text,
                         parse_float=Decimal)
        assert {k: got[k] for k in e} == e
        assert got["quarantined"] == 0


# ------------------------------------------------- kullanılabilir stok

def test_quarantine_more_than_on_hand_available_is_zero_not_negative(db):
    """Kural: kullanılabilir eksiye düşerse 0 gösterilir. Karar: eldekinden fazla Hold
    sınırlanmaz -> karantina 150, eldeki 100, kullanılabilir 0."""
    stock_with(100)
    ingest(hold("h-150", "ist", 150, "2026-11-02T08:00:00Z"))
    s = level()
    assert (s["onHand"], s["quarantined"], s["available"]) == (100, 150, 0)


def test_release_more_than_quarantined_sets_zero_in_database(db):
    """Kural: Release o anda karantinadakinden fazlaysa karantina 0 olur
    (stock_levels CHECK (quarantined >= 0) ihlal edilmez, 500 yok)."""
    stock_with(40)
    ingest(hold("h-10", "ist", 10, "2026-11-02T08:00:00Z"),
           release("l-25", "ist", 25, "2026-11-03T08:00:00Z"))
    s = level()
    assert (s["quarantined"], s["available"], s["movementCount"]) == (0, 40, 3)


def test_late_release_recalculates_by_occurred_at(db):
    """Kural: Hold/Release de geç gelebilir; occurredAt sırasıyla yeniden hesaplanır.
    Önce Hold 6 (t2) işlenir; sonra ondan ÖNCE olmuş Release 10 (t1) gelir.
    occurredAt sırası: Release (karantina 0 -> 0), Hold -> 6. Sonuç 6 kalır."""
    stock_with(50)
    ingest(hold("h-6", "ist", 6, "2026-11-03T08:00:00Z"))
    assert level()["quarantined"] == 6
    ingest(release("l-10", "ist", 10, "2026-11-02T08:00:00Z"))
    assert level()["quarantined"] == 6


def test_duplicate_hold_is_counted_once(db):
    """Kural: aynı movementId (Hold) tekrar gelirse yalnızca bir kez işlenir."""
    stock_with(50)
    ingest(hold("h-dup", "ist", 5, "2026-11-02T08:00:00Z"))
    ingest(hold("h-dup", "ist", 5, "2026-11-02T08:00:00Z"))
    s = level()
    assert (s["quarantined"], s["movementCount"]) == (5, 2)   # giriş + tek Hold


def test_issue_does_not_reduce_quarantine_in_database(db):
    """Kural: Issue karantinayı değiştirmez; eldeki düşer, karantina aynı kalır,
    kullanılabilir 0'a kırpılır (50 − 0 − 30 = 20, çıkış 40 sonrası 10 − 30 < 0 -> 0)."""
    stock_with(50)
    ingest(hold("h-30", "ist", 30, "2026-11-02T08:00:00Z"),
           issue("i-40", "ist", 40, "2026-11-03T08:00:00Z"))
    s = level()
    assert (s["onHand"], s["quarantined"], s["available"]) == (10, 30, 0)


def test_stock_list_endpoint_shows_quarantine(client):
    """Kural: stok ekranı karantina miktarını da gösterir -> liste ucu `quarantined` döner;
    hareketi olmayan ürün 0 ile listelenir."""
    stock_with(100)
    ingest(hold("h-30", "ist", 30, "2026-11-02T08:00:00Z"))
    rows = {r["sku"]: r for r in client.get("/stock/ist", headers=KEY_A).json()}
    assert (rows["CVT-100"]["quarantined"], rows["CVT-100"]["available"]) == (30, 70)
    assert (rows["KLM-025"]["quarantined"], rows["KLM-025"]["available"]) == (0, 0)


# ------------------------------------- önceki kabuller ve teklif hesabı

def test_hold_after_accept_keeps_reservation_and_accept_stays_idempotent(db):
    """Kural: daha önce kabul edilmiş teklifler ve rezervasyonları bozulmaz.
    Kabulden sonra gelen Hold rezervi düşürmez; teklif Accepted kalır; aynı teklife
    tekrar kabul 409 değil 2xx döner; kullanılabilir 0'a kırpılır. İptal rezervi bırakır."""
    stock_with(100)
    create("q-80", [("CVT-100", 80, "ADET")])
    quotes.accept(SIRKET_A, "q-80")
    ingest(hold("h-50", "ist", 50, "2026-11-02T08:00:00Z"))

    s = level()
    # 100 − 80 − 50 = −30 -> 0
    assert (s["onHand"], s["reserved"], s["quarantined"], s["available"]) == (100, 80, 50, 0)
    assert quotes.get_quote(SIRKET_A, "q-80")["status"] == "Accepted"
    assert quotes.accept(SIRKET_A, "q-80")["status"] == "Accepted"
    assert level()["reserved"] == 80

    quotes.cancel(SIRKET_A, "q-80")
    s = level()
    assert (s["reserved"], s["quarantined"], s["available"]) == (0, 50, 50)


def test_quote_amount_cost_and_approval_unchanged_by_quarantine(db):
    """Kural: teklif tutarı, maliyeti ve requiresApproval hesabı değişmez.
    Aynı satırlarla biri karantinadan önce, biri sonra oluşturulan iki teklif aynıdır.
    Karantina eldekini aşsa bile stockOk değişmez (onay hesabı eldeki stoğa bakar)."""
    stock_with(100, cost="2")
    lines = [("CVT-100", 60, "ADET")]
    before = create("q-once", lines).quote
    ingest(hold("h-100", "ist", 100, "2026-11-02T08:00:00Z"))
    after = create("q-sonra", lines).quote

    def comparable(q):
        return {k: v for k, v in q.items() if k not in ("quoteId", "createdAt", "updatedAt")}

    assert comparable(after) == comparable(before)
    assert after["requiresApproval"] is False
    assert after["lines"][0]["stockOk"] is True
    # Maliyet yanıtta yok; DB'de saklanan satır maliyeti de aynı olmalı.
    with db.connect() as conn:
        costs = conn.execute(text(
            "SELECT quote_id, cost FROM quote_lines WHERE company_id='sirket-a' "
            "AND quote_id IN ('q-once','q-sonra') ORDER BY quote_id")).all()
    assert costs[0].cost == costs[1].cost == Decimal("120")   # 60 x 2


def test_accept_sees_pending_hold_not_yet_processed_by_worker(db):
    """Kural: kabul, yeni kullanılabilir stoğa göre yapılır. Hold kaydedildi ama işleyici
    henüz hesaplamadıysa da kabul onu görür: kabul önce o ürünün bekleyen hesabını işler.
    100 eldeki, 70 karantina (bekliyor) -> 40 adetlik kabul 409 (kullanılabilir 30)."""
    stock_with(100)
    create("q-40", [("CVT-100", 40, "ADET")])
    movements.ingest(SIRKET_A, [hold("h-70", "ist", 70, "2026-11-02T08:00:00Z")])   # drain YOK
    with pytest.raises(Conflict) as exc:
        quotes.accept(SIRKET_A, "q-40")
    assert exc.value.details["shortages"][0]["available"] == 30
    assert level()["reserved"] == 0


def test_release_makes_stock_acceptable_again(db):
    """Kural: Release karantinadan çıkarır -> kullanılabilir artar ve önce 409 alan
    teklif artık kabul edilir (409 kalıcı bir durum değildir)."""
    stock_with(100)
    ingest(hold("h-80", "ist", 80, "2026-11-02T08:00:00Z"))
    create("q-50", [("CVT-100", 50, "ADET")])
    with pytest.raises(Conflict):
        quotes.accept(SIRKET_A, "q-50")
    ingest(release("l-40", "ist", 40, "2026-11-03T08:00:00Z"))
    # 100 − 0 − 40 = 60 >= 50
    assert quotes.accept(SIRKET_A, "q-50")["status"] == "Accepted"


def test_accept_409_body_over_http_contains_quarantine(client):
    """Ekranın gerekçe göstermesi için 409 gövdesinde karantina bilgisi bulunur."""
    stock_with(10)
    ingest(hold("h-8", "ist", 8, "2026-11-02T08:00:00Z"))
    create("q-5", [("CVT-100", 5, "ADET")])
    r = client.post("/quotes/q-5/accept", headers=KEY_A)
    assert r.status_code == 409
    shortage = r.json()["details"]["shortages"][0]
    assert (shortage["available"], shortage["quarantined"]) == (2, 8)


def test_movement_unit_cost_on_hold_is_ignored_and_stored_null(db):
    """Karar: Hold/Release'te gelen unitCost / toWarehouseId yok sayılır. DB kısıtı
    (unit_cost yalnızca Receipt'te) ihlal edilmez, hareket reddedilmez."""
    stock_with(10)
    result = movements.ingest(SIRKET_A, [{**hold("h-x", "ist", 2, "2026-11-02T08:00:00Z"),
                                          "unitCost": Decimal("9.99"), "toWarehouseId": "ank"}])
    drain()
    assert (result.accepted, result.rejected) == (1, [])
    assert level()["quarantined"] == 2
    with db.connect() as conn:
        row = conn.execute(text("SELECT unit_cost, to_warehouse_id FROM movements "
                                "WHERE company_id='sirket-a' AND movement_id='h-x'")).one()
    assert (row.unit_cost, row.to_warehouse_id) == (None, None)
