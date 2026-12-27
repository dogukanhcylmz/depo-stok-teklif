"""Canlı yayın ucu: GET /events (Server-Sent Events).

Ekran bu uca bağlanır; stok veya teklif değiştiğinde olay alır ve ilgili veriyi
API'den yeniden okur. Kimlik doğrulama diğer uçlarla aynıdır (X-Api-Key başlığı).
Tarayıcının yerleşik EventSource'u başlık gönderemediği için ekran SSE'yi fetch
akışıyla okur; böylece anahtar adrese (ve sunucu loglarına) yazılmaz.

Olaylar:
    ready   bağlantı kuruldu. Ekran her `ready`de güncel durumu baştan okur; bu,
            "bağlantı kopup geldiğinde ekran güncel duruma döner" kuralının karşılığıdır.
    stock   {"sku", "warehouses"}   o ürünün stoğu değişti
    quote   {"quoteId", "status"}   teklif oluştu / durumu değişti
    resync  {"reason"}              bildirim kaçmış olabilir; ekran her şeyi yeniden okusun
Kalp atışı: olay yokken her HEARTBEAT_SECONDS'ta bir SSE yorumu (`: ping`) gönderilir;
ara katmanların (nginx) boşta bağlantıyı kapatmasını önler, kopuk bağlantıyı ortaya çıkarır.
"""
from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from app.api.deps import current_company
from app.domain.company import Company
from app.services.live import LiveHub, hub

router = APIRouter()

HEARTBEAT_SECONDS = 15.0
RETRY_MS = 3000  # tarayıcıya önerilen yeniden bağlanma süresi (SSE `retry:`)


def format_sse(event: str, data: dict) -> str:
    """Tek SSE mesajı. Veri tek satır JSON'dur (satır sonu içermez)."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"


async def event_stream(company: Company, live: LiveHub,
                       is_disconnected: Callable[[], Awaitable[bool]],
                       heartbeat: float = HEARTBEAT_SECONDS) -> AsyncIterator[str]:
    """Bir tarayıcı bağlantısının olay akışı; bağlantı kapanınca aboneliği siler."""
    sub = live.subscribe(company.id)
    try:
        yield f"retry: {RETRY_MS}\n\n"
        yield format_sse("ready", {"companyId": company.id})
        while not await is_disconnected():
            event = await sub.next_event(heartbeat)
            if event is None:
                yield ": ping\n\n"
            else:
                yield format_sse(event.name, event.data)
    finally:
        live.unsubscribe(sub)


@router.get("/events")
async def events(request: Request, company: Company = Depends(current_company)) -> StreamingResponse:
    """Şirkete ait stok/teklif değişikliklerinin canlı akışı. Geçersiz anahtar 401."""
    return StreamingResponse(
        event_stream(company, hub, request.is_disconnected),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            # nginx yanıtı tamponlamasın: olay anında tarayıcıya ulaşsın.
            "X-Accel-Buffering": "no",
        },
    )
