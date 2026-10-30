// 商店商品：玩具與飼料照搬原版熊貓樂園；動物是 2.0 新增。
// 尺寸 S1–S6 是原版的世界高度（原版單位），渲染時換算成世界像素。

const S1 = 0.045, S2 = 0.058, S3 = 0.075, S4 = 0.095, S5 = 0.12, S6 = 0.15;

export interface Item { k: string; n: string; e: string; p: number; h: number; feat: boolean }
type Row = [string, string, string, number, number, boolean?];

const ITEM_ROWS: Row[] = [
  ['leaf', '葉子', '🍃', 100, S1, true],
  ['newspaper', '報紙', '🗞️', 450, S1, true],
  ['clock', '時鐘', '🕰️', 450, S2, true],
  ['books', '書本', '📚', 450, S1, true],
  ['basketball', '籃球', '🏀', 500, S2, true],
  ['robot', '機器人', '🤖', 1850, S3, true],
  ['balloon', '氣球', '🎈', 300, S3, true],
  ['kite', '風箏', '🪁', 400, S3, true],
  ['yoyo', '溜溜球', '🪀', 350, S1, true],
  ['gift', '禮物', '🎁', 600, S2, true],
  ['tanabata', '七夕竹', '🎋', 300, S4, true],
  ['trophy', '獎盃', '🏆', 1500, S2, true],
  ['tophat', '魔術帽', '🎩', 800, S1, true],
  ['rocket', '火箭', '🚀', 3000, S4, true],
  ['crown', '皇冠', '👑', 2500, S1, true],
  ['dice', '骰子', '🎲', 250, S1, true],
  ['chair', '椅子', '🪑', 50, S2],
  ['teddy', '泰迪熊', '🧸', 50, S2],
  ['daisy', '花朵', '🌼', 100, S1],
  ['plant', '植物', '🪴', 100, S2],
  ['bouquet', '花束', '💐', 150, S2],
  ['cactus', '仙人掌', '🌵', 150, S3],
  ['sakura', '櫻花', '🌸', 150, S1],
  ['palm', '棕櫚樹', '🌴', 150, S4],
  ['pine', '松樹', '🌲', 150, S4],
  ['soap', '肥皂', '🧼', 150, S1],
  ['sofa', '沙發', '🛋️', 150, S3],
  ['frame', '相框', '🖼️', 175, S2],
  ['tissue', '衛生紙', '🧻', 175, S1],
  ['bathtub', '浴缸', '🛁', 200, S3],
  ['bed', '床', '🛏️', 200, S3],
  ['lotus', '蓮花', '🪷', 200, S1],
  ['tree', '樹', '🌳', 200, S4],
  ['lotion', '嬰兒油', '🧴', 225, S1],
  ['faucet', '水龍頭', '🚰', 250, S2],
  ['diya', '油燈', '🪔', 300, S1],
  ['cabinet', '櫃子', '🗄️', 350, S3],
  ['shower', '淋浴', '🚿', 450, S2],
  ['candle', '蠟燭', '🕯️', 500, S1],
  ['camera', '相機', '📷', 650, S1],
  ['laptop', '電腦', '💻', 700, S2],
  ['soccer', '足球', '⚽', 700, S2],
  ['piano', '鋼琴', '🎹', 800, S3],
  ['fountain', '噴泉', '⛲', 850, S4],
  ['satellite', '衛星', '🛰️', 850, S3],
  ['ball8', '八號球', '🎱', 900, S2],
  ['headphone', '耳機', '🎧', 900, S1],
  ['phone', '手機', '📱', 900, S1],
  ['house', '房子', '🏡', 1000, S5],
  ['violin', '小提琴', '🎻', 1050, S2],
  ['ufo', '飛碟', '🛸', 1100, S3],
  ['gamepad', '遊戲機', '🎮', 1200, S2],
  ['moai', '摩艾石像', '🗿', 1600, S4],
  ['tv', '電視', '📺', 1600, S3],
  ['carousel', '旋轉木馬', '🎠', 8000, S5],
  ['sailboat', '帆船', '⛵', 10000, S5],
  ['train', '蒸汽火車', '🚂', 12000, S5],
  ['ferris', '摩天輪', '🎡', 15000, S6],
  ['castle', '城堡', '🏰', 20000, S6],
  ['diamond', '鑽石', '💎', 25000, S2],
];
export const ITEMS: Item[] = ITEM_ROWS.map(([k, n, e, p, h, feat]) => ({ k, n, e, p, h, feat: !!feat }));
export const ITEM: Record<string, Item> = Object.fromEntries(ITEMS.map(i => [i.k, i]));

export interface Feed { k: string; n: string; e: string; p: number; amt: number; d: string }
export const FEEDS: Feed[] = [
  { k: 'feedS', n: '小包飼料', e: '🌿', p: 60, amt: 30, d: '+30 份' },
  { k: 'feedL', n: '大包飼料', e: '🎍', p: 180, amt: 100, d: '+100 份' },
  { k: 'feedXL', n: '豪華竹筍餐', e: '🥬', p: 420, amt: 260, d: '+260 份' },
];

/**
 * 動物：熊貓是原版的手繪動畫；其他動物用系統 emoji（原版玩具也是 emoji），以跳動與搖擺表現走路。
 * h：世界高度（原版單位）；speed：Tile／秒；hop：走路時跳起的高度（世界像素）；faceLeft：emoji 原本面朝左。
 */
export interface AnimalKind { k: string; n: string; e: string; p: number; h: number; speed: number; hop: number; faceLeft: boolean; desc: string }
export const ANIMALS: AnimalKind[] = [
  { k: 'panda', n: '熊貓寶寶', e: '🐼', p: 3000, h: 0, speed: 1.15, hop: 0, faceLeft: false, desc: '會散步、啃竹筍的熊貓寶寶' },
  { k: 'chick', n: '小雞', e: '🐥', p: 300, h: 0.04, speed: 1.4, hop: 5, faceLeft: true, desc: '跑來跑去的小雞' },
  { k: 'rabbit', n: '兔子', e: '🐇', p: 800, h: 0.055, speed: 1.7, hop: 12, faceLeft: true, desc: '一蹦一蹦的兔子' },
  { k: 'duck', n: '鴨子', e: '🦆', p: 900, h: 0.055, speed: 1.0, hop: 3, faceLeft: true, desc: '搖搖擺擺的鴨子' },
  { k: 'turtle', n: '烏龜', e: '🐢', p: 900, h: 0.045, speed: 0.45, hop: 0, faceLeft: true, desc: '慢慢爬的烏龜' },
  { k: 'hedgehog', n: '刺蝟', e: '🦔', p: 1300, h: 0.045, speed: 0.9, hop: 2, faceLeft: true, desc: '圓滾滾的刺蝟' },
  { k: 'cat', n: '貓咪', e: '🐈', p: 1500, h: 0.06, speed: 1.3, hop: 3, faceLeft: true, desc: '自由自在的貓咪' },
  { k: 'dog', n: '狗狗', e: '🐕', p: 1800, h: 0.065, speed: 1.5, hop: 4, faceLeft: true, desc: '活潑的狗狗' },
  { k: 'pig', n: '小豬', e: '🐖', p: 2000, h: 0.06, speed: 0.9, hop: 2, faceLeft: true, desc: '愛吃的小豬' },
  { k: 'sheep', n: '綿羊', e: '🐑', p: 2200, h: 0.065, speed: 0.8, hop: 2, faceLeft: true, desc: '毛茸茸的綿羊' },
  { k: 'squirrel', n: '松鼠', e: '🐿️', p: 2400, h: 0.05, speed: 1.6, hop: 9, faceLeft: true, desc: '靈活的松鼠' },
  { k: 'sloth', n: '樹懶', e: '🦥', p: 3500, h: 0.06, speed: 0.3, hop: 0, faceLeft: true, desc: '慢吞吞的樹懶' },
  { k: 'swan', n: '天鵝', e: '🦢', p: 4500, h: 0.075, speed: 0.8, hop: 1, faceLeft: true, desc: '優雅的天鵝' },
  { k: 'peacock', n: '孔雀', e: '🦚', p: 6000, h: 0.085, speed: 0.8, hop: 1, faceLeft: true, desc: '會開屏的孔雀' },
  { k: 'deer', n: '小鹿', e: '🦌', p: 8000, h: 0.09, speed: 1.2, hop: 5, faceLeft: true, desc: '溫柔的小鹿' },
];
export const ANIMAL: Record<string, AnimalKind> = Object.fromEntries(ANIMALS.map(a => [a.k, a]));

export const START_COINS = 30000;
export const START_FEED = 60;
export const TROUGH_CAP = 100;
export const MAX_ANIMALS = 30;
