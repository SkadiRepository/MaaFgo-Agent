"""Offline recovery gate and progress report. No execution or notification side effects."""
import argparse
import hashlib
import json
from pathlib import Path


def natural(x):
    return type(x) is int and x >= 0


def decide(t, live):
    for key in ('instance','task_id','stage'):
        if not isinstance(t.get(key), str) or not t[key] or live.get(key) != t[key]:
            return {'action':'ignore', 'reason':'different or unknown '+key}
    for key in ('manual_stop','handled','running'):
        if live.get(key) is not False:
            return {'action':'hold', 'reason':key+' true or unknown'}
    if live.get('open') is not True:
        return {'action':'hold', 'reason':'stage closed or unknown'}
    for obj, key in ((t,'goal'), (live,'success'), (t,'retry_limit'), (live,'retries')):
        if not natural(obj.get(key)):
            raise ValueError('invalid '+key)
    if t['goal'] < 1:
        raise ValueError('invalid goal')
    remaining = max(0, t['goal'] - live['success'])
    report = dict(remaining=remaining, action='hold')
    for k in ('bond','seconds','remaining_stock','stock_per_hour'):
        if k in live and not natural(live[k]):
            raise ValueError(k)
    if live.get('seconds') and live['success']:
        report.update(seconds_per_run=round(live['seconds']/live['success'],2))
        if 'bond' in live:
            report['bond_per_hour'] = live['bond']*3600//live['seconds']
    if live.get('stock_per_hour') and 'remaining_stock' in live:
        report['eta_minutes_estimate'] = round(live['remaining_stock']*60/live['stock_per_hour'],1)
    if not remaining:
        return dict(report,reason='goal reached')
    if t.get('recover') is not True or live['retries'] >= t['retry_limit']:
        return dict(report,reason='no recovery permission or retries')
    cause = live.get('cause')
    if cause == 'inventory_full':
        if live.get('capacity_verified') is not True:
            return dict(report,reason='verify inventory capacity')
    elif cause not in ('network_restored','device_restored','rotation_verified'):
        return dict(report,reason='unverified resolution')
    if live.get('safe_page') is not True or live.get('budget_verified') is not True:
        return dict(report,reason='verify screen and budget')
    budget, used = t.get('budget'), live.get('used')
    if not isinstance(budget, dict) or not isinstance(used, dict) or set(used) != set(budget):
        return dict(report,reason='resource mismatch')
    if not all(natural(v) and natural(used[k]) and used[k] <= v for k,v in budget.items()):
        return dict(report,reason='invalid or exceeded budget')
    return dict(report, action='review_resume', remaining_budget={k:v-used[k] for k,v in budget.items()})


def claim(t, folder):
    # One recovery attempt per old task; keep claim on ambiguous submission.
    key = json.dumps([t['instance'],t['task_id']], ensure_ascii=True)
    folder.mkdir(exist_ok=True, parents=True)
    path = folder/(hashlib.sha256(key.encode()).hexdigest()+'.claim')
    try:
        with path.open('x', encoding='utf-8') as f:
            f.write(key)
        return True
    except FileExistsError:
        return False


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('task', type=Path)
    ap.add_argument('live', type=Path, help='independent verified live facts, not a watcher event')
    ap.add_argument('--claim-dir', type=Path, help='reserve one recovery locally; no POST')
    a = ap.parse_args()
    try:
        t, live = (json.loads(f.read_text('utf-8-sig')) for f in (a.task, a.live))
        report = decide(t,live)
        if a.claim_dir and report['action'] == 'review_resume':
            report['claimed'] = claim(t,a.claim_dir)
            if not report['claimed']:
                report.update(action='hold', reason='already claimed')
        print(json.dumps(report, ensure_ascii=False))
    except (KeyError, ValueError, AttributeError, TypeError, OSError) as exc:
        ap.error(str(exc))
