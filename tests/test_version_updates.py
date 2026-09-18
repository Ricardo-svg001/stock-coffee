from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_version_updates_modal_is_injected_for_both_markets():
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "VERSION_UPDATES_HEAD = r" in source
    assert "版本更新" in source
    assert "/api/version-updates" in source
    assert "_github_version_updates(10)" in source
    assert "extra_head=BROAD_INFLATION_HEAD + VERSION_UPDATES_HEAD" in source
    assert "extra_head=US_HEAD + BROAD_INFLATION_HEAD + VERSION_UPDATES_HEAD" in source


def test_changelog_comes_from_merged_pull_requests():
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    assert '"state": "closed"' in source
    assert 'pr.get("merged_at")' in source
    assert '"body": (pr.get("body") or "").strip()[:6000]' in source
    assert '"date": str(merged_at)[:10]' in source


def test_project_requires_pull_request_workflow():
    guardrails = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "All product/code changes must go through a pull request" in guardrails
    assert "Never commit feature or fix work directly to `main`" in guardrails


def test_footer_trigger_is_a_real_anchor_and_has_github_fallback():
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "document.createElement('a')" in source
    assert "btn.href='#version-updates'" in source
    assert "async function fromGithub()" in source
    assert "api.github.com/repos/Ricardo-svg001/stock-coffee/pulls" in source
    assert "X-GitHub-Api-Version" in source
