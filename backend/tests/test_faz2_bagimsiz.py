"""Faz 2 bağımsız testleri: depo hareketleri, FIFO stok hesabı, stok uçları.

Görev belgesindeki kurallara ("Depo hareketleri", "Stok miktarı ve değeri",
"Şirket ayrımı", "API sözleşmesi") ve onaylı
varsayımlara göre yazıldı. Amaç kodun doğru olduğunu göstermek değil, yanlış
olduğu yeri bulmaktır; başarısız testler bilerek düzeltilmeden bırakılmıştır.

Akış: hareket servis (movements.ingest) ya da HTTP (TestClient) ile gönderilir,
yeniden hesap `recalc.process_next()` ile senkron çalıştırılır (testte işleyici
kapalı), sonuç servis ya da GET /stock ile okunur.
"""
from __future__ import annotations

import json
import threading
import time
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.domain.company import Company
from app.main import app
from app.repositories import recalc_jobs
from app.services import movements, recalc, stock

SIRKET_A = Company(id="sirket-a", name="Örnek Elektrik A.Ş.", min_margin_percent=Decimal("15"))
SIRKET_B = Company(id="sirket-b", name="Deneme Ticaret", min_margin_percent=Decimal("10"))
KEY_A = {"X-Api-Key": "test-anahtar-sirket-a"}
KEY_B = {"X-Api-Key": "test-anahtar-sirket-b"}


# ----------------------------------------------------------------- yardımcılar

def rec(mid, wh, qty, cost, at, sku="CVT-100", unit="ADET"):
    return {"movementId": mid, "type": "Receipt", "warehouseId": wh, "sku": sku,
            "quantity": qty, "unit": unit, "unitCost": Decimal(str(cost)), "occurredAt": at}


def iss(mid, wh, qty, at, sku="CVT-100", unit="ADET"):
    return {"movementId": mid, "type": "Issue", "warehouseId": wh, "sku": sku,
            "quantity": qty, "unit": unit, "occurredAt": at}


def trf(mid, src, dst, qty, at, sku="CVT-100", unit="ADET"):
    return {"movementId": mid, "type": "Transfer", "warehouseId": src, "toWarehouseId": dst,
            "sku": sku, "quantity": qty, "unit": unit, "occurredAt": at}


def cnt(mid, wh, qty, at, sku="CVT-100", unit="ADET"):
    return {"movementId": mid, "type": "Count", "warehouseId": wh, "sku": sku,
            "quantity": qty, "unit": unit, "occurredAt": at}


def drain(max_jobs: int = 50) -> int:
    """Kuyruğu senkron boşaltır. Hata veren iş sonsuz döngü yapmasın diye sınırlı."""
    n = 0
    while n < max_jobs and recalc.process_next() is not None:
        n += 1
    return n


def st(wh, sku="CVT-100", company=SIRKET_A):
    s = stock.get_stock(company, wh, sku)
    return s["onHand"], s["stockValue"], s["movementCount"]


def scalar(db, sql, **params):
    with db.connect() as conn:
        return conn.execute(text(sql), params).scalar_one()


@pytest.fixture
def client(db):
    """Gerçek uygulama + gerçek seed anahtarları; 500 durum kodu olarak görünsün."""
    return TestClient(app, raise_server_exceptions=False)


# =============================================================== FIFO uç durumları

def test_transfer_zinciri_hedefte_transfer_aninda_en_yeni_parti_olarak_girer(db):
    """Kural: transferde partiler hedefe TRANSFER ANINDA, kaynaktaki sıralarını koruyarak
    girer. Hedefte daha önce (ama kaynağın girişinden sonra) gelmiş parti önce çıkar.
    Zincir ank -> ist -> ank: geri dönen partiler ank'taki eski partilerin arkasına girer.

    Yorum 1 (test edilen): transfer edilen parti hedefe transfer zamanında girer.
    Yorum 2 (test edilmeyen): parti orijinal giriş tarihini korur ve tarihine göre araya girer.
    """
    movements.ingest(SIRKET_A, [
        rec("z-ra1", "ank", 10, 4, "2026-11-01T08:00:00Z"),
        rec("z-ri1", "ist", 5, 3, "2026-11-02T08:00:00Z"),
        trf("z-t1", "ank", "ist", 8, "2026-11-03T08:00:00Z"),
        iss("z-i1", "ist", 6, "2026-11-04T08:00:00Z"),
    ])
    drain()
    # ist: [5@3, 8@4] -> çıkış 6 = 5@3 + 1@4 -> kalan 7@4 = 28
    # (Yorum 2 olsaydı [8@4, 5@3] -> kalan 2@4 + 5@3 = 23)
    # ist: z-ri1, z-t1, z-i1 = 3 hareket
    assert st("ist") == (7, Decimal("28.00"), 3)
    # ank: 10 - 8 = 2@4 = 8
    assert st("ank") == (2, Decimal("8.00"), 2)

    movements.ingest(SIRKET_A, [
        rec("z-ra2", "ank", 1, 5, "2026-11-04T12:00:00Z"),
        trf("z-t2", "ist", "ank", 7, "2026-11-05T08:00:00Z"),
        iss("z-i2", "ank", 3, "2026-11-06T08:00:00Z"),
    ])
    drain()
    # ank transfer öncesi [2@4, 1@5]; gelen [7@4] arkaya -> [2@4, 1@5, 7@4]
    # çıkış 3 = 2@4 + 1@5 -> kalan 7@4 = 28
    # (orijinal tarihe göre sıralansaydı [2@4, 7@4, 1@5] -> kalan 6@4 + 1@5 = 29)
    # ank movementCount: z-ra1, z-t1, z-ra2, z-t2, z-i2 = 5
    assert st("ank") == (7, Decimal("28.00"), 5)
    # ist: z-ri1, z-t1, z-i1, z-t2 = 4 hareket, stok 0
    assert st("ist") == (0, Decimal("0.00"), 4)


def test_transferden_sonra_kaynakta_gec_gelen_giris_hedef_maliyetini_degistirir(db):
    """Kural: geç gelen hareket sonucu yeniden hesaplatır; transfer kaynağı değişince
    hedef depo da değişir (hesap birimi şirket+sku)."""
    movements.ingest(SIRKET_A, [
        rec("g-r2", "ank", 10, 6, "2026-11-02T08:00:00Z"),
        trf("g-t1", "ank", "ist", 5, "2026-11-03T08:00:00Z"),
    ])
    drain()
    assert st("ist") == (5, Decimal("30.00"), 1)  # 5 x 6
    movements.ingest(SIRKET_A, [rec("g-r1", "ank", 10, 4, "2026-11-01T08:00:00Z")])
    drain()
    # ank: [10@4, 10@6] - 5 -> [5@4, 10@6] = 20 + 60 = 80
    assert st("ank") == (15, Decimal("80.00"), 3)
    # ist artık en eski 4 TL'lik partiden alır: 5 x 4 = 20
    assert st("ist") == (5, Decimal("20.00"), 1)


def test_sayimdan_once_olmus_gec_hareket_sayimi_yeniden_hesaplatir(db):
    """Kural: sayım o andaki toplamdır; sayımdan ÖNCE olmuş ama geç gelen hareket
    sayım farkını değiştirir; sayım eksikse fark FIFO ile düşülür."""
    movements.ingest(SIRKET_A, [
        rec("s-r1", "ank", 10, 4, "2026-11-01T08:00:00Z"),
        cnt("s-c1", "ank", 8, "2026-11-03T08:00:00Z"),
    ])
    drain()
    assert st("ank") == (8, Decimal("32.00"), 2)  # 8 x 4

    movements.ingest(SIRKET_A, [
        rec("s-r2", "ank", 10, 6, "2026-11-02T08:00:00Z"),
        iss("s-i1", "ank", 3, "2026-11-02T12:00:00Z"),
    ])
    drain()
    # sayım öncesi: [10@4, 10@6] - 3 -> [7@4, 10@6] (17 adet)
    # sayım 8 -> eksik 9 FIFO: 7@4 + 2@6 düşülür -> [8@6] = 48
    assert st("ank") == (8, Decimal("48.00"), 4)

    # Sayımdan SONRA gelen giriş sayımın üstüne eklenir: 8@6 + 2@5 = 58
    movements.ingest(SIRKET_A, [rec("s-r3", "ank", 2, 5, "2026-11-04T08:00:00Z")])
    drain()
    assert st("ank") == (10, Decimal("58.00"), 5)


def test_sayim_sifir_depoyu_bosaltir_ve_hareket_olarak_sayilir(db):
    """Kural: Count quantity raftaki toplamdır; 0 geçerlidir ve stoğu sıfırlar."""
    movements.ingest(SIRKET_A, [
        rec("c0-r1", "ank", 10, 4, "2026-11-01T08:00:00Z"),
        iss("c0-i1", "ank", 3, "2026-11-02T08:00:00Z"),
        cnt("c0-c1", "ank", 0, "2026-11-03T08:00:00Z"),
    ])
    drain()
    assert st("ank") == (0, Decimal("0.00"), 3)
    movements.ingest(SIRKET_A, [rec("c0-r2", "ank", 5, 7, "2026-11-04T08:00:00Z")])
    drain()
    assert st("ank") == (5, Decimal("35.00"), 4)  # 5 x 7


def test_eksi_stokta_sayim_sifir_borcu_kapatir(db):
    """Kural: girişi ulaşmamış çıkış reddedilmez (eksi stok). Sayım 0 rafın boş
    olduğunu söyler: borç silinir, sonraki giriş tam olarak stoğa girer."""
    movements.ingest(SIRKET_A, [
        iss("c1-i1", "ank", 5, "2026-11-01T08:00:00Z"),
        cnt("c1-c1", "ank", 0, "2026-11-02T08:00:00Z"),
        rec("c1-r1", "ank", 4, 2, "2026-11-03T08:00:00Z"),
    ])
    drain()
    assert st("ank") == (4, Decimal("8.00"), 3)  # 4 x 2


def test_koli_ile_giris_transfer_cikis_ve_sayim(db):
    """Kural: KOLI packSize ile adede çevrilir (CVT-100 koli = 12); stok adet tutulur.
    Giriş unitCost'u koli maliyetidir."""
    movements.ingest(SIRKET_A, [
        rec("k-r1", "ank", 2, 30, "2026-11-01T08:00:00Z", unit="KOLI"),  # 24 adet @ 30/12 = 2.5
        trf("k-t1", "ank", "ist", 1, "2026-11-02T08:00:00Z", unit="KOLI"),  # 12 adet
        iss("k-i1", "ist", 1, "2026-11-03T08:00:00Z", unit="KOLI"),        # ist 0
        cnt("k-c1", "ank", 2, "2026-11-04T08:00:00Z", unit="KOLI"),        # ank 24: fazla 12 @ 2.5
        iss("k-i2", "ank", 5, "2026-11-05T08:00:00Z"),                     # 19 adet
    ])
    drain()
    # ank: 19 x 2.5 = 47.50 ; hareketler k-r1, k-t1, k-c1, k-i2 = 4
    assert st("ank") == (19, Decimal("47.50"), 4)
    # ist: k-t1, k-i1 = 2
    assert st("ist") == (0, Decimal("0.00"), 2)


def test_eksi_stok_sonrasi_transfer_ve_borcun_kapanmasi(db):
    """Kural: girişi ulaşmamış çıkış reddedilmez. Varsayım: transferde kaynakta parti
    yetmezse eksik kısım kaynakta borç olur, hedefe kaynağın son bilinen maliyetiyle girer;
    borcun değeri 0; sonraki giriş önce borcu kapatır."""
    movements.ingest(SIRKET_A, [
        iss("n-i1", "ank", 5, "2026-11-01T08:00:00Z"),          # ank -5
        rec("n-r1", "ank", 3, 4, "2026-11-02T08:00:00Z"),       # borç 2, son maliyet 4
        trf("n-t1", "ank", "ist", 4, "2026-11-03T08:00:00Z"),   # ank -6, ist 4 @ 4
    ])
    drain()
    s = stock.get_stock(SIRKET_A, "ank", "CVT-100")
    # Karantina talebiyle BİLİNÇLİ değişti: eskiden available = eldeki − rezerve = −6 idi.
    # Yeni kural "kullanılabilir = eldeki − rezerve − karantina; eksiyse 0" (kullanıcı kararı:
    # kırpma karantina olmasa da her durumda). Eldeki −6 olarak kalır, kullanılabilir 0.
    assert (s["onHand"], s["available"], s["stockValue"]) == (-6, 0, Decimal("0.00"))
    assert st("ist") == (4, Decimal("16.00"), 1)  # 4 x 4

    movements.ingest(SIRKET_A, [rec("n-r2", "ank", 10, 5, "2026-11-04T08:00:00Z")])
    drain()
    # borç 6 kapanır, kalan 4 @ 5 = 20
    assert st("ank") == (4, Decimal("20.00"), 4)


def test_ayni_occurred_at_farkli_turler_movement_id_ile_siralanir(db):
    """Varsayım: aynı occurredAt'te sıra movementId'dir. 'a-cnt' (Count 0) 'b-rec'ten önce
    işlenir: önce sayım 0, sonra giriş -> 10 adet. Ters sırada 0 olurdu."""
    movements.ingest(SIRKET_A, [
        rec("b-rec", "ank", 10, 4, "2026-11-01T08:00:00Z"),
        cnt("a-cnt", "ank", 0, "2026-11-01T08:00:00Z"),
    ])
    drain()
    assert st("ank") == (10, Decimal("40.00"), 2)


def test_saat_dilimi_ofseti_gercek_ana_gore_siralanir(db):
    """Kural: sıra occurredAt'e göredir; '10:00+03:00' = 07:00Z, '08:00Z'den ÖNCEDİR.
    Metin ya da yerel saat karşılaştırması yanlış partiyi çıkarırdı."""
    movements.ingest(SIRKET_A, [
        rec("o-a", "ank", 10, 6, "2026-11-01T08:00:00Z"),
        rec("o-z", "ank", 10, 4, "2026-11-01T10:00:00+03:00"),  # 07:00Z, en eski
        iss("o-m", "ank", 10, "2026-11-01T09:00:00Z"),
    ])
    drain()
    # çıkış 10 @ 4 (o-z) -> kalan 10 @ 6 = 60 (yanlış sıralamada 40 olurdu)
    assert st("ank") == (10, Decimal("60.00"), 3)


def test_48_saatten_cok_gecikmis_hareket_de_islenir(db):
    """Kural: hareket fiziksel olarak gerçekleşmiştir; gecikme 48 saati aşsa da kayıp olmaz
    (kural üst sınır vermiyor, reddetme gerekçesi yok)."""
    movements.ingest(SIRKET_A, [rec("l-r2", "ank", 10, 6, "2026-12-01T08:00:00Z"),
                                iss("l-i1", "ank", 10, "2026-12-02T08:00:00Z")])
    drain()
    r = movements.ingest(SIRKET_A, [rec("l-r1", "ank", 10, 4, "2026-10-01T08:00:00Z")])
    assert r.accepted == 1
    drain()
    assert st("ank") == (10, Decimal("60.00"), 3)  # çıkış 4 TL'likten: kalan 10 x 6


# ================================================================= movementCount

def test_movement_count_tekil_ve_depoya_ozgu(db):
    """Kural: movementCount = bu depodaki ürünü etkileyen TEKİL hareket sayısı; transfer
    iki depoda da sayılır. Tekrar, reddedilen, başka ürün ve başka depo hareketi sayılmaz."""
    r1 = rec("mc-r1", "ank", 10, 4, "2026-11-01T08:00:00Z")
    movements.ingest(SIRKET_A, [
        r1, r1,                                                      # tekrar: 1 sayılır
        iss("mc-i1", "ank", 2, "2026-11-02T08:00:00Z"),
        trf("mc-t1", "ank", "ist", 3, "2026-11-03T08:00:00Z"),       # iki depoda
        rec("mc-k1", "ank", 5, 1, "2026-11-03T09:00:00Z", sku="KBL-110"),  # başka ürün
        rec("mc-ri", "ist", 5, 5, "2026-11-04T08:00:00Z"),           # yalnızca ist
        iss("mc-bad", "ank", -1, "2026-11-04T09:00:00Z"),            # reddedilir
        cnt("mc-c1", "ank", 5, "2026-11-05T08:00:00Z"),              # fark 0 ama sayılır
    ])
    movements.ingest(SIRKET_A, [r1])  # istekler arası tekrar
    drain()
    # ank: mc-r1, mc-i1, mc-t1, mc-c1 = 4 ; 10-2-3 = 5 @ 4 = 20
    assert st("ank") == (5, Decimal("20.00"), 4)
    # ist: mc-t1, mc-ri = 2 ; [3@4, 5@5] = 12 + 25 = 37
    assert st("ist") == (8, Decimal("37.00"), 2)
    assert st("ank", "KBL-110") == (5, Decimal("5.00"), 1)


def test_once_reddedilen_id_duzeltilip_tekrar_gelirse_islenir(db):
    """Kural: aynı movementId yalnızca bir kez İŞLENİR. Reddedilen hareket işlenmemiştir;
    aynı id ile düzeltilmiş hâli gelirse kabul edilmelidir (tekrar sayılmamalı)."""
    bad = rec("fix-1", "ank", 10, 4, "2026-11-01T08:00:00")  # saat dilimi yok -> red
    r = movements.ingest(SIRKET_A, [bad])
    assert r.accepted == 0 and len(r.rejected) == 1
    r = movements.ingest(SIRKET_A, [rec("fix-1", "ank", 10, 4, "2026-11-01T08:00:00Z")])
    assert (r.accepted, r.duplicates) == (1, 0)
    drain()
    assert st("ank") == (10, Decimal("40.00"), 1)


# ======================================================================= yuvarlama

def test_yarim_kurus_yukari_yuvarlanir(db):
    """Kural: bütün yuvarlamalarda yarım kuruş yukarı. 1 x 0.005 = 0.005 -> 0.01
    (banker yuvarlaması 0.00 verirdi)."""
    movements.ingest(SIRKET_A, [rec("y-1", "ank", 1, "0.005", "2026-11-01T08:00:00Z", sku="KLM-025")])
    drain()
    assert st("ank", "KLM-025")[1] == Decimal("0.01")


def test_stok_degeri_yalnizca_en_sonda_yuvarlanir_parti_bazinda_degil(db):
    """Kural: stok değeri yalnızca en sonda 2 haneye yuvarlanır.
    3 parti x 0.005 = 0.015 -> 0.02 (parti başına yuvarlansaydı 0.01 x 3 = 0.03)."""
    movements.ingest(SIRKET_A, [
        rec(f"ye-{i}", "ank", 1, "0.005", f"2026-11-01T08:0{i}:00Z", sku="KLM-025") for i in range(3)
    ])
    drain()
    assert st("ank", "KLM-025") == (3, Decimal("0.02"), 3)


def test_koli_birim_maliyeti_kesir_olarak_tasinir(db):
    """Kural: unitCost koli maliyetidir; adet maliyeti ara adımda yuvarlanmamalı.
    KLM-025 koli 50: 1 koli @ 0.01 -> adet 0.0002. 25 çıkış -> kalan 25 x 0.0002 = 0.005 -> 0.01.
    CVT-100 koli 12: 1 koli @ 0.06 -> adet 0.005; 11 çıkış -> kalan 0.005 -> 0.01."""
    movements.ingest(SIRKET_A, [
        rec("kb-1", "ank", 1, "0.01", "2026-11-01T08:00:00Z", sku="KLM-025", unit="KOLI"),
        iss("kb-2", "ank", 25, "2026-11-02T08:00:00Z", sku="KLM-025"),
        rec("kb-3", "ist", 1, "0.06", "2026-11-01T08:00:00Z", unit="KOLI"),
        iss("kb-4", "ist", 11, "2026-11-02T08:00:00Z"),
    ])
    drain()
    assert st("ank", "KLM-025") == (25, Decimal("0.01"), 2)
    assert st("ist") == (1, Decimal("0.01"), 2)


def test_alti_haneden_hassas_unit_cost_ara_adimda_yuvarlanmaz(db):
    """Kural: stok değeri yalnızca en sonda yuvarlanır. unitCost 0.1234567 (7 hane) x 100000
    = 12345.67 tam. Maliyet DB'ye 6 haneye yuvarlanıp yazılırsa 0.123457 x 100000 = 12345.70 olur.

    Belirsizlik: görev unitCost hassasiyetini sınırlamaz. Yorum 1 (test edilen): tam değer
    korunur. Yorum 2: 6 haneden fazlası REDDEDİLİR (o zaman bu test de başarısız olur;
    hiçbir yorumda sessiz yuvarlama doğru değildir)."""
    movements.ingest(SIRKET_A, [rec("p-1", "ank", 100000, "0.1234567", "2026-11-01T08:00:00Z",
                                    sku="KLM-025")])
    drain()
    assert st("ank", "KLM-025")[1] == Decimal("12345.67")


# ============================================== doğrulama: red + kalan işlenir + 2xx

GOOD = rec("iyi-1", "ank", 10, 4, "2026-11-01T08:00:00Z")


def _base(**over):
    m = {"movementId": "kotu-1", "type": "Receipt", "warehouseId": "ank", "sku": "CVT-100",
         "quantity": 5, "unit": "ADET", "unitCost": Decimal("4"), "occurredAt": "2026-11-01T09:00:00Z"}
    for k, v in over.items():
        if v is _DROP:
            m.pop(k)
        else:
            m[k] = v
    return m


_DROP = object()

BAD_ITEMS = {
    "quantity_bool": _base(quantity=True),
    "quantity_ondalik": _base(quantity=Decimal("1.5")),
    "quantity_negatif": _base(quantity=-3),
    "quantity_metin": _base(quantity="10"),
    "quantity_eksik": _base(quantity=_DROP),
    "quantity_sifir_receipt": _base(quantity=0),
    "issue_quantity_sifir": {**iss("kotu-1", "ank", 0, "2026-11-01T09:00:00Z")},
    "unitcost_eksik": _base(unitCost=_DROP),
    "unitcost_null": _base(unitCost=None),
    "unitcost_negatif": _base(unitCost=Decimal("-1")),
    "unitcost_metin_harf": _base(unitCost="abc"),
    "unitcost_bool": _base(unitCost=True),
    "occurred_saat_dilimsiz": _base(occurredAt="2026-11-01T09:00:00"),
    "occurred_yalniz_tarih": _base(occurredAt="2026-11-01"),
    "occurred_bozuk": _base(occurredAt="dün"),
    "occurred_sayi": _base(occurredAt=1730000000),
    "occurred_eksik": _base(occurredAt=_DROP),
    "transfer_ayni_depo": trf("kotu-1", "ank", "ank", 1, "2026-11-01T09:00:00Z"),
    "transfer_baska_sirket_hedef": trf("kotu-1", "ank", "izm", 1, "2026-11-01T09:00:00Z"),
    "transfer_hedef_eksik": {k: v for k, v in trf("kotu-1", "ank", "ist", 1,
                                                  "2026-11-01T09:00:00Z").items()
                             if k != "toWarehouseId"},
    "baska_sirket_kaynak_depo": _base(warehouseId="izm"),
    "bilinmeyen_depo": _base(warehouseId="yok"),
    "bilinmeyen_sku": _base(sku="YOK-1"),
    "tur_kucuk_harf": _base(type="receipt"),
    "tur_eksik": _base(type=_DROP),
    "birim_gecersiz": _base(unit="KUTU"),
    "birim_eksik": _base(unit=_DROP),
    "movement_id_eksik": _base(movementId=_DROP),
    "movement_id_bos": _base(movementId="  "),
    "movement_id_sayi": _base(movementId=123),
    "oge_metin": "merhaba",
    "oge_null": None,
    "oge_dizi": [1, 2],
}


@pytest.mark.parametrize("name", sorted(BAD_ITEMS))
def test_gecersiz_hareket_reddedilir_kalan_islenir(db, name):
    """Kural: geçersiz / başka şirkete ait depo için gelen hareket işlenmez ve hiçbir stoğu
    etkilemez; dizideki diğer hareketler işlenir (servis katmanı)."""
    bad = BAD_ITEMS[name]
    r = movements.ingest(SIRKET_A, [bad, GOOD])
    assert r.accepted == 1
    assert len(r.rejected) == 1
    drain()
    assert st("ank") == (10, Decimal("40.00"), 1)   # yalnızca iyi hareket: 10 x 4
    assert st("ist")[0] == 0
    assert scalar(db, "SELECT count(*) FROM stock_levels WHERE company_id = 'sirket-b'") == 0
    assert scalar(db, "SELECT count(*) FROM movements") == 1


def test_unit_cost_sayisal_metin_reddedilir(db):
    """Belirsiz kural: unitCost JSON'da sayıdır (API sözleşmesi örneği: 33.63).
    Yorum 1 (test edilen): metin "33.63" yanlış tiptir, reddedilir.
    Yorum 2: sayıya çevrilebilen metin kabul edilir (kod bunu yapıyor)."""
    r = movements.ingest(SIRKET_A, [_base(unitCost="33.63"), GOOD])
    assert (r.accepted, len(r.rejected)) == (1, 1)


def test_receipt_disinda_unit_cost_yok_sayilir(db):
    """Varsayım: Receipt dışındaki türlerde gelen unitCost yok sayılır; hareket reddedilmez."""
    m = iss("u-i1", "ank", 2, "2026-11-02T08:00:00Z")
    m["unitCost"] = Decimal("99")
    r = movements.ingest(SIRKET_A, [GOOD, m])
    assert (r.accepted, len(r.rejected)) == (2, 0)
    drain()
    assert st("ank") == (8, Decimal("32.00"), 2)  # 8 x 4


def test_baska_sirket_hedefine_transfer_kaynak_stogu_etkilemez(db):
    """Kural: başka şirkete ait depo için gelen hareket işlenmez ve HİÇBİR stoğu etkilemez
    (kaynak dahil); yanıt 2xx, diğer hareketler işlenir."""
    movements.ingest(SIRKET_A, [GOOD])
    drain()
    r = movements.ingest(SIRKET_A, [trf("x-t", "ank", "izm", 5, "2026-11-02T08:00:00Z")])
    assert r.accepted == 0
    drain()
    assert st("ank") == (10, Decimal("40.00"), 1)
    assert stock.get_stock(SIRKET_B, "izm", "CVT-100")["onHand"] == 0


# ------------------------------------------- HTTP üzerinden bozuk değerler (500 olmamalı)

def _post_raw(client, body: str, headers=KEY_A):
    return client.post("/movements", content=body.encode("utf-8"),
                       headers={**headers, "Content-Type": "application/json"})


IYI_JSON = ('{"movementId":"iyi-1","type":"Receipt","warehouseId":"ank","sku":"CVT-100",'
            '"quantity":10,"unit":"ADET","unitCost":4,"occurredAt":"2026-11-01T08:00:00Z"}')


def _kotu(**fields) -> str:
    base = {"movementId": "kotu-1", "type": "Receipt", "warehouseId": "ank", "sku": "CVT-100",
            "quantity": "5", "unit": "ADET", "unitCost": "4", "occurredAt": "2026-11-01T09:00:00Z"}
    # değerler HAM JSON parçasıdır (NaN gibi standart dışı sabitler için)
    raw = {"movementId": '"kotu-1"', "type": '"Receipt"', "warehouseId": '"ank"',
           "sku": '"CVT-100"', "quantity": "5", "unit": '"ADET"', "unitCost": "4",
           "occurredAt": '"2026-11-01T09:00:00Z"'}
    raw.update(fields)
    assert set(raw) == set(base)
    return "{" + ",".join(f'"{k}":{v}' for k, v in raw.items()) + "}"


HTTP_BAD = {
    "quantity_NaN": _kotu(quantity="NaN"),
    "quantity_Infinity": _kotu(quantity="Infinity"),
    "quantity_bigint_tasmasi": _kotu(quantity=str(10**19)),
    "quantity_koli_carpim_tasmasi": _kotu(quantity=str(10**18), unit='"KOLI"'),
    "unitcost_NaN": _kotu(unitCost="NaN"),
    "unitcost_NaN_metin": _kotu(unitCost='"NaN"'),
    "unitcost_Infinity": _kotu(unitCost="Infinity"),
    "unitcost_Infinity_metin": _kotu(unitCost='"Infinity"'),
    "unitcost_numeric_tasmasi": _kotu(unitCost="1e13"),
    "sku_nul_karakter": _kotu(sku='"\\u0000"'),
    "movement_id_nul_karakter": _kotu(movementId='"a\\u0000b"'),
    "quantity_ondalik_10.0": _kotu(quantity="10.0"),
}


@pytest.mark.parametrize("name", sorted(HTTP_BAD))
def test_http_bozuk_deger_500_vermez_kalan_islenir(client, db, name):
    """Kural: dizideki diğer hareketler işlenir ve yanıt 2xx olur. Tek bir bozuk değer
    (NaN, sonsuz, taşan sayı, NUL karakter) bütün diziyi 500 ile düşürmemeli;
    bozuk hareket reddedilmeli ya da (anlamlıysa) kabul edilmeli, iyi hareket kaydedilmeli."""
    resp = _post_raw(client, f"[{HTTP_BAD[name]},{IYI_JSON}]")
    assert resp.status_code == 202, resp.text[:300]
    body = resp.json()
    assert body["accepted"] >= 1
    assert scalar(db, "SELECT count(*) FROM movements WHERE movement_id = 'iyi-1'") == 1


def test_ucuncu_bin_yila_tasan_tarih_urunun_hesabini_kilitlemez(db):
    """Kural: hareketler birkaç saniye içinde görünmeli; tek bir hareket aynı ürünün
    diğer hareketlerinin hesaplanmasını kalıcı olarak engellememeli.
    '9999-12-31T23:00:00-05:00' geçerli ISO-8601'dir ama UTC'de 10000 yılına düşer.
    Beklenen: ya girişte reddedilir ya da hesap hatasız tamamlanır; her iki durumda
    aynı üründeki normal giriş (10 x 4 = 40) stokta görünür."""
    movements.ingest(SIRKET_A, [
        GOOD,
        rec("tarih-1", "ist", 1, 1, "9999-12-31T23:00:00-05:00"),
    ])
    for _ in range(3):
        try:
            drain(5)
        except Exception:  # noqa: BLE001 - hatayı bastırıp sonucu ölçüyoruz
            pass
    assert st("ank")[0] == 10


# ================================================================ eşzamanlılık

def test_hesap_surerken_gelen_hareket_kaybolmaz(db):
    """Kural: geç gelen hareket sonucu yeniden hesaplatır ve sonuç birkaç saniye içinde
    görünür. İşleyici (şirket, sku) işini kilitleyip hareketleri OKUDUKTAN sonra aynı
    sku'ya yeni hareket gelirse, iş silinip kapanınca yeni hareket hesap dışı kalmamalı.

    Yeniden üretme: işleyici transaction'ı açık (iş kilitli, hareketler okunmuş) ->
    başka bağlantıdan ingest -> işleyici işi silip commit -> kuyruk boşaltılır."""
    from app.db import engine

    movements.ingest(SIRKET_A, [rec("race-1", "ank", 10, 4, "2026-11-01T08:00:00Z")])
    conn = engine.connect()
    tx = conn.begin()
    job = recalc_jobs.claim_next(conn)
    assert job is not None
    recalc.recalculate(conn, job.company_id, job.sku)   # race-1'i okudu

    done = threading.Event()

    def send():
        movements.ingest(SIRKET_A, [rec("race-2", "ank", 5, 6, "2026-11-02T08:00:00Z")])
        done.set()

    t = threading.Thread(target=send)
    t.start()
    time.sleep(1.0)
    ingest_beklemedi = done.is_set()
    recalc_jobs.delete(conn, job)
    tx.commit()
    conn.close()
    t.join(10)
    drain()
    # Beklenen: 10 x 4 + 5 x 6 = 70, 15 adet
    assert st("ank") == (15, Decimal("70.00"), 2), (
        f"ingest kilitli işi bekledi mi: {not ingest_beklemedi}")


# ===================================================================== HTTP katmanı

def test_http_401_gecersiz_ve_eksik_anahtar(client):
    """Kural: her istek X-Api-Key taşır; geçersiz anahtar 401."""
    for headers in ({}, {"X-Api-Key": "yanlis"}):
        assert client.get("/stock/ank/CVT-100", headers=headers).status_code == 401
        assert client.get("/stock/ank", headers=headers).status_code == 401
        r = client.post("/movements", content=IYI_JSON.join("[]"), headers=headers)
        assert r.status_code == 401


def test_http_baska_sirket_ve_bilinmeyen_kayit_404(client, db):
    """Kural: bir şirket başka şirketin stoğunu göremez -> 404; bilinmeyen depo/ürün 404."""
    r = _post_raw(client, f"[{IYI_JSON}]")
    assert r.status_code == 202
    drain()
    assert client.get("/stock/izm/CVT-100", headers=KEY_A).status_code == 404
    assert client.get("/stock/izm", headers=KEY_A).status_code == 404
    assert client.get("/stock/ank/YOK-1", headers=KEY_A).status_code == 404
    assert client.get("/stock/yok/CVT-100", headers=KEY_A).status_code == 404
    # B, A'nın stoğu olan depoyu göremez (aynı sku B'de de var)
    assert client.get("/stock/ank/CVT-100", headers=KEY_B).status_code == 404
    assert client.get("/stock/ank", headers=KEY_B).status_code == 404
    # A'nın KBL-110'u B'de yok
    assert client.get("/stock/izm/KBL-110", headers=KEY_B).status_code == 404


def test_http_stok_yaniti_alanlari_ve_sayi_tipleri(client, db):
    """Kural (API sözleşmesi): GET /stock/{warehouseId}/{sku} alanları warehouseId, sku,
    onHand, reserved, available, stockValue, movementCount; sayılar JSON sayısıdır."""
    body = ('[{"movementId":"h-1","type":"Receipt","warehouseId":"ank","sku":"CVT-100",'
            '"quantity":17,"unit":"KOLI","unitCost":33.63,"occurredAt":"2026-11-02T09:49:55Z"},'
            '{"movementId":"h-2","type":"Issue","warehouseId":"ank","sku":"CVT-100",'
            '"quantity":1,"unit":"ADET","occurredAt":"2026-11-03T09:00:00Z"}]')
    r = _post_raw(client, body)
    assert r.status_code == 202
    assert r.json() == {"accepted": 2, "duplicates": 0, "rejected": []}
    drain()
    resp = client.get("/stock/ank/CVT-100", headers=KEY_A)
    assert resp.status_code == 200
    data = json.loads(resp.text, parse_float=Decimal)
    # Karantina talebiyle BİLİNÇLİ değişti: yanıta `quarantined` alanı eklendi
    # (degisiklik-talebi/KARANTINA.md "Yanıt ve ekran").
    assert set(data) == {"warehouseId", "sku", "onHand", "reserved", "quarantined", "available",
                         "stockValue", "movementCount"}
    # 17 koli x 12 = 204 adet @ 33.63/12 = 2.8025 ; çıkış 1 -> 203 x 2.8025 = 568.9075 -> 568.91
    assert data == {"warehouseId": "ank", "sku": "CVT-100", "onHand": 203, "reserved": 0,
                    "quarantined": 0, "available": 203, "stockValue": Decimal("568.91"),
                    "movementCount": 2}
    assert '"stockValue":568.91' in resp.text
    assert '"onHand":203' in resp.text


def test_http_hareketi_olmayan_gecerli_urun_sifir_doner(client, db):
    """Varsayım: geçerli ama hareketi olmayan ürün 404 değil sıfır değerlerle döner."""
    resp = client.get("/stock/ist/KLM-025", headers=KEY_A)
    assert resp.status_code == 200
    data = resp.json()
    assert (data["onHand"], data["reserved"], data["available"], data["movementCount"]) == (0, 0, 0, 0)
    assert isinstance(data["stockValue"], (int, float))


def test_http_depo_listesi_tum_urunler_sayi_olarak(client, db):
    """Ek uç GET /stock/{warehouseId}: depodaki şirket ürünleri, sayılar JSON sayısı."""
    _post_raw(client, f"[{IYI_JSON}]")
    drain()
    resp = client.get("/stock/ank", headers=KEY_A)
    assert resp.status_code == 200
    rows = {r["sku"]: r for r in resp.json()}
    assert set(rows) == {"CVT-100", "KBL-110", "KLM-025"}
    assert rows["CVT-100"]["onHand"] == 10 and rows["CVT-100"]["stockValue"] == 40
    for r in rows.values():
        for k in ("onHand", "reserved", "available", "stockValue", "movementCount"):
            assert isinstance(r[k], (int, float)) and not isinstance(r[k], bool), (k, r)


def test_http_govde_bozuk_veya_dizi_degil_400_bos_dizi_2xx(client, db):
    """Varsayım: JSON tamamen bozuksa 400; dizi değilse 400; boş dizi 2xx."""
    assert _post_raw(client, "{bozuk").status_code == 400
    assert _post_raw(client, IYI_JSON).status_code == 400   # nesne, dizi değil
    r = _post_raw(client, "[]")
    assert r.status_code == 202 and r.json()["accepted"] == 0


def test_http_karisik_dizi_red_nedenleri_ve_2xx(client, db):
    """Kural: başka şirketin deposu, aynı depoya transfer, saat dilimsiz zaman reddedilir;
    yanıt 2xx, iyi hareket işlenir, tekrar ayrı sayılır."""
    body = ("[" + ",".join([
        IYI_JSON,
        IYI_JSON,
        '{"movementId":"r-1","type":"Receipt","warehouseId":"izm","sku":"CVT-100",'
        '"quantity":5,"unit":"ADET","unitCost":4,"occurredAt":"2026-11-01T08:00:00Z"}',
        '{"movementId":"r-2","type":"Transfer","warehouseId":"ank","toWarehouseId":"ank",'
        '"sku":"CVT-100","quantity":1,"unit":"ADET","occurredAt":"2026-11-01T08:00:00Z"}',
        '{"movementId":"r-3","type":"Issue","warehouseId":"ank","sku":"CVT-100",'
        '"quantity":1,"unit":"ADET","occurredAt":"2026-11-01T08:00:00"}',
    ]) + "]")
    r = _post_raw(client, body)
    assert r.status_code == 202
    data = r.json()
    assert (data["accepted"], data["duplicates"]) == (1, 1)
    assert sorted(x["movementId"] for x in data["rejected"]) == ["r-1", "r-2", "r-3"]
    assert all(x["reason"] for x in data["rejected"])
    drain()
    assert client.get("/stock/ank/CVT-100", headers=KEY_A).json()["onHand"] == 10
