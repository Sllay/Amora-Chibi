"""Standalone synthetic PostgreSQL lab transfer; never a production migrator."""
import argparse
import json
import os
from pathlib import Path
from amora.continuity.persistence_lab import PersistenceLab, canonical
from amora.continuity.persistence_transfer import full_state, import_snapshots, restore_state, restore_sqlite


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation',choices=['initialize','check','import','export','restore-check','restore','return-sqlite'])
    parser.add_argument('--endpoint')
    parser.add_argument('--namespace',required=True)
    parser.add_argument('--journal')
    parser.add_argument('--receipts')
    parser.add_argument('--file')
    parser.add_argument('--table')
    args = parser.parse_args()
    if args.operation == 'return-sqlite':
        snapshot = json.loads(Path(args.file).read_text())
        if snapshot.get('receipt_namespace') != args.namespace:
            parser.error('receipt namespace mismatch')
        restore_sqlite(snapshot,args.journal,args.receipts,args.table)
        print('new private SQLite return files written')
        return
    store = PersistenceLab(args.endpoint or "")
    if args.operation == 'initialize':
        store.migrate()
        print('initialized synthetic lab')
    elif args.operation in ('check','import'):
        print(json.dumps(import_snapshots(store,args.journal,args.receipts,args.namespace,check=args.operation=='check')))
    elif args.operation == 'export':
        data = canonical(full_state(store,args.namespace)).encode()
        fd = os.open(args.file,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
        with os.fdopen(fd,'wb') as f:
            f.write(data)
        print('private full-state export written')
    else:
        snapshot = json.loads(Path(args.file).read_text())
        print(restore_state(store,snapshot,args.namespace,check=args.operation=='restore-check'))

if __name__ == '__main__':
    main()
