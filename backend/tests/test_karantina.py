"""Karantina (değişiklik talebi, 27.12) — saf birim testleri (veritabanı gerekmez).

Talep: degisiklik-talebi/KARANTINA.md.
Kapsam: FIFO motorunda Hold/Release (domain/fifo.py) ve hareket doğrulaması
(domain/movement_input.py). DB/HTTP davranışı test_karantina_db.py'de.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction

import pytest

from app.domain.fifo import Movement, replay
from app.domain.money import round_half_up
from app.domain.movement_input import Rejection, ValidMovement, validate
from tests.test_fifo import _sample_movements

T0 = datetime(2026, 11, 1, 8, 0, tzinfo=timezone.utc)


def t(hours: float) -> datetime:
    return T0 + timedelta(hours=hours)


def receipt(mid, wh, qty, cost, at):
    return Movement(mid, "Receipt", wh, qty, at, unit_cost=Fraction(cost))


def issue(mid, wh, qty, at):
    return Movement(mid, "Issue", wh, qty, at)


def transfer(mid, src, dst, qty, at):
    return Movement(mid, "Transfer", src, qty, at, to_warehouse_id=dst)


def count(mid, wh, qty, at):
    return Movement(mid, "Count", wh, qty, at)


def hold(mid, wh, qty, at):
    return Movement(mid, "Hold", wh, qty, at)


def release(mid, wh, qty, at):
    return Movement(mid, "Release", wh, qty, at)


def snapshot(stocks):
    """Karantina dışındaki stok durumu: depo -> (eldeki, kesin değer, partiler, borç)."""
    return {
        wh: (st.on_hand, st.value, [(l.quantity, l.unit_cost) for l in st.layers], st.deficit)
        for wh, st in stocks.items()
    }


# ------------------------------------------------------- temel davranış

def test_hold_adds_to_quarantine_release_subtracts():
    """Kural: Hold miktarı karantinaya alır, Release karantinadan çıkarır."""
    s = replay([
        receipt("r1", "ank", 100, 2, t(0)),
        hold("h1", "ank", 30, t(1)),
        release("l1", "ank", 10, t(2)),
    ])
    assert s["ank"].quarantined == 20  # 30 - 10


def test_quarantine_stays_in_on_hand_and_value():
    """Kural: karantinadaki ürün eldeki stokta ve stok değerinde kalır.
    Hold/Release partilere, borca ve değere dokunmaz."""
    base = [receipt("r1", "ank", 10, 4, t(0)), receipt("r2", "ank", 10, 6, t(1))]
    without = replay(base)
    with_q = replay(base + [hold("h1", "ank", 15, t(2)), release("l1", "ank", 5, t(3))])
    assert snapshot(with_q) == snapshot(without)
    # 10 x 4 + 10 x 6 = 100.00 ; karantina 10 olsa da değer aynı
    assert (with_q["ank"].on_hand, round_half_up(with_q["ank"].value)) == (20, Decimal("100.00"))
    assert with_q["ank"].quarantined == 10


def test_hold_and_release_count_as_movements():
    """Kural: Hold/Release movementCount sayısına girer (tekil, kendi deposunda)."""
    s = replay([
        receipt("r1", "ank", 10, 1, t(0)),
        hold("h1", "ank", 3, t(1)),
        release("l1", "ank", 3, t(2)),
    ])
    assert s["ank"].movement_count == 3


def test_release_more_than_quarantined_sets_zero():
    """Kural: Release, o anda karantinada olandan fazlaysa karantina 0 olur (eksiye inmez)."""
    s = replay([hold("h1", "ank", 5, t(0)), release("l1", "ank", 8, t(1))])
    assert s["ank"].quarantined == 0


def test_release_with_nothing_quarantined_stays_zero_and_later_hold_counts_fully():
    """Kural: fazla Release'in "fazlası" saklanmaz. Karantina 0'ken Release 0 bırakır;
    sonraki Hold tamamen karantinaya girer (önceki fazla Release onu azaltmaz)."""
    s = replay([release("l1", "ank", 10, t(0)), hold("h1", "ank", 4, t(1))])
    assert s["ank"].quarantined == 4


def test_release_clamp_depends_on_occurred_at_order_late_hold():
    """Kural: geç gelen hareketler de (Hold dahil) occurredAt sırasıyla değerlendirilir.

    Geliş sırası: Hold 10 (t0), Release 8 (t2), sonra geç gelen Hold 5 (t1).
    occurredAt sırası: +10 -> 10, +5 -> 15, -8 -> 7."""
    arrived = [hold("h1", "ank", 10, t(0)), release("l1", "ank", 8, t(2)), hold("h2", "ank", 5, t(1))]
    assert replay(arrived)["ank"].quarantined == 7


def test_release_clamp_late_release_before_hold_is_not_applied_to_later_hold():
    """Kural: Release'in kırpılması o ANDAKİ karantinaya göre yapılır.

    Release 10 (t0) geç geldi; Hold 6 (t1) daha önce gelmişti.
    occurredAt sırası: Release 10 (karantina 0 -> 0), Hold 6 -> 6.
    Geliş sırasıyla işlenseydi: Hold 6, Release 10 -> 0 (YANLIŞ)."""
    arrived = [hold("h1", "ank", 6, t(1)), release("l1", "ank", 10, t(0))]
    assert replay(arrived)["ank"].quarantined == 6
    assert replay(list(reversed(arrived)))["ank"].quarantined == 6


def test_duplicate_hold_processed_once():
    """Kural: aynı movementId (Hold dahil) yalnızca bir kez işlenir."""
    s = replay([hold("h1", "ank", 5, t(0)), hold("h1", "ank", 5, t(0))])
    assert (s["ank"].quarantined, s["ank"].movement_count) == (5, 1)


# ---------------------------------------- diğer türler karantinayı değiştirmez

def test_issue_does_not_change_quarantine():
    """Kural: Issue karantina miktarını değiştirmez (eldeki düşer, karantina aynı)."""
    s = replay([receipt("r1", "ank", 50, 1, t(0)), hold("h1", "ank", 30, t(1)), issue("i1", "ank", 40, t(2))])
    assert (s["ank"].on_hand, s["ank"].quarantined) == (10, 30)


def test_transfer_does_not_move_quarantine():
    """Kural: Transfer karantinayı değiştirmez. Karar: karantina kaynakta kalır, hedefe geçmez."""
    s = replay([
        receipt("r1", "ank", 50, 1, t(0)),
        hold("h1", "ank", 20, t(1)),
        transfer("x1", "ank", "ist", 45, t(2)),
    ])
    assert (s["ank"].on_hand, s["ank"].quarantined) == (5, 20)
    assert (s["ist"].on_hand, s["ist"].quarantined) == (45, 0)


def test_count_does_not_change_quarantine():
    """Kural: Count karantina miktarını değiştirmez (sayım eksik ya da fazla olsa da)."""
    short = replay([receipt("r1", "ank", 50, 1, t(0)), hold("h1", "ank", 20, t(1)), count("c1", "ank", 10, t(2))])
    assert (short["ank"].on_hand, short["ank"].quarantined) == (10, 20)
    surplus = replay([receipt("r1", "ank", 5, 1, t(0)), hold("h1", "ank", 4, t(1)), count("c1", "ank", 90, t(2))])
    assert (surplus["ank"].on_hand, surplus["ank"].quarantined) == (90, 4)


def test_hold_more_than_on_hand_is_not_capped():
    """Karar: eldekinden fazla Hold sınırlanmaz. Gerekçe: girişi geç gelen ürünün Hold'u
    önce işlenebilir; sınır koymak doğru hareketi bozar. Kullanılabilir stok ayrıca 0'a kırpılır."""
    before_receipt = replay([hold("h1", "ank", 12, t(0))])
    assert (before_receipt["ank"].on_hand, before_receipt["ank"].quarantined) == (0, 12)
    # Giriş sonradan (daha erken occurredAt ile) gelir: karantina yine 12.
    s = replay([hold("h1", "ank", 12, t(1)), receipt("r1", "ank", 44, 1, t(0))])
    assert (s["ank"].on_hand, s["ank"].quarantined) == (44, 12)


# ----------------------------------------------------- başlangıç paketi

def test_sample_package_unchanged_and_document_hold_example():
    """Kural: başlangıç paketindeki örnekler aynı sonucu verir; Hold yalnızca karantinayı
    ve hareket sayısını etkiler. Belgedeki örnek: ank/CVT-100'e 1 KOLI (12 adet) Hold ->
    onHand 44, stockValue 123.31, quarantined 12, movementCount 5 -> 6."""
    by_sku = _sample_movements()
    plain = replay(by_sku["CVT-100"])
    assert all(st.quarantined == 0 for st in plain.values())

    held = replay(by_sku["CVT-100"] + [
        hold("orn-CVT-100-900", "ank", 12, datetime(2026, 11, 5, 8, 0, tzinfo=timezone.utc)),
    ])
    ank = held["ank"]
    assert (ank.on_hand, round_half_up(ank.value), ank.quarantined, ank.movement_count) == \
           (44, Decimal("123.31"), 12, 6)
    # Diğer depolar etkilenmez.
    assert {wh: (st.on_hand, st.value, st.movement_count) for wh, st in held.items() if wh != "ank"} == \
           {wh: (st.on_hand, st.value, st.movement_count) for wh, st in plain.items() if wh != "ank"}


# ----------------------------------------------------- hareket doğrulama

WAREHOUSES = {"ank", "ist"}
PACKS = {"CVT-100": 12}


def raw(**over):
    base = {"movementId": "m1", "type": "Hold", "warehouseId": "ank", "sku": "CVT-100",
            "quantity": 1, "unit": "KOLI", "occurredAt": "2026-11-05T08:00:00Z"}
    base.update(over)
    return base


@pytest.mark.parametrize("mtype", ["Hold", "Release"])
def test_validate_accepts_hold_and_release_with_koli_conversion(mtype):
    """Kural: yeni türler geçerli; KOLI packSize ile adede çevrilir (1 KOLI = 12 adet)."""
    v = validate(raw(type=mtype), WAREHOUSES, PACKS)
    assert isinstance(v, ValidMovement)
    assert (v.type, v.quantity, v.quantity_units, v.unit_cost, v.to_warehouse_id) == (mtype, 1, 12, None, None)


@pytest.mark.parametrize("mtype", ["Hold", "Release"])
def test_validate_ignores_unit_cost_and_to_warehouse_for_hold_release(mtype):
    """Karar: Hold/Release'te gelen unitCost / toWarehouseId yok sayılır (bugünkü kuralla aynı).
    DB kısıtları (unit_cost ve to_warehouse_id Receipt/Transfer dışında NULL) bunu gerektirir."""
    v = validate(raw(type=mtype, unitCost=5, toWarehouseId="ist"), WAREHOUSES, PACKS)
    assert isinstance(v, ValidMovement)
    assert (v.unit_cost, v.to_warehouse_id) == (None, None)


@pytest.mark.parametrize("mtype", ["Hold", "Release"])
@pytest.mark.parametrize("qty", [0, -1])
def test_validate_rejects_non_positive_hold_release_quantity(mtype, qty):
    """Kural (Count dışı türler gibi): miktar pozitif olmalı; 0 yalnızca sayımda anlamlı."""
    assert isinstance(validate(raw(type=mtype, quantity=qty), WAREHOUSES, PACKS), Rejection)


def test_validate_rejects_hold_for_unknown_or_other_company_warehouse():
    """Kural: başka şirketin deposu için gelen hareket (Hold dahil) işlenmez."""
    assert isinstance(validate(raw(warehouseId="izm"), WAREHOUSES, PACKS), Rejection)


def test_validate_still_rejects_unknown_type():
    """Mevcut davranış: tanımsız tür reddedilir (yalnızca iki yeni tür eklendi)."""
    assert isinstance(validate(raw(type="Quarantine"), WAREHOUSES, PACKS), Rejection)


# ------------------------------------------------- kullanılabilir stok kuralı

@pytest.mark.parametrize("on_hand, reserved, quarantined, expected", [
    (100, 20, 30, 50),    # belgedeki örnek: 100 − 20 − 30
    (44, 0, 12, 32),      # belgedeki yanıt örneği
    (100, 0, 150, 0),     # karantina eldekini aşar -> 0 (Hold sınırlanmaz)
    (100, 80, 50, 0),     # önceki kabul + sonradan Hold -> 0, rezerv bozulmaz
    (-6, 0, 0, 0),        # eksi eldeki (borç) -> 0 (kırpma her durumda; kullanıcı kararı)
    (10, 0, 0, 10),       # karantina yoksa eski formül: eldeki − rezerve
])
def test_available_units_formula_and_clamp(on_hand, reserved, quarantined, expected):
    """Kural: kullanılabilir = eldeki − rezerve − karantina; sonuç eksiye düşerse 0."""
    from app.domain.availability import available_units
    assert available_units(on_hand, reserved, quarantined) == expected
