"""Değişiklik bildirimleri (PostgreSQL NOTIFY).

Neden NOTIFY: servis iki kopya çalışır. Bir kopyada stok değişince diğer
kopyaya bağlı ekranların da haber alması gerekir. NOTIFY veritabanı üzerinden
bütün dinleyen kopyalara ulaşır; ayrıca transaction commit edilince teslim
edildiği için geri alınan bir değişiklik için yanlış bildirim gitmez.
"""
import json

from sqlalchemy import Connection, text

STOCK_CHANGED = "stock_changed"
QUOTE_CHANGED = "quote_changed"


def notify(conn: Connection, channel: str, payload: dict) -> None:
    """Commit anında teslim edilecek bildirimi kuyruğa koyar (payload JSON, <8000 bayt)."""
    conn.execute(
        text("SELECT pg_notify(:ch, :payload)"),
        {"ch": channel, "payload": json.dumps(payload, ensure_ascii=False, default=str)},
    )
