<!-- "Değişiklik Talebi - Karantina.docx" belgesinden betikle birebir çıkarılmıştır (27.12 09:00'da iletildi). Kaynak: Word belgesi. -->

# Değişiklik Talebi: Karantina

Bazı ürünler rafta durduğu hâlde kalite kontrolü bitene kadar kullanılamaz. Servise karantina kuralını, mevcut davranışı bozmadan ekleyin. Teslim saati değişmedi: bugün 18:00.

## Yeni hareketler

| Tür | Anlamı |
|---|---|
| Hold | warehouseId deposundaki ürünün belirtilen miktarını karantinaya alır |
| Release | Belirtilen miktarı karantinadan çıkarır |

```json
[
  {
    "movementId": "orn-CVT-100-900",
    "type": "Hold",
    "warehouseId": "ank",
    "sku": "CVT-100",
    "quantity": 1,
    "unit": "KOLI",
    "occurredAt": "2026-11-05T08:00:00Z"
  }
]
```

## Kurallar

- Diğer hareketlerin kuralları aynen geçerlidir: tekrar gelebilir, sırası bozulabilir, gecikebilir; KOLI adede çevrilir ve movementCount sayısına girer.
- Karantinadaki ürün eldeki stokta ve stok değerinde kalır.
- Kullanılabilir stok = eldeki − rezerve − karantina. Sonuç eksiye düşerse 0 gösterilir.
- Release, o anda karantinada olandan fazlaysa karantina miktarı 0 olur.
- Issue, Transfer ve Count karantina miktarını değiştirmez.
- Kabul, yeni kullanılabilir stoğa göre yapılır. Yetmiyorsa 409 döner.
- Daha önce kabul edilmiş teklifler ve rezervasyonları bozulmaz.
- Teklif tutarı, maliyeti ve requiresApproval hesabı değişmez.

## Yanıt ve ekran

GET /stock/{warehouseId}/{sku} yanıtına quarantined alanı eklenir. Stok ekranı karantina miktarını da gösterir.

```json
{
  "warehouseId": "ank",
  "sku": "CVT-100",
  "onHand": 44,
  "reserved": 0,
  "quarantined": 12,
  "available": 32,
  "stockValue": 123.31,
  "movementCount": 6
}
```

## Örnek

Depoda 100 adet var, 20 adet rezerve. 30 adet karantinaya alınırsa kullanılabilir stok 50 olur. 60 adetlik teklifin kabulü 409 döner, 50 adetlik teklif kabul edilir.

## Teslim

- Bu değişikliği ayrı commit’lerle yapın.
- Yeni kuralı ve eski davranışın bozulmadığını gösteren testleri ekleyin. Başlangıç paketindeki örnekler aynı sonucu vermeye devam etmeli.
- KARARLAR.md dosyasına kısa bir bölüm ekleyin: hangi yerleri değiştirdiniz, tasarımınızın neresi işinizi kolaylaştırdı ya da zorlaştırdı?
