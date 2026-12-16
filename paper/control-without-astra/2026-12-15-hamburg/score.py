import sys,csv,math,collections,subprocess,json,xml.etree.ElementTree as ET
import sumolib
r=sys.argv[1]; SUMO='/root/exp/control/venv/bin/sumo'
counts={}
for x in csv.DictReader(open('/root/exp/control/data/counts.csv')): counts[(x['detector_id'],int(float(x['begin'])))]=int(x['count'])
det={x['detector_id']:x for x in csv.DictReader(open('/root/exp/control/data/detectors.csv'))}
net=sumolib.net.readNet(f'{r}/final/hh.net.xml')
# placement check
bad=[];maxd=0
for l in ET.parse(f'{r}/final/detectors.add.xml').getroot().iter('inductionLoop'):
    did=l.get('id').split('__')[0]; lane=net.getLane(l.get('lane')); pos=float(l.get('pos'))
    if pos<0: pos+=lane.getLength()
    x,y=sumolib.geomhelper.positionAtShapeOffset(lane.getShape(),pos); sx,sy=net.convertLonLat2XY(float(det[did]['lon']),float(det[did]['lat']))
    d=math.hypot(x-sx,y-sy); maxd=max(maxd,d)
    if d>30: bad.append((l.get('id'),round(d)))
out={'run':r,'loops_max_dist_m':round(maxd,1),'loops_over_30m':bad,'seeds':[]}
for seed in (1,2,3):
    subprocess.run([SUMO,'-c','final/run.sumocfg','--seed',str(seed),'--collision.check-junctions','true','--time-to-teleport','300','--no-warnings','true'],cwd=r,capture_output=True)
    sim=collections.Counter()
    for iv in ET.parse(f'{r}/final/loops.xml').getroot():
        sim[(iv.get('id').split('__')[0],int(float(iv.get('begin'))))]+=int(iv.get('nVehContrib'))
    e=[];m=[]
    for k,c in counts.items(): e.append(c); m.append(sim.get(k,0))
    geh=[math.sqrt(2*(a-b)**2/(a+b)) if a+b else 0 for a,b in zip(e,m)]
    s=ET.parse(f'{r}/final/stats.xml').getroot(); t=s.find('vehicleTripStatistics')
    out['seeds'].append({'seed':seed,'MAE':round(sum(abs(a-b) for a,b in zip(e,m))/len(e),2),'GEH_lt5':round(100*sum(g<5 for g in geh)/len(geh),1),'obs':sum(e),'sim':sum(m),
      'teleports':int(s.find('teleports').get('total')),'collisions':int(s.find('safety').get('collisions')),'sim_end':float(s.find('performance').get('end')) if s.find('performance').get('end') else None,
      'vehicles_inserted':int(s.find('vehicles').get('inserted')),'waiting_at_end':int(s.find('vehicles').get('waiting')),'route_len_m':float(t.get('routeLength')),'trip_s':float(t.get('duration'))})
# edges that carry traffic
used=set()
for el in ET.parse(f'{r}/final/routes.rou.xml').getroot().iter():
    if el.get('edges'): used|=set(el.get('edges').split())
car=[e for e in net.getEdges() if e.allows('passenger')]
out['edges_with_traffic']=len(used); out['car_edges']=len(car); out['tls']=len(net.getTrafficLights())
print(json.dumps(out,indent=1)); json.dump(out,open(f'score-{r}.json','w'),indent=1)
