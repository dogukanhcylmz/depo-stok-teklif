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
