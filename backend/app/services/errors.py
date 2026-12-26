"""Servis katmanının hata türleri.

HTTP'den bağımsızdır; API katmanı bunları durum kodlarına eşler
(bkz. app/api/errors.py): NotFound -> 404, Conflict -> 409, Invalid -> 422.
"""


class ServiceError(Exception):
    """Tüm servis hatalarının atası. `message` kullanıcıya gösterilebilir metindir."""

    def __init__(self, message: str, **details: object) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class NotFound(ServiceError):
    """Kayıt yok ya da başka şirkete ait (şirket ayrımı gereği ikisi ayırt edilmez)."""


class Conflict(ServiceError):
    """İstek mevcut durumla çelişiyor (ör. stok yetmiyor, iptal edilmiş teklif kabul edilemez)."""


class Invalid(ServiceError):
    """İstek iş kuralına göre geçersiz (ör. bilinmeyen ürün, alıcı)."""
