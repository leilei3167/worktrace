import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  base: '/static/ui/',
  server: { proxy: { '/api': 'http://127.0.0.1:18798' } },
  build: { outDir: '../worktrace/web/static/ui', emptyOutDir: true },
})
