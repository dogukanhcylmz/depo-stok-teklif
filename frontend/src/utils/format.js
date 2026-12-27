// Biçimlendirme ve küçük saf yardımcılar (Türkçe yerel ayar).
// Tutarlar API'den sayı olarak gelir ve sunucuda yuvarlanmıştır; ekran yalnızca
// gösterir, para hesabı yapmaz (hesap kuralları backend'de, domain katmanında).

const money = new Intl.NumberFormat('tr-TR', { style: 'currency', currency: 'TRY', minimumFractionDigits: 2 })
const integer = new Intl.NumberFormat('tr-TR', { maximumFractionDigits: 0 })
const percent = new Intl.NumberFormat('tr-TR', { maximumFractionDigits: 2 })
const dateTime = new Intl.DateTimeFormat('tr-TR', { dateStyle: 'short', timeStyle: 'short' })
const time = new Intl.DateTimeFormat('tr-TR', { timeStyle: 'medium' })

export const formatMoney = (value) => (value == null ? '—' : money.format(value))
export const formatQty = (value) => (value == null ? '—' : integer.format(value))
export const formatPercent = (value) => (value == null ? '—' : `%${percent.format(value)}`)
export const formatDateTime = (value) => (value ? dateTime.format(new Date(value)) : '—')
export const formatTime = (value) => (value ? time.format(new Date(value)) : '—')

/** Teklif durumunun ekrandaki adı ve anlamsal rengi (SAP Fiori: renk + metin birlikte). */
export function quoteStatusView(quote) {
  if (quote.status === 'Accepted') return { label: 'Kabul edildi', severity: 'success', icon: 'pi pi-check-circle' }
  if (quote.status === 'Cancelled') return { label: 'İptal edildi', severity: 'secondary', icon: 'pi pi-ban' }
  if (quote.requiresApproval) return { label: 'Onay gerekli', severity: 'warn', icon: 'pi pi-exclamation-triangle' }
  return { label: 'Açık', severity: 'info', icon: 'pi pi-clock' }
}

/** Kabul/iptal hangi durumda gösterilir (sunucu yine de kuralı kendisi uygular). */
export function quoteActions(quote) {
  const open = quote.status === 'Open'
  return { canAccept: open && !quote.requiresApproval, canCancel: quote.status !== 'Cancelled' }
}

/** Stok satırının durumu: karantina/rezerv kullanılabilir stoğu ne kadar etkiliyor. */
export function stockStatusView(row) {
  if (row.onHand < 0) return { label: 'Eksi stok', severity: 'danger' }
  if (row.available === 0 && row.onHand > 0) return { label: 'Kullanılamaz', severity: 'danger' }
  if (row.available === 0) return { label: 'Stok yok', severity: 'secondary' }
  if (row.quarantined > 0) return { label: 'Kısmi karantina', severity: 'warn' }
  return { label: 'Kullanılabilir', severity: 'success' }
}

/**
 * Ekran tarafında üretilen teklif numarası. Neden istemcide: aynı form iki kez
 * gönderilirse (çift tıklama, zaman aşımı sonrası tekrar) aynı quoteId gider ve sunucu
 * ikinci isteğe ilk teklifi döner -> ikinci teklif oluşmaz (görev: çift tıklama ikinci
 * işlem yaratmaz). Numara yalnızca form sıfırlanınca yenilenir.
 */
export function newQuoteId(now = new Date(), random = Math.random) {
  const pad = (n) => String(n).padStart(2, '0')
  const stamp = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}`
  const suffix = Math.floor(random() * 36 ** 6).toString(36).toUpperCase().padStart(6, '0')
  return `TKL-${stamp}-${suffix}`
}
