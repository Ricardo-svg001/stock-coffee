import ast
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from unittest.mock import Mock

from flask import Flask, Response
import pytest
import requests
import version_history as history


def pr(number, merged, updated=None, base='main'):
    return dict(number=number, title=f'Release {number}', body='Details',
                merged_at=merged, updated_at=updated or merged, base={'ref': base})


def response(rows, next_page=False):
    return Mock(json=Mock(return_value=rows), links={'next': {'url': 'unused'}} if next_page else {})


def test_latest_releases_sorted_by_merge_time_not_number_or_last_comment(monkeypatch):
    rows = [pr(1, '2026-01-01T00:00:00Z', '2026-09-20T00:00:00Z')]
    rows += [pr(i, f'2026-09-{i:02d}T00:00:00Z') for i in range(2, 14)]
    rows += [pr(99, None, '2026-09-21T00:00:00Z'), pr(100, '2026-09-22T00:00:00Z', base='other')]
    get = Mock(return_value=response(rows))
    monkeypatch.setattr(history.requests, 'get', get)
    result = history.fetch_merged_updates()
    assert [r['number'] for r in result] == list(range(13, 13 - history.RELEASE_LIMIT, -1))
    assert result[0]['date'] == '2026-09-13'
    assert get.call_args.kwargs['params']['state'] == 'closed'
    assert get.call_args.kwargs['params']['base'] == 'main'


def test_pagination_does_not_stop_after_old_prs_with_recent_comments(monkeypatch):
    old = [pr(i, '2026-01-01T00:00:00Z', '2026-09-22T00:00:00Z') for i in range(10)]
    recent = [pr(i, '2026-09-20T00:00:00Z') for i in range(10, 20)]
    get = Mock(side_effect=[response(old, True), response(recent)])
    monkeypatch.setattr(history.requests, 'get', get)
    assert [x['number'] for x in history.fetch_merged_updates()] == list(range(19, 19 - history.RELEASE_LIMIT, -1))
    assert get.call_count == 2
    assert get.call_args.kwargs['params']['page'] == 2


def test_stop_when_later_pages_cannot_change_latest_releases(monkeypatch):
    rows = [pr(i, f'2026-09-{i:02d}T00:00:00Z') for i in range(20, 8, -1)]
    get = Mock(return_value=response(rows, True))
    monkeypatch.setattr(history.requests, 'get', get)
    assert len(history.fetch_merged_updates()) == history.RELEASE_LIMIT
    assert get.call_count == 1


@pytest.fixture
def service(tmp_path):
    path = tmp_path / 'version_updates.json'
    path.write_text(json.dumps({'items': [{'number': n} for n in range(63, 53, -1)]}))
    return history.VersionHistory(path)


@pytest.mark.parametrize('failure', [requests.Timeout(), requests.ConnectionError(),
    requests.HTTPError('403'), requests.HTTPError('429'), requests.HTTPError('500'), ValueError('JSON')])
def test_api_failure_uses_bundled_json_and_short_retry_cache(service, monkeypatch, failure):
    fetch = Mock(side_effect=failure)
    monkeypatch.setattr(history, 'fetch_merged_updates', fetch)
    clock = Mock(return_value=0)
    monkeypatch.setattr(history.time, 'monotonic', clock)
    assert service.get()['source'] == 'bundled'
    assert [x['number'] for x in service.get()['items']][:4] == [63, 62, 61, 60]
    assert fetch.call_count == 1
    clock.return_value = 61
    fetch.side_effect = None
    fetch.return_value = [{'number': 70}]
    assert service.get()['items'] == [{'number': 70}]
    assert service.get()['source'] == 'github'


def test_success_cache_expires_and_failure_uses_file_even_after_success(service, monkeypatch):
    fetch = Mock(return_value=[{'number': 70}])
    monkeypatch.setattr(history, 'fetch_merged_updates', fetch)
    clock = Mock(return_value=0)
    monkeypatch.setattr(history.time, 'monotonic', clock)
    assert service.get()['source'] == 'github'
    clock.return_value = 299
    service.get()
    assert fetch.call_count == 1
    clock.return_value = 301
    fetch.side_effect = requests.Timeout()
    assert service.get()['source'] == 'bundled'
    assert service.get()['items'][0]['number'] == 63


def test_concurrent_requests_share_one_refresh(service, monkeypatch):
    fetch = Mock(return_value=[{'number': 70}])
    monkeypatch.setattr(history, 'fetch_merged_updates', fetch)
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert all(r['source'] == 'github' for r in pool.map(lambda _: service.get(), range(20)))
    assert fetch.call_count == 1


@pytest.mark.parametrize('rows', [[], {}, [{'merged_at': 'invalid', 'base': {'ref': 'main'}}]])
def test_invalid_response_falls_back(service, monkeypatch, rows):
    monkeypatch.setattr(history.requests, 'get', Mock(return_value=response(rows)))
    assert service.get()['source'] == 'bundled'


def test_pagination_limit_falls_back_instead_of_claiming_wrong_latest_releases(service, monkeypatch):
    get = Mock(return_value=response([pr(1, '2026-01-01T00:00:00Z', '2026-09-20T00:00:00Z')], True))
    monkeypatch.setattr(history.requests, 'get', get)
    assert service.get()['source'] == 'bundled'
    assert get.call_count == 5


def test_optional_token_stays_in_server_request(monkeypatch):
    monkeypatch.setenv('GITHUB_TOKEN', 'test-only-token')
    get = Mock(return_value=response([pr(1, '2026-09-20T00:00:00Z')]))
    monkeypatch.setattr(history.requests, 'get', get)
    payload = history.fetch_merged_updates()
    assert get.call_args.kwargs['headers']['Authorization'] == 'Bearer test-only-token'
    assert 'test-only-token' not in json.dumps(payload)


def test_real_route_returns_fallback_with_no_store(service, monkeypatch):
    # Load the actual route without importing either market's background jobs.
    source = (Path(__file__).resolve().parents[1] / 'app.py').read_text()
    route = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == 'version_updates')
    gateway = Flask(__name__)
    ns = dict(gateway=gateway, Response=Response, json=json, VERSION_HISTORY=service)
    exec(compile(ast.Module(body=[route], type_ignores=[]), 'app.py', 'exec'), ns)
    monkeypatch.setattr(history, 'fetch_merged_updates', Mock(side_effect=requests.Timeout()))
    result = gateway.test_client().get('/api/version-updates')
    assert result.status_code == 200
    assert result.headers['Cache-Control'] == 'no-store'
    assert result.json['source'] == 'bundled'
    assert len(result.json['items']) == history.RELEASE_LIMIT
    service.fallback_file.unlink()
    service._expires = 0
    result = gateway.test_client().get('/api/version-updates')
    assert result.status_code == 503
    assert str(service.fallback_file) not in result.text
