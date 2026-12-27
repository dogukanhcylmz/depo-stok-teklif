<!--
  Uygulama kabuğu: koyu üst çubuk (marka, şirket, canlı bağlantı durumu, çıkış) +
  sol gezinme + sayfa alanı. Giriş ekranında kabuk gösterilmez.
-->
<template>
  <Toast position="top-right" />
  <ConfirmDialog />

  <template v-if="showShell">
    <header class="shell-bar">
      <Button class="shell-menu-btn" icon="pi pi-bars" text rounded severity="contrast"
              aria-label="Menüyü aç" style="color: var(--shell-fg)" @click="navOpen = !navOpen" />
      <div class="shell-brand">
        <img src="/favicon.svg" alt="" />
        <span>Depo Stok Teklif</span>
      </div>
      <span class="shell-divider" />
      <span class="shell-company" :title="session.company?.companyId">{{ session.company?.name }}</span>
      <span class="shell-spacer" />
      <ConnectionBadge />
      <Button icon="pi pi-sign-out" label="Çıkış" text size="small" style="color: var(--shell-fg)" @click="signOut" />
    </header>

    <div class="layout">
      <nav class="side-nav" :class="{ open: navOpen }" aria-label="Ana menü" @click="navOpen = false">
        <div class="nav-section">Depo</div>
        <RouterLink to="/stok"><i class="pi pi-box" />Stok durumu</RouterLink>
        <div class="nav-section">Satış</div>
        <RouterLink to="/teklifler"><i class="pi pi-list" />Teklifler</RouterLink>
        <RouterLink to="/teklifler/yeni"><i class="pi pi-plus-circle" />Yeni teklif</RouterLink>
      </nav>
      <main class="page">
        <RouterView />
      </main>
    </div>
  </template>

  <RouterView v-else />
</template>

<script setup>
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useConfirm } from 'primevue/useconfirm'
import Button from 'primevue/button'
import Toast from 'primevue/toast'
import ConfirmDialog from 'primevue/confirmdialog'
import ConnectionBadge from './components/ConnectionBadge.vue'
import { logout, session } from './composables/session.js'

const route = useRoute()
const router = useRouter()
const confirm = useConfirm()
const navOpen = ref(false)
const showShell = computed(() => Boolean(session.apiKey) && !route.meta.public)

// Çıkış onay ister: yanlışlıkla basılırsa yarım kalan form (ör. yeni teklif) kaybolmasın.
function signOut() {
  confirm.require({
    header: 'Çıkış yapılsın mı?',
    message: 'Oturumunuz kapatılacak ve canlı güncelleme duracak. Kaydedilmemiş bilgiler kaybolur.',
    icon: 'pi pi-sign-out',
    acceptProps: { label: 'Çıkış yap', severity: 'danger' },
    rejectProps: { label: 'Vazgeç', severity: 'secondary', outlined: true },
    accept: () => {
      logout()
      router.push({ name: 'login' })
    },
  })
}
</script>
