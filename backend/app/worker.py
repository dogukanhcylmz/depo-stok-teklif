"""Arka plan yeniden hesap işleyicisi (her API kopyasında bir tane).

Neden API sürecinin içinde: ayrı bir worker konteyneri fazladan parça olurdu.
İki API kopyası olduğu için iki işleyici vardır ve birbirinin yedeğidir; aynı
işi iki kez almazlar (kuyrukta FOR UPDATE SKIP LOCKED).

Uyanma: hareket kaydedilince `NOTIFY recalc_jobs` gönderilir; işleyici LISTEN
ile hemen uyanır. NOTIFY kaçarsa (ör. bağlantı koptuysa) her
WORKER_IDLE_POLL_SECONDS'ta bir kuyruğu yine de yoklar; böylece iş asla takılı kalmaz.
"""
from __future__ import annotations

import logging
import threading

import psycopg

from app.config import WORKER_IDLE_POLL_SECONDS
from app.db import psycopg_dsn
from app.repositories.recalc_jobs import CHANNEL
from app.services import recalc

log = logging.getLogger(__name__)


class RecalcWorker:
    """Kuyruğu boşaltan, boşken bildirim bekleyen iş parçacığı."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        # daemon: süreç kapanırken işleyici kapanmayı engellemez. Yarım kalan iş
        # transaction'ı geri alınır ve kuyrukta kalır; veri kaybı olmaz.
        self._thread = threading.Thread(target=self._run, name="recalc-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _run(self) -> None:
        listen_conn: psycopg.Connection | None = None
        while not self._stop.is_set():
            try:
                if listen_conn is None:
                    # LISTEN, kuyruğu boşaltmadan ÖNCE açılır: boşaltma sırasında gelen
                    # bildirimler bağlantıda birikir ve kaçmaz.
                    listen_conn = psycopg.connect(psycopg_dsn(), autocommit=True)
                    listen_conn.execute(f"LISTEN {CHANNEL}")

                # Kuyruk boşalana kadar iş al.
                while not self._stop.is_set() and recalc.process_next() is not None:
                    pass

                # Boşta: bildirim gelene ya da zaman aşımına kadar bekle.
                for _ in listen_conn.notifies(timeout=WORKER_IDLE_POLL_SECONDS, stop_after=1):
                    pass
            except Exception:
                # Hatalı iş process_next içinde kuyruğun sonuna atıldı; DB koptuysa
                # dinleme bağlantısı yeniden kurulur. Kısa bekleyip devam et.
                log.exception("İşleyici hatası; 1 sn sonra tekrar denenecek")
                if listen_conn is not None:
                    listen_conn.close()
                    listen_conn = None
                self._stop.wait(1)
        if listen_conn is not None:
            listen_conn.close()
