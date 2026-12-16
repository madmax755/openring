import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import UpdatePrompt from './components/UpdatePrompt'
import './index.css'
import { initPwa } from './lib/pwa'

initPwa()

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
    <UpdatePrompt />
  </React.StrictMode>,
)
