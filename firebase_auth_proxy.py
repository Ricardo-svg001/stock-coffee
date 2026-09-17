"""Same-origin Firebase sign-in helpers for browsers with storage partitioning."""
import os
import re

import requests
from flask import Response, abort, request


def attach_firebase_auth_proxy(app):
    @app.route('/__/auth/<path:helper>', methods=['GET', 'POST'])
    def firebase_auth_helper(helper):
        # Fixed upstream derived only from trusted deployment configuration.
        project = os.environ.get('FIREBASE_PROJECT_ID', '').strip()
        if not re.fullmatch(r'[a-z][a-z0-9-]{4,28}[a-z0-9]', project):
            return Response('Login service is not configured', status=503)
        if helper not in {'handler', 'handler.js', 'iframe', 'iframe.js', 'experiments.js'}:
            abort(404)
        request.max_content_length = 1024 * 1024
        body = request.get_data()
        url = f'https://{project}.firebaseapp.com/__/auth/{helper}'
        if request.query_string:
            url += '?' + request.query_string.decode('ascii')
        # Never forward site cookies, Authorization, Host, or proxy headers.
        headers = {'Accept-Encoding': 'identity'}
        if request.content_type:
            headers['Content-Type'] = request.content_type
        try:
            upstream = requests.request(
                request.method, url, data=body, headers=headers,
                timeout=(5, 15), allow_redirects=False,
            )
        except requests.RequestException:
            # Do not log exceptions: OAuth query strings can contain credentials.
            return Response('Login service temporarily unavailable', status=502,
                            headers={'Cache-Control': 'no-store'})
        try:
            response = Response(upstream.content, status=upstream.status_code)
            for name in ('Content-Type', 'Location', 'Content-Security-Policy',
                         'X-Content-Type-Options'):
                if name in upstream.headers:
                    response.headers[name] = upstream.headers[name]
            response.headers['Cache-Control'] = 'no-store'
            response.headers['Referrer-Policy'] = 'no-referrer'
            return response
        finally:
            upstream.close()
