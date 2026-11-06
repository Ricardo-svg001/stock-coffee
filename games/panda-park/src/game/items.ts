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
 * 動物：熊貓是原版的手繪逐格動畫；另外 6 隻是使用者提供的角色圖，拆成部位做動作（AnimalRig）。
 * speed：Tile／秒；hop：跳躍高度（世界像素，兔兔和松鼠用跳的）；e：提示文字用的表情符號。
 */
export interface AnimalKind { k: string; n: string; e: string; p: number; speed: number; hop: number; title: string; desc: string }
export const ANIMALS: AnimalKind[] = [
  { k: 'panda', n: '熊貓寶寶', e: '🐼', p: 3000, speed: 1.15, hop: 0, title: '竹林的主人', desc: '會散步、啃竹筍的熊貓寶寶' },
  { k: 'rabbit', n: '小兔兔', e: '🐰', p: 800, speed: 1.6, hop: 12, title: '胡蘿蔔收藏家', desc: '手上永遠拿著一根胡蘿蔔' },
  { k: 'cat', n: '小貓咪', e: '🐱', p: 1500, speed: 1.25, hop: 0, title: '橡果帽探險家', desc: '戴著橡果帽到處探險' },
  { k: 'squirrel', n: '小松鼠', e: '🐿️', p: 2000, speed: 1.5, hop: 10, title: '堅果銀行行長', desc: '抱著橡果，負責保管大家的堅果' },
  { k: 'fox', n: '小狐狸', e: '🦊', p: 2600, speed: 1.35, hop: 0, title: '森林嚮導', desc: '圍著葉子圍巾，帶大家認路' },
  { k: 'bear', n: '小熊熊', e: '🐻', p: 3200, speed: 0.9, hop: 0, title: '蜂蜜背包客', desc: '背著一罐蜂蜜去旅行' },
  { k: 'deer', n: '小鹿', e: '🦌', p: 3800, speed: 1.2, hop: 0, title: '森林小精靈', desc: '鹿角上會長出小葉子' },
];
export const ANIMAL: Record<string, AnimalKind> = Object.fromEntries(ANIMALS.map(a => [a.k, a]));
/** 商店上架中的動物（熊貓也可以再買） */
export const SHOP_ANIMALS = ANIMALS;
/** 已經下架、從樂園移除的動物：讀到舊存檔時退還當初的價格 */
export const REMOVED_ANIMALS: Record<string, { n: string; p: number }> = {
  chick: { n: '小雞', p: 300 }, duck: { n: '鴨子', p: 900 }, turtle: { n: '烏龜', p: 900 }, hedgehog: { n: '刺蝟', p: 1300 },
  dog: { n: '狗狗', p: 1800 }, pig: { n: '小豬', p: 2000 }, sheep: { n: '綿羊', p: 2200 }, sloth: { n: '樹懶', p: 3500 },
  swan: { n: '天鵝', p: 4500 }, peacock: { n: '孔雀', p: 6000 },
};

/**
 * 建築與地景（2.0 新增，程式手繪）：
 * fw×fh 是佔地格數（沿世界 x、y）；ground 代表貼在地面（石板路、池塘），會畫在動物下面；
 * walk 代表動物可以走過去（石板路）。
 */
export type DecorCat = 'build' | 'land';
export interface DecorKind {
  k: string; cat: DecorCat; n: string; e: string; p: number; fw: number; fh: number; desc: string;
  ground?: boolean; walk?: boolean;
  /** 水面（會有魚，香蒲裝飾） */ water?: boolean;
  /** 商店不賣（地圖預設的大水池） */ noSale?: boolean;
}
export const DECORS: DecorKind[] = [
  { k: 'pavilion', cat: 'build', n: '涼亭', e: '⛩️', p: 2800, fw: 2, fh: 2, desc: '紅柱青瓦的四角涼亭（佔 2×2 格）' },
  { k: 'hut', cat: 'build', n: '竹屋', e: '🛖', p: 3500, fw: 2, fh: 2, desc: '茅草屋頂的高腳竹屋（佔 2×2 格）' },
  { k: 'cabin', cat: 'build', n: '森林小木屋', e: '🏡', p: 4200, fw: 2, fh: 2, desc: '葉子屋頂的原木小屋，煙囪冒出愛心煙（佔 2×2 格）' },
  { k: 'acornshop', cat: 'build', n: '橡果蜂蜜小舖', e: '🍯', p: 5600, fw: 3, fh: 3, desc: '樹樁裡賣蜂蜜和莓果的小店，門口有桌椅（佔 3×3 格）' },
  { k: 'paifang', cat: 'build', n: '牌樓', e: '🏮', p: 2200, fw: 2, fh: 1, desc: '掛著匾額的紅色牌樓（佔 2 格）' },
  { k: 'stonelantern', cat: 'build', n: '石燈籠', e: '🗼', p: 600, fw: 1, fh: 1, desc: '會發光的石燈籠' },
  { k: 'lanternpost', cat: 'build', n: '燈籠柱', e: '🏮', p: 450, fw: 1, fh: 1, desc: '掛著紅燈籠的木柱' },
  { k: 'bench', cat: 'build', n: '長椅', e: '🪑', p: 300, fw: 1, fh: 1, desc: '木頭長椅' },
  { k: 'parasol', cat: 'build', n: '遮陽傘桌', e: '⛱️', p: 800, fw: 1, fh: 1, desc: '有遮陽傘的小圓桌' },
  { k: 'stonepath', cat: 'land', n: '石板路', e: '🪨', p: 40, fw: 1, fh: 1, ground: true, walk: true, desc: '鋪在草地上的石板，動物可以走' },
  { k: 'flowerbed', cat: 'land', n: '花圃', e: '🌷', p: 150, fw: 1, fh: 1, desc: '種滿小花的木框花圃' },
  { k: 'pond', cat: 'land', n: '池塘', e: '🪷', p: 1800, fw: 3, fh: 3, ground: true, water: true, desc: '有荷葉和錦鯉的池塘（佔 3×3 格）' },
  { k: 'bigpond', cat: 'land', n: '大水池', e: '🐟', p: 0, fw: 4, fh: 4, ground: true, water: true, noSale: true, desc: '樂園原本的大水池（佔 4×4 格）' },
  { k: 'cherry', cat: 'land', n: '櫻花樹', e: '🌸', p: 900, fw: 1, fh: 1, desc: '粉紅色的櫻花樹' },
  { k: 'maple', cat: 'land', n: '楓樹', e: '🍁', p: 900, fw: 1, fh: 1, desc: '火紅的楓樹' },
  { k: 'bush', cat: 'land', n: '灌木', e: '🌳', p: 150, fw: 1, fh: 1, desc: '圓圓的小灌木' },
  { k: 'boulder', cat: 'land', n: '大石頭', e: '🪨', p: 200, fw: 1, fh: 1, desc: '長了青苔的大石頭' },
  { k: 'rock', cat: 'land', n: '小石頭', e: '🪨', p: 60, fw: 1, fh: 1, desc: '草地上的小石頭' },
  { k: 'bamboo', cat: 'land', n: '竹子', e: '🎋', p: 120, fw: 1, fh: 1, desc: '一株竹子' },
];
export const DECOR: Record<string, DecorKind> = Object.fromEntries(DECORS.map(d => [d.k, d]));

export const START_COINS = 30000;
export const START_FEED = 60;
export const TROUGH_CAP = 100;
export const MAX_ANIMALS = 30;

/** 買土地：每次往外擴 2 格，上限 20×20 */
export const LAND_STEPS = [
  { size: 14, p: 5000 },
  { size: 16, p: 10000 },
  { size: 18, p: 20000 },
  { size: 20, p: 40000 },
];

/**
 * 熊貓跟玩具的互動（照原版 15 類）：熊貓走到玩具旁邊後，依玩具決定做什麼動作。
 * 其他動物維持原本的「坐在旁邊冒愛心」。
 */
export type ToyAct = 'kick' | 'float' | 'seat' | 'bed' | 'bath' | 'hug' | 'wear' | 'music' | 'screen' | 'sniff' | 'ouch' | 'enter' | 'ride' | 'beam' | 'admire';
const ACT_GROUPS: [ToyAct, string][] = [
  ['kick', 'basketball soccer ball8 dice yoyo'],
  ['float', 'balloon kite'],
  ['seat', 'chair sofa'],
  ['bed', 'bed'],
  ['bath', 'bathtub shower soap faucet lotion tissue'],
  ['hug', 'teddy gift books newspaper bouquet phone camera gamepad'],
  ['wear', 'crown tophat headphone'],
  ['music', 'piano violin'],
  ['screen', 'tv laptop robot'],
  ['sniff', 'daisy plant sakura lotus palm pine tree tanabata leaf'],
  ['ouch', 'cactus'],
  ['enter', 'house castle'],
  ['ride', 'carousel ferris sailboat train rocket'],
  ['beam', 'ufo'],
  ['admire', 'satellite diamond trophy fountain moai candle diya clock frame cabinet'],
];
export const TOY_ACT: Record<string, ToyAct> = {};
for (const [a, ks] of ACT_GROUPS) for (const k of ks.split(' ')) TOY_ACT[k] = a;
/** 會把玩具抱在手上、戴在頭上或拿著線（同一個玩具一次只能一隻） */
export const HOLD_ACTS = new Set<ToyAct>(['float', 'hug', 'wear']);
/** 會坐上去、躺上去、搭乘、被吸上去（同一個玩具一次只能一隻） */
export const RIDE_ACTS = new Set<ToyAct>(['seat', 'bed', 'ride', 'beam']);
/** 動作長度（秒）；沒列的是 4–7 秒隨機 */
export const ACT_TIME: Partial<Record<ToyAct, number>> = { beam: 5.5, bed: 8, enter: 4.5, ouch: 1.4, ride: 7, seat: 6, music: 6, kick: 3 };
const HUG_VERB: Record<string, string> = { books: '看書', newspaper: '看報紙', phone: '滑手機', camera: '拍照', gamepad: '打電動', bouquet: '抱花束', gift: '拆禮物', teddy: '抱泰迪熊' };

/** 狀態欄顯示的動作文字 */
export function actText(act: ToyAct, k: string): string {
  const n = ITEM[k]?.n ?? '玩具';
  switch (act) {
    case 'kick': return `踢${n}`;
    case 'float': return `玩${n}`;
    case 'seat': return `坐${n}`;
    case 'bed': return '在床上睡覺';
    case 'bath': return '洗香香';
    case 'hug': return HUG_VERB[k] ?? `抱${n}`;
    case 'wear': return `戴${n}`;
    case 'music': return `演奏${n}`;
    case 'screen': return k === 'robot' ? '跟機器人玩' : `看${n}`;
    case 'sniff': return `聞${n}`;
    case 'ouch': return '被仙人掌刺到';
    case 'enter': return `在${n}裡`;
    case 'ride': return `搭${n}`;
    case 'beam': return '坐飛碟兜風';
    case 'admire': return k === 'satellite' ? '看衛星' : `欣賞${n}`;
  }
}
