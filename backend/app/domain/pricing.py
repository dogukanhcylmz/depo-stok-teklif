"""Teklif fiyat hesabı (saf; veritabanı, HTTP ve saat bilmez).

Servis katmanı ürün fiyatlarını, alıcı indirimini, şirketin marj oranını ve
depodaki FIFO partilerini okuyup buraya verir; bu modül teklifin satır tutarlarını,
KDV'yi, toplamları ve "onay gerekir mi" kararını hesaplar. Böylece fiyat kuralları
veritabanı olmadan, milisaniyeler içinde test edilir (tests/test_pricing.py).

Kurallar (görev belgesi, "Teklif hesabı"):
- Satır tutarı = adet x listPrice x (1 - kademe indirimi) x (1 - alıcı indirimi).
  Kademe, satırın ADET karşılığına göre seçilir (KOLI önce adede çevrilir).
- Her satır 2 haneye yuvarlanır. KDV, aynı orandaki satırların (yuvarlanmış)
  toplamı üzerinden hesaplanır ve oran başına yuvarlanır.
- Bütün yuvarlamalar yarım kuruş yukarı (domain/money.round_half_up).
- Satırın maliyeti, o miktar depodan ŞİMDİ FIFO ile çıksaydı oluşacak maliyettir;
  rezervasyonlar bu hesaba katılmaz.
- Satır tutarı maliyetin minMarginPercent kadar üzerinde değilse veya eldeki stok
  yetmiyorsa teklif requiresApproval olur.

Hesap içinde float kullanılmaz: ara değerler Fraction (kesin), çıktılar Decimal.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Iterable, Mapping, Sequence

from app.domain.fifo import Layer, fifo_cost
from app.domain.money import round_half_up, to_fraction

UNITS = ("ADET", "KOLI")

# Varsayım: tek satır/teklif tutarı en fazla 999.999.999.999,99. Veritabanındaki
# numeric(14,2) sütununa sığmayan bir tutar 500 yerine anlaşılır bir hatayla
# (422) reddedilsin diye burada denetlenir.
MAX_AMOUNT = Decimal("999999999999.99")
HUNDRED = Fraction(100)


class PricingError(ValueError):
    """Teklif hesaplanamaz (ör. bilinmeyen ürün, tutar sınırı aşıldı). Servis 422'ye çevirir."""


@dataclass(frozen=True)
class ProductPrice:
    """Bir ürünün fiyatlama bilgisi (şirkete özgü; aynı sku başka şirkette farklı olabilir)."""

    sku: str
    pack_size: int
    list_price: Decimal                         # bir ADEDİN KDV hariç liste fiyatı
    vat_percent: Decimal                        # 20 -> %20
    tiers: tuple[tuple[int, Decimal], ...]      # (minQuantity, discountPercent)


@dataclass(frozen=True)
class LineInput:
    """İstekteki bir teklif satırı."""

    sku: str
    quantity: int
    unit: str                                   # ADET | KOLI


@dataclass(frozen=True)
class StockPosition:
    """Teklif anında depodaki ürünün durumu: eldeki miktar ve FIFO partileri (eskiden yeniye)."""

    on_hand: int
    layers: tuple[Layer, ...]


@dataclass(frozen=True)
class PricedLine:
    """Hesaplanmış ve sabitlenmeye hazır teklif satırı."""

    sku: str
    quantity: int
    unit: str
    quantity_units: int
    list_price: Decimal
    tier_discount_percent: Decimal
    customer_discount_percent: Decimal
    vat_percent: Decimal
    net: Decimal          # 2 haneye yuvarlanmış satır tutarı (KDV hariç)
    cost: Fraction        # kesin FIFO maliyeti (yalnızca karşılanabilen adetler)
    margin_ok: bool       # net >= maliyet x (1 + minMargin/100)
    stock_ok: bool        # eldeki stok bu satıra (önceki aynı-ürün satırlarından sonra) yetiyor


@dataclass(frozen=True)
class PricedQuote:
    """Teklifin tamamı: satırlar istekteki sırayla."""

    lines: tuple[PricedLine, ...]
    net_total: Decimal
    vat_total: Decimal
    grand_total: Decimal
    requires_approval: bool


def to_units(quantity: int, unit: str, pack_size: int) -> int:
    """Bildirilen miktarı adede çevirir (KOLI x packSize)."""
    if unit not in UNITS:
        raise PricingError(f"geçersiz unit: {unit!r}")
    return quantity * pack_size if unit == "KOLI" else quantity


def tier_discount(tiers: Iterable[tuple[int, Decimal]], quantity_units: int) -> Decimal:
    """Satırın adet karşılığını aşmayan en büyük minQuantity kademesinin indirimi.

    Ör. CVT-100 kademeleri 1:%0, 36:%5, 120:%10 -> 36 adet %5, 35 adet %0, 120 adet %10.
    Varsayım: adet hiçbir kademeye ulaşmıyorsa (en küçük minQuantity'den az) indirim 0.
    """
    best: tuple[int, Decimal] | None = None
    for min_quantity, discount in tiers:
        if min_quantity <= quantity_units and (best is None or min_quantity > best[0]):
            best = (min_quantity, discount)
    return best[1] if best else Decimal(0)


def line_net(quantity_units: int, list_price: Decimal, tier_percent: Decimal,
             customer_percent: Decimal) -> Decimal:
    """Satır tutarı, 2 haneye yarım-yukarı yuvarlanmış.

    Çarpım önce kesin (Fraction) yapılır, yuvarlama tek seferde en sonda:
    65 x 20 x 0.925 x 0.915 = 1100.2875 -> 1100.29.
    """
    exact = (quantity_units * to_fraction(list_price)
             * (1 - to_fraction(tier_percent) / HUNDRED)
             * (1 - to_fraction(customer_percent) / HUNDRED))
    return round_half_up(exact)


def vat_total(lines: Iterable[tuple[Decimal, Decimal]]) -> Decimal:
    """(oran, yuvarlanmış net) çiftlerinden toplam KDV.

    Kural: KDV aynı orandaki satırların toplamı üzerinden hesaplanır ve oran başına
    yuvarlanır. Ör. %20: (177.50 + 925.00) x 0.20 = 220.50; %10: 86.95 x 0.10 = 8.695
    -> 8.70; toplam 229.20. (Satır satır yuvarlansaydı sonuç farklı çıkabilirdi.)
    """
    by_rate: dict[Decimal, Decimal] = {}
    for rate, net in lines:
        by_rate[rate] = by_rate.get(rate, Decimal(0)) + net
    return sum(
        (round_half_up(to_fraction(total) * to_fraction(rate) / HUNDRED)
         for rate, total in sorted(by_rate.items())),
        Decimal("0.00"),
    )


def margin_ok(net: Decimal, cost: Fraction, min_margin_percent: Decimal) -> bool:
    """Satır tutarı maliyetin en az minMarginPercent kadar üzerinde mi?

    Varsayım: marj maliyet üzerine kâr oranıdır: net >= maliyet x (1 + m/100).
    Eşitlik yeterlidir ("üzerinde değilse" onay gerekir; tam sınırda olan üzerindedir).
    Karşılaştırma kesin kesirle yapılır; maliyet yuvarlanmadan.
    """
    return to_fraction(net) >= cost * (1 + to_fraction(min_margin_percent) / HUNDRED)


def price_quote(
    lines: Sequence[LineInput],
    products: Mapping[str, ProductPrice],
    customer_discount_percent: Decimal,
    min_margin_percent: Decimal,
    stock: Mapping[str, StockPosition],
) -> PricedQuote:
    """Teklifi hesaplar.

    products: şirketin ürünleri (sku -> fiyat bilgisi). stock: teklifin deposunda
    sku -> o anki durum (stoğu hiç olmayan ürün için kayıt olmayabilir = 0).

    Varsayım: aynı ürün birden fazla satırda gelirse satırlar istek sırasıyla aynı
    partilerden ardışık tüketiyormuş gibi değerlendirilir. 2. satırın maliyeti 1.
    satırın aldığı partilerden sonrakilerdir ve stok kontrolü toplam miktara
    yapılır; aksi hâlde iki satır aynı ucuz partiyi iki kez sayar ve eldekinden
    fazlası "yeterli" görünürdü. Kademe ise kural gereği satır bazında seçilir.

    PricingError: bilinmeyen ürün veya tutar sınırı aşımı.
    """
    if not lines:
        raise PricingError("teklif en az bir satır içermeli")

    used_units: dict[str, int] = {}   # sku -> önceki satırların aldığı adet
    priced: list[PricedLine] = []
    for line in lines:
        product = products.get(line.sku)
        if product is None:
            raise PricingError(f"bilinmeyen sku: {line.sku!r}")
        units = to_units(line.quantity, line.unit, product.pack_size)
        tier = tier_discount(product.tiers, units)
        net = line_net(units, product.list_price, tier, customer_discount_percent)
        if net > MAX_AMOUNT:
            raise PricingError(f"{line.sku}: satır tutarı sınırı aşıyor")

        position = stock.get(line.sku, StockPosition(on_hand=0, layers=()))
        before = used_units.get(line.sku, 0)
        after = before + units
        used_units[line.sku] = after

        # Kural: maliyet = bu miktar şimdi FIFO ile çıksaydı oluşacak maliyet.
        # Önceki aynı-ürün satırlarının aldığı partiler düşülerek bulunur:
        # maliyet(önceki + bu) - maliyet(önceki).
        cost_after, _ = fifo_cost(position.layers, after)
        cost_before, _ = fifo_cost(position.layers, before)
        cost = cost_after - cost_before

        # Kural: eldeki stok yetmiyorsa onay gerekir. "Eldeki" = on_hand; rezervasyon
        # düşülmez (rezervasyon yalnızca kabulde kullanılabilir stoğu sınırlar).
        # Eksi stokta (girişi gelmemiş çıkış) eldeki 0 kabul edilir.
        stock_ok = after <= max(position.on_hand, 0)

        priced.append(PricedLine(
            sku=line.sku,
            quantity=line.quantity,
            unit=line.unit,
            quantity_units=units,
            list_price=product.list_price,
            tier_discount_percent=tier,
            customer_discount_percent=customer_discount_percent,
            vat_percent=product.vat_percent,
            net=net,
            cost=cost,
            margin_ok=margin_ok(net, cost, min_margin_percent),
            stock_ok=stock_ok,
        ))

    net_total = sum((p.net for p in priced), Decimal("0.00"))
    vat = vat_total((p.vat_percent, p.net) for p in priced)
    grand_total = net_total + vat
    if grand_total > MAX_AMOUNT:
        raise PricingError("teklif toplamı sınırı aşıyor")

    return PricedQuote(
        lines=tuple(priced),
        net_total=net_total,
        vat_total=vat,
        grand_total=grand_total,
        requires_approval=any(not (p.margin_ok and p.stock_ok) for p in priced),
    )
