import { defineConfig } from '@playwright/test'
import { existsSync } from 'node:fs'
const python = existsSync('../.venv/Scripts/python.exe') ? '..\\.venv\\Scripts\\python.exe' : 'python'
const baseURL = 'http://127.0.0.1:18798'
export default defineConfig({
  testDir: './e2e',
  workers: 1,
  reporter: 'list',
  webServer: {
    command: `${python} ../scripts/preview_ui.py --port 18798`,
    url: baseURL,
    timeout: 45000,
    reuseExistingServer: false,
  },
  use: { baseURL, screenshot: 'only-on-failure', trace: 'retain-on-failure' },
  projects: [
    { name: 'desktop', use: { viewport: { width: 1440, height: 900 } } },
    { name: 'split', use: { viewport: { width: 960, height: 720 } } },
  ],
})
