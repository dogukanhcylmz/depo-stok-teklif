"""quote_lines.cost: numeric(18,4) -> ölçeksiz numeric

Neden: satır maliyeti depodaki partilerden gelir; stok değeri numeric(18,2)
(~10^16) olabildiği için 4 haneli maliyet numeric(18,4) sınırını (~10^14) aşıp
teklif oluşturmayı 500 ile düşürebilirdi. Değer uygulamada 4 haneye yuvarlanıp
yazılır (bilgi amaçlıdır; onay kararı kesin kesirle verilir), sütun yalnızca
büyüklük sınırını kaldırır. Aynı yaklaşım için bkz. 0002 (movements.unit_cost).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-26
"""
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE quote_lines ALTER COLUMN cost TYPE numeric")


def downgrade() -> None:
    op.execute("ALTER TABLE quote_lines ALTER COLUMN cost TYPE numeric(18,4)")
