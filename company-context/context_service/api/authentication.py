"""Django login handoff and process-local portal sessions.

Only the backend owns user identity and admin authority. Access tokens stay in
this service's memory; browsers receive an opaque HttpOnly session cookie.
"""
import base64
import asyncio
from dataclasses import dataclass
from dataclasses import field
import hashlib
import secrets
import time
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import HTTPException, Request

BACKEND_PATH = '/api/v1/auth/'
SESSION_COOKIE = 'context_session'
LOGIN_COOKIE = 'context_login'


def root_url(value):
    parsed = urlsplit(value)
    if (not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in {'', '/'} or not (parsed.scheme == 'https' or
            (parsed.scheme == 'http' and parsed.hostname in {'localhost', '127.0.0.1', '::1', 'host.docker.internal'}))):
        raise ValueError('Use an HTTPS root URL, or HTTP for local development')
    return value.rstrip('/')


@dataclass
class Session:
    access: str
    csrf: str
    expires: float
    refresh: str = ''
    access_expires: float = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class BackendLogin:
    def __init__(self, backend_url, public_url, client_id='company-context', *, browser_backend_url=None, audience=None, issuer=None, transport=None):
        self.backend_url = root_url(backend_url)
        self.browser_backend_url = root_url(browser_backend_url or backend_url)
        self.issuer = root_url(issuer or self.browser_backend_url)
        self.public_url = root_url(public_url)
        if not client_id or len(client_id) > 100:
            raise ValueError('Configure a Company Context login client ID')
        self.client_id = client_id
        self.audience = audience or client_id
        if not isinstance(self.audience, str) or not 1 <= len(self.audience) <= 200:
            raise ValueError("Configure the expected login audience")
        self.redirect_uri = self.public_url + '/auth/callback'
        self.secure = self.public_url.startswith('https://')
        self.client = httpx.AsyncClient(base_url=self.backend_url, timeout=10, follow_redirects=False, transport=transport)
        self.pending = {}
        self.sessions = {}

    def prune(self):
        now = time.monotonic()
        self.pending = {key: value for key, value in self.pending.items() if value['expires'] > now}
        self.sessions = {key: value for key, value in self.sessions.items() if value.expires > now}

    def start(self, previous=''):
        self.prune()
        self.pending.pop(previous, None)
        if len(self.pending) >= 1000:
            raise HTTPException(503, 'Sign-in busy. Please try again later.')
        handle, state, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        self.pending[handle] = {'state': state, 'verifier': verifier, 'expires': time.monotonic() + 300}
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        url = self.browser_backend_url + BACKEND_PATH + 'authorize/?' + urlencode({
            'response_type': 'code', 'client_id': self.client_id, 'redirect_uri': self.redirect_uri,
            'scope': 'profile', 'state': state, 'code_challenge': challenge, 'code_challenge_method': 'S256',
        })
        return handle, url

    async def identity(self, access):
        try:
            response = await self.client.get(BACKEND_PATH + 'userinfo/', headers={'Authorization': 'Bearer ' + access})
            if response.status_code in {401, 403}:
                raise HTTPException(response.status_code, 'Sign in with an MLAI administrator account.')
            response.raise_for_status()
            user = response.json()
            if (not isinstance(user, dict) or user.get('is_superuser') is not True
                    or user.get('client_id') != self.client_id or user.get('audience') != self.audience
                    or user.get('scope') != 'profile'
                    or not isinstance(user.get('id'), str) or not user['id']
                    or not isinstance(user.get('name'), str)):
                raise HTTPException(403, 'MLAI administrator access required.')
            return user
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503, 'MLAI sign-in is temporarily unavailable.') from None

    async def finish(self, handle, state, code):
        self.prune()
        pending = self.pending.pop(handle, None)
        if (not pending or len(state) > 128 or not secrets.compare_digest(pending['state'].encode(), state.encode())
                or not code or len(code) > 4096):
            raise HTTPException(400, 'Sign-in expired or invalid. Please sign in again.')
        try:
            response = await self.client.post(BACKEND_PATH + 'token/', data={
                'grant_type': 'authorization_code', 'client_id': self.client_id,
                'redirect_uri': self.redirect_uri, 'code': code, 'code_verifier': pending['verifier'],
            })
            if response.status_code in {400, 401, 403}:
                raise HTTPException(401, 'Sign-in expired or denied. Please sign in again.')
            response.raise_for_status()
            packet = response.json()
            access = packet['access_token']
            expiry = packet['expires_in']
            refresh = packet.get('refresh_token', '')
            if (packet.get('token_type') != 'Bearer' or not isinstance(access, str) or not access
                    or len(access) > 4096 or type(expiry) is not int or not 0 < expiry <= 900
                    or not isinstance(refresh, str) or len(refresh) > 4096):
                raise ValueError('Invalid login response')
            await self.identity(access)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503, 'MLAI sign-in is temporarily unavailable.') from None
        if len(self.sessions) >= 2000:
            raise HTTPException(503, 'Sign-in busy. Please try again later.')
        session_id = secrets.token_urlsafe(32)
        lifetime = 86400 if refresh else expiry
        self.sessions[session_id] = Session(access, secrets.token_urlsafe(32), time.monotonic() + lifetime,
                                            refresh=refresh, access_expires=time.monotonic() + expiry)
        return session_id, lifetime

    async def refresh_access(self, session_id, session):
        async with session.lock:
            if self.sessions.get(session_id) is not session:
                raise HTTPException(401, 'Sign in again.')
            if session.access_expires > time.monotonic() + 10:
                return
            if not session.refresh:
                self.sessions.pop(session_id, None)
                raise HTTPException(401, 'Sign in again.')
            try:
                response = await self.client.post(BACKEND_PATH + 'token/', data={
                    'grant_type': 'refresh_token', 'client_id': self.client_id,
                    'refresh_token': session.refresh,
                })
                if response.status_code in {400, 401, 403}:
                    self.sessions.pop(session_id, None)
                    raise HTTPException(401, 'Sign in again.')
                response.raise_for_status()
                packet = response.json()
                access, refresh, expiry = packet['access_token'], packet['refresh_token'], packet['expires_in']
                if (packet.get('token_type') != 'Bearer' or not isinstance(access, str) or not access or len(access) > 4096
                        or not isinstance(refresh, str) or not refresh or len(refresh) > 4096
                        or type(expiry) is not int or not 0 < expiry <= 900):
                    raise ValueError('Invalid refresh response')
                if self.sessions.get(session_id) is not session:
                    await self.revoke_refresh(refresh)
                    raise HTTPException(401, 'Sign in again.')
                session.access, session.refresh, session.access_expires = access, refresh, time.monotonic() + expiry
            except HTTPException:
                raise
            except Exception:
                raise HTTPException(503, 'MLAI sign-in is temporarily unavailable.') from None

    async def revoke_refresh(self, refresh):
        if not refresh:
            return
        try:
            await self.client.post(BACKEND_PATH + 'revoke_token/', data={
                'client_id': self.client_id, 'token': refresh, 'token_type_hint': 'refresh_token',
            }, timeout=2)
        except Exception:
            # Logout still clears the local session when the provider is unavailable.
            pass

    async def authorize(self, request: Request):
        header = request.headers.get('Authorization', '')
        if header:
            if not header.startswith('Bearer ') or len(header) > 4096:
                raise HTTPException(401, 'MLAI authentication required.', headers={'WWW-Authenticate': 'Bearer'})
            return await self.identity(header[7:])
        self.prune()
        session_id = request.cookies.get(SESSION_COOKIE, '')
        session = self.sessions.get(session_id)
        if not session:
            raise HTTPException(401, 'MLAI authentication required.', headers={'WWW-Authenticate': 'Bearer'})
        if request.method not in {'GET', 'HEAD', 'OPTIONS'}:
            if (request.headers.get('Origin') != self.public_url or
                    not secrets.compare_digest(request.headers.get('X-Context-CSRF', '').encode(), session.csrf.encode())):
                raise HTTPException(403, 'Invalid request origin or CSRF token.')
        try:
            if session.refresh and session.access_expires <= time.monotonic() + 10:
                await self.refresh_access(session_id, session)
            return await self.identity(session.access)
        except HTTPException as exc:
            if exc.status_code in {401, 403}:
                self.sessions.pop(session_id, None)
            raise

    async def close(self):
        self.pending.clear()
        self.sessions.clear()
        await self.client.aclose()
