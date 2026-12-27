import os

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql+psycopg://depo:depo@localhost:5433/depo"
)
SEED_PATH = os.environ.get("SEED_PATH", "../baslangic-paketi/seed.json")

# Arka plan işleyicisi: iş yokken kuyruğu ne sıklıkla yoklasın (saniye).
# Yeni hareket geldiğinde NOTIFY ile hemen uyanır; bu yalnızca güvenlik ağı.
WORKER_IDLE_POLL_SECONDS = float(os.environ.get("WORKER_IDLE_POLL_SECONDS", "1.0"))
WORKER_ENABLED = os.environ.get("WORKER_ENABLED", "1") == "1"
# Canlı yayın (SSE) dinleyicisi: her kopyada tek LISTEN bağlantısı (services/live.py).
LIVE_ENABLED = os.environ.get("LIVE_ENABLED", "1") == "1"
