"""Teklif senaryoları: oluşturma, okuma, listeleme, kabul (rezervasyon) ve iptal.

Fiyat kuralları `domain/pricing.py`'dedir (saf); bu modül veriyi okuyup oraya
verir, sonucu sabitler ve kabul/iptalde stok rezervini transaction içinde yönetir.

Eşzamanlılık özeti (iki API kopyası, aynı veritabanı; bellekte durum yok):
- Aynı quoteId: quotes birincil anahtarı + ON CONFLICT DO NOTHING -> tek teklif.
- Aynı teklife eşzamanlı kabul/iptal: teklif satırı FOR UPDATE ile kilitlenir;
  ikinci istek bekler, güncel durumu görür (tekrar çağrı stoğu ikinci kez etkilemez).
- Farklı tekliflerin aynı ürünü kabulü: stok satırları sku sırasıyla FOR UPDATE ile
  kilitlenir; ikinci kabul birincinin ayırdığı miktarı görerek karar verir. Bekleme
  hata değildir: stok yetiyorsa ikinci kabul de başarılı olur (gereksiz 409 yok).
"""
from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction

from app.db import engine
from app.domain.availability import available_units
from app.domain.company import Company
from app.domain.fifo import Layer
from app.domain.text import is_storable
from app.domain.pricing import (
    LineInput,
    PricedQuote,
    PricingError,
    ProductPrice,
    StockPosition,
    price_quote,
)
from app.repositories import catalog, events, quotes, stock
from app.services import recalc
from app.services.errors import Conflict, Invalid, NotFound

log = logging.getLogger(__name__)

OPEN, ACCEPTED, CANCELLED = "Open", "Accepted", "Cancelled"
STATUSES = (OPEN, ACCEPTED, CANCELLED)
MAX_LIST_LIMIT = 500


@dataclass(frozen=True)
class CreateResult:
    """Oluşturma sonucu: teklif (API biçiminde) ve bu istekle mi oluşturulduğu."""

    quote: dict
    created: bool


# ----------------------------------------------------------------- oluşturma

def create_quote(company: Company, quote_id: str, customer_id: str, warehouse_id: str,
                 lines: list[LineInput]) -> CreateResult:
    """Teklifi hesaplar ve sabitler; aynı quoteId varsa İLK teklifi döner.

    Kural: aynı quoteId ile gelen ikinci istek yeni teklif oluşturmaz, ilk teklifi
    döner. Varsayım: ikinci isteğin gövdesi farklı olsa bile ilk teklif döner
    (gövde karşılaştırılmaz; quoteId tekrar anahtarıdır).
    Varsayım: gövdedeki depo/alıcı/ürün bu şirkete ait değilse 422 (Invalid); 404
    yalnızca adresteki kaynak (GET /quotes/{id}) için kullanılır. Başka şirketin
    kaydının varlığı her iki durumda da sızdırılmaz.
    """
    _validate_text(quote_id, customer_id, warehouse_id, [line.sku for line in lines])

    existing = _read(company.id, quote_id)
    if existing is not None:
        return CreateResult(existing, created=False)

    skus = sorted({line.sku for line in lines})
    # Hareketi kaydedilmiş ama işleyicinin henüz hesaplamadığı ürün varsa önce o
    # hesaplanır: maliyet ve eldeki miktar teklif anındaki gerçek duruma göre olsun.
    _refresh_stock(company.id, skus)

    priced = _price(company, customer_id, warehouse_id, lines, skus)

    with engine.begin() as conn:
        created = quotes.insert(conn, company.id, quote_id, customer_id, warehouse_id, priced)
        if created:
            events.notify(conn, events.QUOTE_CHANGED,
                          {"companyId": company.id, "quoteId": quote_id, "status": OPEN})
    # Yarışı kaybeden istek (başka kopya aynı quoteId'yi az önce yazdı) de buradan
    # ilk teklifi okur; ikisi aynı yanıtı döner.
    quote = _read(company.id, quote_id)
    assert quote is not None  # az önce yazıldı ya da zaten vardı; silme yok
    return CreateResult(quote, created=created)


def _price(company: Company, customer_id: str, warehouse_id: str,
           lines: list[LineInput], skus: list[str]) -> PricedQuote:
    """Gerekli veriyi tek bir anlık görüntüden okuyup fiyat motoruna verir.

    REPEATABLE READ: stok özeti ile FIFO partileri iki ayrı sorguyla okunur. READ
    COMMITTED'da araya işleyicinin commit'i girerse eldeki miktar eski, partiler
    yeni hesaptan gelebilirdi. Aynı anlık görüntü bunu önler. Yazma ayrı
    transaction'da yapılır (bu transaction salt okunur).
    """
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        with conn.begin():
            if catalog.get_warehouse(conn, company.id, warehouse_id) is None:
                raise Invalid("Depo bulunamadı", warehouseId=warehouse_id)
            customer = catalog.get_customer(conn, company.id, customer_id)
            if customer is None:
                raise Invalid("Alıcı bulunamadı", customerId=customer_id)
            prices = catalog.get_prices(conn, company.id, skus)
            unknown = [sku for sku in skus if sku not in prices]
            if unknown:
                raise Invalid("Bilinmeyen ürün", skus=unknown)
            positions = stock.get_positions(conn, company.id, warehouse_id, skus)

    products = {
        sku: ProductPrice(sku=sku, pack_size=int(p["pack_size"]), list_price=p["list_price"],
                          vat_percent=p["vat_percent"], tiers=tuple(p["tiers"]))
        for sku, p in prices.items()
    }
    stock_positions = {
        sku: StockPosition(
            on_hand=on_hand,
            layers=tuple(Layer(quantity, Fraction(num, den)) for quantity, num, den in layers),
        )
        for sku, (on_hand, layers) in positions.items()
    }
    try:
        return price_quote(lines, products, customer["discount_percent"],
                           company.min_margin_percent, stock_positions)
    except PricingError as exc:
        raise Invalid(str(exc)) from exc


# -------------------------------------------------------------------- okuma

def get_quote(company: Company, quote_id: str) -> dict:
    """Sabitlenmiş teklif. Yoksa ya da başka şirketinse 404 (varlığı sızdırılmaz)."""
    _unstorable_id_is_not_found(quote_id)
    quote = _read(company.id, quote_id)
    if quote is None:
        raise NotFound("Teklif bulunamadı", quoteId=quote_id)
    return quote


def list_quotes(company: Company, status: str | None = None, limit: int = 100) -> list[dict]:
    """Şirketin teklifleri, en yeni önce (satırsız özet; ayrıntı GET /quotes/{id})."""
    if status is not None and status not in STATUSES:
        raise Invalid("Geçersiz durum filtresi", status=status, allowed=list(STATUSES))
    if not 1 <= limit <= MAX_LIST_LIMIT:
        raise Invalid("limit 1 ile 500 arasında olmalı", limit=limit)
    with engine.connect() as conn:
        rows = quotes.list_recent(conn, company.id, status, limit)
    return [_present_header(row) for row in rows]


# ------------------------------------------------------------ kabul ve iptal

def accept(company: Company, quote_id: str) -> dict:
    """Teklifi kabul eder ve bütün satırları için stok ayırır (hepsi ya da hiçbiri).

    Kurallar:
    - Bir satır bile yetmiyorsa hiçbir şey ayrılmaz, 409 döner (transaction geri alınır).
    - Kullanılabilir = eldeki − rezerve − karantina (eksiyse 0); yeni rezervasyon onu aşamaz.
      Karantina değişiklik talebiyle eklendi: "Kabul, yeni kullanılabilir stoğa göre yapılır."
    - requiresApproval olan veya iptal edilmiş teklif kabul edilemez -> 409.
    - Tekrar çağrılabilir: zaten kabul edilmişse 2xx döner, stoğa ikinci kez dokunmaz.
      Kural (karantina): daha önce kabul edilmiş teklif ve rezervasyonu bozulmaz; kabulden
      sonra gelen Hold rezervi düşürmez, tekrar kabul de 409'a dönmez (aşağıdaki ilk dönüş).
    """
    _unstorable_id_is_not_found(quote_id)
    # Bekleyen yeniden hesap varsa önce işlenir: yeni gelmiş bir mal kabulü henüz
    # hesaplanmadı diye stok "yetmiyor" görünüp gereksiz 409 verilmesin.
    pending_skus = _line_skus(company.id, quote_id)
    if pending_skus:
        _refresh_stock(company.id, pending_skus)

    with engine.begin() as conn:
        # Kilit sırası her yerde aynı: önce teklif satırı, sonra stok satırları (sku sırasıyla).
        quote = quotes.get(conn, company.id, quote_id, for_update=True)
        if quote is None:
            raise NotFound("Teklif bulunamadı", quoteId=quote_id)
        if quote["status"] == ACCEPTED:
            return _assemble(quote, quotes.get_lines(conn, company.id, quote_id))
        if quote["status"] == CANCELLED:
            raise Conflict("İptal edilmiş teklif kabul edilemez", quoteId=quote_id)
        lines = quotes.get_lines(conn, company.id, quote_id)
        if quote["requires_approval"]:
            raise Conflict("Onay gerektiren teklif kabul edilemez", quoteId=quote_id,
                           reasons=_approval_reasons(lines))

        need = _units_by_sku(lines)
        # Karantina da bu kilitli satırdan okunur: yeniden hesap (Hold/Release) aynı satırı
        # kilitleyerek yazar, dolayısıyla kabul ya güncel karantinayı görür ya da hesabın
        # bitmesini bekler; yeni bir kilit kuralı gerekmez.
        levels = stock.lock_levels(conn, company.id, quote["warehouse_id"], list(need))
        shortages = []
        for sku, units in sorted(need.items()):
            level = levels.get(sku, {"on_hand": 0, "reserved": 0, "quarantined": 0})
            available = available_units(level["on_hand"], level["reserved"], level["quarantined"])
            if units > available:
                # Gerekçe ekranda gösterilir: kullanıcı yetmezliğin karantinadan mı
                # rezervden mi kaynaklandığını görebilsin.
                shortages.append({"sku": sku, "requested": units, "available": available,
                                  "onHand": level["on_hand"], "reserved": level["reserved"],
                                  "quarantined": level["quarantined"]})
        if shortages:
            # Hiçbir rezerv yazılmadı; with bloğundan istisnayla çıkış transaction'ı geri alır
            # ve stok satırı kilitleri bırakılır.
            raise Conflict("Stok yetersiz; hiçbir satır için stok ayrılmadı",
                           quoteId=quote_id, shortages=shortages)

        for sku, units in sorted(need.items()):
            stock.add_reserved(conn, company.id, quote["warehouse_id"], sku, units)
        quotes.set_status(conn, company.id, quote_id, ACCEPTED)
        _notify_changes(conn, company.id, quote_id, ACCEPTED, quote["warehouse_id"], need)

        quote = quotes.get(conn, company.id, quote_id)
        return _assemble(quote, lines)


def cancel(company: Company, quote_id: str) -> dict:
    """Teklifi iptal eder; kabul edilmişse ayrılan stoğu serbest bırakır.

    Tekrar çağrılabilir: zaten iptal edilmişse 2xx döner, stoğa ikinci kez dokunmaz.
    Varsayım: açık (henüz kabul edilmemiş) ve onay bekleyen teklif de iptal edilebilir.
    """
    _unstorable_id_is_not_found(quote_id)
    with engine.begin() as conn:
        quote = quotes.get(conn, company.id, quote_id, for_update=True)
        if quote is None:
            raise NotFound("Teklif bulunamadı", quoteId=quote_id)
        lines = quotes.get_lines(conn, company.id, quote_id)
        if quote["status"] == CANCELLED:
            return _assemble(quote, lines)

        need: dict[str, int] = {}
        if quote["status"] == ACCEPTED:
            # Kural: iptal ayrılan stoğu serbest bırakır. Ayrılan miktar teklifin
            # sabitlenmiş satırlarından bilinir (kabul tam bu miktarları ayırdı).
            need = _units_by_sku(lines)
            stock.lock_levels(conn, company.id, quote["warehouse_id"], list(need))
            for sku, units in sorted(need.items()):
                stock.add_reserved(conn, company.id, quote["warehouse_id"], sku, -units)
        quotes.set_status(conn, company.id, quote_id, CANCELLED)
        _notify_changes(conn, company.id, quote_id, CANCELLED, quote["warehouse_id"], need)

        quote = quotes.get(conn, company.id, quote_id)
        return _assemble(quote, lines)


# --------------------------------------------------------------- yardımcılar

def _read(company_id: str, quote_id: str) -> dict | None:
    with engine.connect() as conn:
        quote = quotes.get(conn, company_id, quote_id)
        if quote is None:
            return None
        return _assemble(quote, quotes.get_lines(conn, company_id, quote_id))


def _line_skus(company_id: str, quote_id: str) -> list[str]:
    with engine.connect() as conn:
        return sorted({line["sku"] for line in quotes.get_lines(conn, company_id, quote_id)})


def _units_by_sku(lines: list[dict]) -> dict[str, int]:
    """Aynı ürün birden çok satırda olabilir; rezerv ürün başına toplam adettir."""
    need: dict[str, int] = defaultdict(int)
    for line in lines:
        need[line["sku"]] += int(line["quantity_units"])
    return dict(need)


def _approval_reasons(lines: list[dict]) -> list[dict]:
    """Ekranın kullanıcıya gösterebileceği onay gerekçeleri (satır bazında)."""
    reasons = []
    for line in lines:
        if not line["stock_ok"]:
            reasons.append({"lineNo": line["line_no"], "sku": line["sku"], "reason": "stok yetersiz"})
        if not line["margin_ok"]:
            reasons.append({"lineNo": line["line_no"], "sku": line["sku"], "reason": "marj altında"})
    return reasons


def _notify_changes(conn, company_id: str, quote_id: str, status: str, warehouse_id: str,
                    changed_units: dict[str, int]) -> None:
    """Commit anında ekranlara haber verir: teklif durumu ve (varsa) rezervi değişen stok."""
    events.notify(conn, events.QUOTE_CHANGED,
                  {"companyId": company_id, "quoteId": quote_id, "status": status})
    for sku in sorted(changed_units):
        events.notify(conn, events.STOCK_CHANGED,
                      {"companyId": company_id, "sku": sku, "warehouses": [warehouse_id]})


def _refresh_stock(company_id: str, skus: list[str]) -> None:
    """Ürünlerin bekleyen yeniden hesabını hemen işler; başarısız olursa son hesapla devam eder.

    Neden hata yutuluyor: bekleyen iş bozuksa (ör. veritabanı sınırına takılan bir
    hareket) teklif ve kabul 500 ile düşmemeli. Son başarıyla hesaplanmış stok
    kullanılır; iş kuyrukta kalır, işleyici yeniden dener ve hata loglanır.
    ("zehirli stok" hatasının ikinci savunma hattı;
    asıl düzeltme migration 0004.)
    """
    try:
        recalc.process_pending_for(company_id, skus)
    except Exception:  # noqa: BLE001 - bilinçli: teklif akışı son hesapla sürer
        log.exception("Teklif öncesi yeniden hesap başarısız; son hesaplanmış stok kullanılıyor: %s %s",
                      company_id, skus)


def _validate_text(quote_id: str, customer_id: str, warehouse_id: str, skus: list[str]) -> None:
    """Gövdedeki metinler veritabanına yazılabilir ve adreslenebilir olmalı; değilse 422.

    - NUL / tek başına vekil karakter PostgreSQL'e yazılamaz (bkz. domain/text.py); 500 yerine 422.
    - Varsayım: quoteId '/' içeremez. Teklif sonra GET/accept/cancel adresinde
      (/quotes/{quoteId}) kullanılır; '/' içeren id oluşturulup bir daha
      adreslenemezdi (kodlanmış %2F bile yol ayracı olarak çözülür).
    """
    if not all(is_storable(v) for v in (quote_id, customer_id, warehouse_id, *skus)):
        raise Invalid("Alanlar NUL veya geçersiz Unicode (tek başına vekil) karakter içeremez")
    if "/" in quote_id:
        raise Invalid("quoteId '/' içeremez", quoteId=quote_id)


def _unstorable_id_is_not_found(quote_id: str) -> None:
    """Adresteki teklif numarası veritabanına yazılamayan karakter içeriyorsa böyle bir teklif olamaz -> 404."""
    if not is_storable(quote_id):
        raise NotFound("Teklif bulunamadı")


def _present_header(row: dict) -> dict:
    """Teklif başlığı, API alan adlarıyla."""
    return {
        "quoteId": row["quote_id"],
        "customerId": row["customer_id"],
        "warehouseId": row["warehouse_id"],
        "status": row["status"],
        "requiresApproval": row["requires_approval"],
        "netTotal": row["net_total"],
        "vatTotal": row["vat_total"],
        "grandTotal": row["grand_total"],
        "createdAt": row["created_at"].isoformat(),
        "updatedAt": row["updated_at"].isoformat(),
    }


def _assemble(row: dict, lines: list[dict]) -> dict:
    """Teklifin tamamı (POST /quotes ve GET /quotes/{id} aynı yapıyı döner).

    Satırlar istekteki sırayla. Maliyet bilinçli olarak yanıtta yok (iç bilgi);
    onay nedeni marginOk/stockOk ile görünür.
    """
    return {
        **_present_header(row),
        "lines": [
            {
                "lineNo": line["line_no"],
                "sku": line["sku"],
                "quantity": int(line["quantity"]),
                "unit": line["unit"],
                "quantityUnits": int(line["quantity_units"]),
                "listPrice": line["list_price"],
                "tierDiscountPercent": line["tier_discount_percent"],
                "customerDiscountPercent": line["customer_discount_percent"],
                "vatPercent": line["vat_percent"],
                "net": line["net"],
                "marginOk": line["margin_ok"],
                "stockOk": line["stock_ok"],
            }
            for line in lines
        ],
    }
