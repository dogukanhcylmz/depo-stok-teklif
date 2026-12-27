<!--
  Teklif listesi (görev: "Durum ve onay gereği görünür. Teklif kabul ve iptal edilebilir").

  Çift tıklama koruması: işlem süren teklifin düğmeleri devre dışıdır ve işlem bitene
  kadar ikinci istek gönderilmez. Sunucu da kabul/iptali tekrar çağrılabilir yaptığı
  için (aynı teklife ikinci kabul stoğu ikinci kez ayırmaz) ikinci savunma hattı vardır.
  Canlı: `quote` olayında liste yeniden okunur (başka kullanıcının kabulü de görünür).
-->
<template>
  <div class="page-header">
    <div>
      <h1>Teklifler</h1>
      <p class="subtitle">Teklif oluştuğu anda sabitlenir; kabul, kullanılabilir stoğu ayırır.</p>
    </div>
    <div class="toolbar">
      <SelectButton v-model="filter" :options="FILTERS" optionLabel="label" optionValue="value"
                    :allowEmpty="false" aria-label="Durum filtresi" />
      <Button icon="pi pi-refresh" severity="secondary" outlined aria-label="Yenile"
              v-tooltip.bottom="'Yenile'" :loading="loading" @click="load" />
      <Button label="Yeni teklif" icon="pi pi-plus" @click="router.push('/teklifler/yeni')" />
    </div>
  </div>

  <Message v-if="error" severity="error" :closable="false" class="mb">
    {{ error }} <Button label="Tekrar dene" text size="small" @click="load" />
  </Message>

  <div class="card">
    <DataTable :value="visible" dataKey="quoteId" size="small" stripedRows scrollable
               :loading="loading && !quotes.length" :rowClass="rowClass" paginator :rows="20"
               :rowsPerPageOptions="[20, 50, 100]" selectionMode="single" @rowSelect="openDetail($event.data)"
               :metaKeySelection="false">
      <template #empty><div class="empty">Bu filtreye uyan teklif yok.</div></template>
      <Column field="quoteId" header="Teklif no">
        <template #body="{ data }"><span class="mono">{{ data.quoteId }}</span></template>
      </Column>
      <Column header="Alıcı">
        <template #body="{ data }">{{ customerName(data.customerId) }}</template>
      </Column>
      <Column header="Depo">
        <template #body="{ data }">{{ warehouseName(data.warehouseId) }}</template>
      </Column>
      <Column header="Oluşturma">
        <template #body="{ data }"><span class="muted">{{ formatDateTime(data.createdAt) }}</span></template>
      </Column>
      <Column header="Net" bodyClass="num" headerClass="th-num">
        <template #body="{ data }">{{ formatMoney(data.netTotal) }}</template>
      </Column>
      <Column header="Genel toplam" bodyClass="num" headerClass="th-num">
        <template #body="{ data }"><span class="cell-strong">{{ formatMoney(data.grandTotal) }}</span></template>
      </Column>
      <Column header="Durum" style="width: 150px">
        <template #body="{ data }">
          <Tag :value="quoteStatusView(data).label" :severity="quoteStatusView(data).severity"
               :icon="quoteStatusView(data).icon" />
        </template>
      </Column>
      <Column header="İşlemler" style="width: 210px" bodyClass="actions">
        <template #body="{ data }">
          <div class="row-actions" @click.stop>
            <Button v-if="quoteActions(data).canAccept" label="Kabul et" icon="pi pi-check" size="small"
                    :loading="busy[data.quoteId] === 'accept'" :disabled="Boolean(busy[data.quoteId])"
                    @click="accept(data)" />
            <Button v-if="quoteActions(data).canCancel" label="İptal" icon="pi pi-times" size="small"
                    severity="secondary" outlined :loading="busy[data.quoteId] === 'cancel'"
                    :disabled="Boolean(busy[data.quoteId])" @click="confirmCancel(data)" />
          </div>
        </template>
      </Column>
    </DataTable>
  </div>

  <QuoteDetailDrawer :quoteId="detailId" :customers="customers" :warehouses="warehouses"
                     :products="products" @close="detailId = null" />
  <ProblemDialog :problem="problem" @close="problem = null" />
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useConfirm } from 'primevue/useconfirm'
import { useToast } from 'primevue/usetoast'
import Button from 'primevue/button'
import Column from 'primevue/column'
import DataTable from 'primevue/datatable'
import Message from 'primevue/message'
import SelectButton from 'primevue/selectbutton'
import Tag from 'primevue/tag'
import ProblemDialog from '../components/ProblemDialog.vue'
import QuoteDetailDrawer from '../components/QuoteDetailDrawer.vue'
import { onLive, useApi } from '../composables/session.js'
import { formatDateTime, formatMoney, quoteActions, quoteStatusView } from '../utils/format.js'
import { describeProblem } from '../utils/problems.js'

const FILTERS = [
  { label: 'Tümü', value: 'all' },
  { label: 'Açık', value: 'Open' },
  { label: 'Onay gerekli', value: 'approval' },
  { label: 'Kabul', value: 'Accepted' },
  { label: 'İptal', value: 'Cancelled' },
]

const api = useApi()
const router = useRouter()
const toast = useToast()
const confirm = useConfirm()

const quotes = ref([])
const customers = ref([])
const warehouses = ref([])
const products = ref([])
const filter = ref('all')
const loading = ref(false)
const error = ref('')
const busy = reactive({}) // quoteId -> 'accept' | 'cancel' (işlem sürüyor)
const problem = ref(null)
const detailId = ref(null)
const flashing = ref(new Set())
let requestSeq = 0
let reloadTimer = null

const visible = computed(() => {
  if (filter.value === 'all') return quotes.value
  if (filter.value === 'approval') return quotes.value.filter((q) => q.status === 'Open' && q.requiresApproval)
  if (filter.value === 'Open') return quotes.value.filter((q) => q.status === 'Open' && !q.requiresApproval)
  return quotes.value.filter((q) => q.status === filter.value)
})

const customerName = (id) => customers.value.find((c) => c.id === id)?.name ?? id
const warehouseName = (id) => warehouses.value.find((w) => w.id === id)?.name ?? id
const rowClass = (data) => (flashing.value.has(data.quoteId) ? 'row-flash' : '')

async function load({ flashIds = [] } = {}) {
  const seq = ++requestSeq
  loading.value = true
  try {
    const data = await api.quotes({ limit: 500 })
    if (seq !== requestSeq) return
    quotes.value = data
    error.value = ''
    if (flashIds.length) {
      flashing.value = new Set(flashIds)
      setTimeout(() => { flashing.value = new Set() }, 2500)
    }
  } catch (e) {
    if (seq === requestSeq) error.value = `Teklifler okunamadı: ${e.message}`
  } finally {
    if (seq === requestSeq) loading.value = false
  }
}

const pendingFlash = new Set()
function scheduleReload(ids = []) {
  ids.forEach((id) => pendingFlash.add(id))
  clearTimeout(reloadTimer)
  reloadTimer = setTimeout(() => {
    const flashIds = [...pendingFlash]
    pendingFlash.clear()
    load({ flashIds })
  }, 150)
}

/** Satırı sunucunun döndürdüğü güncel teklifle değiştirir (olay beklemeden). */
function replaceRow(updated) {
  const index = quotes.value.findIndex((q) => q.quoteId === updated.quoteId)
  if (index !== -1) quotes.value[index] = { ...quotes.value[index], ...updated }
}

async function accept(quote) {
  if (busy[quote.quoteId]) return // çift tıklama: ikinci istek gönderilmez
  busy[quote.quoteId] = 'accept'
  try {
    replaceRow(await api.acceptQuote(quote.quoteId))
    toast.add({ severity: 'success', summary: 'Teklif kabul edildi', detail: `${quote.quoteId} için stok ayrıldı.`, life: 4000 })
  } catch (e) {
    problem.value = describeProblem(e, 'accept')
    scheduleReload() // durum başka biri tarafından değişmiş olabilir
  } finally {
    delete busy[quote.quoteId]
  }
}

function confirmCancel(quote) {
  const reserved = quote.status === 'Accepted'
  confirm.require({
    header: 'Teklif iptal edilsin mi?',
    message: reserved
      ? `${quote.quoteId} kabul edilmiş; iptal edilince ayrılan stok serbest bırakılır.`
      : `${quote.quoteId} iptal edilecek. Bu işlem geri alınamaz.`,
    icon: 'pi pi-exclamation-triangle',
    acceptProps: { label: 'İptal et', severity: 'danger' },
    rejectProps: { label: 'Vazgeç', severity: 'secondary', outlined: true },
    accept: () => cancel(quote),
  })
}

async function cancel(quote) {
  if (busy[quote.quoteId]) return
  busy[quote.quoteId] = 'cancel'
  try {
    replaceRow(await api.cancelQuote(quote.quoteId))
    toast.add({ severity: 'info', summary: 'Teklif iptal edildi', detail: quote.quoteId, life: 4000 })
  } catch (e) {
    problem.value = describeProblem(e, 'cancel')
    scheduleReload()
  } finally {
    delete busy[quote.quoteId]
  }
}

function openDetail(quote) {
  detailId.value = quote.quoteId
}

const stopLive = onLive((name, data) => {
  if (name === 'ready' || name === 'resync') scheduleReload()
  else if (name === 'quote' && data?.quoteId) scheduleReload([data.quoteId])
})

onMounted(async () => {
  load()
  try {
    ;[customers.value, warehouses.value, products.value] = await Promise.all([
      api.customers(), api.warehouses(), api.products(),
    ])
  } catch (e) {
    error.value = `Ana veriler okunamadı: ${e.message}`
  }
})

onBeforeUnmount(() => {
  stopLive()
  clearTimeout(reloadTimer)
})
</script>

<style scoped>
.mb { margin-bottom: 16px; }
.empty { padding: 24px; text-align: center; color: var(--text-muted); }
.row-actions { display: flex; gap: 6px; justify-content: flex-end; }
:deep(.p-datatable-tbody > tr) { cursor: pointer; }
</style>
