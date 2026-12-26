"""Para yuvarlama. Projede yuvarlama yalnızca buradan yapılır.

Kural: bütün yuvarlamalarda yarım kuruş yukarı (ROUND_HALF_UP; eksi değerde
sıfırdan uzağa). float kullanılmaz: maliyetler Fraction, tutarlar Decimal.
"""
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from math import floor

CENT = Decimal("0.01")


def to_fraction(value: Decimal | int | str) -> Fraction:
    """Decimal/int/str değeri kesin kesre çevirir (float kabul edilmez)."""
    if isinstance(value, float):
        raise TypeError("float para değeri kabul edilmez")
    return Fraction(Decimal(value))


def round_half_up(value: Fraction | Decimal | int, places: int = 2) -> Decimal:
    """Değeri `places` haneye yarım-yukarı yuvarlar ve Decimal döner."""
    if isinstance(value, float):
        raise TypeError("float para değeri kabul edilmez")
    exponent = Decimal(1).scaleb(-places)
    if isinstance(value, (Decimal, int)):
        return Decimal(value).quantize(exponent, rounding=ROUND_HALF_UP)
    scale = 10**places
    magnitude = floor(abs(value) * scale + Fraction(1, 2))
    signed = -magnitude if value < 0 else magnitude
    return (Decimal(signed) / Decimal(scale)).quantize(exponent)
