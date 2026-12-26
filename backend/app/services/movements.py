"""Hareket alımı: POST /movements kullanım senaryosu.

Kurallar:
- 2xx yanıtı hareketin kalıcı kaydedildiği anlamına gelir; servis o anda çökse
  bile hareket kaybolmaz. -> Hareket ve yeniden hesap işi TEK transaction'da
  yazılır; yanıt ancak commit'ten sonra döner.
- Hareketler yanıttan sonra asenkron işlenebilir. -> Stok hesabı burada değil,
  arka plan işleyicisinde (services/recalc.py) yapılır.
- Aynı movementId yalnızca bir kez işlenir. -> DB'deki UNIQUE + ON CONFLICT.
- Başka şirkete ait depo için gelen hareket işlenmez; dizideki diğerleri işlenir
  ve yanıt yine 2xx olur. -> Her öğe ayrı doğrulanır, geçersiz olan reddedilir.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.db import engine
from app.domain.company import Company
from app.domain.movement_input import Rejection, ValidMovement, validate
from app.repositories import catalog, movements, recalc_jobs


@dataclass
class IngestResult:
    """Yanıtta dönen özet: kaç hareket yeni kaydedildi, kaçı tekrardı, hangileri reddedildi."""

    accepted: int = 0
    duplicates: int = 0
    rejected: list[dict[str, Any]] = field(default_factory=list)


def ingest(company: Company, items: list[Any]) -> IngestResult:
    """Hareket dizisini doğrular ve kalıcı olarak yazar; stok hesabını kuyruğa bırakır."""
    result = IngestResult()

    with engine.begin() as conn:
        # Şirketin depo ve ürün bilgisi tek seferde okunur; doğrulama saf fonksiyonda.
        warehouse_ids = catalog.warehouse_ids(conn, company.id)
        pack_sizes = catalog.pack_sizes(conn, company.id)

        valid: dict[str, ValidMovement] = {}
        for raw in items:
            checked = validate(raw, warehouse_ids, pack_sizes)
            if isinstance(checked, Rejection):
                movements.insert_rejection(conn, company.id, checked)
                result.rejected.append({"movementId": checked.movement_id, "reason": checked.reason})
            elif checked.movement_id in valid:
                # Aynı istek içinde tekrar: ilki geçerli (DB'ye ikinci kez gitmeye gerek yok).
                result.duplicates += 1
            else:
                valid[checked.movement_id] = checked

        # Kilitlenme önlemi: hareketler movementId SIRASIYLA yazılır. Aynı hareketleri
        # farklı sırada içeren iki eşzamanlı istek, UNIQUE kontrolünde birbirini
        # çapraz beklemez (aksi hâlde deadlock -> 500).
        touched_skus: list[str] = []
        for movement_id in sorted(valid):
            movement = valid[movement_id]
            if movements.insert_if_new(conn, company.id, movement):
                result.accepted += 1
                touched_skus.append(movement.sku)
            else:
                result.duplicates += 1

        # Yalnızca yeni hareket alan ürünler yeniden hesaplanır. Transfer de aynı
        # sku'dur; (şirket, sku) işi iki depoyu birlikte hesaplar.
        recalc_jobs.enqueue(conn, company.id, touched_skus)

    # Bu noktada commit tamam: hareketler ve işler kalıcı. Yanıt artık dönebilir.
    return result
