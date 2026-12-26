"""HTTP yanıtında Decimal alanların JSON sayısı olarak yazıldığını kanıtlar.

API sözleşmesi `"stockValue": 123.31` (sayı) bekler; FastAPI'nin varsayılanı
`"123.31"` (metin) üretir ve ornek_kontrol.py karşılaştırmasını kırar.
"""
import json
from decimal import Decimal

from app.api.json import DecimalJSONResponse


def test_decimal_is_written_as_number_without_float_rounding():
    body = DecimalJSONResponse(
        content={"stockValue": Decimal("123.31"), "big": Decimal("1234567890123.45"), "ad": "Cıvata"}
    ).body.decode("utf-8")
    # Metin olarak birebir: tırnaksız sayı, float yuvarlaması yok, Türkçe karakter kaçışsız.
    assert '"stockValue":123.31' in body
    assert '"big":1234567890123.45' in body
    assert '"ad":"Cıvata"' in body
    parsed = json.loads(body, parse_float=Decimal)
    assert parsed["stockValue"] == Decimal("123.31")
