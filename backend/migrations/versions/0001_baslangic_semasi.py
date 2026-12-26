"""Başlangıç şeması: şirket ana verisi, hareketler, stok, teklifler

Revision ID: 0001
Revises:
Create Date: 2026-12-26
"""
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ---------------------------------------------------------------- ana veri
    op.execute(
        """
        CREATE TABLE companies (
            id                  text PRIMARY KEY,
            name                text NOT NULL,
            -- Anahtarın kendisi değil SHA-256 özeti saklanır.
            api_key_hash        text NOT NULL UNIQUE,
            min_margin_percent  numeric(5,2) NOT NULL CHECK (min_margin_percent >= 0)
        );

        CREATE TABLE warehouses (
            company_id  text NOT NULL REFERENCES companies(id),
            id          text NOT NULL,
            name        text NOT NULL,
            PRIMARY KEY (company_id, id)
        );

        CREATE TABLE products (
            company_id   text NOT NULL REFERENCES companies(id),
            sku          text NOT NULL,
            name         text NOT NULL,
            pack_size    integer NOT NULL CHECK (pack_size > 0),
            list_price   numeric(14,4) NOT NULL CHECK (list_price >= 0),
            vat_percent  numeric(5,2) NOT NULL CHECK (vat_percent >= 0),
            PRIMARY KEY (company_id, sku)
        );

        CREATE TABLE price_tiers (
            company_id        text NOT NULL,
            sku               text NOT NULL,
            min_quantity      integer NOT NULL CHECK (min_quantity >= 1),
            discount_percent  numeric(5,2) NOT NULL
                              CHECK (discount_percent >= 0 AND discount_percent <= 100),
            PRIMARY KEY (company_id, sku, min_quantity),
            FOREIGN KEY (company_id, sku) REFERENCES products(company_id, sku)
        );

        CREATE TABLE customers (
            company_id        text NOT NULL REFERENCES companies(id),
            id                text NOT NULL,
            name              text NOT NULL,
            discount_percent  numeric(5,2) NOT NULL
                              CHECK (discount_percent >= 0 AND discount_percent <= 100),
            PRIMARY KEY (company_id, id)
        );
        """
    )

    # --------------------------------------------------------------- hareketler
    op.execute(
        """
        CREATE TABLE movements (
            id               bigserial PRIMARY KEY,
            company_id       text NOT NULL REFERENCES companies(id),
            movement_id      text NOT NULL,
            type             text NOT NULL
                             CHECK (type IN ('Receipt', 'Issue', 'Transfer', 'Count')),
            warehouse_id     text NOT NULL,
            to_warehouse_id  text,
            sku              text NOT NULL,
            quantity         bigint NOT NULL,
            unit             text NOT NULL CHECK (unit IN ('ADET', 'KOLI')),
            -- Kayıt anındaki adet karşılığı (quantity x packSize ya da quantity).
            quantity_units   bigint NOT NULL,
            -- Bildirilen birimin (adet veya koli) maliyeti; yalnızca Receipt'te dolu.
            unit_cost        numeric(18,6),
            occurred_at      timestamptz NOT NULL,
            received_at      timestamptz NOT NULL DEFAULT now(),

            -- Aynı movementId yalnızca bir kez işlenir: tekrar koruması DB'de.
            CONSTRAINT uq_movements_company_movement UNIQUE (company_id, movement_id),
            FOREIGN KEY (company_id, warehouse_id) REFERENCES warehouses(company_id, id),
            FOREIGN KEY (company_id, to_warehouse_id) REFERENCES warehouses(company_id, id),
            FOREIGN KEY (company_id, sku) REFERENCES products(company_id, sku),

            CONSTRAINT ck_movements_quantity CHECK (
                (type = 'Count' AND quantity >= 0 AND quantity_units >= 0)
                OR (type <> 'Count' AND quantity > 0 AND quantity_units > 0)
            ),
            CONSTRAINT ck_movements_unit_cost CHECK (
                (type = 'Receipt' AND unit_cost IS NOT NULL AND unit_cost >= 0)
                OR (type <> 'Receipt' AND unit_cost IS NULL)
            ),
            CONSTRAINT ck_movements_transfer CHECK (
                (type = 'Transfer' AND to_warehouse_id IS NOT NULL
                                   AND to_warehouse_id <> warehouse_id)
                OR (type <> 'Transfer' AND to_warehouse_id IS NULL)
            )
        );

        -- Yeniden hesap sorgusu: bir şirketteki bir ürünün tüm hareketleri, occurredAt sırasıyla.
        CREATE INDEX ix_movements_replay
            ON movements (company_id, sku, occurred_at, movement_id);

        -- İşlenemeyen hareketler (bilinmeyen depo/ürün, başka şirketin deposu, hatalı alan).
        -- Denetim izi içindir; stoğu hiçbir şekilde etkilemez.
        CREATE TABLE rejected_movements (
            id           bigserial PRIMARY KEY,
            company_id   text NOT NULL REFERENCES companies(id),
            movement_id  text,
            reason       text NOT NULL,
            payload      jsonb NOT NULL,
            received_at  timestamptz NOT NULL DEFAULT now()
        );

        -- Yeniden hesap kuyruğu: (şirket, sku) başına en fazla bir bekleyen iş.
        CREATE TABLE recalc_jobs (
            company_id    text NOT NULL,
            sku           text NOT NULL,
            requested_at  timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (company_id, sku),
            FOREIGN KEY (company_id, sku) REFERENCES products(company_id, sku)
        );
        CREATE INDEX ix_recalc_jobs_requested_at ON recalc_jobs (requested_at);
        """
    )

    # -------------------------------------------------------------------- stok
    op.execute(
        """
        -- Hareketlerden türetilmiş güncel stok. on_hand/stock_value/movement_count
        -- işleyici tarafından yeniden yazılır; reserved yalnızca kabul/iptal ile değişir.
        CREATE TABLE stock_levels (
            company_id      text NOT NULL,
            warehouse_id    text NOT NULL,
            sku             text NOT NULL,
            on_hand         bigint NOT NULL DEFAULT 0,
            reserved        bigint NOT NULL DEFAULT 0 CHECK (reserved >= 0),
            stock_value     numeric(18,2) NOT NULL DEFAULT 0,
            movement_count  integer NOT NULL DEFAULT 0 CHECK (movement_count >= 0),
            updated_at      timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (company_id, warehouse_id, sku),
            FOREIGN KEY (company_id, warehouse_id) REFERENCES warehouses(company_id, id),
            FOREIGN KEY (company_id, sku) REFERENCES products(company_id, sku)
        );

        -- Depoda kalan FIFO partileri (seq küçük = eski). Teklif maliyeti bunlardan hesaplanır.
        -- Birim maliyet kesin kesir olarak saklanır: unit_cost_num / unit_cost_den.
        CREATE TABLE stock_layers (
            company_id     text NOT NULL,
            warehouse_id   text NOT NULL,
            sku            text NOT NULL,
            seq            integer NOT NULL,
            quantity       bigint NOT NULL CHECK (quantity > 0),
            unit_cost_num  numeric(38,0) NOT NULL CHECK (unit_cost_num >= 0),
            unit_cost_den  numeric(38,0) NOT NULL CHECK (unit_cost_den > 0),
            PRIMARY KEY (company_id, warehouse_id, sku, seq),
            FOREIGN KEY (company_id, warehouse_id, sku)
                REFERENCES stock_levels(company_id, warehouse_id, sku) ON DELETE CASCADE
        );
        """
    )

    # ---------------------------------------------------------------- teklifler
    op.execute(
        """
        CREATE TABLE quotes (
            company_id         text NOT NULL,
            quote_id           text NOT NULL,
            customer_id        text NOT NULL,
            warehouse_id       text NOT NULL,
            status             text NOT NULL DEFAULT 'Open'
                               CHECK (status IN ('Open', 'Accepted', 'Cancelled')),
            requires_approval  boolean NOT NULL,
            net_total          numeric(14,2) NOT NULL,
            vat_total          numeric(14,2) NOT NULL,
            grand_total        numeric(14,2) NOT NULL,
            created_at         timestamptz NOT NULL DEFAULT now(),
            updated_at         timestamptz NOT NULL DEFAULT now(),
            -- Aynı quoteId ikinci teklif oluşturmaz: tekrar koruması DB'de.
            PRIMARY KEY (company_id, quote_id),
            FOREIGN KEY (company_id, customer_id) REFERENCES customers(company_id, id),
            FOREIGN KEY (company_id, warehouse_id) REFERENCES warehouses(company_id, id),
            -- Onay gerektiren teklif kabul edilemez.
            CONSTRAINT ck_quotes_approval_not_accepted
                CHECK (NOT (requires_approval AND status = 'Accepted')),
            CONSTRAINT ck_quotes_totals CHECK (grand_total = net_total + vat_total)
        );
        CREATE INDEX ix_quotes_company_created ON quotes (company_id, created_at DESC);

        -- Teklif oluştuğu anda sabitlenen satırlar (fiyat, indirim, maliyet o anki hâliyle).
        CREATE TABLE quote_lines (
            company_id                 text NOT NULL,
            quote_id                   text NOT NULL,
            line_no                    integer NOT NULL CHECK (line_no >= 1),
            sku                        text NOT NULL,
            quantity                   bigint NOT NULL CHECK (quantity > 0),
            unit                       text NOT NULL CHECK (unit IN ('ADET', 'KOLI')),
            quantity_units             bigint NOT NULL CHECK (quantity_units > 0),
            list_price                 numeric(14,4) NOT NULL,
            tier_discount_percent      numeric(5,2) NOT NULL,
            customer_discount_percent  numeric(5,2) NOT NULL,
            vat_percent                numeric(5,2) NOT NULL,
            net                        numeric(14,2) NOT NULL,
            -- Bilgi amaçlı, 4 haneye yuvarlanmış FIFO maliyeti (karar kesin değerle verilir).
            cost                       numeric(18,4),
            margin_ok                  boolean NOT NULL,
            stock_ok                   boolean NOT NULL,
            PRIMARY KEY (company_id, quote_id, line_no),
            FOREIGN KEY (company_id, quote_id)
                REFERENCES quotes(company_id, quote_id) ON DELETE CASCADE,
            FOREIGN KEY (company_id, sku) REFERENCES products(company_id, sku)
        );
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS quote_lines;
        DROP TABLE IF EXISTS quotes;
        DROP TABLE IF EXISTS stock_layers;
        DROP TABLE IF EXISTS stock_levels;
        DROP TABLE IF EXISTS recalc_jobs;
        DROP TABLE IF EXISTS rejected_movements;
        DROP TABLE IF EXISTS movements;
        DROP TABLE IF EXISTS customers;
        DROP TABLE IF EXISTS price_tiers;
        DROP TABLE IF EXISTS products;
        DROP TABLE IF EXISTS warehouses;
        DROP TABLE IF EXISTS companies;
        """
    )
