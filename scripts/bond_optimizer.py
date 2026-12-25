"""Enumerate CE subsets + dynamic programming over own party slots. No game connection."""
import argparse
import itertools
import json
import math
from pathlib import Path


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def integer(x, low=0):
    return type(x) is int and x >= low


def bp(x):
    require(type(x) in (int, float) and math.isfinite(x) and 0 <= x <= 10000
            and abs(round(x*100)-x*100) < 1e-7, 'pct: nonnegative %, max 2 decimals')
    return round(x*100)


def index(items):
    require(isinstance(items, list), 'expected list')
    out = {}
    for v in items:
        i = v['id']
        require(type(i) is str and i and i not in out, 'missing/duplicate id: '+str(i))
        require(integer(v['cost']), 'cost')
        out[i] = v
    return out


def check_effect(c):
    bp(c['pct'])
    w = c.get('when', [])
    require(isinstance(w, list) and all(isinstance(g, list) and g
            and all(isinstance(t, str) and t for t in g) for g in w), 'when: OR of AND groups')


def gain(c, traits):
    groups = c.get('when', [])
    return bp(c['pct']) if not groups or any(traits.issuperset(g) for g in groups) else 0


def setup(box, p):
    require(isinstance(p, dict) and not set(p)-{'slots','limit','runs','grand_extra','external','must_ce','exclude'}, 'unknown plan field')
    for field in ('must_ce', 'exclude'):
        items = p.get(field, [])
        require(isinstance(items,list) and all(type(i) is str for i in items)
                and len(items)==len(set(items)), 'invalid '+field)
    members, cards = index(box['servants']), index(box['ces'])
    slots = p['slots']
    require(isinstance(slots, list) and 1 <= len(slots) <= 5, 'model 1-5 own slots only')
    require(integer(p['limit']) and integer(p['runs'], 1), 'limit/runs')
    require(type(p['grand_extra']) is bool, 'grand_extra')
    fixed = [s['fixed'] for s in slots if 'fixed' in s]
    banned = set(p.get('exclude', []))
    require(set(fixed + list(banned)) <= members.keys() and not banned.intersection(fixed)
            and len(fixed) == len(set(fixed)), 'unknown, duplicate or excluded fixed ID')
    require(set(p.get('must_ce', [])) <= cards.keys(), 'missing must_ce')
    require(len(cards) <= 16, 'shortlist at most 16 distinct CE IDs')
    for slot in slots:
        require(not set(slot)-{'fixed','base','open'}, 'unknown slot field')
        require(integer(slot['base'], 1), 'base')
        require(type(slot.get('open', True)) is bool, 'open')
    for s in members.values():
        require(not set(s)-{'id','cost','room','name','form','traits','weight','grand'}, 'unknown member field')
        require(integer(s['room']) and type(s.get('grand', False)) is bool, 'room/grand')
        require(type(s['traits']) is list and all(type(t) is str for t in s['traits']), 'traits')
        require(integer(s.get('weight', 1), 1), 'weight')
    external = p.get('external', [])
    for c in list(cards.values()) + external:
        require(not set(c)-{'name','id','cost','when','pct'}, 'unknown CE field')
        check_effect(c)
    return members, cards, slots, banned, external


def solve(box, p):
    members, cards, slots, banned, external = setup(box, p)
    n = len(slots)
    fixed = {s['fixed']: j for j, s in enumerate(slots) if 'fixed' in s}
    opened = sum(s.get('open', True) for s in slots)
    available = [i for i, s in members.items() if i not in banned and (s['room'] or i in fixed)]
    effects = {i: {k: gain(c, set(members[i]['traits'])) for k, c in cards.items()} for i in available}
    ext = {i: sum(gain(c, set(members[i]['traits'])) for c in external) for i in available}
    positions = {i: ([fixed[i]] if i in fixed else
                     [j for j, slot in enumerate(slots) if 'fixed' not in slot]) for i in available}
    # Interchangeable fee profiles: at most k members of a profile can be used
    # across k open positions. For each distinct base, keep its k best.
    groups = {}
    for i in available:
        if i not in fixed:
            s = members[i]
            groups.setdefault((s['cost'], p['grand_extra'] and s.get('grand',False)), []).append(i)
    flexible = n-len(fixed)
    bases = {slot['base'] for slot in slots if 'fixed' not in slot}
    required = set(p.get('must_ce', []))
    maximum_extras = min(n, sum(p['grand_extra'] and members[i].get('grand',False) for i in available))
    winner = None
    for count in range(len(required), min(len(cards), opened + (n if p['grand_extra'] else 0))+1):
        for chosen in itertools.combinations(cards, count):
            if not required.issubset(chosen):
                continue
            # Eligible extra slots waive the highest costs. Locked ordinary slots are not available.
            by_cost = sorted(chosen, key=lambda k: -cards[k]['cost'])
            if count > opened + maximum_extras:
                continue
            fee = [sum(cards[k]['cost'] for k in by_cost[g:]) for g in range(n+1)]
            if min(fee) > p['limit']:
                continue
            # state -> (weighted gain, effective gain, capped horizon gain, slot assignment)
            # keep additive tie-breakers only; room score capped per member.
            dp = {(0, 0, 0): (0, 0, 0, ('',)*n)}
            rates = {i:10000 + ext[i] + sum(effects[i][k] for k in chosen) for i in available}
            pool = set(fixed)
            for group in groups.values():
                for base in bases:
                    def rank(i):
                        s = members[i]
                        v = min(s['room'], base*rates[i]//10000)
                        return v*s.get('weight',1), v, min(s['room'], v*p['runs']), i
                    pool.update(sorted(group, key=rank, reverse=True)[:flexible])
            for i in sorted(pool):
                s = members[i]
                extra = int(p['grand_extra'] and s.get('grand', False))
                scores = {j: min(s['room'], slots[j]['base']*rates[i]//10000) for j in positions[i]}
                for (mask, cost, g), (w, total, life, ids) in list(dp.items()):
                    new_cost = cost+s['cost']
                    if new_cost > p['limit'] or mask == (1<<n)-1:
                        continue
                    for j, val in scores.items():
                        if mask & (1 << j):
                            continue
                        state = mask | (1 << j), new_cost, min(count, g+extra)
                        candidate = (w + val*s.get('weight', 1), total+val,
                                     life+min(s['room'], val*p['runs']), ids[:j]+(i,)+ids[j+1:])
                        if state not in dp or candidate > dp[state]:
                            dp[state] = candidate
            for (mask, cost, g), (w, total, life, ids) in dp.items():
                if mask != (1<<n)-1 or count > opened+g or cost+fee[g] > p['limit']:
                    continue
                key = (w, total, life, -cost-fee[g], -count)
                if winner is None or key > winner[0]:
                    winner = key, ids, by_cost, {i: rates[i] for i in ids}
    if winner is None:
        return None
    (w, total, _, negcost, _), ids, chosen, rates = winner
    assigned = [{'id': i, 'name': members[i].get('name', i), 'form': members[i].get('form'),
                 'bonus_pct': (rates[i]-10000)/100, 'raw': slots[j]['base']*rates[i]//10000,
                 'room': members[i]['room'], 'slot': j+1}
                for j, i in enumerate(ids)]
    free = [row for row in assigned if p['grand_extra'] and members[row['id']].get('grand', False)]
    paid = [row for row, slot in zip(assigned, slots) if slot.get('open', True)]
    for card in chosen:
        if free:
            free.pop(0)['extra_ce'] = card
        else:
            paid.pop(0)['ce'] = card
    for row in assigned:
        row['effective'] = min(row['raw'], row['room'])
        row['cap_in'] = (row['room']+row['raw']-1)//row['raw']
    return dict(cost=-negcost, effective=total, weighted=w, party=assigned,
                ces={k: cards[k].get('name', k) for k in chosen})

def plan(box, params, stages=10):
    import copy
    box, p = copy.deepcopy(box), dict(params)
    members, _, _, _, _ = setup(box, p)
    result = {'schedule': [], 'projected': 0, 'requested': p['runs']}
    for _ in range(stages):
        if p['runs'] == 0:
            break
        team = solve(box, p)
        if not team or not team['effective']:
            result['stop'] = 'no feasible team with positive gain'
            break
        count = min([p['runs']] + [r['cap_in'] for r in team['party'] if r['room']])
        team.update(start=result['requested']-p['runs']+1, runs=count, capped=[], gain=0)
        for r in team['party']:
            inc = min(count*r['raw'], r['room'])
            members[r['id']]['room'] -= inc
            team['gain'] += inc
            if r['room'] == inc and inc:
                team['capped'].append(r['id'])
        result['projected'] += team['gain']
        result['schedule'].append(team)
        p['runs'] -= count
    result['unplanned'] = p['runs']
    if p['runs'] and 'stop' not in result:
        result['stop'] = 'stage limit'
    return result


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('box', type=Path)
    ap.add_argument('plan', type=Path)
    ap.add_argument('--stages', type=int, default=10)
    a = ap.parse_args()
    if a.stages < 1:
        ap.error('stages must be positive')
    try:
        out = plan(*(json.loads(f.read_text('utf-8-sig')) for f in [a.box, a.plan]), a.stages)
        print(json.dumps(out, ensure_ascii=False, indent=2))
    except (KeyError, ValueError, TypeError, OSError) as e:
        ap.error(str(e))
