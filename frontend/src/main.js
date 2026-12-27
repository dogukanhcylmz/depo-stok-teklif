// Uygulama giriş noktası: Vue, yönlendirici ve PrimeVue (kurumsal tema) kurulur.
import { createApp } from 'vue'
import PrimeVue from 'primevue/config'
import ToastService from 'primevue/toastservice'
import ConfirmationService from 'primevue/confirmationservice'
import Tooltip from 'primevue/tooltip'

import '@fontsource/ibm-plex-sans/400.css'
import '@fontsource/ibm-plex-sans/500.css'
import '@fontsource/ibm-plex-sans/600.css'
import 'primeicons/primeicons.css'
import './styles.css'

import App from './App.vue'
import { router } from './router.js'
import { CorporatePreset } from './theme.js'
import { trLocale } from './locale.js'

createApp(App)
  .use(PrimeVue, {
    theme: { preset: CorporatePreset, options: { darkModeSelector: false } },
    locale: trLocale,
  })
  .use(ToastService)
  .use(ConfirmationService)
  .directive('tooltip', Tooltip)
  .use(router)
  .mount('#app')
