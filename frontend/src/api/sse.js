// Canlı yayın istemcisi: GET /api/events (Server-Sent Events) akışını okur.
//
// Neden tarayıcının EventSource'u değil: EventSource özel başlık gönderemez; API
// anahtarını adrese yazmak gerekirdi (sunucu/proxy loglarına düşer). Bu yüzden akış
// fetch + ReadableStream ile okunur ve X-Api-Key başlıkta gider.
//
// Görev kuralı "bağlantı kopup geldiğinde ekran güncel duruma döner":
// - Bağlantı koparsa artan beklemeyle (1 sn, 2 sn, 4 sn ... en fazla 15 sn) yeniden bağlanılır.
// - Sunucu her bağlantıda önce `ready` gönderir. Ekran `ready`yi "baştan oku" sinyali
//   sayar: kopuklukta kaçan olaylar ne olursa olsun güncel durum yeniden okunur.
// - Kalp atışı (`: ping`) HEARTBEAT_TIMEOUT_MS içinde hiç veri gelmezse bağlantı ölü sayılır
//   (ör. ağ sessizce düştü) ve yeniden kurulur.

const HEARTBEAT_TIMEOUT_MS = 40_000 // sunucu 15 sn'de bir ping atar; 2+ ping kaçarsa ölü
const MAX_BACKOFF_MS = 15_000

/**
 * SSE metin akışını mesajlara ayıran saf ayrıştırıcı (WHATWG SSE biçimi).
 * Parça parça gelen metni biriktirir; tamamlanan her mesaj için onMessage çağrılır.
 * Yorum satırları (":" ile başlayan) yalnızca canlılık bilgisidir, mesaj üretmez.
 */
export function createSseParser(onMessage) {
  let buffer = ''
  let event = 'message'
  let data = []

  function dispatchLine(line) {
    if (line === '') {
      if (data.length) onMessage({ event, data: data.join('\n') })
      event = 'message'
      data = []
      return
    }
    if (line.startsWith(':')) return
    const colon = line.indexOf(':')
    const field = colon === -1 ? line : line.slice(0, colon)
    let value = colon === -1 ? '' : line.slice(colon + 1)
    if (value.startsWith(' ')) value = value.slice(1)
    if (field === 'event') event = value
    else if (field === 'data') data.push(value)
    // retry / id alanları: yeniden bağlanmayı kendimiz yönettiğimiz için kullanılmıyor.
  }

  return {
    push(chunk) {
      buffer += chunk
      let index
      // Satır sonu \n, \r\n veya \r olabilir.
      while ((index = buffer.search(/\r\n|\r|\n/)) !== -1) {
        const line = buffer.slice(0, index)
        const sepLength = buffer.startsWith('\r\n', index) ? 2 : 1
        buffer = buffer.slice(index + sepLength)
        dispatchLine(line)
      }
    },
  }
}

/** n. denemedeki bekleme: 1, 2, 4, 8, 15, 15 ... sn (saf; test edilir). */
export function backoffDelay(attempt) {
  return Math.min(1000 * 2 ** attempt, MAX_BACKOFF_MS)
}

/**
 * Canlı yayına bağlanır ve kopunca kendiliğinden yeniden bağlanır.
 * @param {object} options
 * @param {string} options.apiKey
 * @param {(name: string, data: any) => void} options.onEvent  ready/stock/quote/resync
 * @param {(status: 'connecting'|'live'|'reconnecting'|'unauthorized') => void} options.onStatus
 * @param {typeof fetch} [options.fetchImpl]
 * @returns {{ close: () => void }}
 */
export function connectLive({ apiKey, onEvent, onStatus, url = '/api/events', fetchImpl = fetch }) {
  let closed = false
  let controller = null
  let attempt = 0
  let retryTimer = null

  async function run() {
    if (closed) return
    controller = new AbortController()
    let watchdog = null
    const resetWatchdog = () => {
      clearTimeout(watchdog)
      watchdog = setTimeout(() => controller.abort(), HEARTBEAT_TIMEOUT_MS)
    }
    onStatus(attempt === 0 ? 'connecting' : 'reconnecting')
    try {
      const response = await fetchImpl(url, {
        headers: { 'X-Api-Key': apiKey, Accept: 'text/event-stream' },
        cache: 'no-store',
        signal: controller.signal,
      })
      if (response.status === 401) {
        closed = true
        onStatus('unauthorized')
        return
      }
      if (!response.ok || !response.body) throw new Error(`HTTP ${response.status}`)

      const parser = createSseParser(({ event, data }) => {
        let payload = null
        try {
          payload = data ? JSON.parse(data) : null
        } catch {
          return
        }
        if (event === 'ready') {
          attempt = 0
          onStatus('live')
        }
        onEvent(event, payload)
      })
      const reader = response.body.getReader()
      const decoder = new TextDecoder()
      resetWatchdog()
      for (;;) {
        const { value, done } = await reader.read()
        if (done) break
        resetWatchdog()
        parser.push(decoder.decode(value, { stream: true }))
      }
    } catch {
      // Ağ hatası, sunucu kapandı ya da kalp atışı kesildi: aşağıda yeniden bağlanılır.
    } finally {
      clearTimeout(watchdog)
    }
    if (closed) return
    onStatus('reconnecting')
    retryTimer = setTimeout(run, backoffDelay(attempt))
    attempt += 1
  }

  run()
  return {
    close() {
      closed = true
      clearTimeout(retryTimer)
      controller?.abort()
    },
  }
}
