import os
from unittest.mock import Mock, patch

import pytest
import requests
from flask import Flask

from firebase_auth_proxy import attach_firebase_auth_proxy


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv('FIREBASE_PROJECT_ID', 'stock-coffee')
    app = Flask(__name__)
    attach_firebase_auth_proxy(app)
    return app.test_client()


@pytest.mark.parametrize('method', ['get', 'post'])
def test_proxy_preserves_payload_without_site_credentials(client, method):
    upstream = Mock(content=b'helper', status_code=200,
                    headers={'Content-Type': 'text/javascript',
                             'Content-Encoding': 'gzip', 'Set-Cookie': 'unwanted=1'})
    client.set_cookie('member', 'private')
    with patch('firebase_auth_proxy.requests.request', return_value=upstream) as send:
        result = getattr(client, method)(
            '/__/auth/handler?value=a%2Bb&value=two', data=b'payload',
            headers={'Content-Type': 'application/x-www-form-urlencoded',
                     'Authorization': 'Bearer private'})
    args, kwargs = send.call_args
    assert args == (method.upper(),
                   'https://stock-coffee.firebaseapp.com/__/auth/handler?value=a%2Bb&value=two')
    assert kwargs['data'] == b'payload'
    assert kwargs['allow_redirects'] is False
    assert kwargs['headers'] == {'Accept-Encoding': 'identity',
                                  'Content-Type': 'application/x-www-form-urlencoded'}
    assert result.data == b'helper'
    assert result.headers['Cache-Control'] == 'no-store'
    assert 'Set-Cookie' not in result.headers
    assert 'Content-Encoding' not in result.headers
    upstream.close.assert_called_once()


def test_provider_redirect_is_returned_not_followed(client):
    upstream = Mock(content=b'', status_code=302,
                    headers={'Location': 'https://accounts.google.com/'})
    with patch('firebase_auth_proxy.requests.request', return_value=upstream):
        response = client.get('/__/auth/handler')
    assert response.status_code == 302
    assert response.headers['Location'] == 'https://accounts.google.com/'


@pytest.mark.parametrize('path', ['unknown', '..%2Fsecrets', 'https:%2F%2Fevil.example'])
def test_unrecognized_path_never_contacts_upstream(client, path):
    with patch('firebase_auth_proxy.requests.request') as send:
        assert client.get('/__/auth/' + path).status_code == 404
        send.assert_not_called()


def test_invalid_upstream_config_fails_closed(client, monkeypatch):
    monkeypatch.setenv('FIREBASE_PROJECT_ID', 'evil.example/path')
    with patch('firebase_auth_proxy.requests.request') as send:
        assert client.get('/__/auth/iframe').status_code == 503
        send.assert_not_called()


def test_timeout_does_not_disclose_oauth_parameters(client):
    with patch('firebase_auth_proxy.requests.request',
               side_effect=requests.Timeout('secret-code')):
        result = client.get('/__/auth/handler?code=secret-code')
    assert result.status_code == 502
    assert b'secret-code' not in result.data


def test_oversized_post_is_rejected(client):
    with patch('firebase_auth_proxy.requests.request') as send:
        assert client.post('/__/auth/handler', data=b'x' * (1024 * 1024 + 1)).status_code == 413
        send.assert_not_called()
