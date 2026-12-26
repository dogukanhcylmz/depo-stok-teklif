"""FastAPI uygulamasının giriş noktası.

Uç grupları (router) burada bağlanır. Aynı uygulama docker compose'da iki
kopya olarak (8081 ve 8082) aynı veritabanıyla çalışır; bu yüzden uygulama
bellekte paylaşılan durum tutmaz, tüm tutarlılık veritabanında sağlanır.
"""
from fastapi import FastAPI

from app.api import catalog

app = FastAPI(title="Depo, Stok ve Teklif Servisi")

# Ana veri uçları: /me, /warehouses, /products, /customers (ekran için).
app.include_router(catalog.router)


@app.get("/health")
def health() -> dict:
    """Konteyner sağlık kontrolü; veritabanına dokunmaz, kimlik istemez."""
    return {"status": "ok"}
