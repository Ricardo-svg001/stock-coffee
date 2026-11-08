from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_version_updates_modal_is_injected_for_both_markets():
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "VERSION_UPDATES_HEAD = r" in source
    assert "版本更新" in source
    assert "/api/version-updates" in source
    assert 'VERSION_UPDATES_FILE = ROOT / "version_updates.json"' in source
    assert 'extra_head=_tokens_head("tw") + VERSION_UPDATES_HEAD' in source
    assert 'extra_head=_tokens_head("us") + US_HEAD + VERSION_UPDATES_HEAD' in source


def test_changelog_is_deploy_bundled_and_has_five_entries():
    import json
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    data = json.loads((ROOT / "version_updates.json").read_text(encoding="utf-8"))
    assert "VERSION_HISTORY.get()" in source
    assert len(data["items"]) == 5
    numbers = [item["number"] for item in data["items"]]
    assert all(isinstance(number, int) and number > 0 for number in numbers)
    assert len(set(numbers)) == len(numbers)
    assert all(item.get("merged_at") for item in data["items"])
    assert [item["merged_at"] for item in data["items"]] == sorted(
        [item["merged_at"] for item in data["items"]], reverse=True)
    assert all({"number", "title", "body", "date", "url"} <= set(item) for item in data["items"])


def test_project_requires_pull_request_workflow():
    guardrails = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "All product/code changes must go through a pull request" in guardrails
    assert "Never commit feature or fix work directly to `main`" in guardrails


def test_footer_trigger_is_a_real_anchor_and_uses_same_origin_changelog():
    source = (ROOT / "app.py").read_text(encoding="utf-8")
    assert "document.createElement('a')" in source
    assert "btn.href='#version-updates'" in source
    assert "location.origin+'/api/version-updates'" in source
    assert "async function fromGithub()" not in source
