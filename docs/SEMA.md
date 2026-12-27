# Veritabanı şeması

PostgreSQL 16. Şema yalnızca Alembic migration'larıyla kurulur (`backend/migrations/versions/0001`–`0005`).
Her tablo `company_id` taşır ve yabancı anahtarlar `(company_id, ...)` çiftiyle kurulur. Böylece bir şirketin
hareketi, teklifi veya stoğu başka bir şirketin deposuna ya da ürününe veritabanı düzeyinde bağlanamaz.

```mermaid
erDiagram
    companies ||--o{ warehouses : "sahip"
    companies ||--o{ products : "sahip"
    companies ||--o{ customers : "sahip"
    products  ||--o{ price_tiers : "kademe"
    companies ||--o{ movements : ""
    warehouses ||--o{ movements : "warehouse_id / to_warehouse_id"
    products  ||--o{ movements : ""
    companies ||--o{ rejected_movements : ""
    products  ||--o| recalc_jobs : "bekleyen hesap"
    warehouses ||--o{ stock_levels : ""
    products  ||--o{ stock_levels : ""
    stock_levels ||--o{ stock_layers : "FIFO partileri"
    customers ||--o{ quotes : ""
    warehouses ||--o{ quotes : ""
    quotes    ||--|{ quote_lines : "satırlar"
    products  ||--o{ quote_lines : ""

    companies {
        text id PK
        text name
        text api_key_hash UK "anahtarın SHA-256 özeti"
        numeric min_margin_percent
    }
    warehouses {
        text company_id PK,FK
        text id PK
        text name
    }
    products {
        text company_id PK,FK
        text sku PK
        int pack_size "koli içi adet > 0"
        numeric list_price "numeric(14,4)"
        numeric vat_percent
    }
    price_tiers {
        text company_id PK,FK
        text sku PK,FK
        int min_quantity PK
        numeric discount_percent "0-100"
    }
    customers {
        text company_id PK,FK
        text id PK
        numeric discount_percent "0-100"
    }
    movements {
        bigserial id PK
        text company_id FK
        text movement_id UK "(company_id, movement_id)"
        text type "Receipt Issue Transfer Count Hold Release"
        text warehouse_id FK
        text to_warehouse_id FK "yalnızca Transfer"
        text sku FK
        bigint quantity
        text unit "ADET veya KOLI"
        bigint quantity_units "adet karşılığı"
        numeric unit_cost "yalnızca Receipt, ölçeksiz numeric"
        timestamptz occurred_at
        timestamptz received_at
    }
    rejected_movements {
        bigserial id PK
        text company_id FK
        text movement_id
        text reason
        jsonb payload
    }
    recalc_jobs {
        text company_id PK,FK
        text sku PK,FK
        timestamptz requested_at
    }
    stock_levels {
        text company_id PK,FK
        text warehouse_id PK,FK
        text sku PK,FK
        bigint on_hand "hareketlerden türetilir"
        bigint reserved ">= 0, kabul/iptal yazar"
        bigint quarantined ">= 0, Hold/Release'ten türetilir"
        numeric stock_value
        int movement_count
    }
    stock_layers {
        text company_id PK,FK
        text warehouse_id PK,FK
        text sku PK,FK
        int seq PK "küçük = eski parti"
        bigint quantity "> 0"
        numeric unit_cost_num "kesin kesir pay"
        numeric unit_cost_den "kesin kesir payda > 0"
    }
    quotes {
        text company_id PK
        text quote_id PK "tekrar koruması"
        text customer_id FK
        text warehouse_id FK
        text status "Open Accepted Cancelled"
        bool requires_approval
        numeric net_total "numeric(14,2)"
        numeric vat_total
        numeric grand_total "= net + vat"
        timestamptz created_at
    }
    quote_lines {
        text company_id PK,FK
        text quote_id PK,FK
        int line_no PK
        text sku FK
        bigint quantity_units
        numeric list_price
        numeric net
        numeric cost "bilgi amaçlı FIFO maliyeti"
        bool margin_ok
        bool stock_ok
    }
```

## Kuralı veritabanında koruyan kısıtlar

| Kural | Kısıt |
|---|---|
| Aynı movementId yalnızca bir kez işlenir | `uq_movements_company_movement UNIQUE (company_id, movement_id)` ve `INSERT ... ON CONFLICT DO NOTHING` |
| Aynı quoteId ikinci teklif oluşturmaz | `quotes` birincil anahtarı `(company_id, quote_id)` |
| Hareket alanları türüyle tutarlı | `ck_movements_type`, `ck_movements_quantity` (Count ≥ 0, diğerleri > 0), `ck_movements_unit_cost` (yalnızca Receipt'te dolu), `ck_movements_transfer` (hedef depo yalnızca Transfer'de dolu ve kaynaktan farklı) |
| Başka şirketin deposu/ürünü kullanılamaz | Bütün yabancı anahtarlar `(company_id, …)` çiftiyle |
| Rezerv ve karantina eksiye düşemez | `stock_levels.reserved >= 0`, `ck_stock_levels_quarantined` |
| Onay gerektiren teklif kabul edilemez | `ck_quotes_approval_not_accepted` |
| Toplamlar tutarlı | `ck_quotes_totals (grand_total = net_total + vat_total)` |
| Şirket başına (şirket, ürün) için tek bekleyen hesap işi | `recalc_jobs` birincil anahtarı `(company_id, sku)` |

**Para tipleri:**
- Fiyat `numeric(14,4)`, tutarlar `numeric(14,2)`.
- Giriş maliyeti, stok değeri ve teklif maliyeti ölçeksiz `numeric` tutulur (0002–0004). Gelen değer kesilmeden saklanır, yuvarlama yalnızca uygulamadaki tek yuvarlama fonksiyonunda yapılır.
- FIFO partisinin birim maliyeti kesin kesir olarak saklanır (`unit_cost_num / unit_cost_den`).
- Para için hiçbir yerde `float` kullanılmaz.

## İndeksler ve en sık çalışan sorgular

| İndeks | Sorgu | Neden bu indeks |
|---|---|---|
| `ix_movements_replay (company_id, sku, occurred_at, movement_id)` | **Replay**: her yeniden hesapta bir ürünün bütün hareketleri, `occurredAt + movementId` sırasıyla | Filtre (şirket, ürün) ve sıralama aynı indeksten karşılanır. PostgreSQL ayrıca sıralama yapmaz. Geç gelen hareket sırayı değiştirdiği için motor her seferinde baştan okur; bu yüzden en sık ve en ağır sorgu budur |
| `stock_levels` birincil anahtarı `(company_id, warehouse_id, sku)` | **GET /stock/{depo}/{sku}**, teklif kabulünde `FOR UPDATE` | Okuma tek satırdır. Kabulde satırlar sku sırasıyla kilitlenir |
| `ix_quotes_company_created (company_id, created_at DESC)` | Teklif listesi (en yeni 50) | `LIMIT` ile yalnızca ilk satırlar okunur |
| `ix_recalc_jobs_requested_at` | İşleyicinin sıradaki işi alması (`ORDER BY requested_at ... FOR UPDATE SKIP LOCKED`) | Adil sıra. Tablo küçük kalır, çünkü her (şirket, ürün) için en fazla tek iş vardır |

### EXPLAIN ANALYZE özeti

Tam çıktılar:
- `docs/explain-cok-urunlu.txt`: 100 bin hareket, 203 ürün; boş veritabanı ve seed üzerine SQL ile dolduruldu.
- `backend/benchmark/sonuc/explain.txt`: performans ölçümü, 99.401 hareket, 3 ürün.

| Sorgu | Veri | Plan | Süre |
|---|---|---|---|
| Replay | 100 bin hareket, 203 ürün, ürün başına 500 satır | **Index Scan using ix_movements_replay**, Sort düğümü yok, 509 sayfa (buffer) | 0,36 ms |
| Replay | 99 bin hareket, 3 ürün, ürün başına 29.755 satır (tablonun %30'u) | Seq Scan + Sort | 23,6 ms |
| GET /stock/{depo}/{sku} | `stock_levels` 6 satır | Seq Scan (tablo tek sayfa; birincil anahtar indeksi bu boyutta seçilmiyor) | 0,02 ms |
| Teklif listesi | 21.670 teklif | **Index Scan using ix_quotes_company_created** + Incremental Sort, 51 satır okundu | 0,82 ms |

**Yorum:**
- Gerçek kullanımda bir şirketin çok sayıda ürünü olur. Bu durumda replay sorgusu indeksten, sıralamasız okunuyor.
- Tek bir ürün tablonun büyük kısmını oluşturduğunda planlayıcı tam taramayı seçiyor; bu doğru bir seçim.
- 10 bin hareketli bir üründe yeniden hesabın 3 sn sürdüğü ölçüldü. Bunun yalnızca birkaç ms'si SQL; süre uygulamadaki FIFO hesabında harcanıyor (ayrıntı `docs/PERFORMANS.md`).
