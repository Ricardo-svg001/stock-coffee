import { defineConfig, devices } from '@playwright/test';

// 測試對象是網站提供的 /panda/next/（先啟動網站，或用 PP_BASE_URL 指定）。
// 注意：這裡是 Chromium 模擬，WebGL 由 CPU 軟體渲染，FPS 不代表 iPhone 實機效能。
export default defineConfig({
  testDir: './tests',
  timeout: 180_000,
  workers: 1,
  reporter: [['list']],
  use: {
    baseURL: process.env.PP_BASE_URL || 'http://127.0.0.1:8765',
    launchOptions: { args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--js-flags=--expose-gc'] },
  },
  projects: [
    { name: 'iphone', use: { ...devices['iPhone 13'], browserName: 'chromium' } },
    { name: 'desktop', use: { viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 } },
  ],
});
