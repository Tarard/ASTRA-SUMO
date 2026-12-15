import json,sys,os
for n in sys.argv[1:]:
    p=f'/root/exp/repro/{n}/twin.manifest.json'
    if not os.path.exists(p): print(n,'NO MANIFEST'); continue
    d=json.load(open(p)); s=d['stages']; r=s['run']; c=r['calibrators']
    wall=int(open(f'/root/exp/repro/{n}.end').read())-int(open(f'/root/exp/repro/{n}.start').read())
    print('==',n,'exit',open(f'/root/exp/repro/{n}.exit').read().strip(),'wall_s',wall,'status',d['status'],d.get('reason'))
    print(' mapping',{k:v for k,v in s['mapping'].items() if not isinstance(v,(list,dict))})
    print(' counts',json.dumps(s.get('counts'))[:400])
    print(' signal_replan',s.get('signal_replan'))
    print(' supply',json.dumps(s.get('supply'))[:600])
    print(' run',{k:v for k,v in r.items() if not isinstance(v,(dict,list))})
    print(' completion',json.dumps(r.get('completion'))[:600])
    print(' calibrators',{k:v for k,v in c.items() if k!='edges'}, 'n_edges',len(c['edges']))
    low=sorted(c['edges'],key=lambda e:e['passed']/max(1,e['counted']))[:4]
    print(' lowest',[(e.get('edge_id') or e.get('edge'),e['counted'],e['passed'],round(e['passed']/max(1,e['counted']),3)) for e in low], 'under90',sum(1 for e in c['edges'] if e['passed']<0.9*e['counted']))
    for role,sc in s['comparison']['scorecards'].items():
        pi=sc.get('per_interval') or {}; ph=sc.get('per_hour') or {}
        print(' score',role,sc.get('scope'),'interval',{k:pi.get(k) for k in ['n','MAE','RMSE','WAPE','GEH_lt5_percent','bias']},'hour',{k:ph.get(k) for k in ['n','MAE','GEH_lt5_percent']})
    print(' warnings',[w[:260] for w in d['warnings']])
