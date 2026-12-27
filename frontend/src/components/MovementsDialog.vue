<!--
  Hareket özeti: stok ekranındaki "Hareket" sayısına tıklanınca açılır.
  O ürünün o depodaki bütün kayıtlı hareketlerini (giriş, çıkış, transfer, sayım,
  karantina) sade bir dille gösterir; üstte türe göre sayılar, altta en yeni hareketler.
  Veri: GET /api/stock/{warehouseId}/{sku}/movements (sayı tanımı movementCount ile aynı).
-->
<template>
  <Dialog :visible="Boolean(target)" modal :style="{ width: 'min(920px, 96vw)' }"
          @update:visible="(v) => { if (!v) emit('close') }">
    <template #header>
      <div class="head">
        <span class="muted small">Hareket özeti · {{ target?.warehouseName }}</span>
        <span class="title"><span class="mono">{{ target?.sku }}</span> · {{ target?.name }}</span>
      </div>
    </template>

    <p class="intro">
      Bu üründe bu depoda kaydedilmiş bütün depo hareketleri. Bir depolar arası transfer hem
      gönderen hem alan depoda sayılır; aynı hareket iki kez gelse de bir kez sayılır.
      Stok miktarı ve değeri bu hareketlerden, gerçekleştikleri tarih sırasıyla hesaplanır.
    </p>

    <Message v-if="error" severity="error" :closable="false">{{ error }}</Message>
    <div v-else-if="!data" class="loading"><ProgressSpinner style="width: 32px; height: 32px" /></div>

    <template v-else>
      <div class="summary">
        <div class="chip total"><span class="n">{{ formatQty(data.total) }}</span><span>toplam hareket</span></div>
        <div v-for="item in summary" :key="item.kind" class="chip">
          <i :class="item.icon" /><span class="n">{{ formatQty(item.count) }}</span><span>{{ item.label }}</span>
        </div>
      </div>

      <DataTable :value="data.movements" dataKey="movementId" size="small" scrollable scrollHeight="420px" stripedRows>
        <template #empty><div class="empty">Bu üründe bu depoda henüz hareket yok.</div></template>
        <Column header="Tarih" style="width: 150px">
          <template #body="{ data: m }">{{ formatDateTime(m.occurredAt) }}</template>
        </Column>
        <Column header="İşlem" style="width: 190px">
          <template #body="{ data: m }">
            <Tag :value="view(m).label" :severity="view(m).severity" :icon="view(m).icon" />
          </template>
        </Column>
        <Column header="Miktar" bodyClass="num" headerClass="th-num" style="width: 130px">
          <template #body="{ data: m }">
            <span :class="view(m).cls">{{ view(m).qty }}</span>
          </template>
        </Column>
        <Column header="Açıklama">
          <template #body="{ data: m }">{{ view(m).note }}</template>
        </Column>
        <Column header="Hareket no" style="width: 170px">
          <template #body="{ data: m }"><span class="mono muted">{{ m.movementId }}</span></template>
        </Column>
      </DataTable>
      <p v-if="data.total > data.movements.length" class="muted small more">
        En yeni {{ formatQty(data.movements.length) }} hareket gösteriliyor (toplam {{ formatQty(data.total) }}).
      </p>
    </template>

    <template #footer>
      <Button label="Kapat" @click="emit('close')" autofocus />
    </template>
  </Dialog>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import Button from 'primevue/button'
import Column from 'primevue/column'
import DataTable from 'primevue/datatable'
import Dialog from 'primevue/dialog'
import Message from 'primevue/message'
import ProgressSpinner from 'primevue/progressspinner'
import Tag from 'primevue/tag'
import { onLive, useApi } from '../composables/session.js'
import { describeMovement, MOVEMENT_KINDS } from '../utils/movements.js'
import { formatDateTime, formatQty } from '../utils/format.js'

const props = defineProps({
  // { warehouseId, warehouseName, sku, name } ya da null (kapalı)
  target: { type: Object, default: null },
  warehouses: { type: Array, default: () => [] },
})
const emit = defineEmits(['close'])
const api = useApi()
const data = ref(null)
const error = ref('')

const warehouseName = (id) => props.warehouses.find((w) => w.id === id)?.name ?? id
const view = (m) => describeMovement(m, warehouseName)
const summary = computed(() =>
  MOVEMENT_KINDS.filter((k) => data.value?.byType?.[k.kind]).map((k) => ({ ...k, count: data.value.byType[k.kind] })),
)

async function load(target) {
  error.value = ''
  try {
    const result = await api.stockMovements(target.warehouseId, target.sku)
    if (props.target === target) data.value = result
  } catch (e) {
    if (props.target === target) error.value = `Hareketler okunamadı: ${e.message}`
  }
}

watch(() => props.target, (t) => {
  data.value = null
  if (t) load(t)
})

// Pencere açıkken bu ürüne yeni hareket gelirse özet kendiliğinden güncellenir.
const stopLive = onLive((name, payload) => {
  const t = props.target
  if (!t) return
  if (name === 'ready' || name === 'resync' || (name === 'stock' && payload?.sku === t.sku && payload?.warehouses?.includes(t.warehouseId))) load(t)
})
onBeforeUnmount(stopLive)
</script>

<style scoped>
.head { display: flex; flex-direction: column; gap: 2px; }
.title { font-size: 17px; font-weight: 600; }
.small { font-size: 12px; }
.intro { margin: 0 0 16px; color: var(--text-muted); line-height: 1.5; }
.loading { display: flex; justify-content: center; padding: 32px; }
.summary { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; }
.chip { display: inline-flex; align-items: center; gap: 6px; padding: 6px 12px; border: 1px solid var(--border); border-radius: 999px; background: #f7f8fa; font-size: 13px; }
.chip .n { font-weight: 600; font-variant-numeric: tabular-nums; }
.chip.total { background: #e6f0fb; border-color: #abcdef; color: #074a8d; }
.empty { padding: 24px; text-align: center; color: var(--text-muted); }
.more { margin: 10px 0 0; }
</style>
