from pathlib import Path


TW_APP = Path(__file__).resolve().parents[1] / "app.py"


def test_about_page_omits_who_it_serves_card():
    text = TW_APP.read_text(encoding="utf-8")
    assert "這個工具為什麼存在" in text
    assert "它服務誰、不服務誰" not in text
    assert 'data-i18n="ab.scope"' not in text
    assert "ab.scopeBody" not in text
    assert "help.toMember" not in text


def test_about_page_desktop_islands_keep_mobile_column():
    text = TW_APP.read_text(encoding="utf-8")
    assert 'class="card ab-hero"' in text
    assert 'class="card ab-disc"' in text
    assert "#p6{max-width:1100px" in text
    assert 'grid-template-columns:minmax(0,1fr) minmax(0,1fr)' in text
    assert "#p6>.ab-hero,#p6>.ab-disc{grid-column:1/-1}" in text
    assert "width:152px;height:152px" in text
    assert "grid-template-columns:repeat(3,minmax(0,1fr))" in text
    # Mobile default stays a centered 112px portrait in a 560px card.
    assert ".ab-avatar { display:block; width:112px; height:112px;" in text
    assert ".card { background:var(--foam); border:1.5px solid var(--grounds); border-radius:20px;\n          padding:16px 18px; margin-bottom:14px; box-shadow:var(--shadow);\n          max-width:560px;" in text
