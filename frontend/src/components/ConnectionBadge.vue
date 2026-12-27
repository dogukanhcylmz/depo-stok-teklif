<!--
  Canlı bağlantı göstergesi (üst çubuk). Kullanıcı ekrandaki verinin canlı olup
  olmadığını her an görür: "Canlı" iken değişiklikler kendiliğinden gelir; kopukken
  "Yeniden bağlanıyor" görünür, bağlantı gelince ekran güncel durumu baştan okur.
-->
<template>
  <span class="conn" :class="view.cls" role="status" aria-live="polite"
        v-tooltip.bottom="tooltip">
    <span class="dot" aria-hidden="true" />
    {{ view.label }}
  </span>
</template>

<script setup>
import { computed } from 'vue'
import { session } from '../composables/session.js'
import { formatTime } from '../utils/format.js'

const VIEWS = {
  live: { label: 'Canlı', cls: 'is-live' },
  connecting: { label: 'Bağlanıyor', cls: 'is-wait' },
  reconnecting: { label: 'Yeniden bağlanıyor', cls: 'is-wait' },
  offline: { label: 'Çevrimdışı', cls: 'is-off' },
  unauthorized: { label: 'Oturum geçersiz', cls: 'is-off' },
}
const view = computed(() => VIEWS[session.liveStatus] ?? VIEWS.offline)
const tooltip = computed(() =>
  session.lastSyncAt ? `Son eşitleme: ${formatTime(session.lastSyncAt)}` : 'Henüz eşitlenmedi',
)
</script>

<style scoped>
.conn {
  display: inline-flex; align-items: center; gap: 8px;
  padding: 4px 10px; border-radius: 999px;
  font-size: 12px; font-weight: 500; white-space: nowrap;
  background: rgba(255, 255, 255, 0.08); color: var(--shell-fg);
}
.dot { width: 8px; height: 8px; border-radius: 50%; background: currentColor; }
.is-live .dot { background: #3ccf6e; box-shadow: 0 0 0 3px rgba(60, 207, 110, 0.25); }
.is-wait .dot { background: #f5a623; animation: pulse 1.2s infinite; }
.is-off .dot { background: #ef5350; }
@keyframes pulse { 50% { opacity: 0.35; } }
@media (prefers-reduced-motion: reduce) { .is-wait .dot { animation: none; } }
</style>
