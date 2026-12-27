<!--
  Kabul reddedildiğinde (409) kullanıcıya NEDENİ gösterir (görev: "Stok yetmediğinde
  kullanıcı nedenini görür").
  - shortages: hangi üründe ne kadar istendi; eldeki, rezerve, karantina ve kullanılabilir.
  - reasons:   onay gerektiren teklifin satır gerekçeleri (stok yetersiz / marj altında).
-->
<template>
  <Dialog :visible="Boolean(problem)" modal :header="problem?.title" :style="{ width: 'min(720px, 96vw)' }"
          @update:visible="(v) => { if (!v) emit('close') }">
    <template v-if="problem">
      <Message :severity="problem.severity" :closable="false" class="mb">{{ problem.message }}</Message>

      <DataTable v-if="problem.shortages?.length" :value="problem.shortages" size="small" dataKey="sku">
        <Column field="sku" header="SKU"><template #body="{ data }"><span class="mono">{{ data.sku }}</span></template></Column>
        <Column header="İstenen" bodyClass="num" headerClass="th-num"><template #body="{ data }">{{ formatQty(data.requested) }}</template></Column>
        <Column header="Eldeki" bodyClass="num" headerClass="th-num"><template #body="{ data }">{{ formatQty(data.onHand) }}</template></Column>
        <Column header="Rezerve" bodyClass="num" headerClass="th-num"><template #body="{ data }">{{ formatQty(data.reserved) }}</template></Column>
        <Column header="Karantina" bodyClass="num" headerClass="th-num">
          <template #body="{ data }"><span :class="{ 'cell-warn': data.quarantined > 0 }">{{ formatQty(data.quarantined ?? 0) }}</span></template>
        </Column>
        <Column header="Kullanılabilir" bodyClass="num" headerClass="th-num"><template #body="{ data }"><span class="cell-bad">{{ formatQty(data.available) }}</span></template></Column>
        <Column header="Eksik" bodyClass="num" headerClass="th-num"><template #body="{ data }"><span class="cell-bad">{{ formatQty(data.requested - data.available) }}</span></template></Column>
      </DataTable>

      <ul v-if="problem.reasons?.length" class="reasons">
        <li v-for="r in problem.reasons" :key="`${r.lineNo}-${r.reason}`">
          <Tag :value="r.reason" :severity="r.reason === 'marj altında' ? 'warn' : 'danger'" />
          <span>Satır {{ r.lineNo }} · <span class="mono">{{ r.sku }}</span></span>
        </li>
      </ul>

      <p v-if="problem.hint" class="muted hint">{{ problem.hint }}</p>
    </template>
    <template #footer>
      <Button label="Kapat" @click="emit('close')" autofocus />
    </template>
  </Dialog>
</template>

<script setup>
import Button from 'primevue/button'
import Column from 'primevue/column'
import DataTable from 'primevue/datatable'
import Dialog from 'primevue/dialog'
import Message from 'primevue/message'
import Tag from 'primevue/tag'
import { formatQty } from '../utils/format.js'

defineProps({ problem: { type: Object, default: null } })
const emit = defineEmits(['close'])
</script>

<style scoped>
.mb { margin-bottom: 12px; }
.reasons { list-style: none; padding: 0; margin: 12px 0 0; display: grid; gap: 8px; }
.reasons li { display: flex; align-items: center; gap: 10px; }
.hint { margin: 12px 0 0; font-size: 13px; }
</style>
