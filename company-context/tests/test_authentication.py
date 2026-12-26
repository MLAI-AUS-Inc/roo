"""Portal auth tests with a synthetic Django token exchange, no network or DB."""
import base64
import hashlib
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from context_service.api.app import create_app
from context_service.api.authentication import BackendLogin, SESSION_COOKIE
from test_context import Memory

ACCESS = 'synthetic-backend-access-token-not-a-real-credential'
REFRESH = 'synthetic-refresh-token-not-a-real-credential'


@pytest.fixture
def portal(tmp_path):
    state = SimpleNamespace(admin=True, audience='company-context', outage=False, requests=[], verifier=None, packet=None)
    def handle(request):
        state.requests.append(request)
        if state.outage:
            return httpx.Response(503, text='private-backend-error')
        if request.url.path.endswith('/revoke_token/'):
            assert parse_qs(request.content.decode())['token'] == [REFRESH]
            return httpx.Response(200)
        if request.url.path.endswith('/token/'):
            values = parse_qs(request.content.decode())
            assert values['client_id'] == ['company-context']
            if values['grant_type'] == ['refresh_token']:
                assert values['refresh_token'] == [REFRESH]
                return httpx.Response(200, json={'access_token': ACCESS, 'refresh_token': REFRESH,
                                                 'token_type': 'Bearer', 'expires_in': 900})
            assert values['redirect_uri'] == ['https://context.test/auth/callback']
            state.verifier = values['code_verifier'][0]
            return httpx.Response(200, json=state.packet or {
                'access_token': ACCESS, 'refresh_token': REFRESH, 'token_type': 'Bearer', 'expires_in': 900})
        assert request.headers['Authorization'] == 'Bearer ' + ACCESS
        return httpx.Response(200, json={'id': '7', 'name': 'Administrator', 'is_superuser': state.admin, 'client_id': 'company-context', 'audience': state.audience, 'scope': 'profile'})
    auth = BackendLogin('https://backend.test', 'https://context.test', transport=httpx.MockTransport(handle))
    app = create_app(tmp_path, Memory(), auth)
    with TestClient(app, base_url='https://context.test') as client:
        yield SimpleNamespace(client=client, auth=auth, state=state, app=app)


def begin(portal):
    response = portal.client.get('/auth/login', follow_redirects=False)
    assert response.status_code == 303
    assert response.headers['Location'].startswith('https://backend.test/api/v1/auth/authorize/?')
    params = parse_qs(urlsplit(response.headers['Location']).query)
    return response, params


def finish(portal, params):
    return portal.client.get('/auth/callback', params={'state': params['state'][0], 'code': 'one-time-code', 'iss': 'https://backend.test'}, follow_redirects=False)


@pytest.mark.parametrize('issuer', [[], ['https://evil.test'], ['https://backend.test', 'https://backend.test']])
def test_callback_rejects_missing_wrong_or_duplicate_issuer(portal, issuer):
    _, params = begin(portal)
    query = [('state', params['state'][0]), ('code', 'one-time-code')] + [('iss', value) for value in issuer]
    assert portal.client.get('/auth/callback', params=query).status_code == 400
    assert not portal.state.requests
    assert not portal.auth.sessions


def login(portal):
    _, params = begin(portal)
    response = finish(portal, params)
    assert response.status_code == 303
    return response, params


def test_login_uses_pkce_and_keeps_backend_token_out_of_browser(portal):
    assert portal.client.get('/auth/session').json() == {'authenticated': False}
    response, params = login(portal)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(portal.state.verifier.encode()).digest()).decode().rstrip('=')
    assert params['code_challenge'] == [challenge]
    assert params['code_challenge_method'] == ['S256']
    assert response.headers['Location'] == '/'
    cookie = response.headers['Set-Cookie']
    assert 'HttpOnly' in cookie and 'Secure' in cookie and 'SameSite=lax' in cookie
    assert ACCESS not in cookie + response.text and REFRESH not in cookie + response.text
    assert portal.client.cookies.get(SESSION_COOKIE) != ACCESS
    assert response.headers['Cache-Control'] == 'no-store'
    session = portal.client.get('/auth/session').json()
    assert session['authenticated'] is True and session['name'] == 'Administrator'
    assert ACCESS not in str(session)
    assert finish(portal, params).status_code == 400  # Callback is single-use.


def test_expired_access_is_refreshed_and_revalidated_without_exposing_tokens(portal):
    login(portal)
    session = next(iter(portal.auth.sessions.values()))
    session.access_expires = 0
    result = portal.client.get('/auth/session')
    assert result.status_code == 200 and result.json()['authenticated'] is True
    assert REFRESH not in result.text and ACCESS not in result.text
    refresh_requests = [r for r in portal.state.requests if b'grant_type=refresh_token' in r.content]
    assert len(refresh_requests) == 1
    assert portal.client.get('/v1/admin/documents').status_code == 200
    assert len([r for r in portal.state.requests if b'grant_type=refresh_token' in r.content]) == 1


def test_logout_revokes_refresh_token_and_clears_session(portal):
    login(portal)
    csrf = portal.client.get('/auth/session').json()['csrf_token']
    response = portal.client.post('/auth/logout', headers={'Origin': 'https://context.test', 'X-Context-CSRF': csrf})
    assert response.status_code == 200
    assert any(r.url.path.endswith('/revoke_token/') for r in portal.state.requests)
    assert not portal.auth.sessions


def test_refresh_rechecks_admin_and_csrf_before_token_rotation(portal):
    login(portal)
    session = next(iter(portal.auth.sessions.values()))
    session.access_expires = 0
    assert portal.client.post('/v1/admin/recall', json={'query': 'test'}).status_code == 403
    assert not any(b'grant_type=refresh_token' in request.content for request in portal.state.requests)
    portal.state.admin = False
    assert portal.client.get('/v1/admin/documents').status_code == 403
    assert not portal.auth.sessions


def test_invalid_state_missing_browser_binding_and_duplicate_params(portal):
    _, params = begin(portal)
    assert finish(portal, {'state': ['wrong']}).status_code == 400
    assert not portal.state.requests
    assert finish(portal, params).status_code == 400
    _, params = begin(portal)
    portal.client.cookies.clear()
    assert finish(portal, params).status_code == 400
    assert portal.client.get('/auth/callback?state=one&state=two&code=code').status_code == 400
    assert not portal.auth.sessions


def test_pending_and_session_expiry_fail_closed(portal):
    _, params = begin(portal)
    for value in portal.auth.pending.values():
        value['expires'] = 0
    assert finish(portal, params).status_code == 400
    login(portal)
    for value in portal.auth.sessions.values():
        value.expires = 0
    assert portal.client.get('/auth/session').json() == {'authenticated': False}
    assert portal.client.get('/v1/admin/documents').status_code == 401


def test_cookie_writes_require_exact_origin_and_csrf_and_logout_revokes(portal):
    login(portal)
    csrf = portal.client.get('/auth/session').json()['csrf_token']
    headers = {'Origin': 'https://context.test', 'X-Context-CSRF': csrf, 'Idempotency-Key': 'test-request-id'}
    body = {'title': 'Public policy', 'content': 'A synthetic public rule.'}
    assert portal.client.post('/v1/documents', json=body).status_code == 403
    assert portal.client.post('/v1/documents', headers={**headers, 'Origin': 'https://evil.test'}, json=body).status_code == 403
    assert portal.client.post('/v1/documents', headers={**headers, 'X-Context-CSRF': 'wrong'}, json=body).status_code == 403
    assert portal.client.post('/v1/documents', headers=headers, json=body).status_code == 201
    assert portal.client.post('/auth/logout').status_code == 403
    assert portal.client.post('/auth/logout', headers=headers).status_code == 200
    assert portal.client.get('/v1/admin/documents').status_code == 401
    assert not portal.auth.sessions


def test_backend_privilege_revocation_and_outage_never_grant_access(portal):
    login(portal)
    assert portal.client.get('/v1/admin/documents').status_code == 200
    portal.state.outage = True
    denied = portal.client.get('/v1/admin/documents')
    assert denied.status_code == 503 and 'private-backend-error' not in denied.text
    assert portal.client.get('/v1/documents').status_code == 503
    portal.state.outage = False
    portal.state.admin = False
    assert portal.client.get('/v1/admin/documents').status_code == 403
    assert not portal.auth.sessions


@pytest.mark.parametrize('packet', [
    {'access_token': ACCESS, 'token_type': 'Bearer', 'expires_in': 99999},
    {'access_token': ACCESS, 'token_type': 'Bearer', 'expires_in': True},
    {'access_token': ACCESS, 'token_type': 'Other', 'expires_in': 900},
    {'access_token': None, 'token_type': 'Bearer', 'expires_in': 900},
])
def test_malformed_exchange_never_creates_session(portal, packet):
    portal.state.packet = packet
    _, params = begin(portal)
    assert finish(portal, params).status_code == 503
    assert not portal.auth.sessions


def test_non_admin_login_never_creates_session_and_stale_authority_is_not_reused(portal):
    portal.state.admin = False
    _, params = begin(portal)
    assert finish(portal, params).status_code == 403
    assert not portal.auth.sessions


def test_sessions_are_isolated_and_logout_works_during_backend_outage(portal):
    login(portal)
    first = portal.client.cookies.get(SESSION_COOKIE)
    csrf = portal.client.get('/auth/session').json()['csrf_token']
    portal.client.cookies.clear()
    login(portal)
    second = portal.client.cookies.get(SESSION_COOKIE)
    assert first != second and len(portal.auth.sessions) == 2
    portal.state.outage = True
    headers = {'Origin': 'https://context.test', 'X-Context-CSRF': csrf, 'Cookie': f'{SESSION_COOKIE}={first}'}
    assert portal.client.post('/auth/logout', headers=headers).status_code == 200
    assert first not in portal.auth.sessions and second in portal.auth.sessions


def test_browser_login_url_can_differ_from_docker_backend_address():
    auth = BackendLogin('http://host.docker.internal:8002', 'http://127.0.0.1:8090',
                        browser_backend_url='http://127.0.0.1:8002')
    _, url = auth.start()
    assert url.startswith('http://127.0.0.1:8002/api/v1/auth/authorize/?')
    assert str(auth.client.base_url) == 'http://host.docker.internal:8002'
    import asyncio
    asyncio.run(auth.close())


def test_other_resource_tokens_cannot_authorize_company_context(portal):
    portal.state.audience = 'another-resource'
    _, params = begin(portal)
    assert finish(portal, params).status_code == 403
    assert not portal.auth.sessions
