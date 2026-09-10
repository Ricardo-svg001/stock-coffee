from pathlib import Path


TW_APP = Path(__file__).resolve().parents[1] / "app.py"


def test_about_page_omits_who_it_serves_card():
    text = TW_APP.read_text(encoding="utf-8")
    assert "這個工具為什麼存在" in text
    assert "它服務誰、不服務誰" not in text
    assert 'data-i18n="ab.scope"' not in text
    assert "ab.scopeBody" not in text
    assert "help.toMember" not in text
