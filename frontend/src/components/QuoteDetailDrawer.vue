<!--
  Teklif ayrıntısı (yan panel): sabitlenmiş satırlar, indirimler, KDV, satır tutarı ve
  her satırın onay göstergeleri (marj / stok). Teklif oluştuğu anda sabitlendiği için
  burada görünen değerler sonraki stok/maliyet değişikliklerinden etkilenmez.
-->
<template>
  <Drawer :visible="Boolean(quoteId)" position="right" :style="{ width: 'min(760px, 100vw)' }"
          @update:visible="(v) => { if (!v) emit('close') }">
    <template #header>
      <div class="head">
        <span class="muted small">Teklif</span>
        <span class="mono title">{{ quoteId }}</span>
      </div>
    </template>

    <Message v-if="error" severity="error" :closable="false">{{ error }}</Message>
    <div v-else-if="!quote" class="loading"><ProgressSpinner style="width: 32px; height: 32px" /></div>

    <template v-else>
      <div class="meta">
        <div><span class="label">Durum</span>
          <Tag :value="status.label" :severity="status.severity" :icon="status.icon" /></div>
        <div><span class="label">Alıcı</span>{{ customerName }}</div>
        <div><span class="label">Depo</span>{{ warehouseName }}</div>
        <div><span class="label">Oluşturma</span>{{ formatDateTime(quote.createdAt) }}</div>
        <div><span class="label">Son değişiklik</span>{{ formatDateTime(quote.updatedAt) }}</div>
      </div>

      <DataTable :value="quote.lines" dataKey="lineNo" size="small" class="lines">
        <Column field="lineNo" header="#" style="width: 40px" />
        <Column header="Ürün">
          <template #body="{ data }">
            <div class="mono">{{ data.sku }}</div>
            <div class="muted small">{{ productName(data.sku) }}</div>
          </template>
        </Column>
        <Column header="Miktar" bodyClass="num" headerClass="th-num">
          <template #body="{ data }">
            {{ formatQty(data.quantity) }} {{ data.unit === 'KOLI' ? 'koli' : 'adet' }}
            <div v-if="data.unit === 'KOLI'" class="muted small">{{ formatQty(data.quantityUnits) }} adet</div>
          </template>
        </Column>
        <Column header="Liste fiyatı" bodyClass="num" headerClass="th-num">
          <template #body="{ data }">{{ formatMoney(data.listPrice) }}</template>
        </Column>
        <Column header="İndirim" bodyClass="num" headerClass="th-num">
          <template #body="{ data }">
            <div v-tooltip.left="'Kademe / alıcı'">{{ formatPercent(data.tierDiscountPercent) }} · {{ formatPercent(data.customerDiscountPercent) }}</div>
          </template>
        </Column>
        <Column header="KDV" bodyClass="num" headerClass="th-num">
          <template #body="{ data }">{{ formatPercent(data.vatPercent) }}</template>
        </Column>
        <Column header="Net" bodyClass="num" headerClass="th-num">
          <template #body="{ data }"><span class="cell-strong">{{ formatMoney(data.net) }}</span></template>
        </Column>
        <Column header="Kontrol" style="width: 120px">
          <template #body="{ data }">
            <div class="checks">
              <Tag :severity="data.marginOk ? 'success' : 'warn'" :value="data.marginOk ? 'Marj' : 'Marj altı'" />
              <Tag :severity="data.stockOk ? 'success' : 'danger'" :value="data.stockOk ? 'Stok' : 'Stok yok'" />
            </div>
          </template>
        </Column>
      </DataTable>

      <div class="totals">
        <span class="muted">Net toplam</span><span class="num">{{ formatMoney(quote.netTotal) }}</span>
        <span class="muted">KDV</span><span class="num">{{ formatMoney(quote.vatTotal) }}</span>
        <span class="grand">Genel toplam</span><span class="num grand">{{ formatMoney(quote.grandTotal) }}</span>
      </div>

      <Message v-if="quote.requiresApproval" severity="warn" :closable="false" class="note">
        Bu teklif onay gerektiriyor (marj altı veya eldeki stok yetersiz satır var); kabul edilemez.
      </Message>
    </template>
  </Drawer>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import Column from 'primevue/column'
import DataTable from 'primevue/datatable'
import Drawer from 'primevue/drawer'
import Message from 'primevue/message'
import ProgressSpinner from 'primevue/progressspinner'
import Tag from 'primevue/tag'
import { onLive, useApi } from '../composables/session.js'
import { formatDateTime, formatMoney, formatPercent, formatQty, quoteStatusView } from '../utils/format.js'

const props = defineProps({
  quoteId: { type: String, default: null },
  customers: { type: Array, default: () => [] },
  warehouses: { type: Array, default: () => [] },
  products: { type: Array, default: () => [] },
})
const emit = defineEmits(['close'])
const api = useApi()
const quote = ref(null)
const error = ref('')

const status = computed(() => (quote.value ? quoteStatusView(quote.value) : {}))
const customerName = computed(() => props.customers.find((c) => c.id === quote.value?.customerId)?.name ?? quote.value?.customerId)
const warehouseName = computed(() => props.warehouses.find((w) => w.id === quote.value?.warehouseId)?.name ?? quote.value?.warehouseId)
const productName = (sku) => props.products.find((p) => p.sku === sku)?.name ?? ''

async function load(id) {
  error.value = ''
  try {
    const data = await api.quote(id)
    if (props.quoteId === id) quote.value = data
  } catch (e) {
    if (props.quoteId === id) error.value = `Teklif okunamadı: ${e.message}`
  }
}

watch(() => props.quoteId, (id) => {
  quote.value = null
  if (id) load(id)
})

// Panel açıkken teklifin durumu değişirse (başka kullanıcı kabul/iptal etti) güncellenir.
const stopLive = onLive((name, data) => {
  if (!props.quoteId) return
  if (name === 'ready' || name === 'resync' || (name === 'quote' && data?.quoteId === props.quoteId)) load(props.quoteId)
})
onBeforeUnmount(stopLive)
</script>

<style scoped>
.head { display: flex; flex-direction: column; }
.title { font-size: 17px; font-weight: 600; }
.small { font-size: 12px; }
.loading { display: flex; justify-content: center; padding: 40px; }
.meta { display: grid; grid-template-columns: repeat(auto-fill, minmax(200px, 1fr)); gap: 12px 24px; margin-bottom: 16px; }
.meta > div { display: flex; flex-direction: column; align-items: flex-start; gap: 4px; }
.label { font-size: 12px; font-weight: 600; color: var(--text-muted); }
.lines { margin-bottom: 16px; }
.checks { display: flex; flex-direction: column; gap: 4px; align-items: flex-start; }
.note { margin-top: 16px; }
</style>
