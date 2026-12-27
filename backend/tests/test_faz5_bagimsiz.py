"""Faz 5 (Karantina değişiklik talebi) — bağımsız, şüpheci test seti.

Kuralların kaynağı: degisiklik-talebi/KARANTINA.md (birebir) +
"Karantina (Faz 5...)" kararları:
  (1) eldekinden fazla Hold sınırlanmaz, (2) kullanılabilir eksiyse HER durumda 0,
  (3) transfer karantinayı taşımaz (kaynakta kalır), (4) Hold/Release'te unitCost /
  toWarehouseId yok sayılır.
Mevcut test_karantina.py / test_karantina_db.py'nin TEKRARI değildir; onların
kapsamadığı sıra/tekrar/eşzamanlılık/sınır/şirket ayrımı/migration dallarını zorlar.

Not: Testler kuraldan yazıldı; beklenen değerler elle hesaplanıp yorum olarak yazıldı.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.main import app
from app.services import movements, quotes, recalc
from app.services.errors import Conflict, NotFound
from app.services import stock as stock_service
from tests.test_movements_db import SIRKET_A, SIRKET_B, drain, issue, receipt
from tests.test_quotes_db import KEY_A, KEY_B, create, level, load_samples, stock_with

T1 = "2026-11-02T08:00:00Z"
T2 = "2026-11-03T08:00:00Z"
T3 = "2026-11-04T08:00:00Z"


# ----------------------------------------------------------------- yardımcılar

def hold(mid, wh, qty, at, sku="CVT-100", unit="ADET", **extra):
    return {"movementId": mid, "type": "Hold", "warehouseId": wh, "sku": sku,
            "quantity": qty, "unit": unit, "occurredAt": at, **extra}


def release(mid, wh, qty, at, sku="CVT-100", unit="ADET", **extra):
    return {"movementId": mid, "type": "Release", "warehouseId": wh, "sku": sku,
            "quantity": qty, "unit": unit, "occurredAt": at, **extra}


def transfer(mid, src, dst, qty, at, sku="CVT-100"):
    return {"movementId": mid, "type": "Transfer", "warehouseId": src, "toWarehouseId": dst,
            "sku": sku, "quantity": qty, "unit": "ADET", "occurredAt": at}


def count(mid, wh, qty, at, sku="CVT-100"):
    return {"movementId": mid, "type": "Count", "warehouseId": wh, "sku": sku,
            "quantity": qty, "unit": "ADET", "occurredAt": at}


def post(*items, company=SIRKET_A):
    """Hareketleri kaydeder ve kuyruğu senkron işler (testte işleyici kapalı)."""
    result = movements.ingest(company, list(items))
    drain()
    return result


def st(wh="ist", sku="CVT-100", company=SIRKET_A):
    return stock_service.get_stock(company, wh, sku)


def q4(s):
    """(onHand, reserved, quarantined, available) dörtlüsü."""
    return (s["onHand"], s["reserved"], s["quarantined"], s["available"])


def wait_for_lock_waiters(db, n, timeout=10.0):
    """En az n oturum bir kilit beklemeye girene kadar bekler (yarışı zorlamak için)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        with db.connect() as conn:
            waiting = conn.execute(text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )).scalar_one()
        if waiting >= n:
            return
        time.sleep(0.05)
    raise AssertionError(f"{n} oturum kilit beklemesine girmedi")


@pytest.fixture
def client(db):
    return TestClient(app)


# ============================================================ 1. TEKRAR

def test_ayni_movementid_once_receipt_sonra_hold_ikincisi_yok_sayilir(db):
    """Kural: hareket tekrar gelebilir; aynı movementId yalnızca bir kez işlenir — tür farklı
    olsa bile. Önce Receipt 'x-1' 10 adet, sonra AYNI id ile Hold 5 gelir -> Hold yok sayılır."""
    post(receipt("x-1", "ist", 10, 1, T1))
    r = post(hold("x-1", "ist", 5, T2))
    assert (r.accepted, r.duplicates) == (0, 1)
    # Eldeki 10, karantina 0 (Hold işlenmedi), kullanılabilir 10 - 0 - 0 = 10, hareket sayısı 1
    s = st()
    assert q4(s) == (10, 0, 0, 10)
    assert s["movementCount"] == 1


def test_ayni_movementid_once_hold_sonra_receipt_ikincisi_yok_sayilir(db):
    """Kural: tekrar korumasının tersi — önce Hold 'x-2' 5 gelir, sonra aynı id ile Receipt.
    Receipt işlenmez: eldeki 0, karantina 5, kullanılabilir max(0, 0-0-5) = 0."""
    post(hold("x-2", "ist", 5, T1))
    r = post(receipt("x-2", "ist", 10, 1, T2))
    assert (r.accepted, r.duplicates) == (0, 1)
    s = st()
    assert q4(s) == (0, 0, 5, 0)
    assert s["movementCount"] == 1
    assert s["stockValue"] == 0


def test_ayni_istekte_ayni_id_hold_ve_release_tek_islenir(db):
    """Kural: aynı movementId yalnızca bir kez işlenir (aynı dizi içinde, farklı türle).
    [Hold x-3 7, Release x-3 7] -> biri kabul, biri tekrar. Hangisinin kazandığı belirsiz
    olabilir; ama karantina ya 7 (Hold kazandı) ya 0 (Release kazandı) olmalı ve sayım 1."""
    post(receipt("r", "ist", 20, 1, T1))
    r = post(hold("x-3", "ist", 7, T2), release("x-3", "ist", 7, T3))
    assert (r.accepted, r.duplicates) == (1, 1)
    s = st()
    assert s["quarantined"] in (0, 7)
    assert s["movementCount"] == 2       # r + x-3
    # Mevcut uygulama "dizide ilki geçerli" diyor -> Hold kazanır: 20 - 0 - 7 = 13
    assert q4(s) == (20, 0, 7, 13)


def test_hold_tekrarı_http_yanitinda_duplicates_sayilir(client):
    """Kural: tekrar gelen Hold 2xx döner, ikinci kez işlenmez; yanıt özeti bunu gösterir."""
    body = [hold("h-http", "ist", 3, T1)]
    r1 = client.post("/movements", json=body, headers=KEY_A)
    r2 = client.post("/movements", json=body, headers=KEY_A)
    assert r1.status_code == 202 and r2.status_code == 202
    assert r1.json() == {"accepted": 1, "duplicates": 0, "rejected": []}
    assert r2.json() == {"accepted": 0, "duplicates": 1, "rejected": []}
    drain()
    assert st()["quarantined"] == 3


# ============================================================ 2. SIRA / GECİKME

def test_ayni_occurredat_esitlik_movementid_ile_release_once(db):
    """Kural: sıra occurredAt'e göre; eşitlikte movementId (görev + fifo.py). Aynı anda
    Release 'a-r' 4 ve Hold 'b-h' 10: önce a-r -> karantina max(0, 0-4) = 0, sonra b-h -> 10."""
    post(receipt("r", "ist", 50, 1, T1))
    post(hold("b-h", "ist", 10, T2), release("a-r", "ist", 4, T2))
    # 50 - 0 - 10 = 40
    assert q4(st()) == (50, 0, 10, 40)


def test_ayni_occurredat_esitlik_movementid_ile_hold_once(db):
    """Eşitlik bozmanın tersi: Hold 'a-h' 10, Release 'b-r' 4 aynı anda -> 10 - 4 = 6."""
    post(receipt("r", "ist", 50, 1, T1))
    post(release("b-r", "ist", 4, T2), hold("a-h", "ist", 10, T2))
    # 50 - 0 - 6 = 44
    assert q4(st()) == (50, 0, 6, 44)


def test_farkli_saat_dilimi_ayni_an_esitlik_movementid_ile(db):
    """Kural: sıra occurredAt ANINA göre (yerel saat metnine göre değil). Hold 'z-h' 10
    '2026-11-03T10:00:00+02:00' ile Release 'a-r' 4 '2026-11-03T08:00:00Z' aynı an ->
    eşitlik movementId: a-r önce (karantina 0'da kalır), sonra z-h -> 10."""
    post(receipt("r", "ist", 50, 1, T1))
    post(hold("z-h", "ist", 10, "2026-11-03T10:00:00+02:00"),
         release("a-r", "ist", 4, "2026-11-03T08:00:00Z"))
    assert st()["quarantined"] == 10


def test_gec_gelen_hold_onceki_release_kirpmasini_degistirir_db(db):
    """Kural: Release o anda karantinadakinden fazlaysa 0 olur; 'o an' occurredAt sırasıdır.
    t1 Hold 10, t3 Release 15 işlenir -> 0. Sonra geç gelen t2 Hold 10:
    yeniden oynatma: 10 -> 20 -> 20-15 = 5."""
    post(receipt("r", "ist", 100, 1, "2026-11-01T08:00:00Z"))
    post(hold("h1", "ist", 10, T1))
    post(release("rl", "ist", 15, T3))
    assert st()["quarantined"] == 0
    post(hold("h2", "ist", 10, T2))
    # 100 - 0 - 5 = 95
    assert q4(st()) == (100, 0, 5, 95)


def test_gec_gelen_erken_release_sonraki_holdu_dusurmez_db(db):
    """Kural: Release'in kırpması kendi anındaki karantinaya göre yapılır. t3 Hold 10
    işlendi; sonra occurredAt'i t1 olan Release 10 geç gelir -> t1'de karantina 0 -> 0'da
    kalır; t3 Hold 10 tam sayılır. Sonuç 10 (Release sona eklenseydi yanlışlıkla 0 olurdu)."""
    post(receipt("r", "ist", 100, 1, "2026-11-01T08:00:00Z"))
    post(hold("h", "ist", 10, T3))
    post(release("rl", "ist", 10, T1))
    assert q4(st()) == (100, 0, 10, 90)
    assert st()["movementCount"] == 3


# Karışık senaryo (elle hesap):
#   t1 Receipt ank 100 x 2 TL
#   t2 Hold ank 30                     -> ank q 30
#   t3 Transfer ank->ist 50            -> ank 50, ist 50 (q taşınmaz: ank q 30, ist q 0)
#   t4 Issue ank 40                    -> ank 10
#   t5 Count ank 5                     -> ank 5 (q değişmez: 30)
#   t6 Release ank 10                  -> ank q 20
#   t7 Hold ist 20                     -> ist q 20
#   t8 Release ist 50 (fazla)          -> ist q 0
#   t9 Hold ist 5                      -> ist q 5
# Sonuç ank: onHand 5, q 20, available max(0, 5-0-20)=0, değer 5x2=10, hareket 6
#        ist: onHand 50, q 5, available 45, değer 50x2=100, hareket 4 (T, H, R, H)
_MIXED = [
    receipt("m1", "ank", 100, 2, "2026-11-01T01:00:00Z"),
    hold("m2", "ank", 30, "2026-11-01T02:00:00Z"),
    transfer("m3", "ank", "ist", 50, "2026-11-01T03:00:00Z"),
    issue("m4", "ank", 40, "2026-11-01T04:00:00Z"),
    count("m5", "ank", 5, "2026-11-01T05:00:00Z"),
    release("m6", "ank", 10, "2026-11-01T06:00:00Z"),
    hold("m7", "ist", 20, "2026-11-01T07:00:00Z"),
    release("m8", "ist", 50, "2026-11-01T08:00:00Z"),
    hold("m9", "ist", 5, "2026-11-01T09:00:00Z"),
]


@pytest.mark.parametrize("order", [
    list(range(9)),
    list(range(8, -1, -1)),
    [4, 8, 1, 6, 0, 3, 7, 2, 5],
    [5, 7, 2, 0, 8, 1, 3, 6, 4],
], ids=["duz", "ters", "karisik1", "karisik2"])
def test_karisik_turler_her_gelis_sirasinda_ayni_sonuc(db, order):
    """Kural: sırası bozulmuş/gecikmiş hareketler occurredAt sırasıyla değerlendirilir;
    Issue/Transfer/Count karantinayı değiştirmez; transfer karantinayı taşımaz (karar 3).
    Her hareket AYRI istekte ve her biri arasında yeniden hesap yapılarak gelir."""
    for i in order:
        post(_MIXED[i])
    ank, ist = st("ank"), st("ist")
    assert q4(ank) == (5, 0, 20, 0)
    assert ank["stockValue"] == Decimal("10.00") and ank["movementCount"] == 6
    assert q4(ist) == (50, 0, 5, 45)
    assert ist["stockValue"] == Decimal("100.00") and ist["movementCount"] == 4


# ============================================================ 3. TRANSFER

def test_kaynakta_karantina_varken_transfer_kabul_kaynakta_409_hedefte_kabul(db):
    """Karar 3: transfer karantinayı taşımaz, kaynakta kalır. ank 100, Hold 80, ank->ist 50:
    ank onHand 50, q 80 -> available max(0, 50-80) = 0; ist onHand 50, q 0, available 50.
    Kabul yeni kullanılabilire göre: ank'tan 1 adet 409, ist'ten 50 adet kabul."""
    post(receipt("r", "ank", 100, 1, T1), hold("h", "ank", 80, T2),
         transfer("t", "ank", "ist", 50, T3))
    assert q4(st("ank")) == (50, 0, 80, 0)
    assert q4(st("ist")) == (50, 0, 0, 50)

    create("q-ank-1", [("CVT-100", 1, "ADET")], wh="ank")
    with pytest.raises(Conflict):
        quotes.accept(SIRKET_A, "q-ank-1")
    create("q-ist-50", [("CVT-100", 50, "ADET")], wh="ist")
    assert quotes.accept(SIRKET_A, "q-ist-50")["status"] == "Accepted"
    assert q4(st("ist")) == (50, 50, 0, 0)


def test_hedefte_once_hold_sonra_gec_gelen_transfer(db):
    """Kural: gecikme + karantina hedef depoda. ist'e t2'de Hold 20 gelir (stok yok), sonra
    t1'li transfer ank->ist 50 geç gelir. ist: onHand 50, q 20 (Hold eldeki ile sınırlanmaz,
    karar 1), available 30; ank q 0."""
    post(receipt("r", "ank", 100, 1, "2026-11-01T00:00:00Z"))
    post(hold("h", "ist", 20, T2))
    assert q4(st("ist")) == (0, 0, 20, 0)
    post(transfer("t", "ank", "ist", 50, T1))
    assert q4(st("ist")) == (50, 0, 20, 30)
    assert q4(st("ank")) == (50, 0, 0, 50)


def test_hold_release_yanlis_depoda_digerini_etkilemez(db):
    """Kural: Release 'warehouseId deposundaki' karantinadan çıkarır. ank'ta Hold 10,
    ist'te Release 10 -> ank q 10 kalır, ist q 0 (kırpılır); depolar karışmaz."""
    post(receipt("ra", "ank", 20, 1, T1), receipt("ri", "ist", 20, 1, T1),
         hold("h", "ank", 10, T2), release("rl", "ist", 10, T3))
    assert st("ank")["quarantined"] == 10
    assert st("ist")["quarantined"] == 0


# ============================================================ 4. KULLANILABİLİR STOK

def test_yalniz_hold_olan_depo_satiri(db):
    """Kural: Hold eldeki ile sınırlanmaz (karar 1), değer değişmez, movementCount'a girer.
    Hiç girişi olmayan depoya Hold 7 -> onHand 0, q 7, available 0, stockValue 0, sayım 1."""
    post(hold("h", "ist", 7, T1))
    s = st()
    assert q4(s) == (0, 0, 7, 0)
    assert s["stockValue"] == 0 and s["movementCount"] == 1


def test_eksi_eldeki_ve_karantina_available_0_kabul_409(db):
    """Karar 2: kullanılabilir eksiyse HER durumda 0. Girişsiz Issue 6 + Hold 3:
    onHand -6, q 3 -> max(0, -6-0-3) = 0. Teklif zaten stok yetersizden onay ister (409)."""
    post(issue("i", "ist", 6, T1), hold("h", "ist", 3, T2))
    assert q4(st()) == (-6, 0, 3, 0)


def test_rezerv_arti_karantina_eldekini_asinca_0_ve_liste_ayni(client):
    """Kural: kullanılabilir = eldeki − rezerve − karantina, eksiyse 0. 100 giriş, 80 kabul,
    sonra Hold 50: 100-80-50 = -30 -> 0. GET tekil ve GET liste aynı sayıları vermeli."""
    stock_with(100)
    create("q-80", [("CVT-100", 80, "ADET")])
    quotes.accept(SIRKET_A, "q-80")
    post(hold("h", "ist", 50, T2))
    single = client.get("/stock/ist/CVT-100", headers=KEY_A).json()
    assert (single["onHand"], single["reserved"], single["quarantined"], single["available"]) \
        == (100, 80, 50, 0)
    lst = client.get("/stock/ist", headers=KEY_A).json()
    row = next(r for r in lst if r["sku"] == "CVT-100")
    for k in ("onHand", "reserved", "quarantined", "available", "stockValue", "movementCount"):
        assert row[k] == single[k], k

    create("q-1", [("CVT-100", 1, "ADET")])
    with pytest.raises(Conflict) as exc:
        quotes.accept(SIRKET_A, "q-1")
    assert exc.value.details["shortages"][0]["available"] == 0


def test_liste_ucu_tum_urunlerde_tekil_uc_ile_tutarli(client):
    """Kural: GET /stock/{wh} (ekran) ve GET /stock/{wh}/{sku} aynı formülü kullanır.
    Üç ürün farklı karantina durumunda: CVT q 5, KBL q > eldeki, KLM hiç hareketsiz."""
    post(receipt("c", "ist", 40, 1, T1), hold("ch", "ist", 5, T2),
         receipt("k", "ist", 10, 1, T1, sku="KBL-110"), hold("kh", "ist", 25, T2, sku="KBL-110"))
    lst = client.get("/stock/ist", headers=KEY_A).json()
    assert {r["sku"] for r in lst} == {"CVT-100", "KBL-110", "KLM-025"}
    for row in lst:
        single = client.get(f"/stock/ist/{row['sku']}", headers=KEY_A).json()
        assert {k: row[k] for k in single} == single
    by = {r["sku"]: r for r in lst}
    # CVT: 40-0-5 = 35 ; KBL: 10-0-25 = -15 -> 0 ; KLM: 0
    assert (by["CVT-100"]["quarantined"], by["CVT-100"]["available"]) == (5, 35)
    assert (by["KBL-110"]["quarantined"], by["KBL-110"]["available"]) == (25, 0)
    assert (by["KLM-025"]["quarantined"], by["KLM-025"]["available"]) == (0, 0)


def _state_a():
    # 100 giriş, 20 kabul, Hold 30 -> 100-20-30 = 50
    stock_with(100)
    create("pre", [("CVT-100", 20, "ADET")])
    quotes.accept(SIRKET_A, "pre")
    post(hold("h", "ist", 30, T2))


def _state_b():
    # 100 giriş, Hold 130 -> max(0, 100-130) = 0
    stock_with(100)
    post(hold("h", "ist", 130, T2))


def _state_c():
    # 100 giriş, 90 kabul, Hold 5, Issue 10 -> onHand 90, 90-90-5 = -5 -> 0
    stock_with(100)
    create("pre", [("CVT-100", 90, "ADET")])
    quotes.accept(SIRKET_A, "pre")
    post(hold("h", "ist", 5, T2), issue("i", "ist", 10, T3))


def _state_d():
    # 50 giriş, Hold 10, Release 25 (fazla) -> q 0 -> 50 ; sonra Hold 8 -> 42
    stock_with(50)
    post(hold("h", "ist", 10, T1), release("r", "ist", 25, T2), hold("h2", "ist", 8, T3))


@pytest.mark.parametrize("setup,expected", [
    (_state_a, 50), (_state_b, 0), (_state_c, 0), (_state_d, 42),
], ids=["a-50", "b-0", "c-0", "d-42"])
def test_kabul_ile_get_ayni_kullanilabilir_sayiyi_kullanir(db, setup, expected):
    """Kural: 'Kabul, yeni kullanılabilir stoğa göre yapılır. Yetmiyorsa 409.' Ekrandaki
    available ile kabulün kararı aynı sayı olmalı: available+1 -> 409 (gövdedeki available
    = GET'teki), available -> kabul ve sonra available 0."""
    setup()
    s = st()
    a = s["available"]
    assert a == expected
    if a + 1 <= s["onHand"]:  # aksi hâlde teklif stoktan onay isterdi (başka 409 nedeni)
        create("over", [("CVT-100", a + 1, "ADET")])
        with pytest.raises(Conflict) as exc:
            quotes.accept(SIRKET_A, "over")
        assert exc.value.details["shortages"][0]["available"] == a
        assert st()["reserved"] == s["reserved"]
    if a > 0:
        create("exact", [("CVT-100", a, "ADET")])
        assert quotes.accept(SIRKET_A, "exact")["status"] == "Accepted"
        assert st()["available"] == 0


# ============================================================ 5. KABUL

def test_cok_skulu_teklif_bir_satir_karantinadan_yetmezse_hicbiri_ayrilmaz(db):
    """Kural: kabul hepsi-ya-hiç; yetmeyen satır karantina kaynaklı olabilir.
    CVT 100 (karantinasız) ve KLM 100 (Hold 60 -> available 40). Teklif: CVT 50 + KLM 50
    -> KLM yetmez (50 > 40) -> 409; CVT'de de rezerv 0 kalır; shortages yalnızca KLM."""
    stock_with(100, sku="CVT-100")
    stock_with(100, sku="KLM-025")
    post(hold("h", "ist", 60, T2, sku="KLM-025"))
    create("q-multi", [("CVT-100", 50, "ADET"), ("KLM-025", 50, "ADET")])
    with pytest.raises(Conflict) as exc:
        quotes.accept(SIRKET_A, "q-multi")
    assert [x["sku"] for x in exc.value.details["shortages"]] == ["KLM-025"]
    assert exc.value.details["shortages"][0] == {
        "sku": "KLM-025", "requested": 50, "available": 40, "onHand": 100,
        "reserved": 0, "quarantined": 60}
    assert level("CVT-100")["reserved"] == 0
    assert level("KLM-025")["reserved"] == 0
    assert quotes.get_quote(SIRKET_A, "q-multi")["status"] == "Open"


def test_karantina_koli_satiri_ile_kabul(db):
    """Kural: KOLI adede çevrilir (Hold'da da). CVT koli 12. 60 adet giriş, Hold 2 KOLI = 24:
    available 60-24 = 36. 3 KOLI (=36) teklif kabul; ardından 1 adet 409."""
    stock_with(60)
    post(hold("h", "ist", 2, T2, unit="KOLI"))
    assert q4(st()) == (60, 0, 24, 36)
    create("q-3k", [("CVT-100", 3, "KOLI")])
    assert quotes.accept(SIRKET_A, "q-3k")["status"] == "Accepted"
    assert q4(st()) == (60, 36, 24, 0)
    create("q-1", [("CVT-100", 1, "ADET")])
    with pytest.raises(Conflict):
        quotes.accept(SIRKET_A, "q-1")


def test_kabul_edilmis_teklif_hold_sonrasi_birebir_ayni_ve_iptal_rezervi_birakir(db):
    """Kural: daha önce kabul edilmiş teklifler ve rezervasyonları bozulmaz; iptal rezervi
    bırakır. 100 giriş, 60 kabul; Hold 70 -> 100-60-70 < 0 -> available 0, teklif aynı.
    İptal: reserved 0, available 100-0-70 = 30."""
    stock_with(100)
    create("q-60", [("CVT-100", 60, "ADET")])
    before = quotes.accept(SIRKET_A, "q-60")
    post(hold("h", "ist", 70, T2))
    assert quotes.get_quote(SIRKET_A, "q-60") == before
    assert quotes.accept(SIRKET_A, "q-60") == before    # tekrar kabul: 2xx, aynı
    assert q4(st()) == (100, 60, 70, 0)
    assert quotes.cancel(SIRKET_A, "q-60")["status"] == "Cancelled"
    assert q4(st()) == (100, 0, 70, 30)


def test_teklif_stokok_karantinadan_etkilenmez_ama_kabul_409(db):
    """Kural: 'Teklif tutarı, maliyeti ve requiresApproval hesabı değişmez.' 100 eldeki,
    Hold 100 -> available 0. 80 adetlik teklif: stockOk true (eldeki 100'e göre),
    requiresApproval false; tutar karantinasız eşiyle aynı. Kabul ise 409 (kullanılabilir 0).
    Yorum: stockOk'un karantinayı görmemesi belge gereği (requiresApproval değişmez)."""
    stock_with(100)
    plain = create("q-plain", [("CVT-100", 80, "ADET")])
    post(hold("h", "ist", 100, T2))
    held = create("q-held", [("CVT-100", 80, "ADET")])
    p, h = plain.quote, held.quote
    for k in p:
        if k not in ("quoteId", "createdAt", "updatedAt", "status"):
            assert h[k] == p[k], k
    assert h["requiresApproval"] is False
    assert all(line["stockOk"] for line in h["lines"])
    with pytest.raises(Conflict):
        quotes.accept(SIRKET_A, "q-held")


# ============================================================ 6. EŞZAMANLILIK

def test_hold_hesabi_kilitteyken_kabul_bekler_ve_yeni_karantinayi_gorur(db):
    """Kural: kabul yeni kullanılabilir stoğa göre (yarış zorlanarak). Stok satırı ayrı
    bağlantıda kilitli; Hold kaydedilir ve yeniden hesap (işleyici) satırı yazmak için kilitte
    bekler (işi kilitli tutarak). Sonra kabul başlar: bekleyen işi beklemeli, ardından karantinayı
    görmeli. 100 eldeki, Hold 30 -> 70; 100'lük teklif 409 olmalı (500/deadlock değil)."""
    stock_with(100)
    create("q-100", [("CVT-100", 100, "ADET")])
    holder = db.connect()
    tx = holder.begin()
    holder.execute(text("SELECT 1 FROM stock_levels WHERE company_id='sirket-a' "
                        "AND warehouse_id='ist' AND sku='CVT-100' FOR UPDATE"))
    movements.ingest(SIRKET_A, [hold("h", "ist", 30, T2)])
    out = {}

    def worker():
        try:
            out["worker"] = recalc.process_next()
        except Exception as exc:  # noqa: BLE001
            out["worker"] = f"HATA {exc!r}"

    def acceptor():
        try:
            out["accept"] = quotes.accept(SIRKET_A, "q-100")["status"]
        except Conflict as exc:
            out["accept"] = ("409", exc.details["shortages"])
        except Exception as exc:  # noqa: BLE001
            out["accept"] = f"HATA {exc!r}"

    tw = threading.Thread(target=worker)
    tw.start()
    wait_for_lock_waiters(db, 1)
    ta = threading.Thread(target=acceptor)
    ta.start()
    wait_for_lock_waiters(db, 2)
    tx.commit()
    holder.close()
    tw.join(15)
    ta.join(15)
    assert not isinstance(out.get("worker"), str), out
    # 100 - 0 - 30 = 70 < 100 -> 409
    assert out["accept"] == ("409", [{"sku": "CVT-100", "requested": 100, "available": 70,
                                      "onHand": 100, "reserved": 0, "quarantined": 30}]), out
    assert q4(st()) == (100, 0, 30, 70)


def test_kabul_kilitteyken_hold_hesabi_bekler_500_yok(db):
    """Ters yarış: kabul stok satırı kilidinde bekliyorken Hold kaydedilip hesaplanır. Kabul
    önce kuyruğa girdiği için Hold'u görmeden karar verebilir (bu kabul 'önceki' sayılır ve
    bozulmaz); hesap sonra karantinayı yazar. Beklenen: 500/deadlock yok; sonuç tutarlı:
    ya (Accepted, reserved 100, available 0) ya (409, reserved 0, available 70)."""
    stock_with(100)
    create("q-100", [("CVT-100", 100, "ADET")])
    holder = db.connect()
    tx = holder.begin()
    holder.execute(text("SELECT 1 FROM stock_levels WHERE company_id='sirket-a' "
                        "AND warehouse_id='ist' AND sku='CVT-100' FOR UPDATE"))
    out = {}

    def acceptor():
        try:
            out["accept"] = quotes.accept(SIRKET_A, "q-100")["status"]
        except Conflict:
            out["accept"] = "409"
        except Exception as exc:  # noqa: BLE001
            out["accept"] = f"HATA {exc!r}"

    def worker():
        try:
            recalc.process_next()
            out["worker"] = "ok"
        except Exception as exc:  # noqa: BLE001
            out["worker"] = f"HATA {exc!r}"

    ta = threading.Thread(target=acceptor)
    ta.start()
    wait_for_lock_waiters(db, 1)
    movements.ingest(SIRKET_A, [hold("h", "ist", 30, T2)])
    tw = threading.Thread(target=worker)
    tw.start()
    wait_for_lock_waiters(db, 2)
    tx.commit()
    holder.close()
    ta.join(15)
    tw.join(15)
    drain()
    assert out["worker"] == "ok", out
    assert out["accept"] in ("Accepted", "409"), out
    s = st()
    if out["accept"] == "Accepted":
        assert q4(s) == (100, 100, 30, 0)
    else:
        assert q4(s) == (100, 0, 30, 70)


def test_esz_kabuller_ve_hold_yarisi_asiri_rezervasyon_yok(db):
    """Kural: eşzamanlı kabullerde aşırı rezervasyon yok, 500 yok. 100 eldeki; 10 ayrı teklif
    x 10 adet aynı anda kabul edilirken Hold 30 da kaydedilip hesaplanır.
    Değişmezler: kabul sayısı x 10 = reserved; reserved <= 100; Hold'dan sonra kabul edilen
    teklifler 70'i aşmaz -> en az 7 kabul (Hold hiç görülmese 10)."""
    stock_with(100)
    for i in range(10):
        create(f"q-{i}", [("CVT-100", 10, "ADET")])
    outcomes = []
    lock = threading.Lock()

    def acc(i):
        try:
            r = quotes.accept(SIRKET_A, f"q-{i}")["status"]
        except Conflict:
            r = "409"
        except Exception as exc:  # noqa: BLE001
            r = f"HATA {exc!r}"
        with lock:
            outcomes.append(r)

    def holder():
        try:
            movements.ingest(SIRKET_A, [hold("h", "ist", 30, T2)])
            drain()
        except Exception as exc:  # noqa: BLE001
            with lock:
                outcomes.append(f"HATA hold {exc!r}")

    threads = [threading.Thread(target=acc, args=(i,)) for i in range(10)]
    threads.insert(5, threading.Thread(target=holder))
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    drain()
    assert not [o for o in outcomes if o.startswith("HATA")], outcomes
    accepted = outcomes.count("Accepted")
    s = st()
    assert s["reserved"] == accepted * 10
    assert 7 <= accepted <= 10
    assert s["quarantined"] == 30
    assert s["available"] == max(0, 100 - accepted * 10 - 30)


# ============================================================ 7. SINIRLAR / DOĞRULAMA

def test_cok_buyuk_koli_hold_bigint_ve_json_tam_sayi(client):
    """Sınır: quantity 10^12 KOLI x 50 (KLM koli) = 5 x 10^13 adet karantina; bigint'e sığar,
    JSON'da tam sayı olarak (bilimsel gösterim/float değil) döner. available 0."""
    body = [hold("big", "ist", 10**12, T1, sku="KLM-025", unit="KOLI")]
    r = client.post("/movements", json=body, headers=KEY_A)
    assert r.status_code == 202 and r.json()["accepted"] == 1
    drain()
    resp = client.get("/stock/ist/KLM-025", headers=KEY_A)
    assert resp.status_code == 200
    assert '"quarantined":50000000000000' in resp.text
    assert resp.json()["available"] == 0


def test_cok_buyuk_hold_ust_sinir_disi_reddedilir_digerleri_islenir(client):
    """Sınır: quantity 10^12 + 1 reddedilir (MAX_QUANTITY); aynı dizideki geçerli Hold işlenir
    (Kural: bir hareketin geçersizliği diğerlerini engellemez)."""
    body = [hold("too-big", "ist", 10**12 + 1, T1), hold("ok", "ist", 4, T1)]
    r = client.post("/movements", json=body, headers=KEY_A)
    assert r.status_code == 202
    j = r.json()
    assert j["accepted"] == 1 and [x["movementId"] for x in j["rejected"]] == ["too-big"]
    drain()
    assert st()["quarantined"] == 4


@pytest.mark.parametrize("qty", ["5", 5.0, 0, -1, True, None, [5]],
                         ids=["metin", "ondalik", "sifir", "eksi", "bool", "null", "liste"])
@pytest.mark.parametrize("mtype", ["Hold", "Release"])
def test_hold_release_gecersiz_miktar_reddedilir_500_yok(client, mtype, qty):
    """Kural: Hold/Release'te miktar pozitif tam sayı (Count dışı kural aynen geçerli).
    Geçersiz miktar tek başına reddedilir; yanıt 2xx, stok değişmez, 500 yok."""
    bad = {"movementId": "bad", "type": mtype, "warehouseId": "ist", "sku": "CVT-100",
           "quantity": qty, "unit": "ADET", "occurredAt": T1}
    r = client.post("/movements", json=[bad, hold("ok", "ist", 2, T1)], headers=KEY_A)
    assert r.status_code == 202, r.text
    assert r.json()["accepted"] == 1 and len(r.json()["rejected"]) == 1
    drain()
    assert st()["quarantined"] == 2


@pytest.mark.parametrize("mtype", ["hold", "HOLD", "Quarantine", "Unhold"])
def test_bilinmeyen_tur_adlari_reddedilir(client, mtype):
    """Kural: yalnızca belgedeki tür adları geçerlidir (büyük/küçük harf duyarlı varsayımı)."""
    bad = hold("b", "ist", 1, T1)
    bad["type"] = mtype
    r = client.post("/movements", json=[bad], headers=KEY_A)
    assert r.status_code == 202 and r.json()["accepted"] == 0


def test_hold_unitcost_ve_towarehouse_yok_sayilir_transfer_olmaz(db):
    """Karar 4: Hold/Release'te unitCost/toWarehouseId yok sayılır. toWarehouseId=ank verilen
    Hold ist'te karantina yapar; ank'a hiçbir şey geçmez, değer değişmez."""
    stock_with(10)
    post(hold("h", "ist", 4, T2, unitCost=Decimal("99"), toWarehouseId="ank"),
         release("r", "ist", 1, T3, unitCost=Decimal("5"), toWarehouseId="ank"))
    s = st()
    assert q4(s) == (10, 0, 3, 7)
    assert s["stockValue"] == Decimal("10.00")
    with db.connect() as conn:
        n = conn.execute(text("SELECT count(*) FROM stock_levels WHERE warehouse_id='ank'")).scalar_one()
    assert n == 0


def test_hold_towarehouse_baska_sirket_deposu_olsa_da_kabul(db):
    """Karar 4'ün sınırı: toWarehouseId yok sayıldığına göre başka şirketin deposu ('izm')
    yazılmış olsa bile Hold reddedilmemeli ve DB FK/CHECK ile 500 olmamalı."""
    r = post(hold("h", "ist", 4, T1, toWarehouseId="izm"))
    assert r.accepted == 1
    assert st()["quarantined"] == 4


def test_check_quarantined_eksi_olamaz(db):
    """Migration 0005: CHECK (quarantined >= 0) veritabanı düzeyinde korur."""
    stock_with(10)
    with pytest.raises(IntegrityError):
        with db.begin() as conn:
            conn.execute(text("UPDATE stock_levels SET quarantined = -1 "
                              "WHERE company_id='sirket-a' AND warehouse_id='ist'"))


def test_movements_type_check_hold_release_kabul_eder_digerini_reddeder(db):
    """Migration 0005: movements.type CHECK'i Hold/Release'i kabul eder, bilinmeyeni reddeder."""
    with db.connect() as conn:
        defs = conn.execute(text(
            "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conrelid = 'movements'::regclass AND contype = 'c' "
            "AND pg_get_constraintdef(oid) LIKE '%Receipt%Issue%'"
        )).all()
    assert len(defs) == 1, defs          # eski adsız kısıt düşmüş, tek kısıt var
    assert "Hold" in defs[0][1] and "Release" in defs[0][1]
    with pytest.raises(IntegrityError):
        with db.begin() as conn:
            conn.execute(text(
                "INSERT INTO movements (company_id, movement_id, type, warehouse_id, sku, quantity,"
                " unit, quantity_units, occurred_at) VALUES ('sirket-a','zz','Freeze','ist',"
                "'CVT-100',1,'ADET',1, now())"))


# ============================================================ 8. ŞİRKET AYRIMI

def test_b_a_nin_deposuna_hold_gonderirse_2xx_ama_islenmez(client):
    """Kural: başka şirketin deposuna hareket işlenmez ama yanıt 2xx. B, A'nın 'ist' deposuna
    Hold gönderir -> 202, rejected; A'nın karantinası 0 kalır."""
    stock_with(10)
    r = client.post("/movements", json=[hold("hx", "ist", 5, T2)], headers=KEY_B)
    assert r.status_code == 202
    assert r.json()["accepted"] == 0 and len(r.json()["rejected"]) == 1
    drain()
    assert q4(st()) == (10, 0, 0, 10)


def test_b_a_nin_karantinasini_goremez_404(client):
    """Kural: başka şirketin stoğu 404. A'da karantina varken B GET /stock/ist/CVT-100 -> 404,
    GET /stock/ist -> 404; gövdede A'nın karantinası sızmaz."""
    stock_with(10)
    post(hold("h", "ist", 5, T2))
    r1 = client.get("/stock/ist/CVT-100", headers=KEY_B)
    r2 = client.get("/stock/ist", headers=KEY_B)
    assert r1.status_code == 404 and r2.status_code == 404
    assert "quarantined" not in r1.text and "quarantined" not in r2.text


def test_ayni_movementid_iki_sirkette_bagimsiz_ve_b_koli_kendi_paketi(db):
    """Kural: tekrar koruması şirket başına; KOLI şirketin kendi packSize'ıyla çevrilir.
    A: Hold 'same' 1 KOLI ist -> 12 (A koli 12). B: Hold 'same' 1 KOLI izm -> 20 (B koli 20)."""
    post(hold("same", "ist", 1, T1, unit="KOLI"))
    post(hold("same", "izm", 1, T1, unit="KOLI"), company=SIRKET_B)
    assert st("ist")["quarantined"] == 12
    assert st("izm", company=SIRKET_B)["quarantined"] == 20
    with pytest.raises(NotFound):
        st("izm", company=SIRKET_A)


# ============================================================ 9. HTTP ŞEKLİ

def test_get_stock_yanit_sekli_ve_tipleri(client):
    """Kural: GET /stock/{wh}/{sku} yanıtına quarantined eklenir (belgedeki alanlar).
    quarantined JSON tam sayı; diğer alanlar önceki gibi."""
    stock_with(10)
    post(hold("h", "ist", 3, T2))
    r = client.get("/stock/ist/CVT-100", headers=KEY_A)
    data = r.json()
    assert set(data) == {"warehouseId", "sku", "onHand", "reserved", "quarantined",
                         "available", "stockValue", "movementCount"}
    assert type(data["quarantined"]) is int and data["quarantined"] == 3
    assert type(data["available"]) is int and data["available"] == 7
    assert '"quarantined":3' in r.text
    for row in client.get("/stock/ist", headers=KEY_A).json():
        assert type(row["quarantined"]) is int


def test_409_govdesi_http_karantina_iceriyor_ve_sayi(client):
    """Kural: yetmiyorsa 409. Gövdedeki eksik listesinde quarantined sayısal (metin değil)."""
    stock_with(10)
    post(hold("h", "ist", 8, T2))
    create("q-5", [("CVT-100", 5, "ADET")])
    r = client.post("/quotes/q-5/accept", headers=KEY_A)
    assert r.status_code == 409
    assert '"quarantined":8' in r.text
    assert '"available":2' in r.text   # 10 - 0 - 8 = 2


# ============================================================ 10. ÖRNEK PAKET

def test_ornek_paket_hold_release_cifti_sonrasi_beklenen_stok_birebir(client):
    """Kural: başlangıç paketi örnekleri aynı sonucu vermeye devam eder. Hold + tam Release
    çifti eklendiğinde onHand/stockValue/available değişmez; yalnızca movementCount +2."""
    load_samples()
    expected = json.loads((Path(__file__).resolve().parents[2] / "baslangic-paketi" / "ornek"
                           / "expected-stock.json").read_text(encoding="utf-8"),
                          parse_float=Decimal)
    extra = []
    for i, e in enumerate(expected):
        extra += [hold(f"x-h{i}", e["warehouseId"], 3, "2026-11-04T00:00:00Z", sku=e["sku"]),
                  release(f"x-r{i}", e["warehouseId"], 3, "2026-11-04T01:00:00Z", sku=e["sku"])]
    post(*extra)
    for e in expected:
        got = json.loads(client.get(f"/stock/{e['warehouseId']}/{e['sku']}", headers=KEY_A).text,
                         parse_float=Decimal)
        for k, v in e.items():
            if k == "movementCount":
                assert got[k] == v + 2, (e, got)
            else:
                assert got[k] == v, (k, e, got)
        assert got["quarantined"] == 0


# ============================================================ 11. MIGRATION

def _alembic(url: str, *args: str) -> subprocess.CompletedProcess:
    backend = Path(__file__).resolve().parents[1]
    env = {**os.environ, "DATABASE_URL": url}
    return subprocess.run([sys.executable, "-m", "alembic", *args], cwd=str(backend), env=env,
                          capture_output=True, text=True, timeout=120)


@pytest.fixture
def scratch_db(database):
    """Migration testi için ayrı, boş veritabanı (depo_test'e dokunmaz)."""
    url = os.environ["DATABASE_URL"].rsplit("/", 1)[0] + "/depo_mig_faz5"
    base = url.replace("postgresql+psycopg://", "postgresql://", 1).rsplit("/", 1)[0]
    with psycopg.connect(f"{base}/postgres", autocommit=True) as conn:
        conn.execute('DROP DATABASE IF EXISTS "depo_mig_faz5" WITH (FORCE)')
        conn.execute('CREATE DATABASE "depo_mig_faz5"')
    yield url, url.replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(f"{base}/postgres", autocommit=True) as conn:
        conn.execute('DROP DATABASE IF EXISTS "depo_mig_faz5" WITH (FORCE)')


def test_migration_0004_den_yukseltme_veri_korur_ve_geri_alinir(scratch_db):
    """Migration 0005: 0004'te mevcut stok satırı varken yükseltme -> quarantined 0 (geri
    doldurma gerekmez), Hold eklenebilir; Hold yokken geri alma (downgrade 0004) çalışır ve
    tekrar yükseltme mümkündür. Hold varken geri alma bilinçli olarak hata vermeli."""
    url, dsn = scratch_db
    r = _alembic(url, "upgrade", "0004")
    assert r.returncode == 0, r.stderr
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("INSERT INTO companies VALUES ('c','C','h',10)")
        c.execute("INSERT INTO warehouses VALUES ('c','w','W')")
        c.execute("INSERT INTO products VALUES ('c','s','S',1,1,20)")
        c.execute("INSERT INTO stock_levels (company_id, warehouse_id, sku, on_hand, reserved)"
                  " VALUES ('c','w','s',10,4)")
        with pytest.raises(psycopg.errors.CheckViolation):
            c.execute("INSERT INTO movements (company_id, movement_id, type, warehouse_id, sku,"
                      " quantity, unit, quantity_units, occurred_at)"
                      " VALUES ('c','m','Hold','w','s',1,'ADET',1, now())")

    r = _alembic(url, "upgrade", "head")
    assert r.returncode == 0, r.stderr
    with psycopg.connect(dsn, autocommit=True) as c:
        assert c.execute("SELECT on_hand, reserved, quarantined FROM stock_levels").fetchone() \
            == (10, 4, 0)
        c.execute("INSERT INTO movements (company_id, movement_id, type, warehouse_id, sku,"
                  " quantity, unit, quantity_units, occurred_at)"
                  " VALUES ('c','m','Hold','w','s',1,'ADET',1, now())")
    # Hold varken geri alma: eski kısıt eklenemez -> hata (veri sessizce silinmez)
    r = _alembic(url, "downgrade", "0004")
    assert r.returncode != 0
    with psycopg.connect(dsn, autocommit=True) as c:
        # transaction geri alındı: sütun hâlâ yerinde
        assert c.execute("SELECT quarantined FROM stock_levels").fetchone() == (0,)
        c.execute("DELETE FROM movements")
    r = _alembic(url, "downgrade", "0004")
    assert r.returncode == 0, r.stderr
    with psycopg.connect(dsn, autocommit=True) as c:
        cols = {row[0] for row in c.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name='stock_levels'")}
        assert "quarantined" not in cols
    r = _alembic(url, "upgrade", "head")
    assert r.returncode == 0, r.stderr


def test_migration_bos_veritabaninda_head(scratch_db):
    """Migration 0005 boş veritabanında sıfırdan head'e kadar uygulanır."""
    url, dsn = scratch_db
    r = _alembic(url, "upgrade", "head")
    assert r.returncode == 0, r.stderr
    with psycopg.connect(dsn) as c:
        assert c.execute("SELECT version_num FROM alembic_version").fetchone() == ("0005",)


def test_hold_unitcost_nan_yok_sayilir_500_yok(client):
    """Karar 4 sınırı: Hold'da unitCost yok sayılır; standart dışı NaN/metin unitCost gelse de
    hareket işlenir (unit_cost NULL yazılır), 500 olmaz."""
    raw = ('[{"movementId":"hn","type":"Hold","warehouseId":"ist","sku":"CVT-100","quantity":2,'
           '"unit":"ADET","unitCost":NaN,"occurredAt":"2026-11-02T08:00:00Z"},'
           '{"movementId":"hs","type":"Release","warehouseId":"ist","sku":"CVT-100","quantity":1,'
           '"unit":"ADET","unitCost":"abc","occurredAt":"2026-11-03T08:00:00Z"}]')
    r = client.post("/movements", content=raw, headers={**KEY_A, "Content-Type": "application/json"})
    assert r.status_code == 202, r.text
    assert r.json()["accepted"] == 2
    drain()
    # 2 - 1 = 1
    assert st()["quarantined"] == 1
