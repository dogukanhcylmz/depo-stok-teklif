// İstemci, biçimlendirme ve hata açıklama testleri (saf mantık).
import { describe, expect, it, vi } from 'vitest'
import { ApiError, createApi } from '../src/api/client.js'
import { formatMoney, newQuoteId, quoteActions, quoteStatusView, stockStatusView } from '../src/utils/format.js'
import { describeProblem } from '../src/utils/problems.js'

const jsonResponse = (status, body) => ({ ok: status >= 200 && status < 300, status, text: async () => JSON.stringify(body) })

describe('API istemcisi', () => {
  it('her isteğe X-Api-Key ekler ve /api altına gider', async () => {
    const fetchImpl = vi.fn().mockResolvedValue(jsonResponse(200, []))
    await createApi('anahtar', fetchImpl).stockList('İst Depo')
    const [url, init] = fetchImpl.mock.calls[0]
    expect(url).toBe('/api/stock/%C4%B0st%20Depo')
    expect(init.headers['X-Api-Key']).toBe('anahtar')
  })

  it('409 gövdesini korur (ekran stok yetmezliğinin nedenini gösterebilsin)', async () => {
    const body = { detail: 'Stok yetersiz', details: { shortages: [{ sku: 'CVT-100', requested: 60, available: 50 }] } }
    const fetchImpl = vi.fn().mockResolvedValue(jsonResponse(409, body))
    const error = await createApi('k', fetchImpl).acceptQuote('q-1').catch((e) => e)
    expect(error).toBeInstanceOf(ApiError)
    expect(error.status).toBe(409)
    expect(error.details.shortages[0].available).toBe(50)
    expect(fetchImpl.mock.calls[0][0]).toBe('/api/quotes/q-1/accept')
  })

  it('POST /quotes durum kodunu da döner: 201 yeni, 200 zaten vardı', async () => {
    const fetchImpl = vi.fn().mockResolvedValue(jsonResponse(200, { quoteId: 'q' }))
    expect(await createApi('k', fetchImpl).createQuote({ quoteId: 'q' })).toEqual({ status: 200, data: { quoteId: 'q' } })
  })

  it('ağ hatasını anlaşılır ApiError(0) yapar', async () => {
    const error = await createApi('k', vi.fn().mockRejectedValue(new TypeError('Failed to fetch'))).me().catch((e) => e)
    expect(error.status).toBe(0)
    expect(error.message).toMatch(/ulaşılamadı/)
  })
})

describe('describeProblem', () => {
  it('karantina kaynaklı yetmezlikte karantina açıklaması verir', () => {
    const error = new ApiError(409, { detail: 'x', details: { shortages: [{ sku: 'A', requested: 60, available: 50, quarantined: 30 }] } })
    const p = describeProblem(error, 'accept')
    expect(p.shortages).toHaveLength(1)
    expect(p.hint).toMatch(/Karantina/)
  })

  it('onay gerektiren teklifin satır gerekçelerini taşır', () => {
    const error = new ApiError(409, { detail: 'x', details: { reasons: [{ lineNo: 1, sku: 'A', reason: 'marj altında' }] } })
    expect(describeProblem(error, 'accept').reasons[0].reason).toBe('marj altında')
  })
})

describe('biçim ve durum', () => {
  it('Türk lirası biçimi', () => {
    expect(formatMoney(1337.45).replace(/\s/g, ' ')).toBe('₺1.337,45')
  })

  it('teklif durumu: renk her zaman metinle birlikte', () => {
    expect(quoteStatusView({ status: 'Open', requiresApproval: true }).label).toBe('Onay gerekli')
    expect(quoteStatusView({ status: 'Accepted' }).severity).toBe('success')
  })

  it('kabul yalnızca açık ve onay gerektirmeyen teklifte; iptal edilmişte işlem yok', () => {
    expect(quoteActions({ status: 'Open', requiresApproval: false })).toEqual({ canAccept: true, canCancel: true })
    expect(quoteActions({ status: 'Open', requiresApproval: true })).toEqual({ canAccept: false, canCancel: true })
    expect(quoteActions({ status: 'Accepted' })).toEqual({ canAccept: false, canCancel: true })
    expect(quoteActions({ status: 'Cancelled' })).toEqual({ canAccept: false, canCancel: false })
  })

  it('stok durumu: elde var ama kullanılabilir 0 (karantina/rezerv) -> kullanılamaz', () => {
    expect(stockStatusView({ onHand: 44, available: 0, quarantined: 44 }).label).toBe('Kullanılamaz')
    expect(stockStatusView({ onHand: 44, available: 32, quarantined: 12 }).label).toBe('Kısmi karantina')
  })

  it('teklif numarası biçimi: TKL-YYYYAAGG-XXXXXX, "/" içermez (adreste kullanılır)', () => {
    const id = newQuoteId(new Date(2026, 11, 27), () => 0.5)
    expect(id).toMatch(/^TKL-20261227-[0-9A-Z]{6}$/)
  })
})

describe('hareket özeti metinleri', async () => {
  const { describeMovement } = await import('../src/utils/movements.js')
  const name = (id) => ({ ank: 'Ankara Depo', ist: 'İstanbul Depo' })[id]

  it('teknik tür adı yerine günlük dil; transfer yönü bu depoya göre', () => {
    expect(describeMovement({ type: 'Transfer', direction: 'out', toWarehouseId: 'ist', warehouseId: 'ank', quantity: 4, unit: 'ADET', quantityUnits: 4 }, name))
      .toMatchObject({ label: 'Giden transfer', qty: '−4', note: 'İstanbul Depo deposuna gönderildi' })
    expect(describeMovement({ type: 'Transfer', direction: 'in', warehouseId: 'ank', quantity: 4, unit: 'ADET', quantityUnits: 4 }, name))
      .toMatchObject({ label: 'Gelen transfer', qty: '+4' })
  })

  it('koli adede çevrilmiş gösterilir; karantina stokta kalır diye açıklanır', () => {
    const v = describeMovement({ type: 'Hold', quantity: 1, unit: 'KOLI', quantityUnits: 12 })
    expect(v.label).toBe('Karantinaya alma')
    expect(v.note).toMatch(/1 koli = 12 adet/)
    expect(v.note).toMatch(/stokta kalır/)
  })
})
