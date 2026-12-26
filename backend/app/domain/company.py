"""Şirket kavramı (saf veri; DB/HTTP bilmez)."""
from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class Company:
    """İsteği yapan şirket. Tüm okuma/yazma işlemleri bu şirketin id'si ile sınırlanır.

    min_margin_percent: teklif satırının maliyetin en az bu yüzde kadar üzerinde
    olması gerekir; değilse teklif onay gerektirir (requiresApproval).
    """

    id: str
    name: str
    min_margin_percent: Decimal
