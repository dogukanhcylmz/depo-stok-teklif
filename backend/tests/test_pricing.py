"""Saf fiyat motoru testleri (domain/pricing.py) — veritabanı gerekmez.

Her test görev belgesindeki "Teklif hesabı" kurallarından birini kanıtlar;
beklenen değerlerin elle hesabı yorumda yazılıdır. Örnek tekliflerin uçtan uca
doğrulaması (gerçek FIFO partileriyle) tests/test_quotes_db.py'dedir.
"""
from decimal import Decimal
from fractions import Fraction

import pytest

from app.domain.fifo import Layer
from app.domain.pricing import (
    LineInput,
    PricingError,
    ProductPrice,
    StockPosition,
    line_net,
    margin_ok,
    price_quote,
    tier_discount,
    vat_total,
)

D = Decimal

# seed.json'daki sirket-a ürünleri
CVT = ProductPrice("CVT-100", 12, D("5.19"), D("20"), ((1, D("0")), (36, D("5")), (120, D("10"))))
KBL = ProductPrice("KBL-110", 25, D("20.00"), D("20"), ((1, D("0")), (50, D("7.5")), (200, D("12"))))
KLM = ProductPrice("KLM-025", 50, D("2.35"), D("10"), ((1, D("0")), (100, D("4"))))
PRODUCTS = {p.sku: p for p in (CVT, KBL, KLM)}


def bol(qty: int, cost: str = "1") -> StockPosition:
    """Tek partili, bol stok."""
    return StockPosition(on_hand=qty, layers=(Layer(qty, Fraction(D(cost))),))


# ----------------------------------------------------------------- kademe

@pytest.mark.parametrize("units, expected", [
    (1, D("0")), (35, D("0")), (36, D("5")), (119, D("5")), (120, D("10")), (5000, D("10")),
])
def test_tier_is_largest_min_quantity_not_exceeding_units(units, expected):
    """Kural: satırın adet karşılığını aşmayan en büyük minQuantity kademesi geçerlidir."""
    assert tier_discount(CVT.tiers, units) == expected


def test_tier_below_smallest_min_quantity_is_zero():
    """Varsayım: hiçbir kademeye ulaşmayan adet indirimsizdir."""
    assert tier_discount(((10, D("5")),), 9) == D("0")


def test_tier_is_chosen_by_units_not_by_koli_count():
    """Kural: kademe adet karşılığına göre seçilir. 3 KOLI CVT = 36 adet -> %5 kademe.
    # 36 x 5.19 x 0.95 = 177.498 -> 177.50 (örnek tkl-02 ile aynı)."""
    quote = price_quote([LineInput("CVT-100", 3, "KOLI")], PRODUCTS, D("0"), D("15"),
                        {"CVT-100": bol(100, "0.5")})
    line = quote.lines[0]
    assert line.quantity_units == 36
    assert line.tier_discount_percent == D("5")
    assert line.net == D("177.50")


# ----------------------------------------------------------- satır tutarı

def test_line_net_rounds_once_at_the_end_half_up():
    """Kural: satır 2 haneye, yarım yukarı; çarpım kesin yapılır.
    # 65 x 20 x 0.925 x 0.915 = 1100.2875 -> 1100.29"""
    assert line_net(65, D("20.00"), D("7.5"), D("8.5")) == D("1100.29")


def test_line_net_exact_half_cent_rounds_up():
    """Kural: yarım kuruş yukarı. 1 x 0.125 = 0.125 -> 0.13 (bankacı yuvarlaması 0.12 verirdi)."""
    assert line_net(1, D("0.125"), D("0"), D("0")) == D("0.13")


def test_line_net_sample_values():
    """Örnek tekliflerdeki satırlar (elle):
    # CVT 3 adet mus-1: 3 x 5.19 x 1 x 0.915 = 14.24655 -> 14.25
    # KLM 37 adet mus-2: 37 x 2.35 = 86.95
    # KLM 2 KOLI=100 adet mus-1: 100 x 2.35 x 0.96 x 0.915 = 206.424 -> 206.42
    # KBL 20 adet mus-3: 20 x 20 x 0.55 = 220.00"""
    assert line_net(3, D("5.19"), D("0"), D("8.5")) == D("14.25")
    assert line_net(37, D("2.35"), D("0"), D("0")) == D("86.95")
    assert line_net(100, D("2.35"), D("4"), D("8.5")) == D("206.42")
    assert line_net(20, D("20.00"), D("0"), D("45")) == D("220.00")


# -------------------------------------------------------------------- KDV

def test_vat_is_computed_per_rate_on_sum_of_rounded_lines():
    """Kural: KDV aynı orandaki satırların toplamı üzerinden, oran başına yuvarlanır.
    # %20: (177.50 + 925.00) x 0.20 = 220.50 ; %10: 86.95 x 0.10 = 8.695 -> 8.70
    # toplam 229.20 (örnek tkl-02)"""
    assert vat_total([(D("20"), D("177.50")), (D("10"), D("86.95")), (D("20"), D("925.00"))]) == D("229.20")


def test_vat_per_rate_differs_from_per_line_rounding():
    """Oran başına yuvarlama ile satır başına yuvarlama farklı sonuç verebilir; kural oran başınadır.
    # iki satır 0.05, %10: satır başına 0.005->0.01 + 0.01 = 0.02 ; oran başına 0.10 x 0.10 = 0.01"""
    assert vat_total([(D("10"), D("0.05")), (D("10"), D("0.05"))]) == D("0.01")


# ------------------------------------------------------------------- marj

def test_margin_boundary_equal_is_ok():
    """Varsayım: net = maliyet x 1.15 tam sınırdır ve yeterlidir. # 100 x 1.15 = 115.00"""
    assert margin_ok(D("115.00"), Fraction(100), D("15")) is True
    assert margin_ok(D("114.99"), Fraction(100), D("15")) is False


def test_margin_uses_exact_cost_not_rounded():
    """Maliyet yuvarlanmadan karşılaştırılır: 3 x 1/3 = 1 (kesin); 1.15 tam sınır."""
    assert margin_ok(D("1.15"), 3 * Fraction(1, 3), D("15")) is True


def test_low_margin_requires_approval():
    """Kural: satır tutarı maliyetin minMargin kadar üzerinde değilse onay gerekir.
    # 10 x 20 x 0.55 = 110.00 ; maliyet 10 x 10 = 100 ; 100 x 1.15 = 115 > 110 -> onay"""
    quote = price_quote([LineInput("KBL-110", 10, "ADET")], PRODUCTS, D("45"), D("15"),
                        {"KBL-110": bol(50, "10")})
    assert quote.lines[0].margin_ok is False
    assert quote.lines[0].stock_ok is True
    assert quote.requires_approval is True


# ---------------------------------------------------------- stok ve FIFO

def test_cost_is_fifo_over_layers_oldest_first():
    """Kural: maliyet, o miktar şimdi FIFO ile çıksaydı oluşacak maliyet.
    # partiler 10 x 4, 10 x 6 ; 12 adet -> 10 x 4 + 2 x 6 = 52"""
    position = StockPosition(20, (Layer(10, Fraction(4)), Layer(10, Fraction(6))))
    quote = price_quote([LineInput("CVT-100", 12, "ADET")], PRODUCTS, D("0"), D("0"),
                        {"CVT-100": position})
    assert quote.lines[0].cost == 52


def test_insufficient_on_hand_requires_approval():
    """Kural: eldeki stok yetmiyorsa onay gerekir (marj iyi olsa bile)."""
    quote = price_quote([LineInput("CVT-100", 11, "ADET")], PRODUCTS, D("0"), D("15"),
                        {"CVT-100": bol(10, "0.01")})
    assert quote.lines[0].stock_ok is False
    assert quote.requires_approval is True


def test_product_without_stock_record_requires_approval():
    """Hiç hareketi olmayan ürün: eldeki 0 -> onay gerekir, hata değil."""
    quote = price_quote([LineInput("KLM-025", 1, "ADET")], PRODUCTS, D("0"), D("15"), {})
    assert quote.lines[0].stock_ok is False
    assert quote.lines[0].cost == 0
    assert quote.requires_approval is True


def test_negative_on_hand_counts_as_zero():
    """Eksi stok (girişi gelmemiş çıkış): eldeki 0 sayılır."""
    quote = price_quote([LineInput("CVT-100", 1, "ADET")], PRODUCTS, D("0"), D("0"),
                        {"CVT-100": StockPosition(-5, ())})
    assert quote.lines[0].stock_ok is False


def test_same_sku_in_two_lines_consumes_layers_sequentially():
    """Varsayım: aynı ürün iki satırda ise satırlar partileri ardışık tüketir.
    # partiler 10 x 1, 10 x 3. Satır1 10 adet -> 10 ; satır2 10 adet -> 30 (ucuz parti tekrar sayılmaz)
    # stok: 10 + 10 = 20 <= 20 yeter; 3. satır 1 adet -> 21 > 20 yetmez"""
    position = StockPosition(20, (Layer(10, Fraction(1)), Layer(10, Fraction(3))))
    quote = price_quote(
        [LineInput("CVT-100", 10, "ADET"), LineInput("CVT-100", 10, "ADET"),
         LineInput("CVT-100", 1, "ADET")],
        PRODUCTS, D("0"), D("0"), {"CVT-100": position},
    )
    assert [line.cost for line in quote.lines] == [10, 30, 0]
    assert [line.stock_ok for line in quote.lines] == [True, True, False]


def test_reservations_do_not_affect_cost_or_stock_check():
    """Kural: rezervasyonlar teklif maliyetine katılmaz. Motor rezerv bilgisini hiç almaz;
    eldeki 10 iken 10 adetlik teklif stok yeterli sayılır (rezerv ne olursa olsun)."""
    quote = price_quote([LineInput("CVT-100", 10, "ADET")], PRODUCTS, D("0"), D("0"),
                        {"CVT-100": bol(10, "1")})
    assert quote.lines[0].stock_ok is True


# ---------------------------------------------------------- toplamlar

def test_totals_sample_quote_01():
    """Örnek tkl-01 (bol ve ucuz stokla): net 1100.29 + 14.25 = 1114.54 ;
    # KDV (%20) 1114.54 x 0.2 = 222.908 -> 222.91 ; toplam 1337.45"""
    quote = price_quote(
        [LineInput("KBL-110", 65, "ADET"), LineInput("CVT-100", 3, "ADET")],
        PRODUCTS, D("8.5"), D("15"),
        {"KBL-110": bol(100, "1"), "CVT-100": bol(100, "1")},
    )
    assert [line.net for line in quote.lines] == [D("1100.29"), D("14.25")]
    assert (quote.net_total, quote.vat_total, quote.grand_total) == (D("1114.54"), D("222.91"), D("1337.45"))
    assert quote.requires_approval is False


def test_lines_keep_request_order():
    """Kural: satırlar istekteki sırayla döner."""
    quote = price_quote(
        [LineInput("KLM-025", 1, "ADET"), LineInput("CVT-100", 1, "ADET"), LineInput("KBL-110", 1, "ADET")],
        PRODUCTS, D("0"), D("0"), {},
    )
    assert [line.sku for line in quote.lines] == ["KLM-025", "CVT-100", "KBL-110"]


# ----------------------------------------------------------- hatalar

def test_unknown_sku_raises():
    with pytest.raises(PricingError):
        price_quote([LineInput("YOK-1", 1, "ADET")], PRODUCTS, D("0"), D("0"), {})


def test_empty_quote_raises():
    with pytest.raises(PricingError):
        price_quote([], PRODUCTS, D("0"), D("0"), {})


def test_amount_over_limit_raises_instead_of_db_overflow():
    """Varsayım: numeric(14,2) sınırını aşan tutar 500 yerine anlaşılır hata (servis 422)."""
    with pytest.raises(PricingError):
        price_quote([LineInput("KBL-110", 10**12, "ADET")], PRODUCTS, D("0"), D("0"), {})
