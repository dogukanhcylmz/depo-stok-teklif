"""Teklif uçları.

POST /quotes                    teklif oluştur (aynı quoteId -> ilk teklif)
GET  /quotes                    teklif listesi (ekran için ek uç; ?status=&limit=)
GET  /quotes/{quoteId}          sabitlenmiş teklif
POST /quotes/{quoteId}/accept   kabul + hepsi-ya-hiç stok rezervasyonu (gövde almaz)
POST /quotes/{quoteId}/cancel   iptal + rezervi serbest bırak (gövde almaz)

Gövdenin BİÇİMİ burada Pydantic ile denetlenir (alan türleri, pozitif tam sayı
miktar, birim); hatalıysa FastAPI 422 döner. İş kuralları (alıcı/ürün bu şirketin
mi, fiyat, stok) servistedir.
"""
from typing import Literal

from fastapi import APIRouter, Depends, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, StrictInt, StrictStr

from app.api.deps import current_company
from app.api.json import DecimalJSONResponse
from app.domain.company import Company
from app.domain.pricing import LineInput
from app.services import quotes

router = APIRouter()

# Varsayım: tek satırda en fazla 10^12 birim (hareketlerdeki sınırla aynı); daha
# büyüğü anlamsız ve adet karşılığı veritabanı tamsayısına sığmayabilir.
MAX_LINE_QUANTITY = 10**12


class QuoteLineBody(BaseModel):
    """Teklif satırı. Strict türler: "5", 5.0 veya true miktar olarak kabul edilmez."""

    sku: StrictStr = Field(min_length=1, max_length=100)
    quantity: StrictInt = Field(gt=0, le=MAX_LINE_QUANTITY)
    unit: Literal["ADET", "KOLI"]


class QuoteBody(BaseModel):
    """POST /quotes gövdesi (API sözleşmesi)."""

    quoteId: StrictStr = Field(min_length=1, max_length=100)
    customerId: StrictStr = Field(min_length=1, max_length=100)
    warehouseId: StrictStr = Field(min_length=1, max_length=100)
    lines: list[QuoteLineBody] = Field(min_length=1, max_length=500)


@router.post("/quotes")
async def create_quote(body: QuoteBody, company: Company = Depends(current_company)) -> DecimalJSONResponse:
    """Teklif hazırlar ve sabitler. Yeni teklif 201, aynı quoteId tekrarında ilk teklif 200 ile döner."""
    lines = [LineInput(sku=line.sku, quantity=line.quantity, unit=line.unit) for line in body.lines]
    # Servis senkron (DB çağrıları bloklar); olay döngüsünü kilitlememek için iş parçacığında.
    result = await run_in_threadpool(
        quotes.create_quote, company, body.quoteId, body.customerId, body.warehouseId, lines
    )
    return DecimalJSONResponse(status_code=201 if result.created else 200, content=result.quote)


@router.get("/quotes")
def list_quotes(
    status: str | None = Query(default=None, description="Open | Accepted | Cancelled"),
    limit: int = Query(default=100),
    company: Company = Depends(current_company),
) -> DecimalJSONResponse:
    """Şirketin teklifleri, en yeni önce (durum ve onay gereği görünür)."""
    return DecimalJSONResponse(quotes.list_quotes(company, status, limit))


@router.get("/quotes/{quote_id}")
def get_quote(quote_id: str, company: Company = Depends(current_company)) -> DecimalJSONResponse:
    """Teklif; başka şirketinse 404."""
    return DecimalJSONResponse(quotes.get_quote(company, quote_id))


@router.post("/quotes/{quote_id}/accept")
def accept_quote(quote_id: str, company: Company = Depends(current_company)) -> DecimalJSONResponse:
    """Kabul: stok yeterliyse 200; yetmiyor/onay gerekiyor/iptal edilmiş ise 409 (nedeniyle)."""
    return DecimalJSONResponse(quotes.accept(company, quote_id))


@router.post("/quotes/{quote_id}/cancel")
def cancel_quote(quote_id: str, company: Company = Depends(current_company)) -> DecimalJSONResponse:
    """İptal: rezervi serbest bırakır; tekrar çağrı 200 döner, stoğa dokunmaz."""
    return DecimalJSONResponse(quotes.cancel(company, quote_id))
