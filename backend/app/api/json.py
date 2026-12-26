"""Decimal'i JSON sayısı olarak yazan yanıt sınıfı.

Neden: API sözleşmesi ve ornek_kontrol.py sayı bekler ("stockValue": 123.31).
Decimal'i float'a çevirmek istemiyoruz (ikili yuvarlama). simplejson
`use_decimal=True` ile Decimal'i birebir sayı olarak yazar.

ÖNEMLİ: Uçlar bu sınıfın nesnesini DOĞRUDAN döndürmelidir
(`return DecimalJSONResponse(veri)`). Uç düz dict döndürürse FastAPI veriyi
yanıt sınıfına ulaşmadan önce dönüştürür: dönüş tipinden türettiği Pydantic
modeli Decimal'i metne ("15.00"), model yoksa jsonable_encoder float'a çevirir.
Hazır Response nesnesine ise dokunmaz. (Bu tuzak Docker kontrolünde yakalandı;
tests/test_api_contract.py gerçek uç üzerinden korur.)
"""
from typing import Any

import simplejson
from fastapi.responses import JSONResponse


class DecimalJSONResponse(JSONResponse):
    """Tüm uçların varsayılan yanıt sınıfı (main.py'de ayarlanır)."""

    def render(self, content: Any) -> bytes:
        return simplejson.dumps(
            content, use_decimal=True, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
