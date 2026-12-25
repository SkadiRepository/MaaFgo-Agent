"""Maintain independent projections of a verified roster. Never overwrite a snapshot."""
import argparse
import json
from pathlib import Path
from bond_optimizer import setup


def refresh(box, update):
    roster = {s['id']: s for s in box['servants']}
    if not update.get('observed_at') or not update.get('source'):
        raise ValueError('missing observed_at/source')
    if not update.get('changes'):
        raise ValueError('no changes')
    for i, fields in update['changes'].items():
        if not fields or set(fields)-{'room','traits','form','grand','cost'}:
            raise ValueError('unknown change')
        if ('form' in fields) != ('traits' in fields):
            raise ValueError('form and traits must be updated together')
        roster[i].update(fields)
        box.setdefault('observations', []).append(dict(id=i, source=update['source'],
            observed_at=update['observed_at'], fields=fields))
    return box


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('box', type=Path)
    ap.add_argument('--update', type=Path)
    ap.add_argument('--out', type=Path)
    a = ap.parse_args()
    try:
        box = json.loads(a.box.read_text('utf-8-sig'))
        for step in (0, 1):
            setup(box, dict(slots=[dict(base=1)], limit=1, runs=1, grand_extra=False))
            if step == 0 and a.update:
                if not a.out:
                    ap.error('supply --out for new snapshot')
                refresh(box, json.loads(a.update.read_text('utf-8-sig')))
        if a.out:
            with a.out.open('x', encoding='utf-8') as out:
                json.dump(box, out, ensure_ascii=False, indent=2)
        print('OK', len(box['servants']), 'servants,', len(box['ces']), 'CE candidates')
    except (KeyError, TypeError, ValueError, OSError) as exc:
        ap.error(str(exc))
