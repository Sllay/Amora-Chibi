"""Narrow Core receipt API: opaque hashes only, no Discord/provider access."""
import asyncio
import hmac
import json
import os

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from .persistence_lab import HEX, PersistenceLab


def register_receipt_routes(app, store, *, token, namespace):
    if len(token) < 40 or not HEX.fullmatch(namespace):
        raise ValueError('CLEANUP_INTERNAL_CONFIGURATION_REQUIRED')

    @app.post('/v1/internal/cleanup/{scope}/{operation}', include_in_schema=False)
    async def receipt(scope: str, operation: str, request: Request):
        if not hmac.compare_digest(request.headers.get('authorization',''), 'Bearer '+token):
            raise HTTPException(403, 'CLEANUP_INTERNAL_AUTH_REQUIRED')
        if not hmac.compare_digest(scope, namespace) or operation not in ('reserve','settle','lookup'):
            raise HTTPException(403, 'CLEANUP_INTERNAL_SCOPE_DENIED')
        body = await request.body()
        if len(body) > 8192:
            raise HTTPException(413, 'CLEANUP_INTERNAL_BODY_LIMIT')
        try:
            payload = json.loads(body)
            if not isinstance(payload, dict) or set(payload) != ({'keys','state'} if operation == 'settle' else {'keys'}):
                raise ValueError()
            keys = payload['keys']
            if not isinstance(keys,list):
                raise ValueError()
            store.keys(namespace, keys)
            if operation == 'settle' and payload['state'] not in (None,'accepted','uncertain'):
                raise ValueError()
        except (ValueError, TypeError, KeyError):
            raise HTTPException(422, 'CLEANUP_INTERNAL_PAYLOAD_INVALID') from None
        try:
            if operation == 'reserve':
                result = {'keys': await asyncio.to_thread(store.reserve, namespace, keys)}
            elif operation == 'lookup':
                result = {'states': await asyncio.to_thread(store.lookup, namespace, keys)}
            else:
                await asyncio.to_thread(store.settle, namespace, keys, payload['state'])
                result = {'settled':True}
            return JSONResponse(result, headers={'Cache-Control':'no-store'})
        except ValueError:
            raise HTTPException(409, 'CLEANUP_INTERNAL_CAPACITY_OR_CONFLICT') from None
        except Exception:
            return JSONResponse({'detail':'CLEANUP_INTERNAL_UNAVAILABLE'},status_code=503,
                                headers={'Retry-After':'1','Cache-Control':'no-store'})


def register_receipt_lab(app):
    # A separate Core can exercise this path without the Altare supervisor.
    # No production runtime selector is added by this experiment.
    if os.getenv('AMORA_CLEANUP_POSTGRES_LAB') != '1':
        return
    if os.getenv('AMORA_MODE','local') != 'local':
        raise RuntimeError('CLEANUP_POSTGRES_LOCAL_LAB_REQUIRED')
    store = PersistenceLab(os.getenv('AMORA_CONTINUITY_JOURNAL_ENDPOINT',''))
    store.migrate()
    register_receipt_routes(app,store,token=os.getenv('AMORA_CLEANUP_INTERNAL_TOKEN',''),
                            namespace=os.getenv('AMORA_CLEANUP_NAMESPACE',''))
