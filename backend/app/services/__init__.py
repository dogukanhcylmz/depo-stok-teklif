"""Uygulama servisleri (kullanım senaryoları).

Kurallar:
- Transaction sınırını servis belirler (`engine.begin()` / `engine.connect()`).
- SQL yazmaz; repositories'i çağırır. İş kuralını domain'e bırakır.
- HTTP bilmez: hata durumunu `app.services.errors` içindeki türlerle bildirir,
  HTTP koduna çevirmek API katmanının işidir.
"""
