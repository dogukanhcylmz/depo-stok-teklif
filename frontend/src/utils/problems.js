// API hatasını kullanıcıya gösterilecek açıklamaya çevirir (saf; test edilir).
// Görev: "Stok yetmediğinde kullanıcı nedenini görür".
import { ApiError } from '../api/client.js'

/**
 * @param {unknown} error  createApi çağrısından gelen hata
 * @param {'accept'|'cancel'|'create'} action
 * @returns {{title: string, message: string, severity: string, shortages?: any[], reasons?: any[], hint?: string}}
 */
export function describeProblem(error, action) {
  const verb = { accept: 'Teklif kabul edilemedi', cancel: 'Teklif iptal edilemedi', create: 'Teklif oluşturulamadı' }[action]
  if (!(error instanceof ApiError)) {
    return { title: verb, message: 'Beklenmeyen bir hata oluştu.', severity: 'error' }
  }
  const { shortages, reasons } = error.details
  if (error.status === 409 && Array.isArray(shortages) && shortages.length) {
    const quarantine = shortages.some((s) => (s.quarantined ?? 0) > 0)
    return {
      title: verb,
      message: 'Kullanılabilir stok yetmiyor; hiçbir satır için stok ayrılmadı.',
      severity: 'error',
      shortages,
      hint: quarantine
        ? 'Karantinadaki ürün kalite kontrol bitene kadar kullanılamaz. Karantinadan çıkınca teklif yeniden kabul edilebilir.'
        : 'Başka bir teklif aynı stoğu ayırmış olabilir. Stok girişi olunca tekrar deneyin.',
    }
  }
  if (error.status === 409 && Array.isArray(reasons) && reasons.length) {
    return {
      title: verb,
      message: 'Bu teklif onay gerektiriyor; onay akışı bu sistemin kapsamı dışında.',
      severity: 'warn',
      reasons,
    }
  }
  return { title: verb, message: error.message, severity: error.status >= 500 || error.status === 0 ? 'error' : 'warn' }
}
