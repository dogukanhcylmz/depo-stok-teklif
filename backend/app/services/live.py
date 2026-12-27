"""Canlı yayın merkezi: veritabanı bildirimlerini bağlı ekranlara dağıtır (SSE).

Görev kuralı: "Değişiklikler sayfa yenilenmeden görünür" ve "Bağlantı kopup
geldiğinde ekran güncel duruma döner".

Akış:
    stok/teklif değişikliği commit edilir -> NOTIFY stock_changed / quote_changed
    -> her API kopyasındaki LiveHub (tek LISTEN bağlantısı) bildirimi alır
    -> o şirkete abone olan tarayıcıların kuyruğuna koyar -> api/events.py SSE ile gönderir.

Neden her kopyada ayrı merkez: değişiklik hangi kopyada olursa olsun NOTIFY ikisine
de ulaşır; tarayıcı hangi kopyaya bağlıysa oradan haber alır. Kopyalar arasında
bellek paylaşımı yoktur (iki kopya kuralı); merkezin tuttuğu tek şey o kopyaya bağlı
açık bağlantıların listesidir, iş verisi değil.

Kaybolan bildirim: NOTIFY yalnızca o an dinleyene ulaşır. Dinleme bağlantısı kopup
yeniden kurulursa aradaki bildirimler kaybolmuş olabilir; merkez bu durumda bütün
abonelere `resync` gönderir, ekran güncel durumu baştan okur. Aynı şekilde yavaş bir
tarayıcının kuyruğu dolarsa ona da `resync` gider (bellek sınırsız büyümez).
Bildirim yalnızca "neyin değiştiğini" söyler; ekran güncel değeri API'den okur.
Böylece bildirim sırası/kaybı veri tutarlılığını etkilemez.
"""
from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass, field
from typing import Any, Callable

from app.db import psycopg_dsn
from app.repositories import events

log = logging.getLogger(__name__)

QUEUE_LIMIT = 1000          # abone başına bekleyen olay sınırı; aşılırsa resync
LISTEN_POLL_SECONDS = 1.0   # durdurma isteğini fark etme süresi

# Ekrana giden olay adları (SSE `event:` alanı).
STOCK = "stock"
QUOTE = "quote"
RESYNC = "resync"
_CHANNEL_TO_EVENT = {events.STOCK_CHANGED: STOCK, events.QUOTE_CHANGED: QUOTE}


@dataclass(frozen=True)
class LiveEvent:
    """Ekrana gidecek tek olay: ad + şirket bilgisi çıkarılmış yük."""

    name: str
    data: dict[str, Any]


@dataclass(eq=False)
class Subscription:
    """Bir tarayıcı bağlantısı. Kuyruk, bağlantının kendi asyncio döngüsüne aittir."""

    company_id: str
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(QUEUE_LIMIT))
    lagged: bool = False      # kuyruk taştı; bir kez resync gönderilecek

    def offer(self, event: LiveEvent) -> None:
        """Olayı kuyruğa koyar (yalnızca abonenin kendi döngüsünde çağrılır)."""
        if self.lagged:
            return
        try:
            self.queue.put_nowait(event)
        except asyncio.QueueFull:
            # Yavaş tarayıcı: biriken olayları at, yerine tek bir resync koy.
            self.lagged = True
            while not self.queue.empty():
                self.queue.get_nowait()
            self.queue.put_nowait(LiveEvent(RESYNC, {"reason": "lagged"}))

    async def next_event(self, timeout: float) -> LiveEvent | None:
        """Sıradaki olay; `timeout` içinde olay yoksa None (kalp atışı göndermek için)."""
        try:
            event = await asyncio.wait_for(self.queue.get(), timeout)
        except asyncio.TimeoutError:
            return None
        if event.name == RESYNC:
            self.lagged = False
        return event


class LiveHub:
    """Tek LISTEN bağlantısını yöneten ve olayları abonelere dağıtan iş parçacığı."""

    def __init__(self, open_listener: Callable[[], Any] | None = None,
                 wait: Callable[[Any, float], list[tuple[str, dict]]] | None = None) -> None:
        # Testte sahte dinleyici verilebilir; varsayılan gerçek veritabanı bağlantısıdır.
        self._open = open_listener or (lambda: events.open_listener(psycopg_dsn()))
        self._wait = wait or events.wait_notifications
        self._subs: set[Subscription] = set()
        self._lock = threading.Lock()   # abone kümesi iki iş parçacığından erişilir
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.connected = threading.Event()

    # ------------------------------------------------------------ abonelik
    def subscribe(self, company_id: str) -> Subscription:
        """Çalışan asyncio döngüsünden çağrılır (SSE ucu)."""
        sub = Subscription(company_id, asyncio.get_running_loop())
        with self._lock:
            self._subs.add(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        with self._lock:
            self._subs.discard(sub)

    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subs)

    # ------------------------------------------------------------ dağıtım
    def dispatch(self, channel: str, payload: dict) -> None:
        """Bir bildirimi yalnızca kendi şirketinin abonelerine iletir.

        Kural: bir şirket başka şirketin stoğunu ve tekliflerini göremez -> olay
        companyId'ye göre süzülür; yükten companyId çıkarılır (ekranın ihtiyacı yok).
        """
        name = _CHANNEL_TO_EVENT.get(channel)
        company_id = payload.get("companyId")
        if name is None or not company_id:
            return
        event = LiveEvent(name, {k: v for k, v in payload.items() if k != "companyId"})
        for sub in self._snapshot():
            if sub.company_id == company_id:
                self._deliver(sub, event)

    def broadcast_resync(self, reason: str) -> None:
        """Bildirim kaybı olmuş olabilir: bütün ekranlar güncel durumu baştan okusun."""
        event = LiveEvent(RESYNC, {"reason": reason})
        for sub in self._snapshot():
            self._deliver(sub, event)

    def _snapshot(self) -> list[Subscription]:
        with self._lock:
            return list(self._subs)

    @staticmethod
    def _deliver(sub: Subscription, event: LiveEvent) -> None:
        # asyncio.Queue iş parçacığı güvenli değil: koyma işi abonenin döngüsüne devredilir.
        try:
            sub.loop.call_soon_threadsafe(sub.offer, event)
        except RuntimeError:
            pass  # döngü kapanmış (bağlantı bitiyor); abonelik birazdan silinir

    # ------------------------------------------------------------ yaşam döngüsü
    def start(self) -> None:
        # daemon: süreç kapanırken beklemez; dinleme bağlantısı yalnızca okuma yapar.
        self._thread = threading.Thread(target=self._run, name="live-hub", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _run(self) -> None:
        conn = None
        first = True
        while not self._stop.is_set():
            try:
                if conn is None:
                    conn = self._open()
                    self.connected.set()
                    if not first:
                        # Kopukluk sırasında gelen bildirimler kayboldu.
                        self.broadcast_resync("listener-reconnected")
                    first = False
                for channel, payload in self._wait(conn, LISTEN_POLL_SECONDS):
                    self.dispatch(channel, payload)
            except Exception:
                log.exception("Canlı yayın dinleyicisi koptu; 1 sn sonra yeniden bağlanacak")
                self.connected.clear()
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:  # noqa: BLE001 - zaten kopuk bağlantı
                        pass
                    conn = None
                self._stop.wait(1)
        if conn is not None:
            conn.close()


# Uygulama başına tek merkez (main.py lifespan başlatır/durdurur).
hub = LiveHub()
