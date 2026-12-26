"""Yeniden hesap kuyruğu (recalc_jobs).

Kuyruk veritabanındadır; bu yüzden:
- Hareketle aynı transaction'da yazılır: hareket kalıcıysa işi de kalıcıdır.
- İki API kopyasındaki işleyiciler aynı kuyruktan güvenle iş alır (SKIP LOCKED).
- İşleyici çökerse transaction geri alınır, iş kuyrukta kalır.
(şirket, sku) başına en fazla bir bekleyen iş vardır (birincil anahtar).
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import Connection, text

CHANNEL = "recalc_jobs"  # NOTIFY kanalı: yeni iş geldiğinde işleyicileri uyandırır


@dataclass(frozen=True)
class Job:
    company_id: str
    sku: str


def enqueue(conn: Connection, company_id: str, skus: list[str]) -> None:
    """(şirket, sku) için yeniden hesap işi ekler; zaten bekleyen iş varsa onu korur.

    Kilitlenmeyi önlemek için sku'lar SIRALI eklenir: aynı sku'ları farklı sırada
    ekleyen iki eşzamanlı istek birbirini çapraz beklemez.

    Neden DO NOTHING değil DO UPDATE:
    İşleyici bu işi o anda işliyorsa satır FOR UPDATE ile kilitlidir ama henüz
    silinmemiştir. `DO NOTHING` kilitli-ama-canlı satırı görür, BEKLEMEDEN hiçbir
    şey yapmadan döner; işleyici biraz sonra işi siler ve yeni hareket hiç
    hesaplanmaz. `DO UPDATE` ise satırı güncelleyebilmek için kilidi BEKLER:
    işleyici işi silip commit edince PostgreSQL çakışmayı yeniden denetler, satır
    artık yoktur ve yeni iş eklenir -> yeni hareket bir sonraki hesapta görülür.
    Bedeli: aynı sku hesaplanırken gelen istek o hesap bitene kadar (ms) bekler.
    SET requested_at = mevcut değer: sıradaki yeri değişmez (adil kuyruk).
    """
    for sku in sorted(set(skus)):
        conn.execute(
            text(
                """
                INSERT INTO recalc_jobs (company_id, sku) VALUES (:c, :sku)
                ON CONFLICT (company_id, sku)
                DO UPDATE SET requested_at = recalc_jobs.requested_at
                """
            ),
            {"c": company_id, "sku": sku},
        )
    if skus:
        # NOTIFY transaction commit edilince teslim edilir; işleyiciler beklemeden uyanır.
        conn.execute(text("SELECT pg_notify(:ch, '')"), {"ch": CHANNEL})


def claim_next(conn: Connection) -> Job | None:
    """En eski bekleyen işi kilitleyerek alır; iş yoksa None.

    FOR UPDATE: iş, alan transaction bitene kadar kilitli kalır.
    SKIP LOCKED: başka işleyicinin kilitlediği iş atlanır; iki kopya aynı işi
    aynı anda hesaplamaz ve birbirini beklemez.
    Kilit, çağıranın transaction'ı boyunca sürer; iş delete() ile aynı
    transaction'da silinir.
    """
    row = conn.execute(
        text(
            """
            SELECT company_id, sku FROM recalc_jobs
             ORDER BY requested_at
             LIMIT 1
             FOR UPDATE SKIP LOCKED
            """
        )
    ).first()
    return None if row is None else Job(company_id=row.company_id, sku=row.sku)


def claim(conn: Connection, company_id: str, sku: str) -> bool:
    """Belirli bir işi kilitleyerek alır (başkası işliyorsa bitmesini BEKLER).

    Teklif hesabı gibi güncel stoğa hemen ihtiyaç duyan yerler, bekleyen işi
    kendileri işlemek için kullanır. Dönüş: iş vardı ve alındıysa True.
    """
    row = conn.execute(
        text(
            "SELECT 1 FROM recalc_jobs WHERE company_id = :c AND sku = :sku FOR UPDATE"
        ),
        {"c": company_id, "sku": sku},
    ).first()
    return row is not None


def delete(conn: Connection, job: Job) -> None:
    """Tamamlanan işi siler (claim ile aynı transaction'da)."""
    conn.execute(
        text("DELETE FROM recalc_jobs WHERE company_id = :c AND sku = :sku"),
        {"c": job.company_id, "sku": job.sku},
    )


def postpone(conn: Connection, job: Job) -> None:
    """Hata veren işi kuyruğun sonuna atar; tek bir bozuk iş diğerlerini bekletmesin."""
    conn.execute(
        text(
            "UPDATE recalc_jobs SET requested_at = now() WHERE company_id = :c AND sku = :sku"
        ),
        {"c": job.company_id, "sku": job.sku},
    )


def pending_count(conn: Connection) -> int:
    """Bekleyen iş sayısı (teşhis/test)."""
    return conn.execute(text("SELECT count(*) FROM recalc_jobs")).scalar_one()
