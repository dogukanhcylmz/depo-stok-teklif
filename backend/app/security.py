import hashlib


def hash_api_key(api_key: str) -> str:
    """API anahtarı DB'de düz metin değil SHA-256 özeti olarak tutulur.

    Anahtarlar rastgele ve uzun varsayıldığı için tuzsuz hızlı özet yeterli;
    eşitlik araması (WHERE api_key_hash = ...) indeksle yapılabilir.
    """
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()
