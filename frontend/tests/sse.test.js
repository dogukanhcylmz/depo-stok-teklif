// Canlı yayın istemcisi testleri: SSE ayrıştırıcı, yeniden bağlanma ve "ready ile baştan oku".
import { describe, expect, it, vi } from 'vitest'
import { backoffDelay, connectLive, createSseParser } from '../src/api/sse.js'

describe('createSseParser', () => {
  it('parça parça gelen mesajları birleştirir, yorum (ping) satırlarını atlar', () => {
    const got = []
    const parser = createSseParser((m) => got.push(m))
    parser.push('retry: 3000\n\nevent: rea')
    parser.push('dy\ndata: {"companyId":"sirket-a"}\n')
    parser.push('\n: ping\n\nevent: stock\r\ndata: {"sku":"CVT-100"}\r\n\r\n')
    expect(got).toEqual([
      { event: 'ready', data: '{"companyId":"sirket-a"}' },
      { event: 'stock', data: '{"sku":"CVT-100"}' },
    ])
  })

  it('çok satırlı data alanını satır sonuyla birleştirir; olay adı yoksa "message"', () => {
    const got = []
    const parser = createSseParser((m) => got.push(m))
    parser.push('data: a\ndata: b\n\n')
    expect(got).toEqual([{ event: 'message', data: 'a\nb' }])
  })
})

describe('backoffDelay', () => {
  it('1, 2, 4, 8 sn sonra 15 sn ile sınırlı artar', () => {
    expect([0, 1, 2, 3, 4, 10].map(backoffDelay)).toEqual([1000, 2000, 4000, 8000, 15000, 15000])
  })
})

/** Verilen metin parçalarını akıtan, sonra kapanan sahte SSE yanıtı. */
function streamResponse(chunks, status = 200) {
  const encoder = new TextEncoder()
  const body = new ReadableStream({
    start(controller) {
      chunks.forEach((c) => controller.enqueue(encoder.encode(c)))
      controller.close()
    },
  })
  return { ok: status >= 200 && status < 300, status, body }
}

describe('connectLive', () => {
  it('API anahtarını başlıkta gönderir (adrese yazmaz) ve olayları iletir', async () => {
    const fetchImpl = vi.fn().mockResolvedValueOnce(
      streamResponse(['event: ready\ndata: {"companyId":"a"}\n\n', 'event: quote\ndata: {"quoteId":"q1","status":"Accepted"}\n\n']),
    ).mockReturnValue(new Promise(() => {}))
    const events = []
    const statuses = []
    const live = connectLive({ apiKey: 'gizli', fetchImpl, onEvent: (n, d) => events.push([n, d]), onStatus: (s) => statuses.push(s) })
    await vi.waitFor(() => expect(events.length).toBe(2))
    live.close()
    const [url, init] = fetchImpl.mock.calls[0]
    expect(url).toBe('/api/events')
    expect(init.headers['X-Api-Key']).toBe('gizli')
    expect(events).toEqual([['ready', { companyId: 'a' }], ['quote', { quoteId: 'q1', status: 'Accepted' }]])
    expect(statuses.slice(0, 2)).toEqual(['connecting', 'live'])
  })

  it('bağlantı koparsa yeniden bağlanır ve yeni bağlantıda yine ready gelir (ekran baştan okur)', async () => {
    vi.useFakeTimers()
    const fetchImpl = vi.fn()
      .mockResolvedValueOnce(streamResponse(['event: ready\ndata: {}\n\n'])) // sonra akış biter = koptu
      .mockRejectedValueOnce(new TypeError('ağ yok'))
      .mockResolvedValueOnce(streamResponse(['event: ready\ndata: {}\n\n']))
      .mockReturnValue(new Promise(() => {}))
    const ready = []
    const statuses = []
    const live = connectLive({ apiKey: 'k', fetchImpl, onEvent: (n) => n === 'ready' && ready.push(n), onStatus: (s) => statuses.push(s) })
    await vi.waitFor(() => expect(ready.length).toBe(1))
    await vi.advanceTimersByTimeAsync(1000) // 1. yeniden deneme (ağ hatası)
    await vi.advanceTimersByTimeAsync(2000) // 2. yeniden deneme (başarılı)
    await vi.waitFor(() => expect(ready.length).toBe(2))
    live.close()
    vi.useRealTimers()
    expect(fetchImpl).toHaveBeenCalledTimes(3)
    expect(statuses).toContain('reconnecting')
    // kopukluktan SONRA yeniden 'live' olunmuş olmalı (sahte akış her seferinde kapandığı için son durum yine reconnecting olabilir)
    expect(statuses.lastIndexOf('live')).toBeGreaterThan(statuses.indexOf('reconnecting'))
  })

  it('401 alınca yeniden denemez ve oturumun geçersiz olduğunu bildirir', async () => {
    const fetchImpl = vi.fn().mockResolvedValue({ ok: false, status: 401, body: null })
    const statuses = []
    connectLive({ apiKey: 'yanlis', fetchImpl, onEvent: () => {}, onStatus: (s) => statuses.push(s) })
    await vi.waitFor(() => expect(statuses).toContain('unauthorized'))
    expect(fetchImpl).toHaveBeenCalledTimes(1)
  })
})
