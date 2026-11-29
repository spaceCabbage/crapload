import { existsSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import tailwindcss from '@tailwindcss/vite'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

const clientHost = process.env.CLIENT_HOST || '127.0.0.1'
const clientPort = Number(process.env.CLIENT_PORT || 5173)
const serverHost = process.env.SERVER_HOST || '127.0.0.1'
const serverPort = Number(process.env.SERVER_PORT || 8000)

const versionPath = resolve(import.meta.dirname, '../VERSION')
const appVersion = existsSync(versionPath)
  ? readFileSync(versionPath, 'utf-8').trim() || '0.1.0'
  : process.env.APP_VERSION || '0.1.0'

export default defineConfig({
  plugins: [vue(), tailwindcss()],
  define: {
    __APP_VERSION__: JSON.stringify(appVersion),
  },
  server: {
    host: clientHost,
    port: clientPort,
    allowedHosts: true,
    proxy: {
      '/api': `http://${serverHost}:${serverPort}`,
      '/_crapload': `http://${serverHost}:${serverPort}`,
      '/ws': {
        target: `ws://${serverHost}:${serverPort}`,
        ws: true,
      },
      '/admin': `http://${serverHost}:${serverPort}`,
    },
  },
  build: {
    manifest: true,
    outDir: process.env.VITE_OUT_DIR || 'dist',
    emptyOutDir: true,
  },
})
