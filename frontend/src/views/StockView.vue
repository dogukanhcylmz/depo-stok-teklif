<!--
  Stok durumu: seçilen depodaki ürünlerin eldeki, rezerve, karantina ve kullanılabilir
  miktarı ile FIFO stok değeri (görev: "Değişiklikler sayfa yenilenmeden görünür";
  karantina talebi: "Stok ekranı karantina miktarını da gösterir").

  Canlı güncelleme: `stock` olayı bu depoyu içeriyorsa liste API'den yeniden okunur ve
  değişen satır kısa süre vurgulanır. `ready`/`resync` (bağlantı yeniden kuruldu ya da
  olay kaçmış olabilir) gelince de liste baştan okunur. Değerler her zaman API'den gelir;
  olay yalnızca "neyin değiştiğini" söyler.
-->
<template>
  <div class="page-header">
    <div>
      <h1>Stok durumu</h1>
    </div>
    <div class="toolbar">
      <Select v-model="warehouseId" :options="warehouses" optionLabel="name" optionValue="id"
              placeholder="Depo seçin" aria-label="Depo" style="min-width: 200px" :loading="!warehouses.length" />
      <IconField>
        <InputIcon class="pi pi-search" />
        <InputText v-model="search" placeholder="SKU veya ürün ara" aria-label="Ara" />
      </IconField>
      <Button icon="pi pi-refresh" severity="secondary" outlined aria-label="Yenile"
              v-tooltip.bottom="'Yenile'" :loading="loading" @click="load" />
    </div>
  </div>

  <Message v-if="error" severity="error" :closable="false" class="mb">
    {{ error }}
    <Button label="Tekrar dene" text size="small" @click="load" />
  </Message>

  <div class="kpis">
    <div class="kpi">
      <div class="label">Toplam stok değeri</div>
      <div class="value">{{ formatMoney(totals.value) }}</div>
      <div class="hint">{{ selectedName }}</div>
    </div>
    <div class="kpi">
      <div class="label">Ürün çeşidi</div>
      <div class="value">{{ formatQty(rows.length) }}</div>
      <div class="hint">{{ formatQty(totals.withStock) }} üründe stok var</div>
    </div>
    <div class="kpi" :class="{ warn: totals.quarantined > 0 }">
      <div class="label">Karantinadaki adet</div>
      <div class="value">{{ formatQty(totals.quarantined) }}</div>
      <div class="hint">{{ formatQty(totals.quarantinedSkus) }} ürün kalite kontrolde</div>
    </div>
    <div class="kpi" :class="{ bad: totals.blocked > 0 }">
      <div class="label">Kullanılamayan ürün</div>
      <div class="value">{{ formatQty(totals.blocked) }}</div>
      <div class="hint">Elde var, kullanılabilir 0</div>
    </div>
  </div>

  <div class="card">
    <div class="card-header">
      <h2>{{ selectedName || 'Depo' }} · ürünler</h2>
      <span class="muted small">Son güncelleme: {{ formatTime(updatedAt) }}</span>
    </div>
    <DataTable :value="filtered" dataKey="sku" size="small" stripedRows scrollable
               :loading="loading && !rows.length" :rowClass="rowClass"
               sortField="sku" :sortOrder="1" removableSort>
      <template #empty>
        <div class="empty">{{ search ? 'Aramayla eşleşen ürün yok.' : 'Bu depoda ürün yok.' }}</div>
      </template>
      <Column field="sku" header="SKU" sortable style="width: 120px">
        <template #body="{ data }"><span class="mono">{{ data.sku }}</span></template>
      </Column>
      <Column field="name" header="Ürün" sortable />
      <Column field="onHand" header="Eldeki" sortable headerClass="th-num" bodyClass="num">
        <template #body="{ data }">
          <span :class="{ 'cell-bad': data.onHand < 0 }">{{ formatQty(data.onHand) }}</span>
        </template>
      </Column>
      <Column field="reserved" header="Rezerve" sortable headerClass="th-num" bodyClass="num">
        <template #body="{ data }">{{ formatQty(data.reserved) }}</template>
      </Column>
      <Column field="quarantined" header="Karantina" sortable headerClass="th-num" bodyClass="num">
        <template #body="{ data }">
          <span :class="{ 'cell-warn': data.quarantined > 0 }">{{ formatQty(data.quarantined) }}</span>
        </template>
      </Column>
      <Column field="available" header="Kullanılabilir" sortable headerClass="th-num" bodyClass="num">
        <template #body="{ data }">
          <span class="cell-strong">{{ formatQty(data.available) }}</span>
        </template>
      </Column>
      <Column field="stockValue" header="Stok değeri" sortable headerClass="th-num" bodyClass="num">
        <template #body="{ data }">{{ formatMoney(data.stockValue) }}</template>
      </Column>
      <!-- Hareket sayısı: başlıkta ne olduğu açıklanır; sayıya tıklanınca hareket özeti açılır. -->
      <Column field="movementCount" sortable headerClass="th-num" bodyClass="num">
        <template #header>
          <span class="col-help" v-tooltip.top="{ value: MOVEMENT_HELP, class: 'wide-tip' }">
            Hareket <i class="pi pi-info-circle" aria-hidden="true" />
          </span>
        </template>
        <template #body="{ data }">
          <Button :label="formatQty(data.movementCount)" link size="small" class="count-link"
                  :aria-label="`${data.sku} hareket özetini göster`"
                  v-tooltip.left="'Hareket özetini göster'" @click="openMovements(data)" />
        </template>
      </Column>
      <Column header="Durum" style="width: 150px">
        <template #body="{ data }">
          <Tag :value="stockStatusView(data).label" :severity="stockStatusView(data).severity" />
        </template>
      </Column>
    </DataTable>
  </div>

  <MovementsDialog :target="movementTarget" :warehouses="warehouses" @close="movementTarget = null" />
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import Button from 'primevue/button'
import Column from 'primevue/column'
import DataTable from 'primevue/datatable'
import IconField from 'primevue/iconfield'
import InputIcon from 'primevue/inputicon'
import InputText from 'primevue/inputtext'
import Message from 'primevue/message'
import Select from 'primevue/select'
import Tag from 'primevue/tag'
import MovementsDialog from '../components/MovementsDialog.vue'
import { onLive, useApi } from '../composables/session.js'
import { formatMoney, formatQty, formatTime, stockStatusView } from '../utils/format.js'

const WAREHOUSE_PREF = 'depo-stok-teklif.warehouse'
const api = useApi()

const warehouses = ref([])
const warehouseId = ref(null)
const rows = ref([])
const movementTarget = ref(null) // hareket özeti açık olan ürün
const MOVEMENT_HELP = 'Bu üründe bu depoda kaydedilmiş giriş, çıkış, transfer, sayım ve karantina hareketlerinin sayısı. Ayrıntıları görmek için sayıya tıklayın.'
const search = ref('')
const loading = ref(false)
const error = ref('')
const updatedAt = ref(null)
const flashing = ref(new Set())

let requestSeq = 0 // yalnızca en son isteğin yanıtı ekrana yazılır (eski yanıt yenisini ezmesin)
let reloadTimer = null

const selectedName = computed(() => warehouses.value.find((w) => w.id === warehouseId.value)?.name ?? '')
const filtered = computed(() => {
  const q = search.value.trim().toLocaleLowerCase('tr-TR')
  if (!q) return rows.value
  return rows.value.filter((r) => r.sku.toLocaleLowerCase('tr-TR').includes(q) || r.name.toLocaleLowerCase('tr-TR').includes(q))
})
const totals = computed(() => {
  const t = { value: 0, withStock: 0, quarantined: 0, quarantinedSkus: 0, blocked: 0 }
  for (const r of rows.value) {
    t.value += Number(r.stockValue)
    if (r.onHand > 0) t.withStock += 1
    t.quarantined += r.quarantined
    if (r.quarantined > 0) t.quarantinedSkus += 1
    if (r.onHand > 0 && r.available === 0) t.blocked += 1
  }
  t.value = Math.round(t.value * 100) / 100 // gösterim toplamı; satırlar zaten 2 haneli
  return t
})

const rowClass = (data) => (flashing.value.has(data.sku) ? 'row-flash' : '')

async function load({ flashSkus = [] } = {}) {
  if (!warehouseId.value) return
  const seq = ++requestSeq
  loading.value = true
  try {
    const data = await api.stockList(warehouseId.value)
    if (seq !== requestSeq) return
    rows.value = data
    updatedAt.value = new Date()
    error.value = ''
    if (flashSkus.length) flash(flashSkus)
  } catch (e) {
    if (seq === requestSeq) error.value = `Stok okunamadı: ${e.message}`
  } finally {
    if (seq === requestSeq) loading.value = false
  }
}

function openMovements(row) {
  movementTarget.value = { warehouseId: warehouseId.value, warehouseName: selectedName.value, sku: row.sku, name: row.name }
}

function flash(skus) {
  flashing.value = new Set(skus)
  setTimeout(() => { flashing.value = new Set() }, 2500)
}

// Kısa sürede gelen çok sayıda olay tek okumada birleştirilir.
const pendingFlash = new Set()
function scheduleReload(skus = []) {
  skus.forEach((s) => pendingFlash.add(s))
  clearTimeout(reloadTimer)
  reloadTimer = setTimeout(() => {
    const flashSkus = [...pendingFlash]
    pendingFlash.clear()
    load({ flashSkus })
  }, 150)
}

const stopLive = onLive((name, data) => {
  if (name === 'ready' || name === 'resync') scheduleReload()
  else if (name === 'stock' && data?.warehouses?.includes(warehouseId.value)) scheduleReload([data.sku])
})

watch(warehouseId, (id) => {
  try { localStorage.setItem(WAREHOUSE_PREF, id) } catch { /* depolama kapalı olabilir */ }
  rows.value = []
  load()
})

onMounted(async () => {
  try {
    warehouses.value = await api.warehouses()
    let saved = null
    try { saved = localStorage.getItem(WAREHOUSE_PREF) } catch { /* yok say */ }
    warehouseId.value = warehouses.value.some((w) => w.id === saved) ? saved : warehouses.value[0]?.id ?? null
  } catch (e) {
    error.value = `Depolar okunamadı: ${e.message}`
  }
})

onBeforeUnmount(() => {
  stopLive()
  clearTimeout(reloadTimer)
})
</script>

<style scoped>
.col-help { display: inline-flex; align-items: center; gap: 6px; cursor: help; }
.col-help .pi { font-size: 13px; color: var(--text-muted); }
.count-link { padding: 0 4px; font-variant-numeric: tabular-nums; font-weight: 600; }
.mb { margin-bottom: 16px; }
.small { font-size: 12px; }
.empty { padding: 24px; text-align: center; color: var(--text-muted); }
</style>
