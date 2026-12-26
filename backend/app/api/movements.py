"""POST /movements — el terminallerinden gelen hareket dizisi.

Gövde burada elle okunur (FastAPI'nin otomatik JSON ayrıştırması yerine):
- Ondalıklar float'a hiç dönüşmeden Decimal okunur (parse_float=Decimal);
  ör. unitCost 33.63 tam olarak 33.63 kalır.
- Dizideki tek bir hatalı öğe bütün isteği 422 ile reddettirmez; kural gereği
  diğer hareketler işlenir. Doğrulama öğe öğe servis/domain'de yapılır.
Yalnızca gövde hiç JSON değilse ya da dizi değilse 400 döner.
"""
import json
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from app.api.deps import current_company
from app.api.json import DecimalJSONResponse
from app.domain.company import Company
from app.services import movements

router = APIRouter()


@router.post("/movements", status_code=202)
async def post_movements(request: Request, company: Company = Depends(current_company)) -> DecimalJSONResponse:
    """Hareketleri kalıcı kaydeder ve 202 döner; stok birkaç saniye içinde güncellenir.

    202 (Accepted): hareket kalıcı olarak kaydedildi, işlenmesi asenkron.
    """
    try:
        items = json.loads(await request.body(), parse_float=Decimal)
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(status_code=400, detail="Gövde geçerli JSON değil") from exc
    if not isinstance(items, list):
        raise HTTPException(status_code=400, detail="Gövde bir hareket dizisi olmalı")

    # Servis senkron (DB çağrıları bloklar); olay döngüsünü kilitlememek için iş parçacığında.
    result = await run_in_threadpool(movements.ingest, company, items)
    return DecimalJSONResponse(
        status_code=202,
        content={
            "accepted": result.accepted,
            "duplicates": result.duplicates,
            "rejected": result.rejected,
        },
    )
