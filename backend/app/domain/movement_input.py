"""Gelen ham hareketin doğrulanması ve adede çevrilmesi (saf; DB/HTTP bilmez).

POST /movements bir dizi alır. Kural gereği dizideki bir hareketin geçersiz
olması diğerlerinin işlenmesini engellemez: her öğe ayrı ayrı doğrulanır ve ya
`ValidMovement` ya da `Rejection` olur. Reddedilen hareket hiçbir stoğu etkilemez.

Şirkete özgü bilgi (depolar, ürünlerin koli içi adetleri) dışarıdan verilir;
böylece bu modül veritabanı olmadan test edilir.

Kurallar:
- Tür: Receipt, Issue, Transfer, Count, Hold, Release (Hold/Release: karantina
  değişiklik talebi). Birim: ADET veya KOLI.
- KOLI, ürünün packSize değeriyle adede çevrilir; stok her zaman adettir.
- unitCost bildirilen birimin (adet veya koli) maliyetidir; yalnızca Receipt'te anlamlıdır.
- Başka şirkete ait depo için gelen hareket işlenmez (şirketin depo listesinde yoktur).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from datetime import timezone
from decimal import Decimal
from typing import Any

from app.domain.fifo import COUNT, MOVEMENT_TYPES, RECEIPT, TRANSFER
from app.domain.text import is_storable

UNITS = ("ADET", "KOLI")

# Sınırlar (Varsayım; görev belirtmiyor). Amaç: veritabanı tipine sığmayan ya da
# anlamsız bir değerin tüm diziyi 500 ile düşürmesini önlemek, onu tek başına
# reddetmek.
MAX_QUANTITY = 10**12          # tek harekette 1 trilyon birim; KOLI çarpımı bigint'e sığar
MAX_QUANTITY_UNITS = 10**15    # adet karşılığı üst sınırı (bigint ~9.2e18)
MAX_UNIT_COST = Decimal(10**12)
MAX_COST_DECIMALS = 12         # unitCost en fazla 12 ondalık hane (daha fazlası anlamsız)
# occurredAt UTC'ye çevrildiğinde bu aralıkta olmalı; ör. "9999-12-31T23:00-05:00"
# UTC'de 10000 yılına taşar ve PostgreSQL timestamptz'ye sığmaz.
MIN_OCCURRED_AT = datetime(1970, 1, 1, tzinfo=timezone.utc)
MAX_OCCURRED_AT = datetime(2100, 1, 1, tzinfo=timezone.utc)


@dataclass(frozen=True)
class ValidMovement:
    """Doğrulanmış, adede çevrilmiş hareket; veritabanına yazılmaya hazır."""

    movement_id: str
    type: str
    warehouse_id: str
    to_warehouse_id: str | None
    sku: str
    quantity: int            # bildirilen miktar (istekteki birimle)
    unit: str
    quantity_units: int      # adet karşılığı
    unit_cost: Decimal | None  # bildirilen birimin maliyeti; yalnızca Receipt
    occurred_at: datetime


@dataclass(frozen=True)
class Rejection:
    """İşlenemeyen hareket ve nedeni (denetim izi için saklanır)."""

    movement_id: str | None
    reason: str
    payload: Any


class _Invalid(Exception):
    """Doğrulama içinde erken çıkış için; dışarıya sızmaz."""


def validate(raw: Any, warehouse_ids: set[str], pack_sizes: dict[str, int]) -> ValidMovement | Rejection:
    """Tek bir ham hareketi doğrular.

    warehouse_ids: isteği yapan şirketin depoları.
    pack_sizes:    isteği yapan şirketin ürünleri -> koli içi adet.
    """
    movement_id = raw.get("movementId") if isinstance(raw, dict) else None
    # NUL veya tek başına vekil karakter içeren metin PostgreSQL text sütununa
    # yazılamaz (bkz. domain/text.py); böyle bir id geçersizdir.
    if not isinstance(movement_id, str) or not movement_id.strip() or not is_storable(movement_id):
        movement_id = None
    try:
        return _validate(raw, movement_id, warehouse_ids, pack_sizes)
    except _Invalid as exc:
        return Rejection(movement_id=movement_id, reason=str(exc), payload=raw)


def _validate(raw: Any, movement_id: str | None, warehouse_ids: set[str],
              pack_sizes: dict[str, int]) -> ValidMovement:
    if not isinstance(raw, dict):
        raise _Invalid("nesne değil")
    if movement_id is None:
        raise _Invalid("movementId eksik veya geçersiz")

    mtype = raw.get("type")
    if mtype not in MOVEMENT_TYPES:
        raise _Invalid(f"geçersiz type: {mtype!r}")

    unit = raw.get("unit")
    if unit not in UNITS:
        raise _Invalid(f"geçersiz unit: {unit!r}")

    sku = raw.get("sku")
    if not isinstance(sku, str) or sku not in pack_sizes:
        raise _Invalid(f"bilinmeyen sku: {sku!r}")

    warehouse_id = raw.get("warehouseId")
    # Kural: başka şirketin deposu bu şirketin listesinde yoktur -> işlenmez.
    if not isinstance(warehouse_id, str) or warehouse_id not in warehouse_ids:
        raise _Invalid(f"bilinmeyen depo: {warehouse_id!r}")

    to_warehouse_id = None
    if mtype == TRANSFER:
        to_warehouse_id = raw.get("toWarehouseId")
        if not isinstance(to_warehouse_id, str) or to_warehouse_id not in warehouse_ids:
            raise _Invalid(f"bilinmeyen hedef depo: {to_warehouse_id!r}")
        if to_warehouse_id == warehouse_id:
            raise _Invalid("transfer kaynağı ve hedefi aynı")

    quantity = raw.get("quantity")
    # bool, int'in alt sınıfıdır; true/false miktar olarak kabul edilmez.
    if isinstance(quantity, bool) or not isinstance(quantity, int):
        raise _Invalid(f"quantity tam sayı olmalı: {quantity!r}")
    # Sayım 0 olabilir (raf boş); diğer türlerde miktar pozitif olmalı.
    if quantity < 0 or (quantity == 0 and mtype != COUNT) or quantity > MAX_QUANTITY:
        raise _Invalid(f"geçersiz quantity: {quantity}")
    quantity_units = quantity * pack_sizes[sku] if unit == "KOLI" else quantity
    if quantity_units > MAX_QUANTITY_UNITS:
        raise _Invalid(f"quantity adet karşılığı çok büyük: {quantity_units}")

    unit_cost = None
    if mtype == RECEIPT:
        unit_cost = _cost(raw.get("unitCost"))
    # Varsayım: Receipt dışındaki türlerde (Hold/Release dahil) gelen unitCost yok sayılır
    # (anlamı yok). toWarehouseId de yalnızca Transfer'de okunur, diğerlerinde yok sayılır.

    occurred_at = _timestamp(raw.get("occurredAt"))

    return ValidMovement(
        movement_id=movement_id,
        type=mtype,
        warehouse_id=warehouse_id,
        to_warehouse_id=to_warehouse_id,
        sku=sku,
        quantity=quantity,
        unit=unit,
        quantity_units=quantity_units,
        unit_cost=unit_cost,
        occurred_at=occurred_at,
    )


def _cost(value: Any) -> Decimal:
    """Receipt'in unitCost alanını doğrular ve Decimal döner.

    - JSON sayısı olmalı. Varsayım: "33.63" gibi metin reddedilir (API sözleşmesi
      sayı kullanıyor; quantity için de metin kabul edilmiyor, tutarlı olsun).
    - Sonlu olmalı: NaN/Infinity reddedilir (JSON'da standart dışı ama Python kabul ediyor).
    - 0 <= unitCost <= MAX_UNIT_COST, en fazla MAX_COST_DECIMALS ondalık hane.
    Gövde parse_float=Decimal ile okunduğundan ondalıklar Decimal gelir; float
    gelirse (başka çağıran) kısa ondalık gösterimi üzerinden çevrilir.
    """
    if isinstance(value, bool) or not isinstance(value, (int, Decimal, float)):
        raise _Invalid(f"unitCost sayı olmalı: {value!r}")
    cost = Decimal(repr(value)) if isinstance(value, float) else Decimal(value)
    if not cost.is_finite():
        raise _Invalid(f"unitCost sonlu bir sayı olmalı: {value!r}")
    if cost < 0 or cost > MAX_UNIT_COST:
        raise _Invalid(f"unitCost aralık dışı: {value!r}")
    if -cost.as_tuple().exponent > MAX_COST_DECIMALS:
        raise _Invalid(f"unitCost en fazla {MAX_COST_DECIMALS} ondalık hane: {value!r}")
    return cost


def _timestamp(value: Any) -> datetime:
    """ISO-8601 zaman damgası; saat dilimi zorunlu (el terminalleri farklı bölgelerde olabilir)."""
    if not isinstance(value, str):
        raise _Invalid(f"geçersiz occurredAt: {value!r}")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise _Invalid(f"geçersiz occurredAt: {value!r}") from exc
    # Varsayım: saat dilimsiz zaman reddedilir; hangi saate göre sıralanacağı belirsizdir.
    if parsed.tzinfo is None:
        raise _Invalid(f"occurredAt saat dilimi içermeli: {value!r}")
    # Varsayım: UTC karşılığı 1970-2100 aralığında olmalı. Aksi hâlde DB'ye yazılsa
    # bile okunurken taşabilir ve ürünün yeniden hesabını kalıcı olarak kilitler.
    try:
        utc = parsed.astimezone(timezone.utc)
    except OverflowError as exc:  # ör. 9999-12-31T23:00-05:00 -> 10000 yılı
        raise _Invalid(f"occurredAt aralık dışı: {value!r}") from exc
    if not MIN_OCCURRED_AT <= utc < MAX_OCCURRED_AT:
        raise _Invalid(f"occurredAt aralık dışı: {value!r}")
    return parsed
