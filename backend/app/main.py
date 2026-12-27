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
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import catalog, errors, events, movements, quotes, stock
from app.api.json import DecimalJSONResponse
from app.config import LIVE_ENABLED, WORKER_ENABLED
from app.services.live import hub
from app.worker import RecalcWorker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Uygulama açılırken arka plan işleyicisini ve canlı yayın dinleyicisini başlatır,
    kapanırken durdurur.

    Testlerde WORKER_ENABLED=0 ile kapatılır; testler işi senkron işler.
    """
    worker = RecalcWorker() if WORKER_ENABLED else None
    if worker:
        worker.start()
    if LIVE_ENABLED:
        hub.start()
    try:
        yield
    finally:
        if LIVE_ENABLED:
            hub.stop()
        if worker:
            worker.stop()


# Varsayılan yanıt sınıfı: Decimal alanlar JSON'da sayı olarak yazılır.
app = FastAPI(
    title="Depo, Stok ve Teklif Servisi",
    default_response_class=DecimalJSONResponse,
    lifespan=lifespan,
)

# Servis hatası -> HTTP kodu (NotFound 404, Conflict 409, Invalid 422).
errors.register(app)

app.include_router(catalog.router)    # /me, /warehouses, /products, /customers
app.include_router(movements.router)  # POST /movements
app.include_router(stock.router)      # GET /stock/...
app.include_router(quotes.router)     # /quotes, accept, cancel
app.include_router(events.router)     # GET /events (SSE canlı yayın)


@app.get("/health")
def health() -> dict:
    """Konteyner sağlık kontrolü; veritabanına dokunmaz, kimlik istemez."""
    return {"status": "ok"}
