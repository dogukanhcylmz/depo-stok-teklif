// Sayfalar. Oturum açılmamışsa her sayfa giriş ekranına yönlenir.
import { createRouter, createWebHistory } from 'vue-router'
import { restoreSession, session } from './composables/session.js'

import LoginView from './views/LoginView.vue'

// Sayfalar ihtiyaç olunca yüklenir (ilk açılış paketi küçük kalır).
const StockView = () => import('./views/StockView.vue')
const QuotesView = () => import('./views/QuotesView.vue')
const QuoteNewView = () => import('./views/QuoteNewView.vue')

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/giris', name: 'login', component: LoginView, meta: { public: true, title: 'Giriş' } },
    { path: '/', redirect: '/stok' },
    { path: '/stok', name: 'stock', component: StockView, meta: { title: 'Stok durumu' } },
    { path: '/teklifler', name: 'quotes', component: QuotesView, meta: { title: 'Teklifler' } },
    { path: '/teklifler/yeni', name: 'quote-new', component: QuoteNewView, meta: { title: 'Yeni teklif' } },
    { path: '/:pathMatch(.*)*', redirect: '/stok' },
  ],
})

let restored = false
router.beforeEach(async (to) => {
  if (!restored) {
    restored = true
    await restoreSession() // sayfa yenilendiyse sekmedeki anahtarla devam et
  }
  if (!to.meta.public && !session.apiKey) return { name: 'login', query: { sonra: to.fullPath } }
  if (to.name === 'login' && session.apiKey) return { name: 'stock' }
  return true
})

router.afterEach((to) => {
  document.title = `${to.meta.title ?? ''} · Depo Stok Teklif`
})
