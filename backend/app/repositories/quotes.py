"""Teklif kayıtları: quotes (başlık) ve quote_lines (sabitlenmiş satırlar).

Teklif oluştuğu anda sabitlenir: fiyat, indirimler, KDV oranı ve maliyet satıra
o anki hâliyle yazılır; sonraki okuma bunları yeniden hesaplamaz, olduğu gibi döner.
Her sorgu company_id ile sınırlıdır (şirket ayrımı).
"""
from __future__ import annotations

from sqlalchemy import Connection, text

from app.domain.money import round_half_up
from app.domain.pricing import PricedQuote

_QUOTE_COLUMNS = """
    quote_id, customer_id, warehouse_id, status, requires_approval,
    net_total, vat_total, grand_total, created_at, updated_at
"""


def get(conn: Connection, company_id: str, quote_id: str, *, for_update: bool = False) -> dict | None:
    """Teklif başlığı; yoksa (veya başka şirketinse) None.

    for_update=True: satır transaction sonuna kadar kilitlenir. Kabul ve iptal
    aynı teklif üzerinde bu kilitle sıraya girer; böylece aynı teklif için iki
    eşzamanlı kabul stoğu iki kez ayıramaz (ikincisi kilidi bekler, sonra
    durumu "Accepted" görür ve hiçbir şey yapmadan döner).
    """
    lock = " FOR UPDATE" if for_update else ""
    row = conn.execute(
        text(f"SELECT {_QUOTE_COLUMNS} FROM quotes "
             f"WHERE company_id = :c AND quote_id = :q{lock}"),
        {"c": company_id, "q": quote_id},
    ).first()
    return None if row is None else row._asdict()


def get_lines(conn: Connection, company_id: str, quote_id: str) -> list[dict]:
    """Teklifin satırları, istekteki sırayla (line_no). Birincil anahtar indeksiyle okunur."""
    rows = conn.execute(
        text(
            """
            SELECT line_no, sku, quantity, unit, quantity_units, list_price,
                   tier_discount_percent, customer_discount_percent, vat_percent,
                   net, cost, margin_ok, stock_ok
              FROM quote_lines
             WHERE company_id = :c AND quote_id = :q
             ORDER BY line_no
            """
        ),
        {"c": company_id, "q": quote_id},
    ).all()
    return [r._asdict() for r in rows]


def insert(conn: Connection, company_id: str, quote_id: str, customer_id: str,
           warehouse_id: str, priced: PricedQuote) -> bool:
    """Teklifi ve satırlarını yazar. Aynı quoteId zaten varsa hiçbir şey yazmaz.

    Kural: aynı quoteId ile gelen ikinci istek yeni teklif oluşturmaz. Koruma
    birincil anahtardadır (company_id, quote_id): iki API kopyası aynı teklifi aynı
    anda yazmaya çalışırsa ikinci INSERT birincinin commit'ini bekler, sonra
    çakışmayı görüp DO NOTHING ile döner. Çağıran False alınca mevcut teklifi okur.

    Dönüş: teklif bu çağrıyla oluşturulduysa True.
    """
    created = conn.execute(
        text(
            """
            INSERT INTO quotes (company_id, quote_id, customer_id, warehouse_id,
                                requires_approval, net_total, vat_total, grand_total)
            VALUES (:c, :q, :customer, :w, :approval, :net, :vat, :grand)
            ON CONFLICT (company_id, quote_id) DO NOTHING
            RETURNING quote_id
            """
        ),
        {"c": company_id, "q": quote_id, "customer": customer_id, "w": warehouse_id,
         "approval": priced.requires_approval, "net": priced.net_total,
         "vat": priced.vat_total, "grand": priced.grand_total},
    ).first()
    if created is None:
        return False

    for line_no, line in enumerate(priced.lines, start=1):
        conn.execute(
            text(
                """
                INSERT INTO quote_lines (company_id, quote_id, line_no, sku, quantity, unit,
                                         quantity_units, list_price, tier_discount_percent,
                                         customer_discount_percent, vat_percent, net, cost,
                                         margin_ok, stock_ok)
                VALUES (:c, :q, :n, :sku, :qty, :unit, :units, :price, :tier, :cust,
                        :vat, :net, :cost, :margin_ok, :stock_ok)
                """
            ),
            {"c": company_id, "q": quote_id, "n": line_no, "sku": line.sku,
             "qty": line.quantity, "unit": line.unit, "units": line.quantity_units,
             "price": line.list_price, "tier": line.tier_discount_percent,
             "cust": line.customer_discount_percent, "vat": line.vat_percent,
             "net": line.net,
             # Bilgi amaçlı (ekran/denetim); onay kararı kesin kesirle verildi.
             "cost": round_half_up(line.cost, 4),
             "margin_ok": line.margin_ok, "stock_ok": line.stock_ok},
        )
    return True


def set_status(conn: Connection, company_id: str, quote_id: str, status: str) -> None:
    """Durumu değiştirir (çağıran satırı önceden get(for_update=True) ile kilitlemiş olmalı).

    Onay gerektiren teklifin Accepted olması ayrıca DB'de
    ck_quotes_approval_not_accepted kısıtıyla engellenir.
    """
    conn.execute(
        text(
            """
            UPDATE quotes SET status = :s, updated_at = now()
             WHERE company_id = :c AND quote_id = :q
            """
        ),
        {"s": status, "c": company_id, "q": quote_id},
    )


def list_recent(conn: Connection, company_id: str, status: str | None, limit: int) -> list[dict]:
    """Şirketin teklifleri, en yeni önce (teklif listesi ekranı).

    En sık çalışan okumalardan biri: ix_quotes_company_created
    (company_id, created_at DESC) indeksi filtreyi ve sıralamayı karşılar;
    LIMIT ile yalnızca ilk N satır okunur.
    """
    rows = conn.execute(
        text(
            f"""
            SELECT {_QUOTE_COLUMNS}
              FROM quotes
             WHERE company_id = :c
               AND (CAST(:s AS text) IS NULL OR status = :s)
             ORDER BY created_at DESC, quote_id
             LIMIT :limit
            """
        ),
        {"c": company_id, "s": status, "limit": limit},
    ).all()
    return [r._asdict() for r in rows]
