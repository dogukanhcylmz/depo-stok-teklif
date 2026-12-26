# Depo, Stok ve Teklif Servisi

Çok depolu şirketler için depo hareketlerinden FIFO stok miktarı ve değeri hesaplayan,
teklif hazırlayan ve kabul edilen teklif için stok ayıran servis.

## Çalıştırma

```bash
docker compose up --build
```

- API: http://localhost:8081 ve http://localhost:8082 (aynı veritabanı, iki kopya)
- Veritabanı boş açılır; şema migration ile kurulur, `baslangic-paketi/seed.json` yüklenir.
- PostgreSQL dışarıya **5433** portundan açılır (`localhost:5433`, db/kullanıcı/şifre: `depo`;
  yalnızca yerel geliştirme içindir). 5432, makinede kurulu yerel bir PostgreSQL ile çakışmasın diye kullanılmadı.

## Örnek kontrol

```bash
python baslangic-paketi/ornek_kontrol.py
```

## Testler

```bash
cd backend
py -3.11 -m venv .venv
.venv/Scripts/python -m pip install -r requirements-dev.txt
.venv/Scripts/python -m pytest
```
