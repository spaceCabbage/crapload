import tailwindcss from '@tailwindcss/vite'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [vue(), tailwindcss()],
  server: {
    host: '127.0.0.1',
    port: Number(process.env.CLIENT_PORT || 5173),
    proxy: {
      '/api': `http://127.0.0.1:${process.env.SERVER_PORT || 8000}`,
      '/ws': {
        target: `ws://127.0.0.1:${process.env.SERVER_PORT || 8000}`,
        ws: true,
      },
      '/admin': `http://127.0.0.1:${process.env.SERVER_PORT || 8000}`,
    },
  },
  build: {
    outDir: '../data/staticfiles',
    emptyOutDir: true,
  },
})
