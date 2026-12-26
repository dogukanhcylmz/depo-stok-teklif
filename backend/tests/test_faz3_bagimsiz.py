"""Faz 3 (teklif ve rezervasyon) için BAĞIMSIZ testler.

Bu dosya kuralları görev belgesinden ("Teklif hesabı", "Kabul ve
rezervasyon", "Şirket ayrımı", "API sözleşmesi") alır; uygulamanın kendi
testlerini (test_pricing.py, test_quotes_db.py) tekrar etmez, onların
kapsamadığı uçları zorlar:
- fiyat: kademe sınırları (ADET/KOLI), yarım kuruş, oran başına KDV + aynı sku iki satır,
  marj eşitliği çok partili FIFO ile, transferli stokta maliyet, bekleyen hareket;
- kabul/iptal: bekleyen giriş, sabitlenmiş onay gereği, tekrar çağrının stok değişse de 2xx olması;
- eşzamanlılık: yarışı ayrı bağlantıda satır kilidi tutarak ZORLAYAN deterministik düzenler
  (bekleyenler pg_stat_activity'den izlenir, rastgele zamanlamaya güvenilmez);
- HTTP: 422/404 vs 500 (tek başına vekil karakter, garip yol parametreleri, sınır tutarlar),
  JSON'da Decimal'in sayı olması, satır sırası.

Testler gerçek PostgreSQL (depo_test) ile çalışır; arka plan işleyicisi kapalıdır,
yeniden hesap `drain()` ile senkron yapılır.
"""
from __future__ import annotations

import json
import threading
import time
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.domain.pricing import LineInput
from app.main import app
from app.services import movements, quotes, recalc, stock
from app.services.errors import Conflict
from tests.test_movements_db import SIRKET_A, SIRKET_B, drain, issue, receipt

KEY_A = {"X-Api-Key": "test-anahtar-sirket-a"}
KEY_B = {"X-Api-Key": "test-anahtar-sirket-b"}
# JSON'da geçerli kaçış ama UTF-8'e kodlanamayan tek başına vekil karakter (lone surrogate).
VEKIL = "\ud800"


# ------------------------------------------------------------- yardımcılar

def transfer(mid, src, dst, qty, at, sku="CVT-100", unit="ADET"):
    return {"movementId": mid, "type": "Transfer", "warehouseId": src, "toWarehouseId": dst,
            "sku": sku, "quantity": qty, "unit": unit, "occurredAt": at}


def body(qid, lines, customer="mus-2", wh="ist"):
    return {"quoteId": qid, "customerId": customer, "warehouseId": wh,
            "lines": [{"sku": s, "quantity": q, "unit": u} for s, q, u in lines]}


def post_quote(client, qid, lines, customer="mus-2", wh="ist", key=KEY_A):
    return client.post("/quotes", json=body(qid, lines, customer, wh), headers=key)


def stock_of(client, wh="ist", sku="CVT-100", key=KEY_A):
    return client.get(f"/stock/{wh}/{sku}", headers=key).json()


def line(sku, qty, unit="ADET"):
    return LineInput(sku, qty, unit)


def line_cost(db, qid, line_no=1, company="sirket-a"):
    """quote_lines.cost: yanıtta yok (iç bilgi), maliyet doğrulaması için DB'den okunur."""
    with db.connect() as conn:
        return conn.execute(
            text("SELECT cost FROM quote_lines WHERE company_id=:c AND quote_id=:q AND line_no=:n"),
            {"c": company, "q": qid, "n": line_no},
        ).scalar_one()


def wait_lock_waiters(db, n, timeout=10.0):
    """Veritabanında kilit bekleyen en az `n` oturum olana kadar bekler (deterministik yarış)."""
    deadline = time.monotonic() + timeout
    count = 0
    while time.monotonic() < deadline:
        with db.connect() as conn:
            count = conn.execute(text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )).scalar_one()
        if count >= n:
            return
        time.sleep(0.02)
    raise AssertionError(f"{n} kilit bekleyen oturum oluşmadı (görülen {count})")


def run_thread(fn, out, key):
    """fn'i iş parçacığında çalıştırır; sonucu ya da istisnayı out[key]'e yazar."""
    def go():
        try:
            out[key] = fn()
        except Exception as exc:  # noqa: BLE001 - testte her hatayı topla
            out[key] = exc
    t = threading.Thread(target=go, daemon=True)
    t.start()
    return t


def hold_row_lock(db, sku="CVT-100", wh="ist"):
    """Ayrı bağlantıda stok satırını kilitler; (bağlantı, transaction) döner."""
    holder = db.connect()
    tx = holder.begin()
    holder.execute(text("SELECT 1 FROM stock_levels WHERE company_id='sirket-a' "
                        "AND warehouse_id=:w AND sku=:s FOR UPDATE"), {"w": wh, "s": sku})
    return holder, tx


@pytest.fixture
def client(db):
    # 500'ü istisna olarak değil HTTP kodu olarak görmek için.
    return TestClient(app, raise_server_exceptions=False)


# ============================================================ FİYAT (HTTP uçtan uca)

@pytest.mark.parametrize("sku,qty,unit,expected_net", [
    # CVT-100 list 5.19, kademeler 1:%0, 36:%5, 120:%10; mus-2 indirimi %0
    ("CVT-100", 35, "ADET", "181.65"),    # 35 x 5.19 = 181.65 (36'nın altı -> %0)
    ("CVT-100", 36, "ADET", "177.50"),    # 36 x 5.19 x 0.95 = 177.498 -> 177.50
    ("CVT-100", 3, "KOLI", "177.50"),     # 3 koli x 12 = 36 adet -> %5 -> 177.50
    ("CVT-100", 119, "ADET", "586.73"),   # 119 x 5.19 x 0.95 = 586.7295 -> 586.73
    ("CVT-100", 120, "ADET", "560.52"),   # 120 x 5.19 x 0.90 = 560.52
    ("CVT-100", 10, "KOLI", "560.52"),    # 10 koli = 120 adet -> %10
    # KBL-110 list 20.00, kademeler 1:%0, 50:%7.5, 200:%12; packSize 25
    ("KBL-110", 49, "ADET", "980.00"),    # 49 x 20 = 980
    ("KBL-110", 50, "ADET", "925.00"),    # 50 x 20 x 0.925 = 925
    ("KBL-110", 199, "ADET", "3681.50"),  # 199 x 20 x 0.925 = 3681.50
    ("KBL-110", 8, "KOLI", "3520.00"),    # 8 x 25 = 200 adet -> %12: 200 x 20 x 0.88 = 3520
    ("KBL-110", 7, "KOLI", "3237.50"),    # 175 adet -> %7.5: 175 x 20 x 0.925 = 3237.50
    # KLM-025 list 2.35, kademeler 1:%0, 100:%4; packSize 50
    ("KLM-025", 99, "ADET", "232.65"),    # 99 x 2.35 = 232.65
    ("KLM-025", 2, "KOLI", "225.60"),     # 100 adet -> %4: 100 x 2.35 x 0.96 = 225.60
])
def test_kademe_sinirlari_adet_ve_koli_karsiligina_gore(client, sku, qty, unit, expected_net):
    """Kural: kademe, satırın ADET karşılığına göre seçilir; adet karşılığını aşmayan en büyük
    minQuantity geçerli (sınırın bir altı / tam sınırı / KOLI ile sınıra ulaşma)."""
    r = post_quote(client, f"kad-{sku}-{qty}-{unit}", [(sku, qty, unit)])
    assert r.status_code == 201, r.text
    assert Decimal(str(r.json()["lines"][0]["net"])) == Decimal(expected_net)


def test_yarim_kurus_satirda_ve_kdvde_yukari_yuvarlanir(client):
    """Kural: bütün yuvarlamalarda yarım kuruş yukarı (bankacı yuvarlaması değil)."""
    r = post_quote(client, "yarim", [("KLM-025", 2, "ADET")], customer="mus-3")
    assert r.status_code == 201, r.text
    got = r.json()
    # satır: 2 x 2.35 x (1 - 0.45) = 2.585 -> 2.59 (ROUND_HALF_EVEN 2.58 verirdi)
    assert got["lines"][0]["net"] == 2.59
    # KDV %10: 2.59 x 0.10 = 0.259 -> 0.26 ; toplam 2.59 + 0.26 = 2.85
    assert (got["netTotal"], got["vatTotal"], got["grandTotal"]) == (2.59, 0.26, 2.85)


def test_kdv_oran_basina_ve_ayni_sku_iki_satir_istek_sirasiyla(client):
    """Kural: KDV aynı orandaki satırların TOPLAMI üzerinden, oran başına yuvarlanır; satırlar
    istekteki sırayla döner. Aynı sku iki ayrı satırda gelir (her satır kendi kademesiyle)."""
    r = post_quote(client, "kdv-oran", [("CVT-100", 3, "ADET"), ("KLM-025", 3, "ADET"),
                                        ("CVT-100", 3, "ADET")])
    assert r.status_code == 201, r.text
    got = r.json()
    # CVT: 3 x 5.19 = 15.57 (her satır 3 adet -> %0 kademe; satırlar birleştirilmez)
    # KLM: 3 x 2.35 = 7.05
    assert [(l["sku"], l["net"]) for l in got["lines"]] == \
        [("CVT-100", 15.57), ("KLM-025", 7.05), ("CVT-100", 15.57)]
    assert [l["lineNo"] for l in got["lines"]] == [1, 2, 3]
    # %20: (15.57 + 15.57) x 0.20 = 6.228 -> 6.23 (satır satır: 3.114->3.11 x2 = 6.22 olurdu)
    # %10: 7.05 x 0.10 = 0.705 -> 0.71 (yarım kuruş yukarı)
    # KDV = 6.23 + 0.71 = 6.94 ; net = 38.19 ; genel = 45.13
    assert (got["netTotal"], got["vatTotal"], got["grandTotal"]) == (38.19, 6.94, 45.13)


def test_sirket_b_kendi_urun_ve_alici_bilgisiyle_fiyatlanir(client):
    """Kural: ürünler şirkete aittir; aynı sku B'de farklı packSize/fiyat/kademeyle hesaplanır."""
    movements.ingest(SIRKET_B, [receipt("b-r1", "izm", 100, "5", "2026-11-01T08:00:00Z")])
    drain()
    r = post_quote(client, "b-q1", [("CVT-100", 5, "KOLI")], customer="mus-b1", wh="izm", key=KEY_B)
    assert r.status_code == 201, r.text
    got = r.json()
    # B: 5 koli x 20 = 100 adet -> %6 kademe; alıcı %3
    # 100 x 6.40 x 0.94 x 0.97 = 583.552 -> 583.55 ; KDV 583.55 x 0.2 = 116.71 ; genel 700.26
    assert got["lines"][0]["quantityUnits"] == 100
    assert (got["lines"][0]["net"], got["vatTotal"], got["grandTotal"]) == (583.55, 116.71, 700.26)
    # maliyet 100 x 5 = 500 ; 500 x 1.10 = 550 <= 583.55 -> onay gerekmez
    assert got["requiresApproval"] is False


# ================================================== MALİYET / MARJ (FIFO, DB üzerinden)

@pytest.mark.parametrize("second_cost,approval", [("3", False), ("3.01", True)])
def test_marj_esitlik_sinirinda_cok_partili_fifo(client, db, second_cost, approval):
    """Kural: satır tutarı maliyetin minMarginPercent (%15) kadar üzerinde değilse onay gerekir.
    Maliyet çok partili FIFO ile (en eski önce) ve yuvarlanmadan karşılaştırılır.
    Varsayım: net >= maliyet x 1.15 ise onay gerekmez (eşitlik yeterli)."""
    movements.ingest(SIRKET_A, [
        receipt("m-1", "ist", 22, "2", "2026-11-01T08:00:00Z", sku="KLM-025"),
        receipt("m-2", "ist", 1, second_cost, "2026-11-02T08:00:00Z", sku="KLM-025"),
        receipt("m-3", "ist", 10, "100", "2026-11-03T08:00:00Z", sku="KLM-025"),  # FIFO'da dokunulmaz
    ])
    drain()
    got = post_quote(client, "marj", [("KLM-025", 23, "ADET")]).json()
    # net: 23 x 2.35 = 54.05
    # maliyet (FIFO): 22 x 2 + 1 x 3    = 47.00 -> 47.00 x 1.15 = 54.05   -> eşit, onay yok
    #                 22 x 2 + 1 x 3.01 = 47.01 -> 47.01 x 1.15 = 54.0615 -> onay gerekir
    assert got["lines"][0]["net"] == 54.05
    assert got["lines"][0]["stockOk"] is True       # eldeki 33 >= 23
    assert got["lines"][0]["marginOk"] is (not approval)
    assert got["requiresApproval"] is approval
    assert line_cost(db, "marj") == Decimal("44") + Decimal(second_cost)
    if approval:
        acc = client.post("/quotes/marj/accept", headers=KEY_A)
        assert acc.status_code == 409
        assert acc.json()["details"]["reasons"] == \
            [{"lineNo": 1, "sku": "KLM-025", "reason": "marj altında"}]


def _transfer_setup():
    """ist: 5@1 (kendi girişi) ; ank: 10@4, 10@6 ; ank->ist 12 transfer ; sonra ist 3@0.5.
    Kural (transfer): partiler kendi maliyetiyle, kaynaktaki sırasıyla, hedefe transfer ANINDA girer.
    -> ist partileri: 5@1, 10@4, 2@6, 3@0.5 (eldeki 20)."""
    movements.ingest(SIRKET_A, [
        receipt("t-ist-1", "ist", 5, "1", "2026-11-01T08:00:00Z"),
        receipt("t-ank-1", "ank", 10, "4", "2026-11-02T08:00:00Z"),
        receipt("t-ank-2", "ank", 10, "6", "2026-11-03T08:00:00Z"),
        transfer("t-trf", "ank", "ist", 12, "2026-11-04T08:00:00Z"),
        receipt("t-ist-2", "ist", 3, "0.5", "2026-11-05T08:00:00Z"),
    ])
    drain()


def test_transferli_stokta_teklif_maliyeti_fifo(client, db):
    """Kural: satırın maliyeti o miktar depodan ŞİMDİ FIFO ile çıksaydı oluşacak maliyettir;
    transferle gelen partiler kendi maliyetiyle ve transfer anındaki yerinde sayılır."""
    _transfer_setup()
    got = post_quote(client, "trf-q", [("CVT-100", 16, "ADET"), ("CVT-100", 4, "ADET")]).json()
    # 1. satır 16 adet: 5 x 1 + 10 x 4 + 1 x 6 = 51
    assert line_cost(db, "trf-q", 1) == Decimal("51")
    # 2. satır 4 adet (1. satırın aldıklarından sonra): 1 x 6 + 3 x 0.5 = 7.5
    assert line_cost(db, "trf-q", 2) == Decimal("7.5")
    assert [l["stockOk"] for l in got["lines"]] == [True, True]   # toplam 20 <= eldeki 20
    r2 = post_quote(client, "trf-q2", [("CVT-100", 21, "ADET")])
    assert r2.json()["lines"][0]["stockOk"] is False             # 21 > 20


def test_gec_gelen_kaynak_girisi_islenmeden_teklif_hedef_maliyetini_gorur(client, db):
    """Kural: geç gelen hareket sonucu yeniden hesaplatır + teklif anındaki maliyet. Kaynak
    depoya transferden ÖNCE olmuş ucuz bir giriş geç gelir ve henüz işlenmemişken teklif istenir."""
    _transfer_setup()
    movements.ingest(SIRKET_A, [receipt("t-gec", "ank", 10, "1", "2026-11-01T09:00:00Z")])  # drain YOK
    post_quote(client, "gec-q", [("CVT-100", 12, "ADET")])
    # Yeni ank sırası: 10@1, 10@4, 10@6 -> transfer 12: 10@1 + 2@4 ist'e
    # ist: 5@1, 10@1, 2@4, 3@0.5 -> 12 adet: 5 x 1 + 7 x 1 = 12
    # (eski hesapla 5 x 1 + 7 x 4 = 33 olurdu)
    assert line_cost(db, "gec-q") == Decimal("12")


def test_bekleyen_cikis_teklif_stok_kontrolune_yansir(client):
    """Kural: eldeki stok yetmiyorsa onay gerekir; kaydedilmiş ama işlenmemiş çıkış da sayılır."""
    movements.ingest(SIRKET_A, [receipt("bc-r", "ist", 10, "1", "2026-11-01T08:00:00Z")])
    drain()
    movements.ingest(SIRKET_A, [issue("bc-i", "ist", 8, "2026-11-02T08:00:00Z")])  # drain YOK
    got = post_quote(client, "bc-q", [("CVT-100", 5, "ADET")]).json()
    # eldeki 10 - 8 = 2 < 5 -> onay gerekir
    assert got["lines"][0]["stockOk"] is False
    assert got["requiresApproval"] is True


def test_rezervasyon_maliyete_ve_teklif_stok_kontrolune_katilmaz_ama_kabulu_sinirlar(client, db):
    """Kural: maliyet hesabına rezervasyon katılmaz; 'eldeki stok' kontrolü rezervi düşmez.
    Ama kabulde kullanılabilir = eldeki - rezerve aşılamaz (409, hiçbir şey ayrılmaz)."""
    movements.ingest(SIRKET_A, [receipt("rz-1", "ist", 10, "1", "2026-11-01T08:00:00Z"),
                                receipt("rz-2", "ist", 10, "5", "2026-11-02T08:00:00Z")])
    drain()
    assert post_quote(client, "rz-a", [("CVT-100", 10, "ADET")]).status_code == 201
    assert client.post("/quotes/rz-a/accept", headers=KEY_A).status_code == 200
    got = post_quote(client, "rz-b", [("CVT-100", 20, "ADET")]).json()
    # maliyet rezerv yokmuş gibi: 10 x 1 + 10 x 5 = 60
    assert line_cost(db, "rz-b") == Decimal("60")
    # eldeki 20 >= 20 -> stok uygun; net 20 x 5.19 = 103.80 >= 60 x 1.15 = 69 -> onay yok
    assert got["requiresApproval"] is False
    acc = client.post("/quotes/rz-b/accept", headers=KEY_A)
    assert acc.status_code == 409                        # kullanılabilir 20 - 10 = 10 < 20
    assert stock_of(client)["reserved"] == 10


# ======================================================= SABİTLEME ve KABUL/İPTAL

def test_onay_gerektiren_teklif_stok_sonradan_gelse_de_kabul_edilemez(client):
    """Kural: teklif oluştuğu anda sabitlenir + requiresApproval olan teklif kabul edilemez (409).
    Stok sonradan yetse bile onay gereği yeniden hesaplanmaz."""
    assert post_quote(client, "sab", [("CVT-100", 10, "ADET")]).json()["requiresApproval"] is True
    movements.ingest(SIRKET_A, [receipt("sab-r", "ist", 100, "1", "2026-11-01T08:00:00Z")])
    drain()
    assert client.post("/quotes/sab/accept", headers=KEY_A).status_code == 409
    got = client.get("/quotes/sab", headers=KEY_A).json()
    assert (got["requiresApproval"], got["status"]) == (True, "Open")
    assert stock_of(client)["reserved"] == 0


def test_kabul_bekleyen_girisi_isleyip_gereksiz_409_vermez(client):
    """Kural: stok yeterliyken kabul reddedilmez. Mal kabulü kaydedildi ama işleyici henüz
    hesaplamadı; kabul yine başarılı olmalı."""
    movements.ingest(SIRKET_A, [receipt("bg-1", "ist", 10, "1", "2026-11-01T08:00:00Z")])
    drain()
    post_quote(client, "bg-a", [("CVT-100", 10, "ADET")])
    post_quote(client, "bg-b", [("CVT-100", 10, "ADET")])
    assert client.post("/quotes/bg-a/accept", headers=KEY_A).status_code == 200
    movements.ingest(SIRKET_A, [receipt("bg-2", "ist", 10, "1", "2026-11-02T08:00:00Z")])  # drain YOK
    r = client.post("/quotes/bg-b/accept", headers=KEY_A)
    # eldeki 20, rezerve 10 -> kullanılabilir 10 >= 10
    assert r.status_code == 200, r.text
    assert (stock_of(client)["onHand"], stock_of(client)["reserved"]) == (20, 20)


def test_tekrar_kabul_stok_sonradan_dusse_de_2xx_ve_stoga_dokunmaz(client):
    """Kural: kabul tekrar çağrılabilir; ikinci çağrı 2xx döner ve stoğu ikinci kez etkilemez
    (sonradan çıkış olup kullanılabilir eksiye düşse bile)."""
    movements.ingest(SIRKET_A, [receipt("tk-r", "ist", 10, "1", "2026-11-01T08:00:00Z")])
    drain()
    post_quote(client, "tk", [("CVT-100", 10, "ADET")])
    assert client.post("/quotes/tk/accept", headers=KEY_A).status_code == 200
    movements.ingest(SIRKET_A, [issue("tk-i", "ist", 10, "2026-11-02T08:00:00Z")])
    drain()
    r = client.post("/quotes/tk/accept", headers=KEY_A)
    assert r.status_code == 200 and r.json()["status"] == "Accepted"
    # eldeki 10 - 10 = 0, rezerve 10 değişmez
    assert (stock_of(client)["onHand"], stock_of(client)["reserved"]) == (0, 10)


def test_iptal_stok_degistikten_sonra_rezervi_tam_birakir_ve_tekrar_2xx(client):
    """Kural: iptal ayrılan stoğu serbest bırakır; tekrar çağrı 2xx ve stoğa ikinci kez dokunmaz.
    İptal edilmiş teklif kabul edilemez (409)."""
    movements.ingest(SIRKET_A, [receipt("ip-r", "ist", 30, "1", "2026-11-01T08:00:00Z")])
    drain()
    post_quote(client, "ip-a", [("CVT-100", 10, "ADET")])
    post_quote(client, "ip-b", [("CVT-100", 5, "ADET")])
    client.post("/quotes/ip-a/accept", headers=KEY_A)
    client.post("/quotes/ip-b/accept", headers=KEY_A)
    movements.ingest(SIRKET_A, [receipt("ip-r2", "ist", 5, "1", "2026-11-02T08:00:00Z")])
    drain()
    assert client.post("/quotes/ip-a/cancel", headers=KEY_A).status_code == 200
    assert client.post("/quotes/ip-a/cancel", headers=KEY_A).status_code == 200
    # eldeki 35, rezerve 15 - 10 = 5 (ikinci iptal tekrar düşmez), kullanılabilir 30
    s = stock_of(client)
    assert (s["onHand"], s["reserved"], s["available"]) == (35, 5, 30)
    assert client.post("/quotes/ip-a/accept", headers=KEY_A).status_code == 409
    assert stock_of(client)["reserved"] == 5


def test_ayni_sku_iki_satir_kabulde_toplam_ayrilir_hepsi_ya_hic(client):
    """Kural: kabul bütün satırlar için stok ayırır; bir satır yetmezse hiçbir şey ayrılmaz.
    Aynı ürün iki satırda (ADET + KOLI): ihtiyaç toplamdır (3 + 1 x 12 = 15)."""
    movements.ingest(SIRKET_A, [receipt("as-r", "ist", 15, "1", "2026-11-01T08:00:00Z"),
                                receipt("as-k", "ist", 100, "1", "2026-11-01T08:00:00Z",
                                        sku="KLM-025")])
    drain()
    got = post_quote(client, "as-1", [("CVT-100", 3, "ADET"), ("KLM-025", 10, "ADET"),
                                      ("CVT-100", 1, "KOLI")]).json()
    assert got["requiresApproval"] is False
    post_quote(client, "as-0", [("CVT-100", 1, "ADET")])
    assert client.post("/quotes/as-0/accept", headers=KEY_A).status_code == 200
    # CVT kullanılabilir 15 - 1 = 14 < 15 -> 409 ; KLM yetiyordu ama o da ayrılmamalı
    assert client.post("/quotes/as-1/accept", headers=KEY_A).status_code == 409
    assert stock_of(client, sku="CVT-100")["reserved"] == 1
    assert stock_of(client, sku="KLM-025")["reserved"] == 0
    client.post("/quotes/as-0/cancel", headers=KEY_A)
    assert client.post("/quotes/as-1/accept", headers=KEY_A).status_code == 200
    assert (stock_of(client)["reserved"], stock_of(client, sku="KLM-025")["reserved"]) == (15, 10)


# ================================================== EŞZAMANLILIK (yarış zorlanarak)

def test_kabul_eszamanli_yeniden_hesabin_commitini_bekleyip_yeni_eldekini_gorur(db):
    """Kural: stok yeterliyken kabul reddedilmez (gereksiz 409 yok). Yeniden hesap stok satırını
    kilitli tutup eldeki miktarı artırırken kabul gelir: kilidi bekleyip YENİ değeri görmeli."""
    movements.ingest(SIRKET_A, [receipt("ey-r", "ist", 10, "1", "2026-11-01T08:00:00Z")])
    drain()
    quotes.create_quote(SIRKET_A, "ey-a", "mus-2", "ist", [line("CVT-100", 10)])
    quotes.create_quote(SIRKET_A, "ey-b", "mus-2", "ist", [line("CVT-100", 10)])
    quotes.accept(SIRKET_A, "ey-a")
    # Yeniden hesabın yazma anını taklit eden bağlantı: on_hand 10 -> 20, henüz commit yok.
    holder = db.connect()
    tx = holder.begin()
    holder.execute(text("UPDATE stock_levels SET on_hand = 20 WHERE company_id='sirket-a' "
                        "AND warehouse_id='ist' AND sku='CVT-100'"))
    out: dict = {}
    t = run_thread(lambda: quotes.accept(SIRKET_A, "ey-b"), out, "b")
    wait_lock_waiters(db, 1)
    tx.commit()
    holder.close()
    t.join(15)
    assert not t.is_alive()
    # commit sonrası eldeki 20, rezerve 10 -> kullanılabilir 10 >= 10 -> kabul
    assert not isinstance(out["b"], Exception), repr(out["b"])
    assert out["b"]["status"] == "Accepted"


def test_kabul_ve_yeniden_hesap_capraz_kilitlenmez_rezerv_korunur(db):
    """Eşzamanlılık: kabul (CVT, KLM) stok satırlarını sku sırasıyla kilitler; aynı anda CVT'ye
    yeni hareket gelir ve yeniden hesap CVT satırını yazmak ister. Kabul CVT'yi tutup KLM'yi
    beklerken yeniden hesap CVT'yi bekler -> kilitlenme olmamalı; sonunda rezerv korunur,
    eldeki yeni hareketi içerir."""
    movements.ingest(SIRKET_A, [receipt("ck-c", "ist", 50, "1", "2026-11-01T08:00:00Z"),
                                receipt("ck-k", "ist", 50, "1", "2026-11-01T08:00:00Z", sku="KLM-025")])
    drain()
    quotes.create_quote(SIRKET_A, "ck", "mus-2", "ist", [line("KLM-025", 5), line("CVT-100", 5)])
    holder, tx = hold_row_lock(db, sku="KLM-025")
    out: dict = {}
    t_acc = run_thread(lambda: quotes.accept(SIRKET_A, "ck"), out, "accept")
    wait_lock_waiters(db, 1)          # kabul: CVT kilitli, KLM'yi bekliyor
    movements.ingest(SIRKET_A, [receipt("ck-c2", "ist", 7, "1", "2026-11-02T08:00:00Z")])
    t_rec = run_thread(recalc.process_next, out, "recalc")
    wait_lock_waiters(db, 2)          # yeniden hesap: CVT satırını bekliyor
    tx.commit()
    holder.close()
    t_acc.join(15)
    t_rec.join(15)
    assert not t_acc.is_alive() and not t_rec.is_alive()
    assert not isinstance(out["accept"], Exception), repr(out["accept"])
    assert not isinstance(out["recalc"], Exception), repr(out["recalc"])
    drain()
    cvt = stock.get_stock(SIRKET_A, "ist", "CVT-100")
    # eldeki 50 + 7 = 57, rezerve 5 korunur (yeniden hesap reserved'ı ezmez), kullanılabilir 52
    assert (cvt["onHand"], cvt["reserved"], cvt["available"]) == (57, 5, 52)


def test_kabul_ve_iptal_zorlanmis_sirada_tutarli_biter(db):
    """Kural: iptal rezervi bırakır; eşzamanlı kabul+iptal sonrası durum ve rezerv tutarlı.
    Sıra zorlanır: kabul teklif satırını kilitleyip stok satırını bekler, iptal teklif satırını
    bekler. Kilit bırakılınca önce kabul, sonra iptal -> Cancelled ve rezerve 0."""
    movements.ingest(SIRKET_A, [receipt("ki-r", "ist", 10, "1", "2026-11-01T08:00:00Z")])
    drain()
    quotes.create_quote(SIRKET_A, "ki", "mus-2", "ist", [line("CVT-100", 10)])
    holder, tx = hold_row_lock(db)
    out: dict = {}
    t1 = run_thread(lambda: quotes.accept(SIRKET_A, "ki"), out, "accept")
    wait_lock_waiters(db, 1)
    t2 = run_thread(lambda: quotes.cancel(SIRKET_A, "ki"), out, "cancel")
    wait_lock_waiters(db, 2)
    tx.commit()
    holder.close()
    t1.join(15)
    t2.join(15)
    assert out["accept"]["status"] == "Accepted", repr(out["accept"])
    assert out["cancel"]["status"] == "Cancelled", repr(out["cancel"])
    assert stock.get_stock(SIRKET_A, "ist", "CVT-100")["reserved"] == 0


def test_esz_kabuller_kit_stokta_iki_depo_birbirini_etkilemez(db):
    """Kural: kullanılabilir stok depo bazındadır; ist'teki kabul yarışı ank'ın stoğunu etkilemez,
    500 ve aşırı rezervasyon yok. ist 30, ank 30; her depoda 4 x 10'luk teklif aynı anda."""
    movements.ingest(SIRKET_A, [receipt("kd-i", "ist", 30, "1", "2026-11-01T08:00:00Z"),
                                receipt("kd-a", "ank", 30, "1", "2026-11-01T08:00:00Z")])
    drain()
    for wh in ("ist", "ank"):
        for i in range(4):
            quotes.create_quote(SIRKET_A, f"kd-{wh}-{i}", "mus-2", wh, [line("CVT-100", 10)])
    barrier = threading.Barrier(8)
    results: dict = {}

    def go(qid):
        barrier.wait()
        try:
            quotes.accept(SIRKET_A, qid)
            results[qid] = "ok"
        except Conflict:
            results[qid] = "409"
        except Exception as exc:  # noqa: BLE001
            results[qid] = repr(exc)

    threads = [threading.Thread(target=go, args=(f"kd-{wh}-{i}",))
               for wh in ("ist", "ank") for i in range(4)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    for wh in ("ist", "ank"):
        outs = sorted(results[f"kd-{wh}-{i}"] for i in range(4))
        assert outs == ["409", "ok", "ok", "ok"], (wh, results)   # 30 / 10 = 3 başarılı
        assert stock.get_stock(SIRKET_A, wh, "CVT-100")["reserved"] == 30


def test_ayni_quote_id_iki_sirket_ayni_anda_bagimsiz(db):
    """Kural: aynı quoteId tekrar koruması şirket içindir; A ve B aynı numarayla aynı anda
    teklif açar -> iki ayrı teklif, hata yok."""
    movements.ingest(SIRKET_A, [receipt("qa", "ist", 10, "1", "2026-11-01T08:00:00Z")])
    movements.ingest(SIRKET_B, [receipt("qb", "izm", 10, "1", "2026-11-01T08:00:00Z")])
    drain()
    barrier = threading.Barrier(2)
    out: dict = {}

    def go(company, cust, wh):
        barrier.wait()
        return quotes.create_quote(company, "ortak", cust, wh, [line("CVT-100", 1)])

    ta = run_thread(lambda: go(SIRKET_A, "mus-2", "ist"), out, "a")
    tb = run_thread(lambda: go(SIRKET_B, "mus-b1", "izm"), out, "b")
    ta.join(15)
    tb.join(15)
    assert out["a"].created and out["b"].created
    # A: 1 x 5.19 = 5.19 ; B: 1 x 6.40 x 0.97 = 6.208 -> 6.21
    assert (out["a"].quote["lines"][0]["net"], out["b"].quote["lines"][0]["net"]) == \
        (Decimal("5.19"), Decimal("6.21"))


# =============================================================== HTTP: 422/404 vs 500

@pytest.mark.parametrize("field", ["quoteId", "customerId", "warehouseId", "sku"])
def test_tek_basina_vekil_karakter_500_degil_4xx(client, field):
    """Sağlamlık: JSON'da geçerli kaçış olan ama UTF-8'e kodlanamayan tek başına vekil karakter
    (\\ud800) 500 üretmemeli; bozuk girdi 4xx ile reddedilir ve teklif oluşmaz."""
    raw = {"quoteId": "vekil", "customerId": "mus-2", "warehouseId": "ist",
           "lines": [{"sku": "CVT-100", "quantity": 1, "unit": "ADET"}]}
    if field == "sku":
        raw["lines"][0]["sku"] = "CVT" + VEKIL
    else:
        raw[field] = "x" + VEKIL
    payload = json.dumps(raw)                 # ensure_ascii -> "\\ud800" kaçışı olarak gider
    assert "\\ud800" in payload
    r = client.post("/quotes", content=payload,
                    headers={**KEY_A, "Content-Type": "application/json"})
    assert 400 <= r.status_code < 500, (r.status_code, r.text[:200])


@pytest.mark.parametrize("path", [
    "%00", "%FF", "%ED%A0%80", "x" * 5000, "%20", "a%2Fb", "..%2F..", "%E2%80%AE",
])
def test_garip_yol_parametresi_404_500_degil(client, path):
    """Kural: bilinmeyen/başka şirketin teklifi 404. Yol parametresindeki NUL, bozuk UTF-8,
    çok uzun ya da kodlanmış '/' 500 üretmemeli."""
    for method, url in (("GET", f"/quotes/{path}"), ("POST", f"/quotes/{path}/accept"),
                        ("POST", f"/quotes/{path}/cancel")):
        r = client.request(method, url, headers=KEY_A)
        assert r.status_code in (404, 405), (method, url[:40], r.status_code, r.text[:200])


def test_quote_id_icinde_egik_cizgi_olusturulup_okunamaz(client):
    """Kural: POST /quotes ile oluşan teklif GET /quotes/{quoteId} ile aynı yapıyla döner;
    kabul/iptal de bu adresle yapılır. quoteId '/' içeriyorsa ya oluşturma reddedilmeli (422)
    ya da kodlanmış adresle (%2F) teklife ulaşılabilmeli. İkisi de değilse teklif yetim kalır."""
    r = post_quote(client, "TKL/2026/001", [("CVT-100", 1, "ADET")])
    if r.status_code == 422:
        return
    assert r.status_code == 201, r.text
    got = client.get("/quotes/TKL%2F2026%2F001", headers=KEY_A)
    assert got.status_code == 200, (got.status_code, got.text[:200])


def test_unicode_quote_id_kodlanmis_adresle_okunur(client):
    """Türkçe karakterli ve boşluklu quoteId: kodlanmış adresle okunur, kabul edilir."""
    movements.ingest(SIRKET_A, [receipt("u-r", "ist", 5, "1", "2026-11-01T08:00:00Z")])
    drain()
    assert post_quote(client, "teklif ğüşİ 1", [("CVT-100", 1, "ADET")]).status_code == 201
    url = "/quotes/teklif%20%C4%9F%C3%BC%C5%9F%C4%B0%201"
    assert client.get(url, headers=KEY_A).status_code == 200
    assert client.post(url + "/accept", headers=KEY_A).status_code == 200


@pytest.mark.parametrize("name,lines,customer", [
    # 10^12 koli x 12 = 1.2e13 adet x 5.19 -> sınır üstü tutar
    ("koli-dev", [("CVT-100", 10**12, "KOLI")], "mus-2"),
    ("miktar-ust", [("CVT-100", 10**12 + 1, "ADET")], "mus-2"),
    # net 7.5e11 x 2.35 x 0.96 x 0.55 = 930,600,000,000.00 <= sınır, ama KDV %10 ile
    # genel 1,023,660,000,000.00 > 999,999,999,999.99 -> 422
    ("genel-ust", [("KLM-025", 750_000_000_000, "ADET")], "mus-3"),
    # 30 satır x (45e9 x 17.60 = 792e9): her satır sınır altı, toplam 2.376e13 sınır üstü
    ("cok-satir", [("KBL-110", 45_000_000_000, "ADET")] * 30, "mus-2"),
])
def test_cok_buyuk_miktar_ve_tutar_422_500_degil(client, name, lines, customer):
    """Varsayım (pricing.MAX_AMOUNT): veritabanı numeric(14,2) sınırını aşan tutar 500 yerine 422.
    Her satır tek başına sığsa da toplam aşarsa 422; teklif oluşmaz."""
    r = post_quote(client, f"buyuk-{name}", lines, customer=customer)
    assert r.status_code == 422, (r.status_code, r.text[:300])
    assert client.get(f"/quotes/buyuk-{name}", headers=KEY_A).status_code == 404


def test_sinirdaki_en_buyuk_tutar_kabul_edilir(client):
    """Sınır durumu: genel toplam tam sınırın altında kalan teklif 201 ile oluşur (yanlış 422 yok)
    ve tutarlar JSON'da tam basamaklı sayı olarak döner (float'a dönüşüp hassasiyet kaybetmez)."""
    # KBL-110 mus-2, 200+ adet %12: adet başı 20 x 0.88 = 17.60
    # 47_348_484_848 x 17.60 = 833,333,333,324.80 ; KDV %20 = 166,666,666,664.96
    # genel = 999,999,999,989.76 <= 999,999,999,999.99
    r = post_quote(client, "sinir", [("KBL-110", 47_348_484_848, "ADET")])
    assert r.status_code == 201, r.text
    got = json.loads(r.text, parse_float=Decimal)
    assert got["netTotal"] == Decimal("833333333324.80")
    assert got["vatTotal"] == Decimal("166666666664.96")
    assert got["grandTotal"] == Decimal("999999999989.76")


def test_zehirli_stok_degeri_teklif_ve_kabulu_500_ile_dusurmez(client, db):
    """Sağlamlık: hareket doğrulaması kabul ettiği (sınır içi: 10^9 adet, unitCost 10^8) bir giriş,
    stok değeri numeric(18,2)'ye (~10^16) sığmayan 10^17 üretir. Teklif oluşturma ve kabul bekleyen
    işi kendileri hesapladığı için bu ürüne gelen teklif/kabul istekleri 500 ile düşmemeli."""
    movements.ingest(SIRKET_A, [receipt("z-ok", "ist", 10, "1", "2026-11-01T08:00:00Z")])
    drain()
    assert post_quote(client, "zehir-once", [("CVT-100", 1, "ADET")]).status_code == 201
    # 10^9 adet x 10^8 TL = 10^17 > numeric(18,2) üst sınırı (10^16)
    res = movements.ingest(SIRKET_A, [receipt("z-big", "ist", 10**9, "100000000",
                                              "2026-11-02T08:00:00Z")])
    assert res.accepted == 1          # 2xx: hareket kabul edildi (doğrulama sınırları içinde)
    codes = {
        "POST /quotes": post_quote(client, "zehir", [("CVT-100", 1, "ADET")]).status_code,
        "accept": client.post("/quotes/zehir-once/accept", headers=KEY_A).status_code,
    }
    assert all(c < 500 for c in codes.values()), codes


def test_ek_bulgu_hareket_dizisinde_vekil_karakter_digerlerini_dusurmez(client):
    """Ek bulgu (Faz 2 kuralı, teklif testleri sırasında görüldü). Kural: geçersiz hareket
    işlenmez, 'dizideki diğer hareketler işlenir ve yanıt yine 2xx olur'. movementId'de tek
    başına vekil karakter olan bir öğe tüm diziyi 500 ile düşürmemeli."""
    items = [
        {"movementId": "v" + VEKIL, "type": "Receipt", "warehouseId": "ist", "sku": "CVT-100",
         "quantity": 1, "unit": "ADET", "unitCost": 1, "occurredAt": "2026-11-01T08:00:00Z"},
        {"movementId": "v-ok", "type": "Receipt", "warehouseId": "ist", "sku": "KLM-025",
         "quantity": 4, "unit": "ADET", "unitCost": 1, "occurredAt": "2026-11-01T08:00:00Z"},
    ]
    r = client.post("/movements", content=json.dumps(items),
                    headers={**KEY_A, "Content-Type": "application/json"})
    assert 200 <= r.status_code < 300, (r.status_code, r.text[:200])
    drain()
    assert stock_of(client, sku="KLM-025")["onHand"] == 4


@pytest.mark.parametrize("raw", ["", "null", "[]", "{", '"metin"', '{"quoteId": "x"}',
                                 json.dumps(body("x", [("CVT-100", 1, "ADET")] * 501))])
def test_bozuk_govde_422(client, raw):
    """Biçimi bozuk gövde (boş, null, dizi, yarım JSON, eksik alan, 501 satır) 422 alır, 500 değil."""
    r = client.post("/quotes", content=raw, headers={**KEY_A, "Content-Type": "application/json"})
    assert r.status_code == 422, (r.status_code, r.text[:200])


def test_json_decimal_alanlar_sayi_ve_satir_sirasi(client):
    """API sözleşmesi: net/toplamlar JSON'da SAYI (metin değil); POST ve GET aynı yapı;
    status Open; satırlar istek sırasıyla."""
    r = post_quote(client, "json-q", [("KLM-025", 37, "ADET"), ("CVT-100", 3, "KOLI")])
    assert r.status_code == 201
    got = json.loads(r.text, parse_float=Decimal)
    for key in ("netTotal", "vatTotal", "grandTotal"):
        assert isinstance(got[key], (Decimal, int)), (key, got[key])
    for ln in got["lines"]:
        for key in ("net", "listPrice", "vatPercent", "tierDiscountPercent", "customerDiscountPercent"):
            assert isinstance(ln[key], (Decimal, int)), (key, ln[key])
    # KLM 37 x 2.35 = 86.95 ; CVT 36 adet x 5.19 x 0.95 = 177.498 -> 177.50
    assert [(ln["sku"], ln["net"]) for ln in got["lines"]] == \
        [("KLM-025", Decimal("86.95")), ("CVT-100", Decimal("177.50"))]
    assert got["status"] == "Open"
    assert client.get("/quotes/json-q", headers=KEY_A).json() == r.json()


@pytest.mark.parametrize("query", ["limit=0", "limit=501", "limit=abc", "status=open",
                                   "limit=99999999999999999999999", "status=%00"])
def test_teklif_listesi_gecersiz_parametre_422(client, query):
    """Ek uç GET /quotes: geçersiz limit/durum 422, 500 değil."""
    r = client.get(f"/quotes?{query}", headers=KEY_A)
    assert r.status_code == 422, (query, r.status_code, r.text[:200])


def test_baska_sirket_govde_referanslari_ve_adres_404(client):
    """Kural: başka şirketin teklifi 404. Varsayım: gövdede B'nin deposu/alıcısı -> 422.
    B anahtarıyla A'nın teklifi kabul/iptal edilemez; A'nın stoğu etkilenmez."""
    movements.ingest(SIRKET_A, [receipt("sb-r", "ist", 10, "1", "2026-11-01T08:00:00Z")])
    drain()
    post_quote(client, "sb", [("CVT-100", 5, "ADET")])
    assert client.post("/quotes/sb/accept", headers=KEY_B).status_code == 404
    assert client.post("/quotes", json=body("sb-x", [("CVT-100", 1, "ADET")], wh="izm"),
                       headers=KEY_A).status_code == 422
    assert client.post("/quotes", json=body("sb-y", [("CVT-100", 1, "ADET")], customer="mus-b1"),
                       headers=KEY_A).status_code == 422
    # B, A'nın deposunda teklif açamaz
    assert client.post("/quotes", json=body("sb-z", [("CVT-100", 1, "ADET")], customer="mus-b1"),
                       headers=KEY_B).status_code == 422
    assert client.post("/quotes/sb/accept", headers=KEY_A).status_code == 200
    assert client.post("/quotes/sb/cancel", headers=KEY_B).status_code == 404
    assert stock_of(client)["reserved"] == 5
