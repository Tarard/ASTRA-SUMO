"""The showcase of station hh_0296911: stills of the approach on each rung, the station's day and the numbers, as an HTML section."""
import json, csv, os, math
from PIL import Image, ImageFilter
import numpy as np
S = '/var/tmp/showcase-0296911/'; R = '/var/tmp/site4/raw/'; O = '/var/tmp/site3/page/img/'
RUNGS = [('1-osm-only', 'r1'), ('2a-aerial-edits', 'r2a'), ('2b-city-lane-connections', 'r2b'), ('3-city-connections-plus-diagnosed-connection', 'r3')]
def still(view, name, out):
    a = Image.open(f'{R}{view}--aerial.jpg').convert('RGB')
    n = np.asarray(Image.open(f'{R}{view}--{name}--traffic.png').convert('RGB')).astype(int); r, g, b = n[..., 0], n[..., 1], n[..., 2]
    ground = (g > r + 40) & (g > b + 40)
    alpha = Image.fromarray(((~ground) * 255).astype('uint8')).filter(ImageFilter.GaussianBlur(0.8)).point(lambda v: int(v * 0.8))
    a.paste(Image.fromarray(n.astype('uint8')), (0, 0), alpha)
    a.save(O + out + '.webp', quality=72, method=6); a.resize((1600, 1000), Image.LANCZOS).save(O + out + '-1600.webp', quality=70, method=6)
data = []
for (k, name) in RUNGS:
    if os.path.exists(f'{R}a--{name}--traffic.png'): still('a', name, f'approach-{name}')
    d = json.load(open(S + k + '/rung.json')); rows = list(csv.DictReader(open(S + k + '/station-curve.csv'))); assert len(rows) == 96
    f = lambda c: [round(float(r[c])) for r in rows]
    # GEH on flows scaled to vehicles per hour, as astra_sumo.core.twin_metrics does; share of the 96 intervals below 5, mean of the seeds
    geh = lambda o, m: 0.0 if o + m == 0 else math.sqrt(2 * (o - m) ** 2 / (o + m))
    g5 = sum(100 * sum(geh(float(r['counted']) * 4, float(r[f'simulated_seed{q}']) * 4) < 5 for r in rows) / 96 for q in range(1, 6)) / 5
    # agreement of the simulated loop with the city's count, interval by interval: 1 - sum|counted - simulated| / sum counted, per seed
    tot = sum(float(r['counted']) for r in rows)
    ag = [100 * (1 - sum(abs(float(r['counted']) - float(r[f'simulated_seed{q}'])) for r in rows) / tot) for q in range(1, 6)]
    rd = [100 * sum(float(r[f'simulated_seed{q}']) for r in rows) / tot for q in range(1, 6)]
    data.append(dict(agree=round(sum(ag) / 5, 1), agree_lo=round(min(ag), 1), agree_hi=round(max(ag), 1), read=round(sum(rd) / 5, 1), geh5=round(g5, 1), mean=round(sum(float(r['counted']) for r in rows) / 96), name=name, share=round(d['station_passed_share_mean'] * 100, 1), lo=round(d['station_passed_share_min'] * 100, 1), hi=round(d['station_passed_share_max'] * 100, 1),
                     mae=d['station_MAE_per_15min'], all=round(d['all_39_stations_passed_share_mean'] * 100, 1), counted=d['station_counted_vehicles'],
                     o=f('counted'), m=f('simulated_mean'), a=f('simulated_min'), b=f('simulated_max')))
json.dump(data, open('/var/tmp/site4/showcase.json', 'w'), separators=(',', ':'))
for x in data: print(x['name'], x['share'], x['lo'], x['hi'], x['mae'], x['all'], x['counted'])

# NetEdit pictures of each rung (made by the research session; unretouched screenshots of netedit 1.27.1, crop and scale only):
# connection mode with the middle lane of the approach clicked, and inspect mode with "show connections" on
for (k, name) in RUNGS:
    for src, out in [('connection-lane1-map.png', 'ne-conn'), ('inspect-map.png', 'ne-inspect')]:
        im = Image.open(f'/var/tmp/netedit-shots/out/{k}/{src}').convert('RGB')
        im.save(O + f'{out}-{name}.webp', quality=82, method=6); im.resize((1212, 890), Image.LANCZOS).save(O + f'{out}-{name}-1200.webp', quality=80, method=6)
