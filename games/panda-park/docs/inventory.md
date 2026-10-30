# 熊貓樂園（原版）功能與資料盤點

原版保存在 `reference/panda-classic.html`（與網站 `/panda` 同一份程式，2026-10-30，含 PR #198）。
Claude Artifact 原版另外保留在使用者的 Artifact，不刪除。2.0 以這兩份作為視覺與行為參考。

## 技術概況

- 單一 HTML、約 2,000 行，全部以 Canvas 2D 即時程式繪製，沒有任何圖片檔。
- 視角：透視投影的方形地台（yaw 旋轉 + pitch 俯仰），豎直物件是固定角度的精靈圖（billboard）。
- 背景音樂：WebAudio 即時合成，三首曲目。

## 場景元素

| 類別 | 內容 | 繪圖函式 |
|---|---|---|
| 地面 | 草地紋理、小路、池塘、荷葉、落花、落葉、地台分層切面 | `genGroundTex`、`drawSlab`、`drawTop` |
| 植物 | 竹子 8 種高度、竹苗、櫻花樹 2 棵、灌木、香蒲、荷花、小花、草叢、竹筍 | `drawBamboo`、`drawCherry`、`drawBush` 等 |
| 裝飾 | 木牌「熊貓樂園」、柵欄、樹樁、蘑菇、竹篮、倒下的竹筒、石頭 | `drawSign`、`drawFence` 等 |
| 動態 | 池裡兩條魚、漣漪、三隻蝴蝶、櫻花飄落、雲 | `drawFish`、`drawButterfly` |
| 光影 | 物件軟陰影、移軸模糊、柔光漸層 | `softShadow`、`renderGround` |

## 熊貓

- 動作與幀數：走路 12、坐 8、吃竹筍 8、睡覺 8、被拎起 8；另有眨眼、開心眼。
- 狀態：sit / walk / eat / sleep / follow（跟隨大熊貓）/ goEat / feeding / goPlay / play。
- 飽食度每秒下降 1/8；低於 50 會去糧食槽吃飯；歸零會離開樂園。
- 吃飽（≥50）時每 10 秒產生金幣。
- 點熊貓會說話（依時段、飢餓、遊玩狀態選台詞），連點會「戳」。
- 上限 30 隻；在草地畫圈召喚新熊貓。

## 經濟與物品

- 起始 5,000 金幣；重置樂園給 10,000。
- 60 種玩具（16 種在每日精選池，每日 6 種），3 種飼料。
- 玩具互動 15 類：kick、float、seat、bed、bath、hug、wear、music、screen、sniff、ouch、enter、ride、beam、admire。
- 糧食槽容量 100；「倒飼料」一次最多 25 份。

## 操作

- 拖動空白處轉視角、右鍵拖動、← → 旋轉 45°、復位。
- 拖動熊貓或玩具、點玩具收回、Delete 刪除熊貓。
- 商店、儲藏室、音樂選單、計時（本次／累計）。

## 存檔格式（localStorage `pandaPark.v1`）

```
{ playTime, coins, feed, trough, inv: {物品: 數量},
  toys:   [{ k, u, v }],
  pandas: [{ name, u, v, size, sat, home: { u, v, r } }],
  t }
```

其他鍵：`pandaPark.music2`（曲目）、`pandaPark.vol2`（音量）、`pandaPark.resetBonus`。
座標 `u, v` 是 0–1 的地台座標。2.0 改用等角 Tile 座標，日後移轉存檔時需要轉換。

## 2.0 第一版（MVP）範圍

只做：小型竹林地圖、一隻熊貓與行走動畫、攝影機拖曳與縮放、正確遮擋、WebGL 渲染、效能監控。
其餘功能（召喚、飢餓、金幣、商店、玩具、音樂、存檔移轉）在功能追上之前，網站 `/panda` 維持原版。

## 2.0 正式上線（beta.1）

- 網址：`/panda` 是 2.0；原版移到 `/panda/classic`（存檔 `pandaPark.v1` 不動）；舊測試網址 `/panda/next` 導回 `/panda`。
- 商店分頁：玩具、建築（涼亭、竹屋、牌樓、石燈籠、燈籠柱、長椅、遮陽傘桌）、地景（石板路、花圃、小池塘、櫻花樹、楓樹、灌木、大石頭、竹子）、動物、糧食。
- 動物：4,500 元以上（天鵝、孔雀、小鹿）暫時下架；舊存檔裡已有的照常保留。
- 地圖：竹林密度是 1.0 的一半；內建 3×3 水池（不能走）與 4 棵櫻花樹。
- 視角：↺ ↻ 以 90° 旋轉（只重新擺放 Sprite）、「全島」縮到整座島放進畫面、「復位」。
- 天氣背景：自動（依時間）、晴天、日落、月夜、銀河、雷雨。天空畫在島後的 2D 畫布，雨、閃電、流星用固定數量 Sprite，島嶼色調用 Container tint。
- 存檔 `pandaPark2.v1` v2 加入選填欄位：`world.decor`、`camera.rot`、`weather`。
- Texture Atlas 改為 Skyline 裝箱，加入建築後仍是 2 頁（32MB）。
