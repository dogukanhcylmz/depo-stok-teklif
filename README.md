# Depo, Stok ve Teklif Servisi

Çok depolu şirketler için depo hareketlerinden FIFO stok miktarı ve değeri hesaplayan,
teklif hazırlayan ve kabul edilen teklif için stok ayıran servis.

## Çalıştırma

```bash
docker compose up -d --build
```

- **Ekran:** http://localhost:8080. Giriş için şirketin API anahtarı gerekir; örnek veride `test-anahtar-sirket-a`.
- API: http://localhost:8081 ve http://localhost:8082 (aynı veritabanı, iki kopya). Ekran `/api` üzerinden
  nginx'e gider, nginx istekleri iki kopyaya dağıtır.
- Canlı güncelleme: `GET /events` (SSE). Her kopya veritabanını tek bir LISTEN bağlantısıyla dinler ve
  olayları kendisine bağlı ekranlara iletir.
- Veritabanı boş açılır; şema migration ile kurulur, `baslangic-paketi/seed.json` yüklenir.
- PostgreSQL dışarıya **5433** portundan açılır (`localhost:5433`, db/kullanıcı/şifre: `depo`;
  yalnızca yerel geliştirme içindir). 5432, makinede kurulu yerel bir PostgreSQL ile çakışmasın diye kullanılmadı.

## Örnek kontrol

```bash
python baslangic-paketi/ornek_kontrol.py
```

## Ekran

Görüntüler örnek veriyle (`ornek_kontrol.py`), İstanbul deposunda bir karantina hareketi ve kabul edilmiş
`orn-tkl-01` teklifiyle alındı. Sunum verisinden ayrı, geçici bir ortamda çekildi.

| Stok durumu (İstanbul Depo: rezerv ve karantina) | Hareket özeti (Hareket sayısına tıklanınca) |
|---|---|
| ![Stok durumu](docs/ekran/2-stok.png) | ![Hareket özeti](docs/ekran/3-hareket-ozeti.png) |
| **Teklif listesi (durum, onay gereği, kabul/iptal)** | **Teklif ayrıntısı (onay gerekçesi)** |
| ![Teklifler](docs/ekran/4-teklifler.png) | ![Teklif ayrıntısı](docs/ekran/5-teklif-detay.png) |
| **Yeni teklif** | **Giriş** |
| ![Yeni teklif](docs/ekran/6-yeni-teklif.png) | ![Giriş](docs/ekran/1-giris.png) |

## Veritabanı şeması

Kısıtlar, indeks gerekçeleri ve EXPLAIN ANALYZE özeti: [docs/SEMA.md](docs/SEMA.md).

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

## Belgeler

- `docs/SEMA.md`: şema diyagramı, kısıtlar, indeksler ve EXPLAIN ANALYZE özeti
- `docs/PERFORMANS.md`: RAM/CPU, gecikme, 1x/10x karşılaştırması (`backend/benchmark/olcum.py`)

## Testler

Backend testleri ayrı bir `depo_test` veritabanı kullanır: önce `docker compose up -d db` ile
veritabanını açın (localhost:5433). Veritabanı kapalıysa veritabanı testleri atlanır.

```bash
cd backend
py -3.11 -m venv .venv
.venv/Scripts/python -m pip install -r requirements-dev.txt
.venv/Scripts/python -m pytest
```

Ekran testleri ve geliştirme sunucusu (Node 22+):

```bash
cd frontend
npm ci
npm test          # birim testleri (vitest)
npm run dev       # http://localhost:5173, /api -> localhost:8081
```
