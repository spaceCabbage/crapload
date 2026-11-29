import { startSSRServer } from '@crapload/client/ssr'
import HomePage from './pages/HomePage.vue'

startSSRServer({
  pages: {
    HomePage,
  },
  port: Number(process.env.SSR_PORT || 4173),
})
