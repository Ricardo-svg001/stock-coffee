import { defineConfig } from 'vite';

// 建置輸出直接放到網站的 static/panda-next/，由 Flask 在 /panda/next/ 提供。
// 網站部署映像檔沒有 Node，所以建置結果要一起提交進 repo。
export default defineConfig({
  base: '/panda/next/',
  build: {
    outDir: '../../static/panda-next',
    emptyOutDir: true,
    target: 'es2020',            // iOS 15 以上的 Safari
    assetsDir: 'assets',
    sourcemap: false,
    chunkSizeWarningLimit: 1200,
  },
});
