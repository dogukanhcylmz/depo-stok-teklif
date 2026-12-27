<!--
  Giriş: şirketin API anahtarıyla oturum açılır (görev: her istek X-Api-Key taşır).
  Anahtar GET /me ile doğrulanır; geçersizse kullanıcı nedenini görür.
-->
<template>
  <div class="login">
    <section class="brand-panel" aria-hidden="true">
      <div class="brand">
        <img src="/favicon.svg" alt="" />
        <span>Depo Stok Teklif</span>
      </div>
      <h1>Stok, rezervasyon ve teklifler tek ekranda</h1>
      <ul>
        <li><i class="pi pi-bolt" />Depo hareketleri anında yansır</li>
        <li><i class="pi pi-chart-bar" />Stok miktarı ve değeri otomatik hesaplanır</li>
        <li><i class="pi pi-lock" />Kabul edilen teklif için stok ayrılır</li>
      </ul>
    </section>

    <section class="form-panel">
      <form class="form" @submit.prevent="submit">
        <h2>Oturum açın</h2>
        <p class="muted">Şirketinize ait API anahtarını girin.</p>

        <div class="field">
          <label for="apiKey">API anahtarı</label>
          <Password v-model="apiKey" inputId="apiKey" :feedback="false" toggleMask fluid
                    autocomplete="off" :invalid="Boolean(error)" placeholder="Anahtarınızı yapıştırın" />
          <small class="help">Örnek veride: <span class="mono">test-anahtar-sirket-a</span></small>
        </div>

        <Message v-if="error" severity="error" :closable="false">{{ error }}</Message>

        <Button type="submit" label="Giriş yap" icon="pi pi-sign-in" :loading="loading"
                :disabled="!apiKey.trim()" fluid />
      </form>
    </section>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import Button from 'primevue/button'
import Message from 'primevue/message'
import Password from 'primevue/password'
import { login } from '../composables/session.js'

const route = useRoute()
const router = useRouter()
const apiKey = ref('')
const loading = ref(false)
const error = ref('')

async function submit() {
  if (loading.value) return // çift gönderim koruması
  loading.value = true
  error.value = ''
  try {
    await login(apiKey.value)
    const next = typeof route.query.sonra === 'string' && route.query.sonra.startsWith('/') ? route.query.sonra : '/stok'
    router.replace(next)
  } catch (e) {
    error.value = e.status === 401 ? 'API anahtarı geçersiz.' : e.message
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
.login { min-height: 100vh; display: grid; grid-template-columns: 1.1fr 1fr; }
.brand-panel {
  background: linear-gradient(160deg, #0b2239 0%, #0a3d62 70%, #085caf 100%);
  color: #e8eef5; padding: 48px 56px; display: flex; flex-direction: column; justify-content: center;
}
.brand { display: flex; align-items: center; gap: 12px; font-weight: 600; font-size: 18px; margin-bottom: 40px; }
.brand img { width: 36px; height: 36px; }
.brand-panel h1 { font-size: 30px; line-height: 1.25; font-weight: 600; max-width: 440px; margin: 0 0 28px; }
.brand-panel ul { list-style: none; padding: 0; margin: 0; display: grid; gap: 14px; color: #c5d3e2; }
.brand-panel li { display: flex; align-items: center; gap: 12px; }
.brand-panel .pi { color: #78ade3; }
.form-panel { display: flex; align-items: center; justify-content: center; padding: 32px 16px; background: #fff; }
.form { width: 100%; max-width: 380px; display: grid; gap: 18px; }
.form h2 { margin: 0; font-size: 22px; font-weight: 600; }
.form p { margin: -10px 0 0; }
@media (max-width: 820px) {
  .login { grid-template-columns: 1fr; }
  .brand-panel { padding: 28px 16px; }
  .brand-panel h1 { font-size: 22px; }
  .brand-panel ul { display: none; }
  .brand { margin-bottom: 16px; }
}
</style>
