"""Dedicated, scoped /delete receipt service; no conversation or DDL surface."""
import asyncio
import json
import os

from fastapi import HTTPException,Request
from fastapi.responses import JSONResponse
from amora.security import token_equal

from amora.storage.cleanup_receipts import HEX,ReceiptError,valid_keys,receipt_store_from_environment


def register_cleanup_receipt_service(app,store,*,token,namespace):
    if len(token)<40 or not HEX.fullmatch(namespace):raise ReceiptError('CLEANUP_SERVICE_CONFIGURATION')
    store.require_namespace(namespace)

    @app.post('/v1/internal/cleanup/{scope}/{operation}',include_in_schema=False)
    async def receipt(scope:str,operation:str,request:Request):
        if not token_equal(request.headers.get('authorization',''),'Bearer '+token):
            raise HTTPException(403,'CLEANUP_INTERNAL_AUTH_REQUIRED')
        if not token_equal(scope,namespace) or operation not in ('reserve','settle','lookup'):
            raise HTTPException(403,'CLEANUP_INTERNAL_SCOPE_DENIED')
        data=await request.body()
        if len(data)>8192:raise HTTPException(413,'CLEANUP_INTERNAL_BODY_LIMIT')
        try:
            body=json.loads(data)
            if not isinstance(body,dict) or set(body)!=({'keys','state'} if operation=='settle' else {'keys'}):raise ValueError()
            valid_keys(namespace,body['keys'])
            if operation=='settle' and body['state'] not in (None,'accepted','uncertain'):raise ValueError()
        except (ValueError,TypeError,KeyError,ReceiptError):
            raise HTTPException(422,'CLEANUP_INTERNAL_PAYLOAD_INVALID') from None
        try:
            if operation=='reserve':result={'keys':await asyncio.to_thread(store.reserve,namespace,body['keys'])}
            elif operation=='lookup':result={'states':await asyncio.to_thread(store.lookup,namespace,body['keys'])}
            else:
                await asyncio.to_thread(store.settle,namespace,body['keys'],body['state']);result={'settled':True}
            return JSONResponse(result,headers={'Cache-Control':'no-store'})
        except Exception:
            # No retry here, especially after an ambiguous COMMIT/response.
            return JSONResponse({'detail':'CLEANUP_INTERNAL_UNAVAILABLE'},status_code=503,
                headers={'Retry-After':'1','Cache-Control':'no-store'})


def register_cleanup_receipt_routes(app,core):
    store=receipt_store_from_environment()
    if store is None:return
    backend=getattr(core.database.backend,'delegate',core.database.backend)
    if not callable(getattr(backend,'matches_target',None)) or not backend.matches_target(store.target):
        raise ReceiptError('CLEANUP_ACTIVE_CORE_TARGET_MISMATCH')
    register_cleanup_receipt_service(app,store,token=os.getenv('AMORA_CLEANUP_INTERNAL_TOKEN',''),
        namespace=os.getenv('AMORA_CLEANUP_NAMESPACE',''))
