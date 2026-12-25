import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './tests',
  use: {
    baseURL: 'http://127.0.0.1:5178',
    channel: process.env.DUOQUEUE_BROWSER || undefined,
  },
  webServer: [
    {
      cwd: '..',
      command: process.platform === 'win32'
        ? '.venv\\Scripts\\python.exe -m tests.offline_server'
        : '.venv/bin/python -m tests.offline_server',
      url: 'http://127.0.0.1:8179/api/health',
      reuseExistingServer: false,
    },
    {
      command: 'npm run dev -- --mode offline --port 5178',
      url: 'http://127.0.0.1:5178',
      reuseExistingServer: false,
    },
  ],
})
