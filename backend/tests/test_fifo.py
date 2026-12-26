"""FIFO motorunun saf birim testleri (veritabanı gerekmez)."""
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

from app.domain.fifo import Layer, Movement, fifo_cost, replay
from app.domain.money import round_half_up, to_fraction

PAKET = Path(__file__).resolve().parents[2] / "baslangic-paketi"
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


def value(stocks, wh) -> Decimal:
    return round_half_up(stocks[wh].value)


# ----------------------------------------------------------- görev belgesi

def test_document_transfer_example():
    """Ankara: 10@4 sonra 10@6; İstanbul'a 12 -> Ankara 8 (48), İstanbul 12 (52)."""
    s = replay([
        receipt("r1", "ank", 10, 4, t(0)),
        receipt("r2", "ank", 10, 6, t(1)),
        transfer("x1", "ank", "ist", 12, t(2)),
    ])
    assert (s["ank"].on_hand, value(s, "ank")) == (8, Decimal("48.00"))
    assert (s["ist"].on_hand, value(s, "ist")) == (12, Decimal("52.00"))
    # Partiler kaynaktaki sıralarını koruyarak girer: önce 10@4, sonra 2@6.
    assert [(l.quantity, l.unit_cost) for l in s["ist"].layers] == [(10, 4), (2, 6)]


def _sample_movements():
    seed = json.loads((PAKET / "seed.json").read_text(encoding="utf-8"), parse_float=Decimal)
    packs = {p["sku"]: p["packSize"] for p in seed["companies"][0]["products"]}
    raw = json.loads((PAKET / "ornek" / "movements.json").read_text(encoding="utf-8"),
                     parse_float=Decimal)
    by_sku: dict[str, list[Movement]] = {}
    for m in raw:
        mult = packs[m["sku"]] if m["unit"] == "KOLI" else 1
        cost = None
        if m["type"] == "Receipt":
            cost = to_fraction(m["unitCost"]) / mult
        by_sku.setdefault(m["sku"], []).append(Movement(
            movement_id=m["movementId"], type=m["type"], warehouse_id=m["warehouseId"],
            to_warehouse_id=m.get("toWarehouseId"), quantity_units=m["quantity"] * mult,
            occurred_at=datetime.fromisoformat(m["occurredAt"].replace("Z", "+00:00")),
            unit_cost=cost,
        ))
    return by_sku


def test_sample_package_expected_stock():
    """ornek/movements.json (karışık sıra + tekrar) -> expected-stock.json."""
    by_sku = _sample_movements()
    expected = json.loads((PAKET / "ornek" / "expected-stock.json").read_text(encoding="utf-8"),
                          parse_float=Decimal)
    results = {sku: replay(ms) for sku, ms in by_sku.items()}
    for e in expected:
        st = results[e["sku"]][e["warehouseId"]]
        assert st.on_hand == e["onHand"], e
        assert round_half_up(st.value) == e["stockValue"], e
        assert st.movement_count == e["movementCount"], e


def test_sample_result_independent_of_arrival_order():
    by_sku = _sample_movements()
    for ms in by_sku.values():
        a = replay(ms)
        b = replay(list(reversed(ms)))
        assert {k: (v.on_hand, v.value) for k, v in a.items()} == \
               {k: (v.on_hand, v.value) for k, v in b.items()}


# ------------------------------------------------------------- sıralama

def test_late_movement_recalculates_by_occurred_at():
    """Geç gelen, eskiye tarihli giriş FIFO sırasını değiştirir."""
    early = [receipt("r2", "w", 10, 6, t(2)), issue("i1", "w", 5, t(3))]
    s = replay(early)
    assert value(s, "w") == Decimal("30.00")            # 5@6
    s = replay(early + [receipt("r1", "w", 10, 4, t(1))])  # sonradan gelen, daha önce olmuş
    assert s["w"].on_hand == 15
    assert value(s, "w") == Decimal("80.00")            # çıkış 4'lükten: 5@4 + 10@6


def test_same_occurred_at_tie_broken_by_movement_id():
    at = t(1)
    ms = [receipt("b", "w", 10, 6, at), receipt("a", "w", 10, 4, at), issue("z", "w", 10, t(2))]
    s = replay(ms)
    assert value(s, "w") == Decimal("60.00")  # "a" (4 TL) önce girdi, önce çıktı


def test_duplicate_movement_id_processed_once():
    r = receipt("r1", "w", 10, 4, t(1))
    s = replay([r, r, r])
    assert s["w"].on_hand == 10
    assert s["w"].movement_count == 1


# ------------------------------------------------------- eksi stok / borç

def test_issue_before_receipt_is_not_rejected_and_settles_later():
    s = replay([issue("i1", "w", 4, t(1))])
    assert s["w"].on_hand == -4
    assert value(s, "w") == Decimal("0.00")
    s = replay([issue("i1", "w", 4, t(1)), receipt("r1", "w", 10, 5, t(2))])
    assert s["w"].on_hand == 6
    assert value(s, "w") == Decimal("30.00")  # borç girişin ilk 4 adedini tüketti


def test_transfer_with_insufficient_source_moves_shortfall_at_last_cost():
    s = replay([
        receipt("r1", "a", 3, 5, t(1)),
        issue("i1", "a", 3, t(2)),
        transfer("x1", "a", "b", 4, t(3)),
    ])
    assert s["a"].on_hand == -4
    assert s["b"].on_hand == 4
    assert value(s, "b") == Decimal("20.00")


# ------------------------------------------------------------------ sayım

def test_count_shortage_is_deducted_fifo():
    s = replay([
        receipt("r1", "w", 10, 4, t(1)),
        receipt("r2", "w", 10, 6, t(2)),
        count("c1", "w", 15, t(3)),
    ])
    assert s["w"].on_hand == 15
    assert value(s, "w") == Decimal("80.00")  # 5@4 düştü: 5@4 + 10@6


def test_count_surplus_uses_newest_remaining_layer_cost():
    s = replay([
        receipt("r1", "w", 10, 4, t(1)),
        receipt("r2", "w", 10, 6, t(2)),
        count("c1", "w", 23, t(3)),
    ])
    assert s["w"].on_hand == 23
    assert value(s, "w") == Decimal("118.00")  # 10@4 + 10@6 + 3@6


def test_count_surplus_with_empty_warehouse_uses_last_known_cost():
    s = replay([
        receipt("r1", "w", 5, 7, t(1)),
        issue("i1", "w", 5, t(2)),
        count("c1", "w", 2, t(3)),
    ])
    assert value(s, "w") == Decimal("14.00")


def test_count_surplus_without_any_cost_history_is_zero():
    s = replay([count("c1", "w", 3, t(1))])
    assert s["w"].on_hand == 3
    assert value(s, "w") == Decimal("0.00")


def test_count_clears_deficit():
    s = replay([issue("i1", "w", 4, t(1)), count("c1", "w", 2, t(2))])
    assert s["w"].on_hand == 2


def test_count_equal_still_counts_as_movement():
    s = replay([receipt("r1", "w", 5, 7, t(1)), count("c1", "w", 5, t(2))])
    assert s["w"].on_hand == 5
    assert s["w"].movement_count == 2


# ---------------------------------------------------------- değer / maliyet

def test_value_rounded_only_at_the_end():
    # 1/3'lük maliyetler: ara yuvarlama yapılsa 3 x 0.33 = 0.99 olurdu.
    s = replay([receipt("r1", "w", 3, Fraction(1, 3), t(1))])
    assert value(s, "w") == Decimal("1.00")


def test_fifo_cost_does_not_mutate_and_reports_shortfall():
    layers = [Layer(10, Fraction(4)), Layer(10, Fraction(6))]
    assert fifo_cost(layers, 12) == (Fraction(52), 0)
    assert fifo_cost(layers, 25) == (Fraction(100), 5)
    assert [l.quantity for l in layers] == [10, 10]


@pytest.mark.parametrize("bad", [
    Movement("x", "Transfer", "w", 1, T0, to_warehouse_id="w"),
    Movement("x", "Receipt", "w", 1, T0),
    Movement("x", "Lost", "w", 1, T0),
])
def test_invalid_movements_raise(bad):
    with pytest.raises(ValueError):
        replay([bad])
