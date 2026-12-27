"""Stok ekranı hareket özeti: GET /stock/{warehouseId}/{sku}/movements.

Kural: özet, stok yanıtındaki movementCount ile AYNI tanımı kullanır (deponun kendi
hareketleri + bu depoya gelen transferler; aynı movementId tek kayıt). Başka şirketin
deposu/ürünü 404.
"""
import json
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import movements, stock
from app.services.errors import NotFound
from tests.test_movements_db import SIRKET_A, SIRKET_B, drain, issue, receipt
from tests.test_quotes_db import KEY_A, KEY_B, load_samples


@pytest.fixture
def client(db):
    return TestClient(app)


def test_history_total_matches_movement_count_for_every_sample_row(db):
    """Kural: özetin toplamı her depo/ürün için movementCount ile aynı (tekrarlar dahil
    örnek paket: tekrar gelen hareket bir kez sayılır, transfer iki depoda sayılır)."""
    load_samples()
    for wh in ("ank", "ist"):
        for row in stock.list_stock(SIRKET_A, wh):
            history = stock.movement_history(SIRKET_A, wh, row["sku"])
            assert history["total"] == row["movementCount"], (wh, row["sku"])
            assert len(history["movements"]) == row["movementCount"]


def test_history_newest_first_with_transfer_direction_per_warehouse(db):
    """Transfer kaynak depoda "out", hedef depoda "in" olarak görünür; liste en yeniden eskiye."""
    movements.ingest(SIRKET_A, [
        receipt("h-r1", "ank", 10, "4", "2026-11-01T08:00:00Z"),
        {"movementId": "h-t1", "type": "Transfer", "warehouseId": "ank", "toWarehouseId": "ist",
         "sku": "CVT-100", "quantity": 4, "unit": "ADET", "occurredAt": "2026-11-02T08:00:00Z"},
        issue("h-i1", "ank", 1, "2026-11-03T08:00:00Z"),
    ])
    drain()
    ank = stock.movement_history(SIRKET_A, "ank", "CVT-100")
    assert [m["movementId"] for m in ank["movements"]] == ["h-i1", "h-t1", "h-r1"]
    assert ank["movements"][1]["direction"] == "out"
    assert ank["byType"] == {"Receipt": 1, "TransferOut": 1, "Issue": 1}
    # Mal girişinin maliyeti bildirilen birim için; sayı olarak döner.
    assert ank["movements"][2]["unitCost"] == Decimal("4")

    ist = stock.movement_history(SIRKET_A, "ist", "CVT-100")
    assert [(m["movementId"], m["direction"]) for m in ist["movements"]] == [("h-t1", "in")]
    assert ist["byType"] == {"TransferIn": 1}


def test_history_includes_quarantine_movements(db):
    """Karantina hareketleri (Hold/Release) de özette görünür ve hareket sayısına girer."""
    movements.ingest(SIRKET_A, [
        receipt("q-r1", "ist", 10, "1", "2026-11-01T08:00:00Z"),
        {"movementId": "q-h1", "type": "Hold", "warehouseId": "ist", "sku": "CVT-100",
         "quantity": 1, "unit": "KOLI", "occurredAt": "2026-11-02T08:00:00Z"},
    ])
    drain()
    history = stock.movement_history(SIRKET_A, "ist", "CVT-100")
    hold = history["movements"][0]
    assert (hold["type"], hold["quantity"], hold["unit"], hold["quantityUnits"], hold["unitCost"]) == \
           ("Hold", 1, "KOLI", 12, None)
    assert history["byType"] == {"Receipt": 1, "Hold": 1}


def test_history_for_product_without_movements_is_empty(db):
    """Hareketi olmayan geçerli ürün: boş özet (hata değil)."""
    history = stock.movement_history(SIRKET_A, "ist", "KLM-025")
    assert (history["total"], history["byType"], history["movements"]) == (0, {}, [])


def test_history_other_company_is_404(client):
    """Kural: şirket başka şirketin kaydını göremez -> 404 (servis ve HTTP)."""
    load_samples()
    with pytest.raises(NotFound):
        stock.movement_history(SIRKET_B, "ank", "CVT-100")
    assert client.get("/stock/ank/CVT-100/movements", headers=KEY_B).status_code == 404
    assert client.get("/stock/ank/YOK-1/movements", headers=KEY_A).status_code == 404
    assert client.get("/stock/ank/CVT-100/movements").status_code == 401


def test_history_over_http_shape_and_numbers(client):
    """HTTP yanıtı: sayılar JSON'da sayı, tarih ISO-8601; ürün/depo ayrımı bozulmaz."""
    load_samples()
    r = client.get("/stock/ank/CVT-100/movements", headers=KEY_A)
    assert r.status_code == 200
    data = json.loads(r.text, parse_float=Decimal)
    assert set(data) == {"warehouseId", "sku", "total", "byType", "limit", "movements"}
    assert data["total"] == 5   # expected-stock.json: ank/CVT-100 movementCount 5
    first = data["movements"][0]
    assert set(first) == {"movementId", "type", "direction", "warehouseId", "toWarehouseId",
                          "quantity", "unit", "quantityUnits", "unitCost", "occurredAt"}
    assert isinstance(first["quantity"], int) and "T" in first["occurredAt"]
