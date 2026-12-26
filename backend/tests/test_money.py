from decimal import Decimal
from fractions import Fraction

import pytest

from app.domain.money import round_half_up, to_fraction


@pytest.mark.parametrize(
    "value, expected",
    [
        (Fraction(1, 200), "0.01"),          # tam yarım kuruş -> yukarı
        (Fraction(1, 201), "0.00"),
        (Decimal("1.005"), "1.01"),          # float'ta 1.00 çıkardı
        (Decimal("2.675"), "2.68"),          # float'ta 2.67 çıkardı
        (Decimal("8.695"), "8.70"),          # örnek teklif 02'deki %10 KDV
        (Fraction(-1, 200), "-0.01"),        # eksi: sıfırdan uzağa
        (Fraction(2225, 12), "185.42"),
        (0, "0.00"),
    ],
)
def test_round_half_up(value, expected):
    assert round_half_up(value) == Decimal(expected)


def test_repeating_decimal_is_rounded_only_once():
    # 7 adet x (25/12) = 14.58333...; Decimal ara yuvarlamasıyla birikim hatası olmamalı.
    assert round_half_up(7 * Fraction(25, 12) + 61 * Fraction("2.8025")) == Decimal("185.54")


def test_float_is_rejected():
    with pytest.raises(TypeError):
        round_half_up(0.1)
    with pytest.raises(TypeError):
        to_fraction(0.1)
