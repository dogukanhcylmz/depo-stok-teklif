// Oturum ve canlı yayın durumu (uygulama genelinde tek örnek).
//
// - API anahtarı sessionStorage'da tutulur: sekme kapanınca silinir, başka sekmeye
//   veya kalıcı depolamaya yazılmaz. Anahtar şirketi belirler (seed.json'daki apiKey).
// - Canlı yayın bağlantısı oturum açılınca kurulur, çıkışta kapanır.
// - Ekranlar `onLive(handler)` ile olaylara abone olur. `ready` ve `resync` olaylarını
//   "her şeyi baştan oku" sinyali olarak alırlar (bağlantı kopup gelince güncel durum).
import { reactive, readonly } from 'vue'
import { ApiError, createApi } from '../api/client.js'
import { connectLive } from '../api/sse.js'

const STORAGE_KEY = 'depo-stok-teklif.apiKey'

const state = reactive({
  apiKey: null,
  company: null, // { companyId, name, minMarginPercent }
  liveStatus: 'offline', // offline | connecting | live | reconnecting | unauthorized
  lastSyncAt: null,
})

let api = null
let live = null
const listeners = new Set()

function storage() {
  try {
    return window.sessionStorage
  } catch {
    return null // gizli mod / engellenmiş depolama: oturum yalnızca bellekte kalır
  }
}

function emit(name, data) {
  if (name === 'ready' || name === 'resync') state.lastSyncAt = new Date()
  for (const handler of listeners) {
    try {
      handler(name, data)
    } catch (error) {
      console.error('Canlı yayın işleyicisi hata verdi', error)
    }
  }
}

function startLive() {
  live?.close()
  live = connectLive({
    apiKey: state.apiKey,
    onEvent: emit,
    onStatus: (status) => {
      state.liveStatus = status
      if (status === 'unauthorized') logout()
    },
  })
}

/** Anahtarı doğrular (GET /me) ve oturumu açar. Geçersizse ApiError fırlatır. */
export async function login(apiKey) {
  const key = apiKey.trim()
  const candidate = createApi(key)
  const company = await candidate.me()
  state.apiKey = key
  state.company = company
  api = candidate
  storage()?.setItem(STORAGE_KEY, key)
  startLive()
  return company
}

/** Sayfa yenilendiğinde kayıtlı anahtarla oturumu geri yükler. */
export async function restoreSession() {
  const key = storage()?.getItem(STORAGE_KEY)
  if (!key) return false
  try {
    await login(key)
    return true
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) storage()?.removeItem(STORAGE_KEY)
    return false
  }
}

export function logout() {
  live?.close()
  live = null
  api = null
  state.apiKey = null
  state.company = null
  state.liveStatus = 'offline'
  storage()?.removeItem(STORAGE_KEY)
}

/** Oturum açıkken API istemcisi. */
export function useApi() {
  if (!api) throw new Error('Oturum açık değil')
  return api
}

/** Canlı yayın olaylarına abone olur; aboneliği kaldıran fonksiyonu döner. */
export function onLive(handler) {
  listeners.add(handler)
  return () => listeners.delete(handler)
}

export const session = readonly(state)
