"""Kullanılabilir stok kuralı (saf; DB/HTTP bilmez).

Tek bir yerde tanımlanır çünkü iki yer aynı sayıyı kullanmak zorundadır:
- stok okuma (GET /stock... yanıtındaki `available`, services/stock.py),
- teklif kabulü (yeni rezervasyon kullanılabilir stoğu aşamaz, services/quotes.py).
İkisi ayrı formül kullanırsa ekran "50 kullanılabilir" derken kabul 409 verebilirdi.

Kural (görev belgesi + karantina değişiklik talebi):
    kullanılabilir = eldeki − rezerve − karantina; sonuç eksiye düşerse 0.
Eksiye düşme yolları: karantina eldekini aşabilir (Hold sınırlanmaz), daha önce
kabul edilmiş rezervasyonlar sonradan gelen Hold/çıkış yüzünden eldekini aşabilir
(bozulmazlar), eldeki stok borç yüzünden eksi olabilir.
Varsayım (kullanıcı kararı): kırpma karantina olmasa da her durumda uygulanır.
"""
from __future__ import annotations


def available_units(on_hand: int, reserved: int, quarantined: int) -> int:
    """Yeni rezervasyon için kullanılabilir adet; asla eksi değildir."""
    return max(0, on_hand - reserved - quarantined)
