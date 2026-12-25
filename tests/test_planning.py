import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from itertools import permutations, combinations
from random import Random

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
import bond_optimizer as opt
import box_manager
import task_manager
import maafgo_client as client
import event_watcher as watch


def example(name):
    return json.loads((ROOT/'examples'/(name+'.json')).read_text('utf-8-sig'))


class Planning(unittest.TestCase):
    def setUp(self):
        self.b, self.p = example('box'), example('plan')

    def test_cap(self):
        r = opt.plan(self.b,self.p)
        self.assertEqual(r['projected'],12700)
        self.assertEqual(r['schedule'][0]['capped'],['B'])
        self.assertEqual(r['schedule'][0]['party'][0]['effective'],0)
        self.assertEqual(r['schedule'][1]['start'],3)
        self.assertEqual(self.b['servants'][1]['room'],2500)

    def test_no_grand(self):
        self.p['grand_extra'] = False
        self.assertEqual(opt.solve(self.b,self.p)['effective'],2500)
        self.p['limit']=1
        self.assertEqual(opt.plan(self.b,self.p)['unplanned'],5)

    def test_updates(self):
        box_manager.refresh(self.b,example('observed'))
        self.assertEqual(opt.solve(self.b,self.p)['effective'],2500)
        self.b['servants'].append(self.b['servants'][0])
        with self.assertRaises(ValueError):
            opt.solve(self.b,self.p)

    def test_conditions(self):
        self.assertEqual(opt.gain(dict(pct=2.5,when=[['x','y'],['z']]),{'z'}),250)
        self.assertEqual(opt.gain(dict(pct=2.5,when=[['x','y'],['z']]),{'x'}),0)

    def test_gate(self):
        t, f = example('task'), example('live')
        self.assertEqual(task_manager.decide(t,f)['remaining'],17)
        self.assertEqual(task_manager.decide(t,f)['action'],'review_resume')
        for k,v in dict(manual_stop=True,running=True,handled=True,stage='different',
                        task_id='other',instance='other',success=25,retries=1,
                        used={'gold_apple':3},open=False,cause='unknown').items():
            self.assertNotEqual(task_manager.decide(t,dict(f,**{k:v}))['action'],'review_resume')
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(task_manager.claim(t,Path(d)))
            self.assertFalse(task_manager.claim(t,Path(d)))

    def test_against_exhaustive(self):
        rng = Random(543)
        for _ in range(24):
            own = [dict(id=str(j), cost=rng.choice([4,7]), grand=rng.choice([True,False]),
                        traits=[str(j%2)], weight=rng.randint(1,2), room=rng.randint(300,3000))
                   for j in range(7)]
            ces = [dict(id=str(j),cost=rng.randint(1,5),pct=5+j*5,when=[[str(j%2)]]) for j in range(3)]
            bases = [1011,802,802]
            p = dict(limit=rng.randint(13,27),slots=[dict(base=v) for v in bases],
                     runs=4,grand_extra=True)
            p['slots'][0]['open']=False
            best = None
            for party in permutations(own,3):
                g = sum(s['grand'] for s in party)
                for size in range(min(2+g,3)+1):
                    for picked in combinations(ces,size):
                        cost = sum(s['cost'] for s in party)+sum(sorted(
                            (c['cost'] for c in picked),reverse=True)[g:])
                        if cost > p['limit']:
                            continue
                        points = [min(s['room'],base*(100+sum(c['pct'] for c in picked
                              if c['when'][0]==s['traits']))//100) for base,s in zip(bases,party)]
                        score = (sum(v*s['weight'] for v,s in zip(points,party)),sum(points))
                        best = max(best or score, score)
            ans = opt.solve(dict(servants=own,ces=ces),p)
            self.assertEqual(best, (ans['weighted'],ans['effective']) if ans else None)

    def test_stale(self):
        s=client.summarize_instance_state({'instances':{'a':{'status':'running','task_id':'9'}}},'a')
        with patch.object(watch,'_monotonic', side_effect=[0,0,0,0,12,12]), patch.object(
            watch,'_sleep'), patch.object(watch,'_fetch_snapshot',return_value=(None,None,s,[])), patch.object(
                client,'_emit') as emit:
            watch.main(['--instance','a','--port','1234','--task-id','9','--event-on','state','--stale','10'])
            self.assertEqual(emit.call_args.args[0]['event'],'stale')

    def test_mxu(self):
        s=client.summarize_instance_state({'instances':{'a':{'is_running':True,
            'task_run_state':{'overall_status':'Running','mappings':{'45':{}}}}}},'a')
        self.assertEqual(watch.classify_state(s,'45'),'active')
        self.assertEqual(watch.classify_state(s,'44'),'changed')
        self.assertTrue(client.state_blocks_start(s))
        self.assertTrue(client.state_blocks_stop(s,'44'))
