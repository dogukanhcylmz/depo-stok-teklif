"""Servis hatalarını HTTP yanıtına çeviren eşleyiciler.

Servis katmanı HTTP bilmez; burada tek yerde koda dönüştürülür. Yanıt gövdesi
ekranın kullanıcıya nedeni gösterebilmesi için `detail` (metin) ve varsa
`details` (yapısal bilgi, ör. hangi satırın stoğu yetmedi) içerir.
"""
from fastapi import FastAPI, Request

from app.api.json import DecimalJSONResponse
from app.services.errors import Conflict, Invalid, NotFound, ServiceError

STATUS_BY_ERROR: dict[type[ServiceError], int] = {
    NotFound: 404,
    Conflict: 409,
    Invalid: 422,
}


def register(app: FastAPI) -> None:
    """Uygulamaya servis hatası eşleyicisini ekler."""

    @app.exception_handler(ServiceError)
    def handle_service_error(_: Request, exc: ServiceError) -> DecimalJSONResponse:
        status = STATUS_BY_ERROR.get(type(exc), 400)
        return DecimalJSONResponse(
            status_code=status, content={"detail": exc.message, "details": exc.details}
        )
