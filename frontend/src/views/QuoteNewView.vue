<!--
  Teklif hazırlama: alıcı, depo ve satırlar (ürün, miktar, birim ADET/KOLI).

  Tutar, indirim, KDV, marj ve stok kontrolü SUNUCUDA hesaplanır (domain/pricing.py);
  ekran para hesabı yapmaz, yalnızca bilgi amaçlı liste fiyatı ve depodaki kullanılabilir
  stoğu gösterir. Gönderimden sonra sunucunun sabitlediği teklif gösterilir.

  Çift tıklama / tekrar gönderim: teklif numarası (quoteId) formda üretilir ve form
  sıfırlanana kadar değişmez. Aynı form iki kez gönderilse de sunucu aynı quoteId'ye ilk
  teklifi döner (201 yeni, 200 zaten vardı) -> ikinci teklif oluşmaz. Gönderim sürerken
  düğme de kilitlidir.
-->
<template>
  <div class="page-header">
    <div>
      <h1>Yeni teklif</h1>
      <p class="subtitle">Fiyat, indirim, KDV ve onay kontrolü sunucuda hesaplanır; teklif oluştuğu anda sabitlenir.</p>
    </div>
    <div class="toolbar">
      <Button label="Teklif listesi" icon="pi pi-list" severity="secondary" outlined @click="router.push('/teklifler')" />
    </div>
  </div>

  <Message v-if="loadError" severity="error" :closable="false" class="mb">{{ loadError }}</Message>

  <!-- Sonuç: sunucunun sabitlediği teklif -->
  <div v-if="result" class="card mb">
    <div class="card-header">
      <h2>
        <i class="pi pi-check-circle ok-icon" />
        Teklif {{ resultCreated ? 'oluşturuldu' : 'zaten vardı' }} · <span class="mono">{{ result.quoteId }}</span>
      </h2>
      <Tag :value="statusView.label" :severity="statusView.severity" :icon="statusView.icon" />
    </div>
    <div class="card-body">
      <Message v-if="!resultCreated" severity="info" :closable="false" class="mb">
        Bu teklif numarasıyla daha önce bir teklif oluşturulmuştu; ikinci teklif oluşturulmadı, mevcut teklif gösteriliyor.
      </Message>
      <Message v-if="result.requiresApproval" severity="warn" :closable="false" class="mb">
        Onay gerekiyor: marj altında veya eldeki stoğu yetmeyen satır var. Bu teklif kabul edilemez.
      </Message>
      <DataTable :value="result.lines" dataKey="lineNo" size="small" class="mb">
        <Column field="lineNo" header="#" style="width: 40px" />
        <Column header="Ürün"><template #body="{ data }"><span class="mono">{{ data.sku }}</span> · {{ productName(data.sku) }}</template></Column>
        <Column header="Miktar" bodyClass="num" headerClass="th-num">
          <template #body="{ data }">{{ formatQty(data.quantity) }} {{ data.unit === 'KOLI' ? 'koli' : 'adet' }}</template>
        </Column>
        <Column header="İndirim (kademe · alıcı)" bodyClass="num" headerClass="th-num">
          <template #body="{ data }">{{ formatPercent(data.tierDiscountPercent) }} · {{ formatPercent(data.customerDiscountPercent) }}</template>
        </Column>
        <Column header="Net" bodyClass="num" headerClass="th-num">
          <template #body="{ data }"><span class="cell-strong">{{ formatMoney(data.net) }}</span></template>
        </Column>
        <Column header="Kontrol">
          <template #body="{ data }">
            <Tag :severity="data.marginOk ? 'success' : 'warn'" :value="data.marginOk ? 'Marj uygun' : 'Marj altı'" class="mr" />
            <Tag :severity="data.stockOk ? 'success' : 'danger'" :value="data.stockOk ? 'Stok var' : 'Stok yetersiz'" />
          </template>
        </Column>
      </DataTable>
      <div class="result-foot">
        <div class="totals">
          <span class="muted">Net toplam</span><span class="num">{{ formatMoney(result.netTotal) }}</span>
          <span class="muted">KDV</span><span class="num">{{ formatMoney(result.vatTotal) }}</span>
          <span class="grand">Genel toplam</span><span class="num grand">{{ formatMoney(result.grandTotal) }}</span>
        </div>
        <div class="toolbar">
          <Button v-if="actions.canAccept" label="Kabul et ve stok ayır" icon="pi pi-check"
                  :loading="accepting" :disabled="accepting" @click="acceptResult" />
          <Button label="Yeni teklif" icon="pi pi-plus" severity="secondary" outlined @click="resetForm" />
        </div>
      </div>
    </div>
  </div>

  <!-- Form -->
  <form v-else class="card" @submit.prevent="submit">
    <div class="card-header">
      <h2>Teklif bilgileri</h2>
      <span class="muted small">Teklif no: <span class="mono">{{ quoteId }}</span></span>
    </div>
    <div class="card-body">
      <div class="form-grid">
        <div class="field">
          <label for="customer">Alıcı</label>
          <Select v-model="customerId" inputId="customer" :options="customers" optionValue="id"
                  :optionLabel="(c) => `${c.name} (%${c.discountPercent} indirim)`" placeholder="Alıcı seçin"
                  filter :invalid="submitted && !customerId" fluid />
        </div>
        <div class="field">
          <label for="warehouse">Depo</label>
          <Select v-model="warehouseId" inputId="warehouse" :options="warehouses" optionLabel="name" optionValue="id"
                  placeholder="Depo seçin" :invalid="submitted && !warehouseId" fluid />
          <span class="help">Maliyet ve stok kontrolü bu depoya göre yapılır.</span>
        </div>
      </div>

      <h3 class="section-title">Satırlar</h3>
      <div class="lines">
        <div class="line line-head" aria-hidden="true">
          <span>Ürün</span><span>Miktar</span><span>Birim</span><span class="num">Liste fiyatı</span><span class="num">Kullanılabilir</span><span />
        </div>
        <div v-for="(line, i) in lines" :key="line.key" class="line">
          <Select v-model="line.sku" :options="products" optionValue="sku" :optionLabel="(p) => `${p.sku} · ${p.name}`"
                  placeholder="Ürün seçin" filter :invalid="submitted && !line.sku" fluid :aria-label="`Satır ${i + 1} ürün`" />
          <InputNumber v-model="line.quantity" :min="1" :max="1000000000000" :useGrouping="true" locale="tr-TR"
                       :invalid="submitted && !(line.quantity > 0)" fluid :aria-label="`Satır ${i + 1} miktar`" />
          <SelectButton v-model="line.unit" :options="UNITS" optionLabel="label" optionValue="value" :allowEmpty="false"
                        :aria-label="`Satır ${i + 1} birim`" />
          <span class="num muted">{{ lineInfo(line).price }}</span>
          <span class="num" :class="lineInfo(line).short ? 'cell-bad' : 'muted'"
                v-tooltip.top="lineInfo(line).short ? 'İstenen adet kullanılabilir stoğu aşıyor; kabulde 409 alınabilir' : ''">
            {{ lineInfo(line).available }}
          </span>
          <Button icon="pi pi-trash" text severity="secondary" :disabled="lines.length === 1"
                  :aria-label="`Satır ${i + 1} sil`" @click="removeLine(i)" />
        </div>
      </div>
      <Button label="Satır ekle" icon="pi pi-plus" text size="small" @click="addLine" :disabled="lines.length >= 500" />

      <Message v-if="formError" severity="error" :closable="false" class="mt">{{ formError }}</Message>

      <div class="form-foot">
        <span class="muted small">KOLI, ürünün koli içi adediyle adede çevrilir; kademe indirimi adet karşılığına göre seçilir.</span>
        <Button type="submit" label="Teklif oluştur" icon="pi pi-file-check" :loading="submitting" :disabled="submitting" />
      </div>
    </div>
  </form>

  <ProblemDialog :problem="problem" @close="problem = null" />
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'
import Column from 'primevue/column'
import DataTable from 'primevue/datatable'
import InputNumber from 'primevue/inputnumber'
import Message from 'primevue/message'
import Select from 'primevue/select'
import SelectButton from 'primevue/selectbutton'
import Tag from 'primevue/tag'
import ProblemDialog from '../components/ProblemDialog.vue'
import { onLive, useApi } from '../composables/session.js'
import { formatMoney, formatPercent, formatQty, newQuoteId, quoteActions, quoteStatusView } from '../utils/format.js'
import { describeProblem } from '../utils/problems.js'

const UNITS = [{ label: 'Adet', value: 'ADET' }, { label: 'Koli', value: 'KOLI' }]
const api = useApi()
const router = useRouter()
const toast = useToast()

const customers = ref([])
const warehouses = ref([])
const products = ref([])
const stock = ref([]) // seçili depodaki stok (yalnızca bilgi amaçlı)
const loadError = ref('')

let lineKey = 0
const blankLine = () => ({ key: ++lineKey, sku: null, quantity: 1, unit: 'ADET' })
const quoteId = ref(newQuoteId())
const customerId = ref(null)
const warehouseId = ref(null)
const lines = ref([blankLine()])
const submitted = ref(false)
const submitting = ref(false)
const formError = ref('')

const result = ref(null)
const resultCreated = ref(false)
const accepting = ref(false)
const problem = ref(null)

const statusView = computed(() => (result.value ? quoteStatusView(result.value) : {}))
const actions = computed(() => (result.value ? quoteActions(result.value) : {}))
const productName = (sku) => products.value.find((p) => p.sku === sku)?.name ?? ''

/** Satırın bilgi alanları: liste fiyatı ve depodaki kullanılabilir stok (adet). */
function lineInfo(line) {
  const product = products.value.find((p) => p.sku === line.sku)
  if (!product) return { price: '—', available: '—', short: false }
  const row = stock.value.find((s) => s.sku === line.sku)
  const units = (line.quantity || 0) * (line.unit === 'KOLI' ? product.packSize : 1)
  const available = row ? row.available : 0
  return {
    price: `${formatMoney(product.listPrice)}${line.unit === 'KOLI' ? ' /adet' : ''}`,
    available: warehouseId.value ? `${formatQty(available)} adet` : '—',
    short: Boolean(warehouseId.value) && units > available,
  }
}

function addLine() { lines.value.push(blankLine()) }
function removeLine(i) { lines.value.splice(i, 1) }

function validate() {
  if (!customerId.value) return 'Alıcı seçin.'
  if (!warehouseId.value) return 'Depo seçin.'
  if (lines.value.some((l) => !l.sku)) return 'Her satırda ürün seçin.'
  if (lines.value.some((l) => !(Number.isInteger(l.quantity) && l.quantity > 0))) return 'Miktar pozitif tam sayı olmalı.'
  return ''
}

async function submit() {
  if (submitting.value) return // çift tıklama: ikinci istek gönderilmez
  submitted.value = true
  formError.value = validate()
  if (formError.value) return
  submitting.value = true
  try {
    const { status, data } = await api.createQuote({
      quoteId: quoteId.value,
      customerId: customerId.value,
      warehouseId: warehouseId.value,
      lines: lines.value.map((l) => ({ sku: l.sku, quantity: l.quantity, unit: l.unit })),
    })
    result.value = data
    resultCreated.value = status === 201
  } catch (e) {
    // Ağ hatasında quoteId aynı kalır: kullanıcı tekrar gönderirse sunucu teklifi
    // oluşturduysa onu döner, oluşturmadıysa şimdi oluşturur. Çift teklif olmaz.
    formError.value = e.status === 422 ? `Geçersiz bilgi: ${detailText(e.body)}` : e.message
  } finally {
    submitting.value = false
  }
}

function detailText(body) {
  if (typeof body?.detail === 'string') return body.detail
  if (Array.isArray(body?.detail)) return body.detail.map((d) => d.msg).join('; ')
  return 'istek reddedildi'
}

async function acceptResult() {
  if (accepting.value) return
  accepting.value = true
  try {
    result.value = await api.acceptQuote(result.value.quoteId)
    toast.add({ severity: 'success', summary: 'Teklif kabul edildi', detail: 'Stok ayrıldı.', life: 4000 })
  } catch (e) {
    problem.value = describeProblem(e, 'accept')
  } finally {
    accepting.value = false
  }
}

function resetForm() {
  result.value = null
  submitted.value = false
  formError.value = ''
  quoteId.value = newQuoteId() // yeni teklif = yeni numara
  lines.value = [blankLine()]
}

async function loadStock() {
  if (!warehouseId.value) return
  try {
    stock.value = await api.stockList(warehouseId.value)
  } catch {
    stock.value = [] // bilgi amaçlı; okunamazsa form yine çalışır
  }
}
watch(warehouseId, loadStock)

const stopLive = onLive((name, data) => {
  if (name === 'ready' || name === 'resync' || (name === 'stock' && data?.warehouses?.includes(warehouseId.value))) loadStock()
  if (name === 'quote' && result.value && data?.quoteId === result.value.quoteId) {
    api.quote(result.value.quoteId).then((q) => { result.value = q }).catch(() => {})
  }
})

onMounted(async () => {
  try {
    ;[customers.value, warehouses.value, products.value] = await Promise.all([
      api.customers(), api.warehouses(), api.products(),
    ])
  } catch (e) {
    loadError.value = `Ana veriler okunamadı: ${e.message}`
  }
})
onBeforeUnmount(stopLive)
</script>

<style scoped>
.mb { margin-bottom: 16px; }
.mt { margin-top: 12px; }
.mr { margin-right: 6px; }
.small { font-size: 12px; }
.ok-icon { color: var(--good); margin-right: 6px; }
.section-title { font-size: 14px; font-weight: 600; margin: 24px 0 8px; }
.lines { display: grid; gap: 8px; margin-bottom: 8px; }
.line { display: grid; grid-template-columns: minmax(220px, 2.4fr) minmax(110px, 1fr) 130px minmax(110px, 1fr) minmax(110px, 1fr) 40px; gap: 10px; align-items: center; }
.line-head { font-size: 12px; font-weight: 600; color: var(--text-muted); }
.form-foot { display: flex; align-items: center; justify-content: space-between; gap: 16px; margin-top: 20px; padding-top: 16px; border-top: 1px solid var(--border); flex-wrap: wrap; }
.result-foot { display: flex; align-items: flex-end; justify-content: space-between; gap: 16px; flex-wrap: wrap-reverse; }
@media (max-width: 900px) {
  .line { grid-template-columns: 1fr 1fr; padding: 12px; border: 1px solid var(--border); border-radius: var(--radius); }
  .line-head { display: none; }
}
</style>
