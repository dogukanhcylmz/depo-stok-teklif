"""Dışarıdan gelen metnin veritabanına yazılabilirliği (saf; DB bilmez).

PostgreSQL text/jsonb iki tür metni saklayamaz ve sürücü bunları yazarken istisna
fırlatır (istek 500 olur):
- NUL karakter (\\u0000),
- tek başına vekil karakter (ör. \\ud800): JSON'da geçerli bir kaçış dizisidir,
  Python'da str olur, ama UTF-8'e kodlanamaz.
Bu modül ikisini tek yerde tanımlar; doğrulayıcılar bu metinleri reddeder,
denetim kaydı yazan yerler ise görünür kaçış dizisine çevirir.
(Vekil karakter de NUL gibi 500 hatasına yol açıyordu.)
"""


def is_storable(value: str) -> bool:
    """Metin olduğu gibi veritabanına yazılabilir mi?"""
    if "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:  # tek başına vekil karakter
        return False
    return True


def make_storable(value: str) -> str:
    """Yazılamayan karakterleri görünür kaçış dizisine çevirir (denetim izi için; kayıpsız okunur)."""
    value = value.replace("\x00", "\\u0000")
    return value.encode("utf-8", "backslashreplace").decode("utf-8")
