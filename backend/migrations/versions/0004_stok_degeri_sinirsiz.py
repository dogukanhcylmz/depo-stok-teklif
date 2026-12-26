"""stock_levels.stock_value: numeric(18,2) -> ölçeksiz numeric

Neden: hareket doğrulaması tek girişte 10^9 adet ve
10^8 TL birim maliyeti kabul ediyor (movement_input sınırları). Bunların çarpımı
10^17 TL stok değeri üretir; numeric(18,2) en fazla ~10^16 taşır. Sonuç: hareket
2xx ile kaydediliyor ama yeniden hesap her seferinde NumericValueOutOfRange ile
düşüyor, o ürünün stoğu bir daha güncellenmiyor ve teklif/kabul 500 dönüyordu.
Kabul edilen her girdinin sonucu saklanabilmeli: sınır sütundan kaldırılır.
Değer uygulamada 2 haneye yuvarlanıp yazılır (yuvarlama domain/money.py'de),
yani ölçek pratikte yine 2'dir.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-26
"""
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE stock_levels ALTER COLUMN stock_value TYPE numeric")


def downgrade() -> None:
    op.execute("ALTER TABLE stock_levels ALTER COLUMN stock_value TYPE numeric(18,2)")
