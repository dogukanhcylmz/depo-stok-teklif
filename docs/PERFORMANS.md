# Performans ölçümü

27.12.2026'da tek bilgisayarda ölçüldü. Ölçüm, sunum ortamından ayrı bir compose
projesinde (`depo-perf`) yapıldı: portlar 18081, 18082 ve 18080, veritabanı volume'u ayrı.
Ham sonuçlar `backend/benchmark/sonuc/` klasöründe.

## Ortam ve veri

| | |
|---|---|
| Makine | Intel i7-10750H (6 çekirdek / 12 iş parçacığı), 15,9 GB RAM, Windows 11 |
| Docker | Docker Desktop (WSL2): 12 CPU ve 7,7 GB RAM görünür, kapsayıcılarda sınır yok |
| Servis | 2 API kopyası (uvicorn, tek süreç), PostgreSQL 16, nginx (web) |
| Yük istemcisi | Aynı makinede (httpx, asyncio), aynı anda en fazla 32 açık istek |
| 1x / 10x | Sabit hız: saniyede 10 / 100 istek. İstekler iki kopyaya dönüşümlü gider |
| Veri | Boş veritabanı + seed. Yük sırasında ~14,4 bin hareket API ile girildi. EXPLAIN için SQL ile doldurma yapıldı: toplam 99.401 hareket, 21.670 teklif |

## Sonuçlar

CPU değerlerinde %100 bir çekirdeğe karşılık gelir. RAM değerleri senaryodaki en yüksek değerdir.

| Senaryo | Gerçekleşen hız | p50 | p95 | api1 / api2 CPU ort. | db CPU ort. (en yüksek) | RAM en yüksek (api / db / web) |
|---|---|---|---|---|---|---|
| Boşta (20 sn) | — | — | — | %0,6 / %0,7 | %2,9 | 61 / 44 / 11 MB |
| POST /movements 1x | 10,0 /sn, 0 hata | 55 ms | 72 ms | %12 / %13 | %20 (38) | 62 / 64 / 11 MB |
| POST /movements 10x | **91,7 /sn** (100 istendi), 0 hata | **264 ms** | **725 ms** | %83 / %84 | **%84 (119)** | 67 / 139 / 11 MB |
| GET /stock/ank 1x | 5 /sn | 9 ms | 26 ms | %5 / %6 | %12 | 67 / 103 / 11 MB |
| GET /stock/ank 10x | 50 /sn | 9 ms | 18 ms | %39 / %39 | %42 | 71 / 108 / 11 MB |
| POST /quotes 1x | 5 /sn | 70 ms | 101 ms | (okumayla aynı) | | |
| POST /quotes 10x | 50 /sn, 0 hata | 68 ms | 85 ms | (okumayla aynı) | | |

**Kabulden stoğa yansıma.** Hareket 8081'e gönderildi, stok 8082'den okunarak hareketin
görünmesi beklendi. Ölçüm boştaki bir ürün (B şirketi, CVT-100) üzerinde yapıldı.

| Durum | Örnek | p50 | p95 |
|---|---|---|---|
| Boşta | 15 | 98 ms | 148 ms |
| 1x hareket yükü sırasında | 20 | 90 ms | 102 ms |
| 10x hareket yükü sırasında | 16 | 615 ms | 1.400 ms |

Yük bittikten sonra kuyruğun tamamen boşalması 1x'te 0,27 sn, 10x'te 0,26 sn sürdü.
Yani 40 saniyelik 10x yükte iş birikmedi.

**Geçmiş uzadıkça yeniden hesap.** Ölçüm tek bir ürün üzerinde yapıldı; her basamakta 5 örnek alındı.

| Ürünün geçmişi | Yansıma p50 | Yansıma en yüksek | Replay SQL sorgusu |
|---|---|---|---|
| 100 hareket | 133 ms | 215 ms | 0,18 ms |
| 1.000 hareket | 384 ms | 445 ms | 0,50 ms |
| 10.000 hareket | **3.055 ms** | 3.095 ms | **5,9 ms** |

**Aynı ürüne eşzamanlı kabul.** 20 teklif aynı anda iki kopyaya gönderildi. Her teklif 140 adetti;
kullanılabilir stok 1.402 adetti, yani toplam istek stoğun 2 katıydı.

- 10 teklif kabul edildi (200), 10 teklif reddedildi (409). Başka bir yanıt kodu gelmedi.
- Toplam süre 116 ms; istek başına p50 71 ms, en yüksek 110 ms.
- Rezerv tam olarak 1.400 arttı ve kullanılabilir stokta 2 adet kaldı. **Stok aşılmadı.**

## 1x ile 10x karşılaştırması: ilk zorlanan yer

1. **Hareket kabulü (POST /movements) ilk zorlanan yer.**
   - 10 kat yükte p50 süresi 55 ms'den 264 ms'ye çıktı (4,8 kat), p95 süresi 72 ms'den 725 ms'ye çıktı (10 kat).
   - Saniyede 100 istek istendi, 91,7 istek gerçekleşti; 32 açık istek sınırı doldu.
   - Aynı 10x yükte teklif ve stok okuma yavaşlamadı (teklif p95: 101 → 85 ms).
   - Kopyalar ortalama %83, veritabanı ortalama %84 CPU kullandı; veritabanında anlık en yüksek değer %119'du.
   - Olası neden: her istek kendi transaction'ını commit ediyor ve aynı ürün hesaplanırken kuyruğa ekleme
     (`ON CONFLICT DO UPDATE`) hesabın bitmesini bekliyor. Yükte yalnızca 3 ürün vardı.
     Bu bekleme süresini ayrıca ölçmedim. Bu nedenle bu bir **varsayım**, ölçülmüş sonuç değil.
2. **Uzun geçmişte yeniden hesap süresi geçmişle doğru orantılı artıyor ve süre Python tarafında harcanıyor.**
   - 10 bin hareketli üründe bir hareketin yansıması 3 sn sürdü; bunun 5,9 ms'si SQL sorgusu.
   - Yani sürenin yaklaşık %99,8'i FIFO replay'in uygulama içindeki hesabı (Fraction).
   - Yük 10 katına çıkıp ürün geçmişleri uzadıkça burası ikinci darboğaz olur.
3. **RAM bir sorun değil.**
   - API kopyaları 60–78 MB kullandı. Veritabanı boşta 44 MB, yükte en çok 139 MB kullandı. web 11 MB kullandı.
4. **İlk denemeden ek bulgu.** `sonuc/olcum-ilk-deneme.json` dosyasındaki ilk denemede betik hatası
   yüzünden 10x yükteki bütün teklifler tek kopyaya gitti.
   - O kopya %117 CPU'da saniyede 43 teklif üretebildi ve p95 süresi 1.066 ms oldu.
   - Bu, tek kopyanın teklif kapasitesi için kaba bir üst sınır gösteriyor.
   - Rapordaki tablo, dağıtımı düzeltilmiş ikinci çalıştırmanın sonucudur.

## Sorgu planları (EXPLAIN ANALYZE, BUFFERS; 99.401 hareket, 21.670 teklif)

Tam çıktı `backend/benchmark/sonuc/explain.txt` dosyasında.

| Sorgu | Plan | Süre | İndeks kullanılıyor mu? |
|---|---|---|---|
| Replay (A şirketi, CVT-100: 29.755 satır) | Seq Scan + Sort (quicksort, 3,1 MB) | 23,6 ms | **Hayır.** Ürün tablonun %30'u olduğu için tam tarama daha ucuz; planlayıcının seçimi doğru. `ix_movements_replay` çok ürünlü (seçici) veride kullanılır mı, **ölçülmedi** (seed'de şirket başına en çok 3 ürün var) |
| Depo stok listesi (ank) | Merge Left Join, iki küçük Seq Scan | 0,18 ms | Hayır. `products` 4 satır, `stock_levels` 8 satır olduğu için indeks gerekmiyor. Büyük katalogda **ölçülmedi** |
| Teklif listesi (son 50) | Index Scan `ix_quotes_company_created` + Incremental Sort | 0,82 ms | **Evet.** 21.670 tekliften yalnızca 51 satır okundu. Ek sıralama yalnızca aynı `created_at` değerine sahip satırlar içindir (`quote_id` indekste yok) |

## Çalıştırma

```
docker compose stop          # isteğe bağlı: sunum ortamı açıksa CPU paylaşmasın
cd backend
.venv/Scripts/python benchmark/olcum.py           # ~4,5 dk; sonunda yalnızca depo-perf kapanır
.venv/Scripts/python benchmark/olcum.py --birak   # ölçüm ortamını açık bırakır
```

## Ölçümün sınırları

- İstemci ve sunucu aynı makinede çalıştığı için CPU'yu paylaşıyor. Docker Desktop (WSL2) ek yük getiriyor.
  Sayılar yalnızca bu makine için geçerli ve sunucu kapasitesi olarak okunmamalı.
- Her senaryo yalnızca 30–40 sn sürdü ve her biri bir kez çalıştırıldı. Isınma, uzun süreli yük ve tekrarlar arasındaki fark **ölçülmedi**.
- 10x yük, 32 açık istek sınırına takıldı. Daha yüksek eşzamanlılıkta davranış **ölçülmedi**.
- Hareket yükü yalnızca tek hareketli isteklerle ve 3 ürünle yapıldı. Toplu istek iş hacmi ve çok ürünlü dağılım **ölçülmedi**.
- EXPLAIN verisinin büyük kısmı SQL ile eklendi ve bu satırlar stok hesabına girmedi. Bu veri yalnızca sorgu planı içindir.
- SSE (canlı yayın) bağlantılarının yük altındaki maliyeti, nginx üzerinden geçen istekler ve ekranın kendisi **ölçülmedi**.
  web satırı yalnızca boştaki nginx'i gösteriyor.
- Kilit bekleme süresi (`pg_locks` / `pg_stat_activity`) ayrıca **ölçülmedi**. 1. maddedeki neden bir varsayımdır.
