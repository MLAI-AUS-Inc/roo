"""Portal sign-in, callback, session state and local sign-out."""
import secrets

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from ..authentication import LOGIN_COOKIE, SESSION_COOKIE

router = APIRouter(prefix='/auth')


@router.get('/login')
async def login(request: Request):
    auth = request.app.state.authentication
    handle, url = auth.start(request.cookies.get(LOGIN_COOKIE, ''))
    response = RedirectResponse(url, status_code=303)
    response.set_cookie(LOGIN_COOKIE, handle, max_age=300, httponly=True, secure=auth.secure, samesite='lax', path='/auth')
    return response


@router.get('/callback')
async def callback(request: Request):
    auth = request.app.state.authentication
    params = request.query_params
    if (any(len(params.getlist(name)) != 1 for name in ('state', 'code', 'iss'))
            or not secrets.compare_digest(params['iss'].encode(), auth.issuer.encode())):
        raise HTTPException(400, 'Invalid sign-in callback.')
    session_id, expiry = await auth.finish(request.cookies.get(LOGIN_COOKIE, ''), params['state'], params['code'])
    # Replace only this browser's old session, without affecting other users.
    removed = auth.sessions.pop(request.cookies.get(SESSION_COOKIE, ''), None)
    if removed:
        async with removed.lock:
            await auth.revoke_refresh(removed.refresh)
    response = RedirectResponse('/', status_code=303)
    response.delete_cookie(LOGIN_COOKIE, path='/auth', secure=auth.secure, httponly=True, samesite='lax')
    response.set_cookie(SESSION_COOKIE, session_id, max_age=expiry, httponly=True, secure=auth.secure, samesite='lax', path='/')
    return response


@router.get('/session')
async def session(request: Request):
    auth = request.app.state.authentication
    auth.prune()
    current = auth.sessions.get(request.cookies.get(SESSION_COOKIE, ''))
    if not current:
        return {'authenticated': False}
    try:
        user = await auth.authorize(request)
    except HTTPException as exc:
        if exc.status_code in {401, 403}:
            return {'authenticated': False}
        raise
    return {'authenticated': True, 'name': user['name'], 'csrf_token': current.csrf}


@router.post('/logout')
async def logout(request: Request):
    auth = request.app.state.authentication
    # Check CSRF even if the backend is unavailable or has revoked the account.
    current = auth.sessions.get(request.cookies.get(SESSION_COOKIE, ''))
    if current:
        if (request.headers.get('Origin') != auth.public_url or
                not secrets.compare_digest(request.headers.get('X-Context-CSRF', '').encode(), current.csrf.encode())):
            raise HTTPException(403, 'Invalid request origin or CSRF token.')
    removed = auth.sessions.pop(request.cookies.get(SESSION_COOKIE, ''), None)
    if removed:
        async with removed.lock:
            await auth.revoke_refresh(removed.refresh)
    response = JSONResponse({'authenticated': False})
    response.delete_cookie(SESSION_COOKIE, path='/', secure=auth.secure, httponly=True, samesite='lax')
    return response
