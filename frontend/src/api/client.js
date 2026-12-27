// API istemcisi: bütün HTTP istekleri buradan geçer.
//
// - Her isteğe X-Api-Key başlığı eklenir (görev kuralı: her istek anahtar taşır).
// - Adresler göreli "/api" ile başlar; nginx (üretim) ya da Vite (geliştirme) bunu
//   iki API kopyasına yönlendirir. Ekran hangi kopyaya gittiğini bilmez ve bilmesi
//   gerekmez: iki kopya aynı veritabanını kullanır.
// - 2xx dışı yanıt ApiError olarak fırlatılır; gövde (ör. 409'daki `details.shortages`)
//   korunur ki ekran stok yetmezliğinin nedenini gösterebilsin.

export const API_BASE = '/api'

export class ApiError extends Error {
  /**
   * @param {number} status HTTP durum kodu (ağ hatasında 0)
   * @param {any} body Yanıt gövdesi (JSON ise nesne)
   */
  constructor(status, body) {
    super(describe(status, body))
    this.name = 'ApiError'
    this.status = status
    this.body = body
  }

  /** 409 gövdesindeki ayrıntılar (shortages / reasons) ya da boş nesne. */
  get details() {
    return (this.body && typeof this.body === 'object' && this.body.details) || {}
  }
}

function describe(status, body) {
  if (status === 0) return 'Sunucuya ulaşılamadı. Bağlantınızı kontrol edin.'
  if (status === 401) return 'API anahtarı geçersiz veya oturum süresi doldu.'
  if (body && typeof body.detail === 'string') return body.detail
  if (status === 422) return 'Gönderilen bilgiler geçersiz.'
  if (status >= 500) return 'Sunucuda beklenmeyen bir hata oluştu. Lütfen tekrar deneyin.'
  return `İstek başarısız (HTTP ${status}).`
}

/**
 * Bir API isteği yapar ve JSON gövdeyi döner.
 * @param {string} apiKey
 * @param {string} path  "/stock/ist" gibi; API_BASE eklenir
 * @param {{method?: string, body?: any, signal?: AbortSignal, fetchImpl?: typeof fetch, withStatus?: boolean}} [options]
 *   withStatus: true ise { status, data } döner (ör. POST /quotes'ta 201 = yeni, 200 = zaten vardı).
 */
export async function request(apiKey, path, { method = 'GET', body, signal, fetchImpl = fetch, withStatus = false } = {}) {
  const headers = { Accept: 'application/json', 'X-Api-Key': apiKey }
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  let response
  try {
    response = await fetchImpl(API_BASE + path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
    })
  } catch (error) {
    if (error?.name === 'AbortError') throw error
    throw new ApiError(0, null)
  }
  const text = await response.text()
  let data = null
  if (text) {
    try {
      data = JSON.parse(text)
    } catch {
      data = text
    }
  }
  if (!response.ok) throw new ApiError(response.status, data)
  return withStatus ? { status: response.status, data } : data
}

/** Ekranın kullandığı uçlar; tek yerde toplanır ki sözleşme kolay izlensin. */
export function createApi(apiKey, fetchImpl = fetch) {
  const call = (path, options = {}) => request(apiKey, path, { ...options, fetchImpl })
  const enc = encodeURIComponent
  return {
    me: () => call('/me'),
    warehouses: () => call('/warehouses'),
    products: () => call('/products'),
    customers: () => call('/customers'),
    stockList: (warehouseId) => call(`/stock/${enc(warehouseId)}`),
    stockMovements: (warehouseId, sku) => call(`/stock/${enc(warehouseId)}/${enc(sku)}/movements`),
    quotes: ({ status, limit = 200 } = {}) => {
      const query = new URLSearchParams({ limit: String(limit) })
      if (status) query.set('status', status)
      return call(`/quotes?${query}`)
    },
    quote: (quoteId) => call(`/quotes/${enc(quoteId)}`),
    // { status, data }: 201 yeni teklif, 200 aynı quoteId ile daha önce oluşturulmuş teklif.
    createQuote: (body) => call('/quotes', { method: 'POST', body, withStatus: true }),
    acceptQuote: (quoteId) => call(`/quotes/${enc(quoteId)}/accept`, { method: 'POST' }),
    cancelQuote: (quoteId) => call(`/quotes/${enc(quoteId)}/cancel`, { method: 'POST' }),
  }
}
