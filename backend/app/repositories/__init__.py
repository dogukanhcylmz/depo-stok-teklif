"""Veri erişim katmanı: projedeki bütün SQL burada yaşar.

Kurallar:
- Fonksiyonlar dışarıdan bir `Connection` alır; transaction'ı açan ve kapatan
  servis katmanıdır. Böylece birden çok repository çağrısı tek transaction'da
  birleşebilir (ör. hareketi yaz + kuyruğa iş ekle).
- Her sorgu company_id ile sınırlıdır (şirket ayrımı).
- HTTP bilmez; iş kuralı içermez.
"""
