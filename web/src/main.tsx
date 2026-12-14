import React from 'react'
import { createRoot } from 'react-dom/client'
import './fonts.css'
import 'leaflet/dist/leaflet.css'
import './styles.css'
import App from './App'
import { prefetch, type Index } from './lib/data'

// Find areas (a city's opening page) needs its areas and map grid: start both downloads now, alongside the page's code
// and the city index, rather than after them (lib/hooks.ts parse reads the same address). The bare address opens the
// index's first city (App.tsx cities[0]), known only from index.json: those two start the moment it arrives.
{
  const [city, page] = window.location.hash.replace(/^#\/?/, '').split('?')[0].split('/').filter(Boolean)
  const find = (id: string) => { prefetch(`${id}/areas.json`); prefetch(`${id}/grid.json`) }
  if (!city) {
    prefetch<Index>('index.json').then((index) => { const first = index?.cities[0]?.id; if (first) find(first) })
  } else if (/^[a-z0-9-]+$/.test(city) && !['engine', 'pipeline', 'about', 'methods'].includes(city) && (!page || page === 'find')) {
    find(city)
  }
}

createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)
