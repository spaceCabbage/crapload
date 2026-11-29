import { createCraploadApp } from '@crapload/client'
import App from './App.vue'
import './style.css'

const pages = import.meta.glob('./pages/**/*.vue')

void createCraploadApp({
  rootComponent: App,
  pages,
})
