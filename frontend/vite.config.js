// Vite yapılandırması.
// Geliştirmede /api istekleri yerel API kopyasına (8081) yönlendirilir; üretimde
// aynı işi nginx yapar ve iki kopyaya dağıtır (nginx.conf). Ekran kodu her iki
// durumda da yalnızca göreli "/api" yolunu bilir.
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: process.env.API_URL || 'http://localhost:8081',
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/api/, ''),
      },
    },
  },
  test: {
    environment: 'jsdom',
  },
})
