import React from 'react'
import { createRoot } from 'react-dom/client'
import './fonts.css'
import 'leaflet/dist/leaflet.css'
import './styles.css'
import App from './App'
import { prefetch } from './lib/data'

// Find areas (a city's opening page) needs its areas and map grid: start both downloads now, alongside the page's code
// and the city index, rather than after them (lib/hooks.ts parse reads the same address)
{
  const [city, page] = window.location.hash.replace(/^#\/?/, '').split('?')[0].split('/').filter(Boolean)
  if (city && /^[a-z0-9-]+$/.test(city) && !['engine', 'pipeline', 'about', 'methods'].includes(city) && (!page || page === 'find')) {
    prefetch(`${city}/areas.json`); prefetch(`${city}/grid.json`)
  }
}

createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)
