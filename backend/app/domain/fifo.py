"""FIFO stok motoru.

Bir şirketteki tek bir ürünün (sku) tüm hareketlerini occurredAt sırasıyla
baştan oynatır ve her depo için kalan partileri, eldeki miktarı, değeri ve
hareket sayısını üretir. Transfer aynı ürünün depolarını birbirine bağladığı
için hesap birimi (depo, sku) değil (şirket, sku)'dur.

Kurallar (görev belgesi):
- Sıra occurredAt'e göredir; eşitlikte movementId (deterministik sonuç).
- Çıkış önce en eski partiden düşer (FIFO).
- Transferde partiler kendi maliyetiyle, kaynaktaki sırasını koruyarak hedefe
  transfer anında (hedefteki en yeni partiler olarak) girer.
- Sayım eksikse fark FIFO ile düşülür; fazlaysa fark depoda kalan en yeni
  partinin birim maliyetiyle eklenir.
- Girişi henüz gelmemiş çıkış reddedilmez.
- Karantina (değişiklik talebi, degisiklik-talebi/KARANTINA.md): Hold karantinaya
  alır, Release çıkarır; Release o anda karantinadakinden fazlaysa karantina 0 olur.
  Karantinadaki ürün eldeki stokta ve değerde kalır: Hold/Release partilere dokunmaz.
  Issue, Transfer ve Count karantinayı değiştirmez.

Varsayımlar:
- Yetmeyen çıkış "borç" (deficit) olur; eldeki miktar eksiye iner, borcun değeri
  0'dır. Sonraki giriş önce borcu kapatır, kalanı parti olarak eklenir.
- Sayım fazlası geldiğinde depoda parti yoksa son bilinen birim maliyet
  kullanılır; hiç yoksa 0.
- Transferde kaynakta parti yetmezse eksik kısım kaynakta borç olur, hedefe
  kaynağın son bilinen maliyetiyle (yoksa 0) girer.
- Eldekinden fazla Hold sınırlanmaz (girişi geç gelen ürünün Hold'u önce işlenebilir);
  kullanılabilir stok okunurken 0'a kırpılır. Transferde karantina kaynakta kalır.

Değişmez: borç > 0 ise depoda parti yoktur.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from fractions import Fraction
from typing import Iterable

RECEIPT = "Receipt"  #ürün depoya girişi (mal kabul)
ISSUE = "Issue"     #ürün depodan çıkışı
TRANSFER = "Transfer"  #ürün depolar arasında transferi
COUNT = "Count"     #stok sayımı
HOLD = "Hold"       # karantinaya alma (kalite kontrol bitene kadar kullanılamaz)
RELEASE = "Release"  # karantinadan çıkarma
MOVEMENT_TYPES = (RECEIPT, ISSUE, TRANSFER, COUNT, HOLD, RELEASE)


@dataclass(frozen=True) #değiştirilemezd
class Movement:  #olmuş bir olay
    movement_id: str
    type: str
    warehouse_id: str
    quantity_units: int
    occurred_at: datetime
    to_warehouse_id: str | None = None
    # Yalnızca Receipt: bir ADEDİN maliyeti (koli maliyeti / packSize), kesin kesir.
    unit_cost: Fraction | None = None


@dataclass
class Layer:
    quantity: int
    unit_cost: Fraction


@dataclass
class WarehouseStock:
    layers: deque[Layer] = field(default_factory=deque)  #not:default_factory, her depoya ayrı bir kuyruk verir. Paylaşılsaydı depoların malları karışırdı.
    deficit: int = 0 #borç yani girişi gelmeden çıkan adett
    last_cost: Fraction | None = None
    movement_ids: set[str] = field(default_factory=set)
    # Karantinadaki adet. on_hand'den AYRI tutulur ve ondan düşülmez: karantinadaki ürün
    # rafta durur, eldeki stokta ve değerde kalır; yalnızca kullanılabilir stoğu azaltır.
    quarantined: int = 0

    @property
    def on_hand(self) -> int:           # partilerin toplamı − borç
        return sum(layer.quantity for layer in self.layers) - self.deficit

    @property
    def value(self) -> Fraction:
        """Yuvarlanmamış kesin değer; yuvarlama yalnızca en sonda yapılır."""
        return sum((layer.quantity * layer.unit_cost for layer in self.layers), Fraction(0))

    @property
    def movement_count(self) -> int:
        return len(self.movement_ids)


def sort_key(m: Movement) -> tuple[datetime, str]: # ZAMAN EŞİTSE İD YE BAKILIR
    return (m.occurred_at, m.movement_id)


def replay(movements: Iterable[Movement]) -> dict[str, WarehouseStock]:
    """Hareketleri occurredAt sırasıyla oynatır; depo -> stok durumu döner."""
    stocks: dict[str, WarehouseStock] = {}
    seen: set[str] = set()

    def wh(warehouse_id: str) -> WarehouseStock:     # depoyu getirir, yoksa boş oluşturur
        return stocks.setdefault(warehouse_id, WarehouseStock())

    # Kural: hareketler geliş sırasına göre değil occurredAt sırasına göre
    # değerlendirilir. Her çağrıda baştan sıralanıp oynatıldığı için geç gelen
    # hareket otomatik olarak doğru yerine oturur.
    for m in sorted(movements, key=sort_key):
        # Kural: aynı movementId yalnızca bir kez işlenir. Asıl koruma DB'deki
        # UNIQUE kısıtıdır; bu kontrol motoru tek başına da güvenli kılar.
        if m.movement_id in seen:
            continue
        seen.add(m.movement_id)

        source = wh(m.warehouse_id)
        # movementCount: bu depodaki ürünü etkileyen tekil hareket sayısı.
        source.movement_ids.add(m.movement_id)

        if m.type == RECEIPT:
            # Mal kabul: yeni parti depodaki en yeni parti olarak eklenir.
            if m.unit_cost is None:
                raise ValueError(f"{m.movement_id}: Receipt maliyetsiz olamaz")
            _put(source, [Layer(m.quantity_units, m.unit_cost)])

        elif m.type == ISSUE:
            # Çıkış: en eski partiden düşülür (FIFO).
            # Kural: girişi henüz ulaşmamış çıkış reddedilmez -> yetmeyen kısım borç olur.
            _, shortfall = _take(source, m.quantity_units)
            source.deficit += shortfall

        elif m.type == TRANSFER:
            if not m.to_warehouse_id or m.to_warehouse_id == m.warehouse_id:
                raise ValueError(f"{m.movement_id}: geçersiz transfer hedefi")
            target = wh(m.to_warehouse_id)
            # Kural: transfer iki depoda da hareket sayısına girer.
            target.movement_ids.add(m.movement_id)
            # Kural: partiler kendi maliyetleriyle, kaynaktaki sıralarını koruyarak taşınır.
            moved, shortfall = _take(source, m.quantity_units)
            if shortfall:
                # Varsayım: kaynakta yetmeyen kısım kaynakta borç olur; hedefe fiziksel
                # olarak ulaştığı için kaynağın son bilinen maliyetiyle (yoksa 0) girer.
                source.deficit += shortfall
                moved.append(Layer(shortfall, source.last_cost or Fraction(0)))
            # Hedefe transfer anında girer: hedefteki mevcut partilerin arkasına eklenir.
            _put(target, moved)

        elif m.type == COUNT:
            # Sayım: quantity, o anda rafta sayılan TOPLAM miktardır; fark hesaplanır.
            diff = m.quantity_units - source.on_hand
            if diff < 0:
                # Kural: sayım eksik çıkarsa fark FIFO ile düşülür.
                # on_hand > sayım >= 0 olduğundan partiler her zaman yeter.
                _take(source, -diff)
            elif diff > 0:
                # Kural: fazla çıkarsa fark, depoda kalan en yeni partinin birim maliyetiyle eklenir.
                if source.layers:
                    cost = source.layers[-1].unit_cost
                else:
                    # Varsayım: depoda parti yoksa son bilinen maliyet, o da yoksa 0.
                    cost = source.last_cost or Fraction(0)
                _put(source, [Layer(diff, cost)])
            # diff == 0: stok değişmez ama hareket yine sayılır (movement_ids'e eklendi).
            # Kural: Count karantinayı değiştirmez (Issue ve Transfer de değiştirmez).

        elif m.type == HOLD:
            # Kural: Hold belirtilen miktarı karantinaya alır; partilere/değere dokunmaz.
            # Varsayım (kullanıcı kararı): eldeki ile sınırlanmaz; girişi geç gelen ürünün
            # Hold'u girişten önce işlenebilir ve sınır doğru hareketi bozardı.
            source.quarantined += m.quantity_units

        elif m.type == RELEASE:
            # Kural: Release o anda karantinadakinden fazlaysa karantina 0 olur.
            # "O anda" = occurredAt sırası; replay her seferinde baştan sıraladığı için
            # geç gelen Hold/Release kırpmanın doğru ana göre yapılmasını sağlar.
            source.quarantined = max(0, source.quarantined - m.quantity_units)

        else:
            raise ValueError(f"{m.movement_id}: bilinmeyen hareket türü {m.type!r}")

    return stocks


def fifo_cost(layers: Iterable[Layer], quantity: int) -> tuple[Fraction, int]:
    """`quantity` adet şimdi FIFO ile çıksaydı oluşacak maliyet.

    (maliyet, karşılanamayan adet) döner. Partileri değiştirmez.
    """
    remaining = quantity
    cost = Fraction(0)
    for layer in layers:
        if remaining == 0:
            break
        used = min(layer.quantity, remaining)
        cost += used * layer.unit_cost
        remaining -= used
    return cost, remaining


def _take(stock: WarehouseStock, quantity: int) -> tuple[list[Layer], int]:
    """En eski partilerden `quantity` adet alır. (alınan partiler, eksik) döner."""
    taken: list[Layer] = []
    remaining = quantity
    while remaining > 0 and stock.layers:
        head = stock.layers[0]   #FİFO EN ESKİ parti
        used = min(head.quantity, remaining)    # partide olan kadar alıncak
        taken.append(Layer(used, head.unit_cost))
        head.quantity -= used
        remaining -= used # kalab varsa sıradakş parti
        if head.quantity == 0:
            stock.layers.popleft()
    return taken, remaining


def _put(stock: WarehouseStock, incoming: list[Layer]) -> None:             #sona ekle
    """Partileri sırasıyla depoya ekler; önce varsa borcu kapatır."""
    for layer in incoming:
        if layer.quantity <= 0:
            continue
        stock.last_cost = layer.unit_cost
        settle = min(stock.deficit, layer.quantity)     # borcun ne kadarı kapanır?
        stock.deficit -= settle
        rest = layer.quantity - settle # alınan miktar borçtan düşüldükten sonra kalan miktar
        if rest:
            stock.layers.append(Layer(rest, layer.unit_cost))
