import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import UpdatePrompt from './components/UpdatePrompt'
// oxlint-disable-next-line import/no-unassigned-import -- a stylesheet is imported for its side effect: Vite injects it
import './index.css'
import { initPwa } from './lib/pwa'

initPwa()

const rootElement = document.querySelector('#root')
if (!rootElement) throw new Error('index.html has no #root element')

ReactDOM.createRoot(rootElement).render(
  <React.StrictMode>
    <App />
    <UpdatePrompt />
  </React.StrictMode>,
)
