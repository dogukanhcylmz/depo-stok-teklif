"""Canlı yayın (SSE): olay merkezi ve akış testleri.

Kurallar: "Değişiklikler sayfa yenilenmeden görünür", "Bağlantı kopup geldiğinde
ekran güncel duruma döner", şirket ayrımı (başka şirketin olayı gitmez).
Saf testler sahte dinleyiciyle; son iki test gerçek PostgreSQL LISTEN/NOTIFY ile.
"""
import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient

from app.api.events import event_stream, format_sse
from app.main import app
from app.services import quotes
from app.services.live import QUEUE_LIMIT, RESYNC, LiveEvent, LiveHub
from tests.test_movements_db import SIRKET_A, SIRKET_B
from tests.test_quotes_db import create, stock_with


def run(coro):
    return asyncio.run(coro)


async def drain_loop():
    """call_soon_threadsafe ile planlanan teslimlerin çalışması için döngüye bir tur ver."""
    await asyncio.sleep(0.01)


# ------------------------------------------------------------- dağıtım

def test_dispatch_goes_only_to_same_company_and_strips_company_id():
    """Kural: şirket başka şirketin stok/teklif olayını almaz; yükte companyId yok."""
    hub = LiveHub(open_listener=lambda: None, wait=lambda c, t: [])

    async def scenario():
        a = hub.subscribe("sirket-a")
        b = hub.subscribe("sirket-b")
        hub.dispatch("stock_changed", {"companyId": "sirket-a", "sku": "CVT-100", "warehouses": ["ist"]})
        await drain_loop()
        got_a = await a.next_event(0.1)
        got_b = await b.next_event(0.05)
        return got_a, got_b

    got_a, got_b = run(scenario())
    assert got_a == LiveEvent("stock", {"sku": "CVT-100", "warehouses": ["ist"]})
    assert got_b is None


def test_unknown_channel_or_missing_company_is_ignored():
    """Savunma: tanımsız kanal ya da companyId'siz yük hiçbir aboneye gitmez."""
    hub = LiveHub(open_listener=lambda: None, wait=lambda c, t: [])

    async def scenario():
        a = hub.subscribe("sirket-a")
        hub.dispatch("recalc_jobs", {"companyId": "sirket-a"})
        hub.dispatch("quote_changed", {"quoteId": "q"})
        await drain_loop()
        return await a.next_event(0.05)

    assert run(scenario()) is None


def test_slow_subscriber_gets_single_resync_instead_of_unbounded_queue():
    """Yavaş tarayıcı: kuyruk sınırı aşılınca biriken olaylar atılır, yerine tek resync
    gelir (bellek sınırsız büyümez; ekran güncel durumu baştan okur)."""
    hub = LiveHub(open_listener=lambda: None, wait=lambda c, t: [])

    async def scenario():
        a = hub.subscribe("sirket-a")
        for i in range(QUEUE_LIMIT + 50):
            hub.dispatch("quote_changed", {"companyId": "sirket-a", "quoteId": f"q{i}", "status": "Open"})
        await drain_loop()
        first = await a.next_event(0.1)
        rest = await a.next_event(0.05)
        # resync alındıktan sonra yeni olaylar yeniden akar
        hub.dispatch("quote_changed", {"companyId": "sirket-a", "quoteId": "yeni", "status": "Open"})
        await drain_loop()
        after = await a.next_event(0.1)
        return first, rest, after

    first, rest, after = run(scenario())
    assert first.name == RESYNC and first.data == {"reason": "lagged"}
    assert rest is None
    assert after.data["quoteId"] == "yeni"


def test_listener_reconnect_broadcasts_resync():
    """Kural: bağlantı kopup gelince ekran güncel duruma döner. Dinleme bağlantısı
    koparsa aradaki bildirimler kaybolmuş olabilir -> yeniden bağlanınca bütün abonelere
    resync gider."""
    calls = {"open": 0, "wait": 0}

    class FakeConn:
        def close(self):
            pass

    def fake_open():
        calls["open"] += 1
        return FakeConn()

    def fake_wait(conn, timeout):
        calls["wait"] += 1
        if calls["wait"] == 1:
            raise ConnectionError("db koptu")
        time.sleep(0.02)
        return []

    hub = LiveHub(open_listener=fake_open, wait=fake_wait)

    async def scenario():
        a = hub.subscribe("sirket-a")
        hub.start()
        try:
            return await a.next_event(3.0)
        finally:
            hub.stop()

    event = run(scenario())
    assert event == LiveEvent(RESYNC, {"reason": "listener-reconnected"})
    assert calls["open"] == 2


# ------------------------------------------------------------- SSE akışı

def test_event_stream_sends_ready_then_events_and_heartbeat_then_unsubscribes():
    """Akış: önce retry + ready (ekran buna göre baştan okur), olay yokken kalp atışı,
    olay gelince SSE mesajı; bağlantı kapanınca abonelik silinir."""
    hub = LiveHub(open_listener=lambda: None, wait=lambda c, t: [])
    state = {"closed": False}

    async def is_disconnected():
        return state["closed"]

    async def scenario():
        gen = event_stream(SIRKET_A, hub, is_disconnected, heartbeat=0.05)
        chunks = [await gen.__anext__(), await gen.__anext__()]
        assert hub.subscriber_count() == 1
        chunks.append(await gen.__anext__())                     # olay yok -> ping
        hub.dispatch("quote_changed", {"companyId": "sirket-a", "quoteId": "q-1", "status": "Accepted"})
        chunks.append(await gen.__anext__())
        state["closed"] = True
        with pytest.raises(StopAsyncIteration):
            await gen.__anext__()
        return chunks

    chunks = run(scenario())
    assert chunks[0] == "retry: 3000\n\n"
    assert chunks[1] == 'event: ready\ndata: {"companyId":"sirket-a"}\n\n'
    assert chunks[2] == ": ping\n\n"
    assert chunks[3] == 'event: quote\ndata: {"quoteId":"q-1","status":"Accepted"}\n\n'
    assert hub.subscriber_count() == 0


def test_format_sse_is_single_line_json_with_unicode():
    """Veri satırı tek satır JSON; Türkçe karakter kaçışsız (ekran doğrudan okur)."""
    assert format_sse("quote", {"quoteId": "TKL-ç\nx"}) == 'event: quote\ndata: {"quoteId":"TKL-ç\\nx"}\n\n'


def test_events_endpoint_requires_api_key(db):
    """Kural: her istek X-Api-Key taşır; canlı yayın da 401 ile korunur."""
    client = TestClient(app)
    assert client.get("/events").status_code == 401
    assert client.get("/events", headers={"X-Api-Key": "yanlis"}).status_code == 401


# ------------------------------------------- gerçek LISTEN/NOTIFY (entegrasyon)

def _start_real_hub():
    hub = LiveHub()
    hub.start()
    assert hub.connected.wait(5), "dinleyici veritabanına bağlanamadı"
    return hub


def test_accept_produces_quote_and_stock_events_only_for_own_company(db):
    """Uçtan uca: kabul commit edilince NOTIFY -> merkez -> abone. Şirket A'nın abonesi
    teklif ve stok olayını alır; şirket B'nin abonesi hiçbir şey almaz."""
    stock_with(50)
    create("q-canli", [("CVT-100", 10, "ADET")])
    hub = _start_real_hub()

    async def scenario():
        a = hub.subscribe(SIRKET_A.id)
        b = hub.subscribe(SIRKET_B.id)
        await asyncio.to_thread(quotes.accept, SIRKET_A, "q-canli")
        got = []
        for _ in range(2):
            got.append(await a.next_event(5.0))
        return got, await b.next_event(0.5)

    try:
        got, other = run(scenario())
    finally:
        hub.stop()
    names = sorted((e.name, json.dumps(e.data, sort_keys=True)) for e in got)
    assert names == [
        ("quote", json.dumps({"quoteId": "q-canli", "status": "Accepted"}, sort_keys=True)),
        ("stock", json.dumps({"sku": "CVT-100", "warehouses": ["ist"]}, sort_keys=True)),
    ]
    assert other is None


def test_rolled_back_change_sends_no_event(db):
    """NOTIFY commit'te teslim edilir: 409 ile geri alınan kabul ekrana olay göndermez
    (ekran olmayan bir değişikliği göstermez)."""
    stock_with(5)
    create("q-yetmez", [("CVT-100", 5, "ADET")])
    create("q-once", [("CVT-100", 5, "ADET")])
    quotes.accept(SIRKET_A, "q-once")
    hub = _start_real_hub()

    async def scenario():
        a = hub.subscribe(SIRKET_A.id)

        def try_accept():
            try:
                quotes.accept(SIRKET_A, "q-yetmez")
            except Exception:  # noqa: BLE001 - 409 bekleniyor
                pass

        await asyncio.to_thread(try_accept)
        return await a.next_event(0.7)

    try:
        assert run(scenario()) is None
    finally:
        hub.stop()
