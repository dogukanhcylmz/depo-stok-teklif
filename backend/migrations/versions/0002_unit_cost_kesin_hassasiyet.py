"""movements.unit_cost: sabit ölçekten (numeric(18,6)) sınırsız numeric'e

Neden: numeric(18,6) 6 haneden uzun maliyeti yazarken PostgreSQL SESSİZCE
yuvarlıyordu (0.1234567 -> 0.123457). Bu, "stok değeri yalnızca en sonda
yuvarlanır" kuralını ihlal eder (100000 x 0.1234567
-> 12345.70, doğrusu 12345.67). Ölçeksiz numeric değeri olduğu gibi saklar.
Aşırı hassasiyet uygulamada reddedilir (movement_input.MAX_COST_DECIMALS = 12),
böylece sütun sınırsız ama girdi sınırlı.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-26
"""
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE movements ALTER COLUMN unit_cost TYPE numeric")


def downgrade() -> None:
    op.execute("ALTER TABLE movements ALTER COLUMN unit_cost TYPE numeric(18,6)")
