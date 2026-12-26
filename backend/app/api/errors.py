"""Servis hatalarını ve istek doğrulama hatalarını HTTP yanıtına çeviren eşleyiciler.

Servis katmanı HTTP bilmez; burada tek yerde koda dönüştürülür. Yanıt gövdesi
ekranın kullanıcıya nedeni gösterebilmesi için `detail` (metin) ve varsa
`details` (yapısal bilgi, ör. hangi satırın stoğu yetmedi) içerir.
"""
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError

from app.api.json import DecimalJSONResponse
from app.domain.text import make_storable
from app.services.errors import Conflict, Invalid, NotFound, ServiceError

STATUS_BY_ERROR: dict[type[ServiceError], int] = {
    NotFound: 404,
    Conflict: 409,
    Invalid: 422,
}


def register(app: FastAPI) -> None:
    """Uygulamaya servis hatası ve doğrulama hatası eşleyicilerini ekler."""

    @app.exception_handler(ServiceError)
    def handle_service_error(_: Request, exc: ServiceError) -> DecimalJSONResponse:
        status = STATUS_BY_ERROR.get(type(exc), 400)
        return DecimalJSONResponse(
            status_code=status, content=_safe({"detail": exc.message, "details": exc.details})
        )

    @app.exception_handler(RequestValidationError)
    def handle_validation_error(_: Request, exc: RequestValidationError) -> DecimalJSONResponse:
        """Biçimi bozuk gövde/parametre -> 422.

        Neden FastAPI'nin varsayılanı değil: varsayılan
        yanıt hatalı girdiyi (`input`) gövdeye olduğu gibi geri yazar. Girdi tek
        başına vekil karakter (\ud800) içeriyorsa bu JSON UTF-8'e kodlanamaz ve
        422 yerine 500 döner. Metinler yazılabilir hâle getirilerek döndürülür.
        """
        return DecimalJSONResponse(status_code=422, content=_safe({"detail": jsonable_encoder(exc.errors())}))


def _safe(value):
    """Yanıttaki bütün metinleri UTF-8'e kodlanabilir hâle getirir (bkz. domain/text.py)."""
    if isinstance(value, str):
        return make_storable(value)
    if isinstance(value, dict):
        return {_safe(k): _safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe(v) for v in value]
    return value
