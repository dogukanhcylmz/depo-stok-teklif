// Depo hareketlerinin kullanıcıya gösterilen sade karşılıkları (saf; test edilir).
// Teknik tür adları (Receipt, Issue ...) ekranda görünmez; her hareket günlük dille anlatılır.
import { formatMoney, formatQty } from './format.js'

/** Özet sayılarının sırası ve adları (API byType anahtarları). */
export const MOVEMENT_KINDS = [
  { kind: 'Receipt', label: 'mal girişi', icon: 'pi pi-arrow-down' },
  { kind: 'Issue', label: 'çıkış', icon: 'pi pi-arrow-up' },
  { kind: 'TransferIn', label: 'gelen transfer', icon: 'pi pi-sign-in' },
  { kind: 'TransferOut', label: 'giden transfer', icon: 'pi pi-sign-out' },
  { kind: 'Count', label: 'sayım', icon: 'pi pi-check-square' },
  { kind: 'Hold', label: 'karantinaya alma', icon: 'pi pi-lock' },
  { kind: 'Release', label: 'karantinadan çıkarma', icon: 'pi pi-lock-open' },
]

/**
 * Tek hareketin ekrandaki karşılığı.
 * @param {object} m  API'den gelen hareket
 * @param {(id: string) => string} warehouseName  depo kodu -> adı
 */
export function describeMovement(m, warehouseName = (id) => id) {
  const unitText = m.unit === 'KOLI' ? `${formatQty(m.quantity)} koli = ${formatQty(m.quantityUnits)} adet` : `${formatQty(m.quantityUnits)} adet`
  switch (m.type) {
    case 'Receipt':
      return {
        label: 'Mal girişi', severity: 'success', icon: 'pi pi-arrow-down', cls: 'cell-good',
        qty: `+${formatQty(m.quantityUnits)}`,
        note: `${unitText} depoya girdi; ${m.unit === 'KOLI' ? 'koli' : 'adet'} başı maliyet ${formatMoney(m.unitCost)}`,
      }
    case 'Issue':
      return { label: 'Çıkış', severity: 'danger', icon: 'pi pi-arrow-up', cls: 'cell-bad', qty: `−${formatQty(m.quantityUnits)}`, note: `${unitText} depodan çıktı` }
    case 'Transfer':
      return m.direction === 'in'
        ? { label: 'Gelen transfer', severity: 'info', icon: 'pi pi-sign-in', cls: 'cell-good', qty: `+${formatQty(m.quantityUnits)}`, note: `${warehouseName(m.warehouseId)} deposundan geldi` }
        : { label: 'Giden transfer', severity: 'info', icon: 'pi pi-sign-out', cls: 'cell-bad', qty: `−${formatQty(m.quantityUnits)}`, note: `${warehouseName(m.toWarehouseId)} deposuna gönderildi` }
    case 'Count':
      return { label: 'Sayım', severity: 'secondary', icon: 'pi pi-check-square', cls: 'cell-strong', qty: `= ${formatQty(m.quantityUnits)}`, note: `Rafta ${unitText} sayıldı; stok bu sayıya eşitlendi` }
    case 'Hold':
      return { label: 'Karantinaya alma', severity: 'warn', icon: 'pi pi-lock', cls: 'cell-warn', qty: formatQty(m.quantityUnits), note: `${unitText} kalite kontrol için kullanıma kapatıldı (stokta kalır)` }
    case 'Release':
      return { label: 'Karantinadan çıkarma', severity: 'success', icon: 'pi pi-lock-open', cls: 'cell-good', qty: formatQty(m.quantityUnits), note: `${unitText} yeniden kullanılabilir oldu` }
    default:
      return { label: m.type, severity: 'secondary', icon: 'pi pi-question', cls: '', qty: formatQty(m.quantityUnits), note: '' }
  }
}
