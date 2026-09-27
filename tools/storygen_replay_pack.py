#!/usr/bin/env python3
"""Export a metrics-only ledger while preserving source scheduling order."""
import argparse
from pathlib import Path
import sqlite3


def write_excerpt(source, destination, jobs):
    if not jobs:
        raise ValueError('At least one job is required')
    source, destination = Path(source).resolve(), Path(destination)
    with destination.open('xb'):
        pass
    original = sqlite3.connect(source.as_uri()+'?mode=ro', uri=True)
    exported = sqlite3.connect(destination)
    try:
        marks = ','.join('?' for _ in jobs)
        found = original.execute('SELECT id FROM jobs WHERE id IN ('+marks+')', jobs).fetchall()
        if len(found) != len(set(jobs)):
            raise ValueError('Every requested job must exist')
        for table in ('jobs', 'asset_requests', 'asset_routes', 'events'):
            schema = original.execute('SELECT sql FROM sqlite_master WHERE type=? AND name=?',
                                      ('table', table)).fetchone()[0]
            exported.execute(schema)
            if table == 'asset_routes':
                query = ('SELECT r.rowid,r.* FROM asset_routes r JOIN asset_requests a '
                         'ON r.request_id=a.id WHERE a.job IN ('+marks+') ORDER BY r.rowid')
            else:
                column = 'id' if table == 'jobs' else 'job'
                query = 'SELECT rowid,* FROM '+table+' WHERE '+column+' IN ('+marks+') ORDER BY rowid'
            cursor = original.execute(query, jobs)
            columns = ['rowid'] + [item[0] for item in cursor.description[1:]]
            names = ','.join('"'+name.replace('"', '""')+'"' for name in columns)
            exported.executemany('INSERT INTO '+table+' ('+names+') VALUES ('+
                                 ','.join('?' for _ in columns)+')', cursor)
        exported.commit()
    except Exception:
        exported.close()
        destination.unlink()
        raise
    finally:
        original.close()
        exported.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ledger', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--job', action='append', required=True)
    args = parser.parse_args()
    write_excerpt(args.ledger, args.output, args.job)


if __name__ == '__main__':
    main()
