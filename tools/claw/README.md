# 娃娃機模擬器（/claw）前端

- `src/main.js`：遊戲程式（Three.js r160 + cannon-es 0.20）。
- `npm run build`：用 esbuild 打包成單一檔 `static/claw/claw.<內容雜湊>.js`，並刪掉舊檔。
- `static/claw.html`：頁面外殼（版面、CSS、載入進度條），`app.py` 的 `/claw` 會把 `__CLAW_BUNDLE__` 換成最新的打包檔。

改了 `src/main.js` 之後一定要重新打包並把 `static/claw/` 一起提交：

```sh
cd tools/claw
npm install
npm run build
```

打包檔檔名含雜湊，`/static/claw/claw.<hash>.js` 會以 `immutable` 長期快取；頁面本身是 `no-cache`。
