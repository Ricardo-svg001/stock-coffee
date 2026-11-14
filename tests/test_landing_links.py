from pathlib import Path

LANDING = Path(__file__).resolve().parent.parent / "static" / "landing.html"


def _links_block():
    html = LANDING.read_text(encoding="utf-8")
    block = html[html.index('<div class="landing-links">'):]
    return html, block[:block.index("</div>")]


def _group(block, name):
    start = block.index(f'data-group="{name}"')
    return block[start:block.index("</details>", start)]


def test_mobile_links_merged_into_two_menus():
    _, block = _links_block()
    assert block.count('<details class="landing-group"') == 2
    games = _group(block, "games")
    tools = _group(block, "tools")
    for href in ("/game", "/panda", "/uno", "/rummi", "/dominion", "/joraku", "/loveletter", "/claw", "/daytrade"):
        assert f'class="landing-game" href="{href}"' in games, href
    for href in ("/life", "/study/"):
        assert f'class="landing-game" href="{href}"' in tools, href
    assert "小遊戲<small>9</small>" in games
    assert "實用工具<small>2</small>" in tools


def test_desktop_keeps_links_expanded():
    html, _ = _links_block()
    css = html[html.index("@media (orientation: landscape) and (min-width: 700px)"):]
    css = css[:css.index("}\n  }") + 4]
    assert ".landing-account .landing-group > summary { display: none; }" in css
    assert "g.open = wide.matches" in html
