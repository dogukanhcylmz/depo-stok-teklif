"""FastAPI uygulamasının giriş noktası.

Katmanlı monolit (bağımlılık yönü yukarıdan aşağı, tersi yasak):
    api/           HTTP: router, istek/yanıt, durum kodları
    services/      kullanım senaryoları, transaction sınırları
    repositories/  SQL
    domain/        saf iş kuralları (FIFO, fiyat, yuvarlama)
Kural tests/test_architecture.py ile korunur.

Aynı uygulama docker compose'da iki kopya olarak (8081 ve 8082) aynı veritabanıyla
çalışır; bu yüzden bellekte paylaşılan durum tutulmaz, tutarlılık veritabanındadır.
"""
from fastapi import FastAPI

from app.api import catalog, errors
from app.api.json import DecimalJSONResponse

# Varsayılan yanıt sınıfı: Decimal alanlar JSON'da sayı olarak yazılır.
app = FastAPI(title="Depo, Stok ve Teklif Servisi", default_response_class=DecimalJSONResponse)

# Servis hatası -> HTTP kodu (NotFound 404, Conflict 409, Invalid 422).
errors.register(app)

# Ana veri uçları: /me, /warehouses, /products, /customers (ekran için).
app.include_router(catalog.router)


@app.get("/health")
def health() -> dict:
    """Konteyner sağlık kontrolü; veritabanına dokunmaz, kimlik istemez."""
    return {"status": "ok"}
