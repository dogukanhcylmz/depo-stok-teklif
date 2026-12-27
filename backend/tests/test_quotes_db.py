"""Teklif ve rezervasyon: veritabanıyla entegrasyon testleri.

En riskli davranışlar: örnek tekliflerin birebir tutması, teklifin sabitlenmesi,
aynı quoteId, hepsi-ya-hiç rezervasyon, eşzamanlı kabul (500 yok, gereksiz 409
yok, aşırı rezervasyon yok), tekrar çağrılabilir kabul/iptal, 409 kuralları ve
şirket ayrımı. HTTP testleri gerçek uygulama + gerçek API anahtarıyla çalışır.
"""
import json
import threading
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.domain.pricing import LineInput
from app.main import app
from app.services import movements, quotes, stock
from app.services.errors import Conflict, Invalid, NotFound
from tests.conftest import PAKET
from tests.test_movements_db import SIRKET_A, SIRKET_B, drain, issue, receipt

KEY_A = {"X-Api-Key": "test-anahtar-sirket-a"}
KEY_B = {"X-Api-Key": "test-anahtar-sirket-b"}
T0 = "2026-11-01T08:00:00Z"


def load_samples():
    """ornek/movements.json'u işler (örnek teklifler hareketlerden sonra gönderilir)."""
    data = json.loads((PAKET / "ornek" / "movements.json").read_text(encoding="utf-8"),
                      parse_float=Decimal)
    movements.ingest(SIRKET_A, data)
    drain()


def stock_with(qty, cost="1", wh="ist", sku="CVT-100", mid=None, at=T0):
    """Depoya tek bir mal kabulü ekleyip hesaplatır."""
    movements.ingest(SIRKET_A, [receipt(mid or f"r-{wh}-{sku}-{qty}-{at}", wh, qty, cost, at, sku=sku)])
    drain()


def create(quote_id, lines, customer="mus-2", wh="ist", company=SIRKET_A):
    return quotes.create_quote(company, quote_id, customer, wh,
                               [LineInput(sku, qty, unit) for sku, qty, unit in lines])


def level(sku="CVT-100", wh="ist"):
    return stock.get_stock(SIRKET_A, wh, sku)


@pytest.fixture
def client(db):
    return TestClient(app)


# ------------------------------------------------------ örnek teklifler

def test_sample_quotes_match_expected_exactly(db):
    """Kural seti (kademe, alıcı indirimi, satır yuvarlama, oran başına KDV, marj, stok):
    ornek/quotes.json'daki 4 teklifin beklenen yanıtı birebir tutar."""
    load_samples()
    samples = json.loads((PAKET / "ornek" / "quotes.json").read_text(encoding="utf-8"),
                         parse_float=Decimal)
    for sample in samples:
        req, expected = sample["request"], sample["expected"]
        result = create(req["quoteId"], [(l["sku"], l["quantity"], l["unit"]) for l in req["lines"]],
                        customer=req["customerId"], wh=req["warehouseId"])
        got = result.quote
        assert result.created
        assert got["status"] == expected["status"]
        assert got["requiresApproval"] is expected["requiresApproval"], req["quoteId"]
        assert [(l["sku"], l["net"]) for l in got["lines"]] == \
               [(l["sku"], l["net"]) for l in expected["lines"]], req["quoteId"]
        for field in ("netTotal", "vatTotal", "grandTotal"):
            assert got[field] == expected[field], (req["quoteId"], field)


def test_sample_quotes_over_http_twice_and_get(client):
    """ornek_kontrol.py'nin yaptığı akış: POST, aynı POST tekrar, GET -> üçü de aynı teklif;
    ilk POST 201, tekrar 200. Tutarlar JSON'da sayıdır."""
    load_samples()
    sample = json.loads((PAKET / "ornek" / "quotes.json").read_text(encoding="utf-8"))[1]
    first = client.post("/quotes", json=sample["request"], headers=KEY_A)
    again = client.post("/quotes", json=sample["request"], headers=KEY_A)
    got = client.get(f"/quotes/{sample['request']['quoteId']}", headers=KEY_A)
    assert (first.status_code, again.status_code, got.status_code) == (201, 200, 200)
    assert first.json() == again.json() == got.json()
    assert '"vatTotal":229.20' in first.text  # metin değil sayı


# ---------------------------------------------------------- sabitleme

def test_quote_is_frozen_against_later_stock_and_cost_changes(db):
    """Kural: teklif oluştuğu anda sabitlenir; sonraki stok/maliyet değişiklikleri onu etkilemez.
    Varsayım kontrolü: ayrıca seed fiyatı değişse bile satır fiyatı sabit (satıra yazıldı)."""
    stock_with(10, cost="4")
    before = create("q-frozen", [("CVT-100", 10, "ADET")]).quote
    assert before["requiresApproval"] is False
    # Sonradan: stok tükenir, maliyet çok artar.
    movements.ingest(SIRKET_A, [issue("i-1", "ist", 10, "2026-11-02T08:00:00Z"),
                                receipt("r-pahali", "ist", 5, "999", "2026-11-03T08:00:00Z")])
    drain()
    with db.begin() as conn:
        conn.execute(text("UPDATE products SET list_price = 1 WHERE company_id='sirket-a' AND sku='CVT-100'"))
    try:
        after = quotes.get_quote(SIRKET_A, "q-frozen")
    finally:
        with db.begin() as conn:
            conn.execute(text("UPDATE products SET list_price = 5.19 WHERE company_id='sirket-a' AND sku='CVT-100'"))
    assert after == before


def test_same_quote_id_returns_first_quote_even_with_different_body(db):
    """Kural: aynı quoteId yeni teklif oluşturmaz, ilk teklifi döner (Varsayım: gövde farklı olsa da)."""
    stock_with(100)
    first = create("q-dup", [("CVT-100", 1, "ADET")])
    second = create("q-dup", [("CVT-100", 50, "ADET")], customer="mus-1")
    assert first.created and not second.created
    assert second.quote == first.quote
    with db.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM quote_lines WHERE quote_id='q-dup'")).scalar_one() == 1


def test_concurrent_same_quote_id_creates_one_quote_no_error(db):
    """Kural + iki kopya: aynı quoteId aynı anda 8 kez gelir -> tek teklif, hepsi aynı yanıt, hata yok."""
    stock_with(100)
    results, errors = [], []
    barrier = threading.Barrier(8)

    def go():
        try:
            barrier.wait()
            results.append(create("q-race", [("CVT-100", 5, "ADET")]))
        except Exception as exc:  # noqa: BLE001 - testte her hatayı topla
            errors.append(exc)

    threads = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    assert sum(r.created for r in results) == 1
    assert len({json.dumps(r.quote, default=str, sort_keys=True) for r in results}) == 1


def test_quote_sees_pending_unprocessed_receipt(db):
    """Hareket kaydedildi ama işleyici henüz hesaplamadı: teklif yine güncel stokla hesaplanır
    (bekleyen iş teklif öncesi işlenir); aksi hâlde stok 0 görünüp gereksiz onay çıkardı."""
    movements.ingest(SIRKET_A, [receipt("r-pending", "ist", 10, "1", T0)])  # drain YOK
    quote = create("q-pending", [("CVT-100", 10, "ADET")]).quote
    assert quote["lines"][0]["stockOk"] is True


# -------------------------------------------------------------- kabul

def test_accept_reserves_all_lines(db):
    """Kural: kabul bütün satırlar için stok ayırır; kullanılabilir = eldeki - rezerve."""
    stock_with(50)
    stock_with(50, sku="KLM-025")
    create("q-acc", [("CVT-100", 10, "ADET"), ("KLM-025", 1, "KOLI")])  # KLM 1 koli = 50 adet
    result = quotes.accept(SIRKET_A, "q-acc")
    assert result["status"] == "Accepted"
    assert (level()["reserved"], level()["available"]) == (10, 40)
    assert (level("KLM-025")["reserved"], level("KLM-025")["available"]) == (50, 0)


def test_accept_all_or_nothing_when_one_line_short(db):
    """Kural: bir satır bile yetmiyorsa hiçbir şey ayrılmaz ve 409 döner.
    Teklif oluşurken stok yeterliydi; kabule kadar başka teklif KLM'yi ayırdı."""
    stock_with(50)
    stock_with(50, sku="KLM-025")
    create("q-a", [("CVT-100", 10, "ADET"), ("KLM-025", 30, "ADET")])
    create("q-b", [("KLM-025", 30, "ADET")])
    quotes.accept(SIRKET_A, "q-b")
    with pytest.raises(Conflict) as exc:
        quotes.accept(SIRKET_A, "q-a")
    # Karantina talebiyle BİLİNÇLİ değişti: 409 gerekçesine `quarantined` eklendi
    # (kullanıcı yetmezliğin karantinadan mı rezervden mi geldiğini görsün).
    # available = 50 − 30 − 0 = 20
    assert exc.value.details["shortages"] == [
        {"sku": "KLM-025", "requested": 30, "available": 20, "onHand": 50, "reserved": 30,
         "quarantined": 0}
    ]
    assert level()["reserved"] == 0          # CVT satırı yeterliydi ama o da ayrılmadı
    assert level("KLM-025")["reserved"] == 30
    assert quotes.get_quote(SIRKET_A, "q-a")["status"] == "Open"


def test_accept_is_idempotent(db):
    """Kural: kabul tekrar çağrılabilir; ikinci çağrı 2xx döner ve stoğu ikinci kez etkilemez."""
    stock_with(50)
    create("q-idem", [("CVT-100", 10, "ADET")])
    first = quotes.accept(SIRKET_A, "q-idem")
    second = quotes.accept(SIRKET_A, "q-idem")
    assert first == second
    assert level()["reserved"] == 10


def test_requires_approval_quote_cannot_be_accepted(db):
    """Kural: requiresApproval olan teklif kabul edilemez -> 409; stok ayrılmaz.
    Gerekçe ekranda gösterilebilsin diye yanıtta var."""
    stock_with(5)
    quote = create("q-onay", [("CVT-100", 10, "ADET")]).quote   # eldeki 5 < 10
    assert quote["requiresApproval"] is True
    with pytest.raises(Conflict) as exc:
        quotes.accept(SIRKET_A, "q-onay")
    assert exc.value.details["reasons"] == [{"lineNo": 1, "sku": "CVT-100", "reason": "stok yetersiz"}]
    assert level()["reserved"] == 0


def test_cancelled_quote_cannot_be_accepted(db):
    """Kural: iptal edilmiş teklif kabul edilemez -> 409."""
    stock_with(50)
    create("q-c", [("CVT-100", 10, "ADET")])
    quotes.cancel(SIRKET_A, "q-c")
    with pytest.raises(Conflict):
        quotes.accept(SIRKET_A, "q-c")
    assert level()["reserved"] == 0


def test_accept_uses_available_not_on_hand(db):
    """Kural: yeni rezervasyon kullanılabilir stoğu (eldeki - rezerve) aşamaz.
    Eldeki 10: ilk teklif 6 ayırır; ikinci 6'lık teklif (oluşturulurken eldeki 10 yeterliydi) 409."""
    stock_with(10)
    create("q-1", [("CVT-100", 6, "ADET")])
    create("q-2", [("CVT-100", 6, "ADET")])
    quotes.accept(SIRKET_A, "q-1")
    with pytest.raises(Conflict):
        quotes.accept(SIRKET_A, "q-2")
    assert level()["reserved"] == 6


def test_concurrent_accepts_never_over_reserve_and_no_needless_409(db):
    """Kural: eşzamanlı kabuller 500 veya gereksiz 409 üretmez, kullanılabilir stok aşılmaz.
    Eldeki 100, 10 teklif x 10 adet aynı anda kabul -> hepsi başarılı (stok tam yetiyor)."""
    stock_with(100)
    for i in range(10):
        create(f"q-par-{i}", [("CVT-100", 10, "ADET")])
    outcomes, barrier = [], threading.Barrier(10)

    def go(i):
        barrier.wait()
        try:
            quotes.accept(SIRKET_A, f"q-par-{i}")
            outcomes.append("ok")
        except Conflict:
            outcomes.append("409")
        except Exception as exc:  # noqa: BLE001
            outcomes.append(f"HATA {exc!r}")

    threads = [threading.Thread(target=go, args=(i,)) for i in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert outcomes.count("ok") == 10, outcomes
    assert level()["reserved"] == 100


def test_concurrent_accepts_with_scarce_stock_exactly_fill(db):
    """Eldeki 50, 10 teklif x 10 adet aynı anda -> tam 5 başarılı, 5 tane 409, hiç 500 yok;
    reserved tam 50 (aşırı rezervasyon yok)."""
    stock_with(50)
    for i in range(10):
        create(f"q-kit-{i}", [("CVT-100", 10, "ADET")])
    outcomes, barrier = [], threading.Barrier(10)

    def go(i):
        barrier.wait()
        try:
            quotes.accept(SIRKET_A, f"q-kit-{i}")
            outcomes.append("ok")
        except Conflict:
            outcomes.append("409")
        except Exception as exc:  # noqa: BLE001
            outcomes.append(f"HATA {exc!r}")

    threads = [threading.Thread(target=go, args=(i,)) for i in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(outcomes) == ["409"] * 5 + ["ok"] * 5, outcomes
    assert level()["reserved"] == 50


def test_concurrent_accepts_of_same_quote_reserve_once(db):
    """Aynı teklif iki kopyaya aynı anda (çift tıklama) gelir: ikisi de 2xx, stok bir kez ayrılır."""
    stock_with(50)
    create("q-cift", [("CVT-100", 10, "ADET")])
    outcomes, barrier = [], threading.Barrier(6)

    def go():
        barrier.wait()
        try:
            outcomes.append(quotes.accept(SIRKET_A, "q-cift")["status"])
        except Exception as exc:  # noqa: BLE001
            outcomes.append(f"HATA {exc!r}")

    threads = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert outcomes == ["Accepted"] * 6
    assert level()["reserved"] == 10


def test_double_accept_forced_overlap_reserves_once(db):
    """Aynı teklife iki kabul, yarışın tam o anı ZORLANARAK: stok satırı ayrı bir
    bağlantıda kilitli tutulur, iki kabul de başlar; sonra kilit bırakılır.
    Teklif satırı kilidi (FOR UPDATE) olmasaydı ikisi de "Open" görüp stoğu iki kez
    ayırırdı (reserved 20). Rastgele zamanlamalı test bunu her seferinde yakalamıyordu."""
    import time

    stock_with(50)
    create("q-zorla", [("CVT-100", 10, "ADET")])
    holder = db.connect()
    tx = holder.begin()
    holder.execute(text("SELECT 1 FROM stock_levels WHERE company_id='sirket-a' "
                        "AND warehouse_id='ist' AND sku='CVT-100' FOR UPDATE"))
    outcomes = []

    def go():
        try:
            outcomes.append(quotes.accept(SIRKET_A, "q-zorla")["status"])
        except Exception as exc:  # noqa: BLE001
            outcomes.append(f"HATA {exc!r}")

    threads = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in threads]
    time.sleep(0.5)          # iki kabul de kilide kadar ilerlesin
    tx.commit()
    holder.close()
    [t.join() for t in threads]
    assert outcomes == ["Accepted", "Accepted"]
    assert level()["reserved"] == 10


def test_crossing_skus_concurrent_accepts_do_not_deadlock(db):
    """Kilit sırası: A teklifi (KLM, CVT) ve B teklifi (CVT, KLM) farklı satır sırasıyla aynı anda
    kabul edilir. Stok satırları sku sırasıyla kilitlendiği için kilitlenme (deadlock) yok."""
    stock_with(1000)
    stock_with(1000, sku="KLM-025")
    for i in range(10):
        lines = [("KLM-025", 1, "ADET"), ("CVT-100", 1, "ADET")]
        create(f"q-x-{i}", lines if i % 2 else list(reversed(lines)))
    errors, barrier = [], threading.Barrier(10)

    def go(i):
        barrier.wait()
        try:
            quotes.accept(SIRKET_A, f"q-x-{i}")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=go, args=(i,)) for i in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    assert (level()["reserved"], level("KLM-025")["reserved"]) == (10, 10)


def test_recalculation_after_accept_keeps_reservation(db):
    """Kabulden sonra gelen hareket stoğu yeniden hesaplatır; reserved korunur."""
    stock_with(50)
    create("q-r", [("CVT-100", 10, "ADET")])
    quotes.accept(SIRKET_A, "q-r")
    stock_with(5, mid="r-sonra", at="2026-11-05T08:00:00Z")
    assert (level()["onHand"], level()["reserved"], level()["available"]) == (55, 10, 45)


# --------------------------------------------------------------- iptal

def test_cancel_releases_reservation_and_is_idempotent(db):
    """Kural: iptal ayrılan stoğu serbest bırakır; tekrar çağrı 2xx ve stoğu ikinci kez etkilemez."""
    stock_with(50)
    create("q-iptal", [("CVT-100", 10, "ADET")])
    quotes.accept(SIRKET_A, "q-iptal")
    first = quotes.cancel(SIRKET_A, "q-iptal")
    second = quotes.cancel(SIRKET_A, "q-iptal")
    assert first["status"] == second["status"] == "Cancelled"
    assert level()["reserved"] == 0


def test_cancel_open_quote_does_not_touch_stock(db):
    """Varsayım: açık teklif de iptal edilebilir; rezervi olmadığı için stok değişmez."""
    stock_with(50)
    create("q-o", [("CVT-100", 10, "ADET")])
    create("q-other", [("CVT-100", 5, "ADET")])
    quotes.accept(SIRKET_A, "q-other")
    quotes.cancel(SIRKET_A, "q-o")
    assert level()["reserved"] == 5


def test_concurrent_accept_and_cancel_end_consistent(db):
    """Aynı teklife eşzamanlı kabul ve iptal: hangi sıra olursa olsun sonunda reserved
    teklifin durumuyla tutarlı (Cancelled -> 0) ve hata yok."""
    for i in range(5):
        stock_with(10, mid=f"r-ac-{i}", at=f"2026-11-0{i + 1}T08:00:00Z")
    for i in range(10):
        create(f"q-ac-{i}", [("CVT-100", 3, "ADET")])
    errors, barrier = [], threading.Barrier(20)

    def act(fn, qid):
        barrier.wait()
        try:
            fn(SIRKET_A, qid)
        except Conflict:
            pass  # iptal önce gelirse kabul 409 alır; beklenen
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=act, args=(fn, f"q-ac-{i}"))
               for i in range(10) for fn in (quotes.accept, quotes.cancel)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    statuses = [quotes.get_quote(SIRKET_A, f"q-ac-{i}")["status"] for i in range(10)]
    assert set(statuses) == {"Cancelled"}
    assert level()["reserved"] == 0


# ---------------------------------------------------- şirket ayrımı ve HTTP

def test_other_company_cannot_see_or_change_quote(client):
    """Kural: bir şirket başka şirketin tekliflerini göremez, değiştiremez -> 404."""
    stock_with(50)
    create("q-gizli", [("CVT-100", 10, "ADET")])
    assert client.get("/quotes/q-gizli", headers=KEY_B).status_code == 404
    assert client.post("/quotes/q-gizli/accept", headers=KEY_B).status_code == 404
    assert client.post("/quotes/q-gizli/cancel", headers=KEY_B).status_code == 404
    assert all(q["quoteId"] != "q-gizli" for q in client.get("/quotes", headers=KEY_B).json())
    assert quotes.get_quote(SIRKET_A, "q-gizli")["status"] == "Open"
    assert level()["reserved"] == 0


def test_same_quote_id_in_two_companies_are_independent(db):
    """quoteId tekilliği şirket bazında: B aynı numarayla kendi teklifini oluşturur."""
    stock_with(50)
    a = create("q-ortak", [("CVT-100", 1, "ADET")])
    b = create("q-ortak", [("CVT-100", 1, "ADET")], customer="mus-b1", wh="izm", company=SIRKET_B)
    assert a.created and b.created
    assert a.quote["lines"][0]["listPrice"] != b.quote["lines"][0]["listPrice"]  # 5.19 vs 6.40


def test_body_references_of_other_company_are_rejected(db):
    """Varsayım: gövdedeki depo/alıcı/ürün başka şirketinse 422; teklif oluşmaz."""
    with pytest.raises(Invalid):
        create("q-x1", [("CVT-100", 1, "ADET")], wh="izm")             # B'nin deposu
    with pytest.raises(Invalid):
        create("q-x2", [("CVT-100", 1, "ADET")], customer="mus-b1")    # B'nin alıcısı
    with pytest.raises(Invalid):
        create("q-x3", [("YOK-999", 1, "ADET")])
    with pytest.raises(NotFound):
        quotes.get_quote(SIRKET_A, "q-x1")


@pytest.mark.parametrize("body_patch", [
    {"lines": []},
    {"lines": [{"sku": "CVT-100", "quantity": 0, "unit": "ADET"}]},
    {"lines": [{"sku": "CVT-100", "quantity": -1, "unit": "ADET"}]},
    {"lines": [{"sku": "CVT-100", "quantity": "5", "unit": "ADET"}]},
    {"lines": [{"sku": "CVT-100", "quantity": 1.5, "unit": "ADET"}]},
    {"lines": [{"sku": "CVT-100", "quantity": True, "unit": "ADET"}]},
    {"lines": [{"sku": "CVT-100", "quantity": 1, "unit": "PALET"}]},
    {"quoteId": ""},
    {"quoteId": 123},
    {"quoteId": "a\u0000b"},
    {"customerId": None},
])
def test_malformed_quote_body_is_422_not_500(client, body_patch):
    """Biçimi bozuk gövde 422 alır (500 değil) ve teklif oluşmaz."""
    body = {"quoteId": "q-bozuk", "customerId": "mus-1", "warehouseId": "ist",
            "lines": [{"sku": "CVT-100", "quantity": 1, "unit": "ADET"}], **body_patch}
    response = client.post("/quotes", json=body, headers=KEY_A)
    assert response.status_code == 422, response.text
    assert client.get("/quotes/q-bozuk", headers=KEY_A).status_code == 404


def test_http_status_codes_for_accept_flow(client):
    """HTTP eşlemesi: kabul 200, stok yetmezliği 409 (nedeniyle), bilinmeyen teklif 404, anahtarsız 401."""
    stock_with(10)
    body = {"quoteId": "h-1", "customerId": "mus-2", "warehouseId": "ist",
            "lines": [{"sku": "CVT-100", "quantity": 10, "unit": "ADET"}]}
    assert client.post("/quotes", json=body, headers=KEY_A).status_code == 201
    assert client.post("/quotes", json={**body, "quoteId": "h-2"}, headers=KEY_A).status_code == 201
    assert client.post("/quotes/h-1/accept", headers=KEY_A).status_code == 200
    conflict = client.post("/quotes/h-2/accept", headers=KEY_A)
    assert conflict.status_code == 409
    assert conflict.json()["details"]["shortages"][0]["sku"] == "CVT-100"
    assert client.post("/quotes/yok/accept", headers=KEY_A).status_code == 404
    assert client.post("/quotes/h-1/accept").status_code == 401
    assert client.get("/stock/ist/CVT-100", headers=KEY_A).json()["reserved"] == 10


def test_quote_list_newest_first_with_status_filter(client):
    """Teklif listesi: en yeni önce, durum ve onay gereği görünür; durum filtresi çalışır."""
    stock_with(50)
    create("l-1", [("CVT-100", 1, "ADET")])
    create("l-2", [("CVT-100", 100, "ADET")])   # stok yetmez -> onay gerekir
    quotes.accept(SIRKET_A, "l-1")
    listed = client.get("/quotes", headers=KEY_A).json()
    assert [q["quoteId"] for q in listed] == ["l-2", "l-1"]
    assert listed[0]["requiresApproval"] is True
    accepted = client.get("/quotes?status=Accepted", headers=KEY_A).json()
    assert [q["quoteId"] for q in accepted] == ["l-1"]
    assert client.get("/quotes?status=Bilinmiyor", headers=KEY_A).status_code == 422
