"""Değişiklik bildirimleri (PostgreSQL NOTIFY).

Neden NOTIFY: servis iki kopya çalışır. Bir kopyada stok değişince diğer
kopyaya bağlı ekranların da haber alması gerekir. NOTIFY veritabanı üzerinden
bütün dinleyen kopyalara ulaşır; ayrıca transaction commit edilince teslim
edildiği için geri alınan bir değişiklik için yanlış bildirim gitmez.
"""
import json

import psycopg
from sqlalchemy import Connection, text

STOCK_CHANGED = "stock_changed"
QUOTE_CHANGED = "quote_changed"


def notify(conn: Connection, channel: str, payload: dict) -> None:
    """Commit anında teslim edilecek bildirimi kuyruğa koyar (payload JSON, <8000 bayt)."""
    conn.execute(
        text("SELECT pg_notify(:ch, :payload)"),
        {"ch": channel, "payload": json.dumps(payload, ensure_ascii=False, default=str)},
    )


# ------------------------------------------------------------- dinleme (LISTEN)
# Ekran canlı yayını (SSE) için: her API kopyası TEK bir dinleme bağlantısı açar ve
# gelen bildirimleri kendi bağlı tarayıcılarına dağıtır (services/live.py). Tarayıcı
# başına ayrı bağlantı açılsaydı ekran sayısı arttıkça veritabanı bağlantıları tükenirdi.

LIVE_CHANNELS = (STOCK_CHANGED, QUOTE_CHANGED)


def open_listener(dsn: str, channels: tuple[str, ...] = LIVE_CHANNELS) -> psycopg.Connection:
    """Bildirim dinleyen uzun ömürlü bağlantı açar.

    autocommit: LISTEN transaction içinde kalırsa bildirimler commit'e kadar teslim
    edilmez. Kanal adları sabit listeden gelir (dışarıdan girdi değil), bu yüzden
    SQL'e doğrudan yazılması güvenlidir; LISTEN parametre bağlamayı desteklemez.
    """
    conn = psycopg.connect(dsn, autocommit=True)
    for channel in channels:
        if channel not in LIVE_CHANNELS:
            raise ValueError(f"bilinmeyen kanal: {channel}")
        conn.execute(f"LISTEN {channel}")
    return conn


def wait_notifications(conn: psycopg.Connection, timeout: float) -> list[tuple[str, dict]]:
    """En fazla `timeout` saniye bekler; gelen bildirimleri (kanal, yük) listesi olarak döner.

    Bozuk JSON yükü atlanır (bildirimleri yalnızca bu servis üretir; savunma amaçlı).
    Bağlantı koptuysa psycopg hatası yükselir; çağıran yeniden bağlanır.
    """
    received: list[tuple[str, dict]] = []
    for note in conn.notifies(timeout=timeout):
        try:
            received.append((note.channel, json.loads(note.payload)))
        except ValueError:
            continue
        if len(received) >= 500:   # tek turda sınırsız birikmesin; kalanı sonraki turda
            break
    return received
