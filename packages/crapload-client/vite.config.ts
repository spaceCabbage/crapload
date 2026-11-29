import tailwindcss from '@tailwindcss/vite'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [vue(), tailwindcss()],
  build: {
    lib: {
      entry: {
        index: './src/index.ts',
        ssr: './src/runtime/ssr.ts',
      },
      formats: ['es'],
    },
    rollupOptions: {
      external: ['vue', 'vue/server-renderer', '@phosphor-icons/vue'],
    },
  },
})
