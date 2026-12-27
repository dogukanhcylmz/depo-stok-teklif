// Kurumsal tema: PrimeVue Aura üzerine kendi renk ön ayarımız.
//
// Yön (araştırma): SAP Fiori Horizon ve Microsoft Dynamics 365 gibi kurumsal ERP
// ekranları — koyu lacivert üst çubuk, sakin gri zemin, tek bir güçlü mavi vurgu,
// anlamsal renkler (yeşil = iyi, turuncu = uyarı, kırmızı = kötü, mavi = bilgi) her
// zaman metinle birlikte. Dekoratif renk yok; renk bir anlam taşır.
import { definePreset } from '@primevue/themes'
import Aura from '@primevue/themes/aura'

export const CorporatePreset = definePreset(Aura, {
  semantic: {
    // Vurgu rengi: kurumsal mavi (Fiori "brand" mavisine yakın, WCAG AA kontrastlı).
    primary: {
      50: '#eef5fc',
      100: '#d5e6f7',
      200: '#abcdef',
      300: '#78ade3',
      400: '#4a8dd6',
      500: '#0a6ed1',
      600: '#085caf',
      700: '#074a8d',
      800: '#063a6e',
      900: '#052c54',
      950: '#031c37',
    },
    colorScheme: {
      light: {
        surface: {
          0: '#ffffff',
          50: '#f7f8fa',
          100: '#eef1f4',
          200: '#dfe4ea',
          300: '#c9d1da',
          400: '#a3aebb',
          500: '#7b8794',
          600: '#5b6672',
          700: '#3f4a56',
          800: '#29333d',
          900: '#1a222b',
          950: '#0f151b',
        },
      },
    },
    focusRing: { width: '2px', style: 'solid', color: '{primary.500}', offset: '2px' },
  },
})
