"""Karantina (değişiklik talebi, 27.12): Hold/Release hareket türleri + stock_levels.quarantined

Talep: degisiklik-talebi/KARANTINA.md.

1) movements.type CHECK'ine 'Hold' ve 'Release' eklenir.
   0001'de kısıt sütun üzerinde adsız yazılmıştı; PostgreSQL'in verdiği ad
   `movements_type_check`. Eski kısıt düşürülüp diğer kısıtlar gibi `ck_` önekli
   adla yeniden eklenir.
   Diğer kısıtlar yeni türleri değişiklik gerekmeden doğru kapsıyor:
   - ck_movements_quantity: Count dışı her tür için quantity > 0 → Hold/Release de pozitif.
   - ck_movements_unit_cost: Receipt dışında unit_cost NULL → doğrulayıcı zaten yok sayıyor.
   - ck_movements_transfer: Transfer dışında to_warehouse_id NULL.

2) stock_levels.quarantined: o depodaki ürünün karantinadaki adedi.
   - on_hand gibi hareketlerden TÜRER: yeniden hesap (FIFO replay) yazar; reserved'ın
     aksine kalıcı kaynak değildir.
   - Neden stock_levels'ta (ayrı tablo değil): teklif kabulü bu satırı zaten FOR UPDATE ile
     kilitliyor. Karantina aynı satırda olunca kabul, yeniden hesabın yazdığı güncel karantinayı
     kilit altında görür; yeni bir kilit/eşzamanlılık kuralı gerekmez.
   - CHECK (>= 0): Release fazlaysa karantina 0'a iner (Kural), asla eksi olmaz.
   - DEFAULT 0: mevcut verilerde Hold yok → 0 doğru, geri doldurma/yeniden hesap gerekmez.
     PostgreSQL 11+ sabit varsayılanlı sütun eklemede tabloyu yeniden yazmaz (anlık).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-27
"""
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE movements DROP CONSTRAINT movements_type_check")
    op.execute(
        """
        ALTER TABLE movements ADD CONSTRAINT ck_movements_type
            CHECK (type IN ('Receipt', 'Issue', 'Transfer', 'Count', 'Hold', 'Release'))
        """
    )
    op.execute(
        """
        ALTER TABLE stock_levels
            ADD COLUMN quarantined bigint NOT NULL DEFAULT 0,
            ADD CONSTRAINT ck_stock_levels_quarantined CHECK (quarantined >= 0)
        """
    )


def downgrade() -> None:
    # Bilerek veri silinmez: Hold/Release hareketi varsa eski kısıt eklenemez ve geri alma
    # hata verir. Karantina kayıtlarını sessizce yok etmek yerine elle karar verilmeli.
    op.execute("ALTER TABLE stock_levels DROP COLUMN quarantined")
    op.execute("ALTER TABLE movements DROP CONSTRAINT ck_movements_type")
    op.execute(
        """
        ALTER TABLE movements ADD CONSTRAINT movements_type_check
            CHECK (type IN ('Receipt', 'Issue', 'Transfer', 'Count'))
        """
    )
