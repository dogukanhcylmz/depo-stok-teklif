#!/usr/bin/env python3
"""Örnek veriyi servise gönderir, sonucu beklenen değerlerle karşılaştırır.

Kullanım:
    python ornek_kontrol.py
    python ornek_kontrol.py http://localhost:8081 http://localhost:8082

Boş veritabanıyla açılmış servis bekler. Ek paket gerekmez (Python 3.8+).
"""
import json
import random
import sys
import time
import urllib.error
import urllib.request
from decimal import Decimal
from pathlib import Path

KLASOR = Path(__file__).resolve().parent
ADRESLER = [a.rstrip("/") for a in sys.argv[1:]] or [
    "http://localhost:8081",
    "http://localhost:8082",
]
BEKLEME_SANIYE = 20
hatalar = 0


def oku(yol):
    with open(KLASOR / yol, encoding="utf-8") as dosya:
        return json.load(dosya, parse_float=Decimal)


def istek(yontem, yol, anahtar, govde=None):
    veri = None if govde is None else json.dumps(govde, default=float).encode("utf-8")
    talep = urllib.request.Request(random.choice(ADRESLER) + yol, data=veri, method=yontem)
    talep.add_header("X-Api-Key", anahtar)
    if veri is not None:
        talep.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(talep, timeout=15) as yanit:
            kod, metin = yanit.status, yanit.read().decode("utf-8")
    except urllib.error.HTTPError as hata:
        kod, metin = hata.code, hata.read().decode("utf-8", "replace")
    except OSError as hata:
        sys.exit(f"Servise ulaşılamadı ({talep.full_url}): {hata}")
    try:
        return kod, json.loads(metin, parse_float=Decimal) if metin else None
    except ValueError:
        return kod, metin


def farklar(beklenen, gelen, yol=""):
    """Beklenen alanları karşılaştırır; yanıttaki ek alanlar sorun değildir."""
    if isinstance(beklenen, dict):
        if not isinstance(gelen, dict):
            return [f"{yol or 'yanıt'}: nesne bekleniyordu, gelen {gelen!r}"]
        sonuc = []
        for ad, deger in beklenen.items():
            tam_ad = f"{yol}.{ad}" if yol else ad
            if ad not in gelen:
                sonuc.append(f"{tam_ad}: alan yok")
            else:
                sonuc += farklar(deger, gelen[ad], tam_ad)
        return sonuc
    if isinstance(beklenen, list):
        if not isinstance(gelen, list) or len(gelen) != len(beklenen):
            return [f"{yol}: {len(beklenen)} satır bekleniyordu, gelen {gelen!r}"]
        return [f for i, b in enumerate(beklenen) for f in farklar(b, gelen[i], f"{yol}[{i}]")]
    sayi = (int, Decimal)
    if isinstance(beklenen, bool) or isinstance(gelen, bool):
        ayni = beklenen is gelen
    else:
        ayni = isinstance(beklenen, sayi) == isinstance(gelen, sayi) and beklenen == gelen
    return [] if ayni else [f"{yol}: beklenen {beklenen}, gelen {gelen}"]


def yaz(ad, sorunlar):
    global hatalar
    print(("TAMAM  " if not sorunlar else "HATA   ") + ad)
    for sorun in sorunlar:
        print("         - " + sorun)
    hatalar += bool(sorunlar)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    anahtar = oku("seed.json")["companies"][0]["apiKey"]

    print("1) Hareketler gönderiliyor")
    hareketler = oku("ornek/movements.json")
    for i in range(0, len(hareketler), 4):
        kod, yanit = istek("POST", "/movements", anahtar, hareketler[i:i + 4])
        if not 200 <= kod < 300:
            sys.exit(f"HATA   POST /movements {kod} döndü: {yanit}")
    print(f"TAMAM  {len(hareketler)} kayıt gönderildi (tekrarlar dahil)")

    print("\n2) Stok karşılaştırılıyor")
    son = time.monotonic() + BEKLEME_SANIYE
    for beklenen in oku("ornek/expected-stock.json"):
        yol = f"/stock/{beklenen['warehouseId']}/{beklenen['sku']}"
        while True:
            kod, yanit = istek("GET", yol, anahtar)
            sorunlar = [f"HTTP {kod}"] if kod != 200 else farklar(beklenen, yanit)
            if not sorunlar or time.monotonic() > son:
                break
            time.sleep(0.5)
        yaz(yol, sorunlar)
    if hatalar:
        print("\nStok tutmadığı için teklifler gönderilmedi; teklif oluştuğu anda sabitlenir.")
        print("Düzelttikten sonra veritabanını boşaltıp yeniden deneyin.")
        return 1

    print("\n3) Teklifler karşılaştırılıyor")
    for ornek in oku("ornek/quotes.json"):
        teklif_no = ornek["request"]["quoteId"]
        for ad, yontem, yol, govde in (
            ("POST /quotes", "POST", "/quotes", ornek["request"]),
            ("POST /quotes (tekrar)", "POST", "/quotes", ornek["request"]),
            ("GET /quotes", "GET", f"/quotes/{teklif_no}", None),
        ):
            kod, yanit = istek(yontem, yol, anahtar, govde)
            sorunlar = farklar(ornek["expected"], yanit) if 200 <= kod < 300 else [f"HTTP {kod}: {yanit}"]
            yaz(f"{teklif_no}  {ad}", sorunlar)

    print("\nSonuç: " + ("örneklerin tamamı tuttu." if not hatalar else f"{hatalar} kontrol tutmadı."))
    print("Örnek veri kuralların tamamını kapsamaz; kalanını kendi testlerinizle doğrulayın.")
    return 1 if hatalar else 0


if __name__ == "__main__":
    sys.exit(main())
