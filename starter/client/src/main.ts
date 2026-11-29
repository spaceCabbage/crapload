import { createCraploadApp } from '@crapload/client'
import './style.css'
import HomePage from './pages/HomePage.vue'

void createCraploadApp({
  pages: {
    HomePage,
  },
})
