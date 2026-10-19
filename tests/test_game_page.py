import os
import sys
import types

os.environ.setdefault("ENABLE_PREFETCH", "0")
os.environ.setdefault("ENABLE_DAILY_UPDATE", "0")
try:
    import holidays  # noqa: F401
except ModuleNotFoundError:
    sys.modules["holidays"] = types.SimpleNamespace(
        country_holidays=lambda *args, **kwargs: {})

from werkzeug.test import Client

import app as gateway


def _get(path):
    return Client(gateway.app).get(path)


def test_game_page_served_at_game():
    for path in ("/game", "/game/"):
        resp = _get(path)
        assert resp.status_code == 200, path
        assert resp.headers["Content-Type"].startswith("text/html")
        html = resp.get_data(as_text=True)
        assert "<title>股市大富翁｜Stock Coffee</title>" in html
        assert 'rel="canonical" href="https://stock-coffee.com/game"' in html
        assert 'href="/"' in html  # 回咖啡館首頁
        assert 'id="board"' in html


def test_game_page_enables_site_online_mode():
    html = _get("/game").get_data(as_text=True)
    # 本站用 HTTP 輪詢房間中繼（game_rooms.py）；頁面要注入 API 位置才會顯示「建立線上房間」。
    assert '<script>window.SC_GAME_API="/api/game";</script>' in html
    assert "function httpRooms(base)" in html
    assert 'id="ruleNet"' in html


def test_game_page_not_long_cached():
    resp = _get("/game")
    assert resp.headers.get("Cache-Control") == "no-cache"


def test_landing_links_to_game():
    html = (gateway.ROOT / "static" / "landing.html").read_text(encoding="utf-8")
    assert 'class="landing-game" href="/game"' in html
    assert "股市大富翁" in html
    # 入口放在登陸舞台的帳號區內，不可用 fixed 定位蓋住市場頁。
    css = html[html.index(".landing-account .landing-game {"):html.index(".landing-account-status {")]
    assert "position: fixed" not in css


def test_game_popups_wait_twenty_seconds():
    html = _get("/game").get_data(as_text=True)
    assert "const POPUP_SEC=20;" in html
    assert "知道了（${n}）" in html


def test_game_has_desktop_layout():
    html = _get("/game").get_data(as_text=True)
    # 電腦版：棋盤依視窗高度放大置左、操作面板放右側，不可退回只有 540px 的手機欄寬。
    css = html[html.index("@media (min-width:1024px){"):html.index("</style>")]
    assert ".wrap{max-width:1440px" in html
    assert "#game:not([hidden]){--bs:" in css and "100vh" in css
    assert "grid-template-columns:var(--bs) minmax(380px,1fr)" in css
    assert "position:sticky" in css


def test_lobby_collects_name_length_and_ai_type():
    html = _get("/game").get_data(as_text=True)
    assert 'id="nm"' in html and "setName(this.value)" in html          # 玩家名稱
    assert "兩年・24 回合" in html and 'aria-label="遊戲年限"' in html      # 遊戲年限
    assert "電腦・${STY[k].n}" in html and "真人・同機輪流" in html       # 每個座位的 AI 類型
    assert "找一張空位，一起開局" in html and "/rooms'" in html            # 公開房間列表
    assert '<a href="/" class="nav-btn">' in html                          # 回咖啡館


def test_strategy_cards_have_hover_tilt_and_shine():
    html = _get("/game").get_data(as_text=True)
    assert 'class="gc-shine"' in html
    assert ".gcard:hover .gc-shine" in html and "@keyframes sweep" in html
    assert "addEventListener('pointermove'" in html
    # 減少動態效果時關閉傾斜與掃光
    assert "prefers-reduced-motion: reduce" in html


def test_company_tiles_open_detail_panel():
    html = _get("/game").get_data(as_text=True)
    assert "function showDetail(i)" in html and "d.onclick=()=>showDetail(i)" in html
    for label in ("股東結構", "廠房與地標", "股價走勢", "產業狀況"):
        assert label in html
    assert "function recordHist()" in html          # 每回合記錄股價供走勢圖使用


def test_acquisition_from_players_is_negotiated_tender():
    html = _get("/game").get_data(as_text=True)
    # 不再以 1.2 倍向其他股東強制收購；改為現金＋持股的要約，可還價
    assert "Math.round(u*1.2)" not in html and "offerPrice" not in html
    assert "function startDeal(d)" in html and "const DEAL_SEC=30,DEAL_ROUNDS=3;" in html
    assert "加上${e.mode==='build'?'我的'" in html     # 可用自己的持股支付
    assert "還價" in html and "r.on('deal'" in html     # 線上對手也能收到要約並還價


def test_strategy_cards_have_painted_art():
    html = _get("/game").get_data(as_text=True)
    assert "function cardArt(id)" in html and 'class="art"' in html
    for cid in ("fix", "rail", "short", "poach", "tax", "strike", "seize", "pill", "stop", "legal", "buyback", "capup", "fund", "bid"):
        assert f"case '{cid}':" in html


def test_ai_tender_uses_published_acceptance_rules():
    html = _get("/game").get_data(as_text=True)
    # 一般 1.5 倍 70%；能讓對方達 75% 或連線時 1.3 倍 60%；每 0.1 倍 +10%
    assert "const RULE={base:1.5,p0:.7,sBase:1.3,sP0:.6,step:1,cap:.98};" in html
    assert "function stratFor(s,d)" in html and "function sellerEval(s,d)" in html
    assert "電腦收購標準" in html     # 擬約時顯示標準與同意機率


def test_tender_has_standard_price_preset_and_mobile_safe_buttons():
    html = _get("/game").get_data(as_text=True)
    assert "`${RULE.base} 倍・電腦標準`" in html            # 一鍵帶入 1.5 倍
    assert "#ov .cd.deal .foot{position:sticky;bottom:0" in html  # 手機按鈕固定在可視範圍內
    assert "env(safe-area-inset-bottom" in html


def test_normal_and_advanced_modes():
    html = _get("/game").get_data(as_text=True)
    assert "let ROUNDS=0,MODE='normal'," in html
    assert "普通模式" in html and "進階模式" in html
    # 普通模式不再有每回合隨機產業漲跌；進階模式每家公司 −10%～+10%
    assert "rnd(11)-5" not in html
    assert "if(MODE==='adv'){const mv=comps().map(c=>{const d=rnd(21)-10;" in html
    assert "md:MODE" in html   # 線上房間同步模式


def test_hand_size_and_license_fee():
    html = _get("/game").get_data(as_text=True)
    assert "const HAND_MAX=5,HAND_START=3," in html
    assert "hand:Array.from({length:HAND_START},drawId)" in html
    assert "const toll=c=>Math.round(c.rent[c.lv]" in html  # 授權費依大富翁地契租金


def test_dividend_on_passing_start_is_one_third_of_holdings():
    html = _get("/game").get_data(as_text=True)
    assert "const DIV_RATE=.15;" in html and "cap(c)*freeU(c,i)/4,0)*DIV_RATE" in html
    assert "持股市值 15% 的股利" in html


def test_detail_panel_shows_fee_and_dividend_per_quarter_share():
    html = _get("/game").get_data(as_text=True)
    assert "踩到要付的授權費" in html and "Math.round(toll(c)/4)" in html
    assert "走完一圈的股利" in html and "Math.round(unit(c)*DIV_RATE)" in html
    assert "誰踩到要付多少" in html


def test_player_rows_open_income_panel():
    html = _get("/game").get_data(as_text=True)
    assert 'onclick="showPlayer(${i})"' in html and "function playerHTML(i)" in html
    assert "每走完一圈可領" in html and "薪資 $200 ＋ 股利" in html


def test_tender_from_player_panel_without_landing():
    html = _get("/game").get_data(as_text=True)
    assert "const canTender=()=>inGame&&['roll','act'].includes(ph)" in html
    assert 'onclick="tenderOpen(${i})"' in html            # 從玩家資訊卡發動
    assert "function backTo(from)" in html                   # 要約後回到原階段，不結束回合
    assert "act('tender',{ci:ED.ci," in html                 # 可指定任一公司


def test_mortgage_rules():
    html = _get("/game").get_data(as_text=True)
    assert "const MORT_LOAN=.8,MORT_RESID=.2,MORT_FEE=1.1;" in html
    assert "const hv=i=>comps().reduce((a,c)=>a+cap(c)*(freeU(c,i)+mgOf(c,i)*MORT_RESID)/4,0);" in html
    assert "due=P.map((q,j)=>j!==T&&freeU(c,j)?" in html     # 抵押股份不收授權費
    assert "act('mort'," in html


def test_monopoly_board_layout_jail_and_doubles():
    html = _get("/game").get_data(as_text=True)
    layout = "cohoxsoeooJouoosohoofoeoosoouogoohoseoxo"
    assert f"const LAYOUT='{layout}',NB=LAYOUT.length,JAIL_POS=10;" in html
    # 大富翁原位置：交通建設 5/15/25/35、公用事業 12/28、機會 7/22/36、公益基金 2/17/33、稅 4/38、監獄 10、免費停車 20、入獄 30
    assert [i for i, c in enumerate(layout) if c == "s"] == [5, 15, 25, 35]
    assert [i for i, c in enumerate(layout) if c == "u"] == [12, 28]
    assert [i for i, c in enumerate(layout) if c == "e"] == [7, 22, 36]
    assert [i for i, c in enumerate(layout) if c == "h"] == [2, 17, 33]
    assert [i for i, c in enumerate(layout) if c == "x"] == [4, 38]
    assert layout[10] == "J" and layout[20] == "f" and layout[30] == "g" and layout.count("o") == 22
    assert "const SIDE_IND=[3,2,1,0];" in html            # 每一邊同一產業
    assert "function goJail(why)" in html and "function drawChest()" in html
    assert "JAIL_FEE=100" in html and "bail:()=>" in html and "function extraRoll()" in html


def test_ai_auction_bid_is_capped():
    html = _get("/game").get_data(as_text=True)
    assert "if(minBid()>cap)return bidPass();" in html


def test_phone_forces_landscape():
    html = _get("/game").get_data(as_text=True)
    assert '<div id="rotate"' in html and "請將手機轉為橫向" in html
    assert "(hover:none) and (pointer:coarse) and (orientation:portrait) and (max-width:767px)" in html
    assert "(orientation:landscape) and (max-height:520px) and (max-width:1023px)" in html
    assert "function tryLandscape()" in html and "o.lock('landscape')" in html


def test_monopoly_title_deed_values_and_color_sets():
    html = _get("/game").get_data(as_text=True)
    assert "[60,50,[2,10,30,90,160,250],0]" in html              # 第一格：大富翁地中海大道
    assert "[400,200,[50,200,600,1400,1700,2000],7]]" in html    # 最後一格：大富翁木板道
    assert "const GCOL=['#9a6235','#5fc2ec','#d9479b','#f39a2b','#e23a32','#eccb2e','#22a85a','#2f5fd0']" in html
    assert "SET_MUL=2;" in html and "(syn(c)?SET_MUL:1)" in html  # 集滿色組 ×2
    assert "LV_MAX=5" in html and "cash:1500" in html
    assert "STP0=200,STB0=300,UTP0=150" in html and "[0,25,50,100,200][stOf(j)]" in html


def test_quick_build_landmark_follows_ownership():
    """手遊快速版：每 25% 股權＝一棟廠房，同一人持有 100% 即成地標，不能被要約。"""
    html = _get("/game").get_data(as_text=True)
    assert "get(){return fullBy(this)>=0?LV_MAX:held(this)}" in html
    assert "const cap=c=>Math.round((c.price+4*c.hc)*eff(c.ind)/100)" in html
    assert "c.u[b]<4&&fullBy(c)<0" in html          # 地標不在可要約清單
    assert "act('up')" not in html and "upCost" not in html  # 不再另外付費蓋廠房
    assert "'地標'];" in html


def test_bankruptcy_elimination_and_smarter_ai():
    """經典大富翁：預設不限回合、破產淘汰；電腦考慮色組、破產風險、監獄時機與贖回。"""
    html = _get("/game").get_data(as_text=True)
    assert "let ROUNDS=0," in html and "破產制・不限回合，玩到只剩一人（經典大富翁）" in html
    assert "const pubM=()=>2**Math.floor((Math.max(1,R||1)-1)/10)" in html and "const tollM=()=>R>25?1.1**(R-25):1" in html  # 後期通膨
    assert "function bankrupt(i,to)" in html and "if(a<amt)bankrupt(from,to)" in html
    assert "function checkOver()" in html and "while(P[T].out)" in html
    assert "const pxM=c=>(c.price+4*c.hc)*eff(c.ind)/100/(c.p0+4*c.hc)" in html and "*pxM(c)*stM(c)" in html  # 授權費隨股價
    assert "function setPot(j,L)" in html and "function risk(i)" in html and "function aiRedeem(i)" in html


def test_fair_liquidation_handover_social_aid_and_achievements():
    html = _get("/game").get_data(as_text=True)
    # 現金不足以市價賣股；回到初心取代停損單
    assert "以市價賣股" in html and "stop:{n:'回到初心',t:'移動'" in html
    # 欠玩家錢且資不抵債：資產直接移交債主
    assert "function handOver(i,to)" in html and "P[from].cash+liqCap(from)<amt" in html
    # 社會救助：總資產最少、最後一位通過起點各多抽一張
    assert "draw(i,1+aid)" in html and "社會救助" in html
    # 成就存在 cookie，並有成就頁
    for name in ("命中有數", "長跑選手", "最後的資本", "法外狂徒", "大政府家", "老股東", "避風港", "白手起家", "最後的暗器"):
        assert name in html
    assert "sc_ach=" in html and 'id="achOv"' in html and "function achSettle()" in html


def test_card_gallery_on_lobby():
    html = _get("/game").get_data(as_text=True)
    assert "function toggleCards(show)" in html and 'id="cardsOv"' in html and "種策略卡・查看全部" in html
    assert "儘管未必如意，能夠坦然走到這裡，也很了不起。" in html


def test_legend_card_start_bonus_buy_and_lobby_gallery():
    html = _get("/game").get_data(as_text=True)
    assert "stop:{n:'回到初心',t:'移動',w:1," in html and "rail:{n:'搭乘專車',t:'移動',w:1," in html
    assert "正好踩到起點：可再收購一家你已持股公司的 25% 未發行股份" in html
    assert "o.u[T]>=1&&held(o)<4" in html
    assert 'class="stat stat-btn" onclick="toggleCards(true)"' in html


def test_travel_anywhere_jail_names_laps_and_card_odds():
    html = _get("/game").get_data(as_text=True)
    assert "if(tot>2500&&!was&&P[T].out)" in html and "超過 2,500 元" in html
    assert "if(wrap)passStart(T)" in html and "d>0&&d<NB))travelTo(d)" in html and "現金 20%" in html
    assert "name:'看守所'" in html and "name:'警察逮捕'" in html and "監獄" not in html
    assert "已跑圈數" in html and "每次抽牌獲得機率" in html


def test_light_theme_card_odds_and_tax_min():
    html = _get("/game").get_data(as_text=True)
    assert 'html[data-theme="light"]{color-scheme:light}' in html and "function toggleTheme()" in html and "sc_theme" in html
    assert "機率合計" in html and "Math.max(150,Math.round(P[j].cash*.2))" in html
    assert "fund:{n:'救市資金',t:'經濟',w:2," in html


def test_card_uniform_size_and_duplicate_badge():
    html = _get("/game").get_data(as_text=True)
    assert "seize:{n:'建設專家',t:'攻擊',w:2," in html
    assert "-webkit-line-clamp:4" in html and 'class="gc-cnt"' in html and "抽到重複的卡牌" in html


def test_dice_click_to_roll_and_hand_in_button_slot():
    html = _get("/game").get_data(as_text=True)
    assert "function diceClick()" in html and 'onclick="diceClick()"' in html and "點擊骰子擲骰" in html
    assert "act('roll')\">擲骰子</button>" not in html and "function handMini(p)" in html
    assert "else if(R>1||T>0)startTimer();" in html
    assert "免費取得 ${c.name}" in html


def test_paid_capup_and_builder_uses_current_price():
    html = _get("/game").get_data(as_text=True)
    assert "以市價買下一家你持股 50% 以上公司的 25% 未發行股權" in html and "p.cash<unit(c)));" in html
    assert "建設專家：以原價 ${STP}" in html and "const maintRate=()=>0;" in html


def test_light_theme_day_scene_and_light_cards():
    html = _get("/game").get_data(as_text=True)
    assert 'html[data-theme="light"],html[data-theme="light"] [data-c="tw"]{--skyA:#8fd0ef' in html
    assert 'html[data-theme="light"] .gcard{color:#2c2820' in html and 'html[data-theme="light"] .gcard.back{' in html
