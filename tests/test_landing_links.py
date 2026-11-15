from pathlib import Path

LANDING = Path(__file__).resolve().parent.parent / "static" / "landing.html"


def _links_block():
    html = LANDING.read_text(encoding="utf-8")
    block = html[html.index('<div class="landing-links">'):]
    return html, block[:block.index("</main>")]


def _group(block, name):
    start = block.index(f'data-group="{name}"')
    return block[start:block.index("</section>", start)]


def test_links_grouped_into_games_and_tools_sections():
    _, block = _links_block()
    games = _group(block, "games")
    tools = _group(block, "tools")
    for href in ("/game", "/panda", "/uno", "/rummi", "/dominion", "/joraku", "/loveletter", "/claw", "/daytrade", "/reef"):
        assert f'class="landing-game" href="{href}"' in games, href
    for href in ("/life", "/study/"):
        assert f'class="landing-game" href="{href}"' in tools, href
    assert games.count('class="landing-game"') == 10
    assert tools.count('class="landing-game"') == 2
    assert ">小遊戲</h2>" in games and ">10</span>" in games
    assert ">實用工具</h2>" in tools and ">2</span>" in tools


def test_links_are_always_visible_cards():
    html, block = _links_block()
    # No collapsed menus: every entry is a plain link in a card grid at every width.
    assert "<details" not in block
    assert block.count('<ul class="card-grid">') == 2
    assert "repeat(auto-fill" in html
