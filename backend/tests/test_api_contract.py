"""HTTP sözleşmesi testleri: gerçek FastAPI uygulaması üzerinden, veritabanı olmadan.

Kimlik bağımlılığı (current_company) test şirketiyle değiştirilir; böylece
yanıtın gerçekten hangi biçimde çıktığı uçtan uca sınanır. test_json_response.py
yalnızca yanıt sınıfını tek başına sınıyordu ve FastAPI'nin araya giren
dönüşümünü (Decimal -> "15.00") yakalayamamıştı.
"""
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.api.deps import current_company
from app.domain.company import Company
from app.main import app

TEST_COMPANY = Company(id="sirket-test", name="Test A.Ş.", min_margin_percent=Decimal("15.00"))


@pytest.fixture
def client():
    app.dependency_overrides[current_company] = lambda: TEST_COMPANY
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def test_decimal_fields_are_json_numbers_on_real_endpoint(client):
    """Kural (API sözleşmesi): para/yüzde alanları JSON'da sayıdır, metin değil."""
    response = client.get("/me")
    assert response.status_code == 200
    assert '"minMarginPercent":15.00' in response.text  # tırnaksız, birebir


def test_missing_api_key_is_401():
    """Kural: geçersiz/eksik anahtar 401 alır (bağımlılık değiştirilmeden)."""
    response = TestClient(app).get("/me")
    assert response.status_code == 401
