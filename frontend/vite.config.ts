import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

/** Where the backend control plane listens in development. */
const BACKEND_ORIGIN = 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    // `/api/...` reaches the backend at `/...`. Proxying `/` itself would
    // shadow index.html and break the dashboard.
    proxy: {
      '/api': {
        target: BACKEND_ORIGIN,
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/api/, ''),
      },
    },
  },
})
