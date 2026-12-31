"""Explicit Core-side receipt operations. No production action on import/startup."""
import argparse
import json
import sys

from amora.storage.cleanup_receipts import receipt_store_from_environment,ReceiptError
from amora.storage.cleanup_receipt_transfer import import_sqlite,export_snapshot,rollback_sqlite


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('operation',choices=['migrate','check','import','export','rollback-sqlite'])
    p.add_argument('--namespace')
    p.add_argument('--file',help='snapshot or NEW export destination; never a production DB path')
    p.add_argument('--output',help='NEW SQLite rollback path')
    p.add_argument('--confirmation',default='')
    args=p.parse_args()
    if args.operation!='migrate' and (not args.namespace or not args.file):
        p.error('this operation requires --namespace and --file')
    if args.operation=='rollback-sqlite' and not args.output:
        p.error('rollback requires --output with a NEW path')
    try:
        if args.operation=='rollback-sqlite':
            result=rollback_sqlite(args.file,args.output,args.namespace)
        else:
            store=receipt_store_from_environment()
            if store is None:raise ReceiptError('CLEANUP_PG_EXPLICIT_SELECTION_REQUIRED')
            if args.operation=='migrate':result={'created':store.migrate(args.confirmation)}
            elif args.operation=='export':result=export_snapshot(store,args.file,args.namespace)
            else:
                if args.operation=='import' and args.confirmation!='IMPORT_FINAL_FROZEN_DELETE_RECEIPTS_SNAPSHOT':
                    raise ReceiptError('CLEANUP_IMPORT_FREEZE_CONFIRMATION_REQUIRED')
                result=import_sqlite(store,args.file,args.namespace,dry_run=args.operation=='check')
        print(json.dumps(result)) # counts/status only; no rows, DSN, tokens or text
        return 0
    except Exception as exc:
        from amora.storage.postgres_runtime_connection import PostgresRuntimeError
        code=str(exc) if isinstance(exc,(ReceiptError,PostgresRuntimeError)) else 'CLEANUP_OPERATOR_FAILED'
        if not code.replace('_','').isalnum() or code.upper()!=code:code='CLEANUP_OPERATOR_FAILED'
        print(code,file=sys.stderr)
        return 2

if __name__=='__main__':raise SystemExit(main())
