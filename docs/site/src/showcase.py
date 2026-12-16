"""The showcase of station hh_0296911: stills of the approach on each rung, the station's day and the numbers, as an HTML section."""
import json, csv, os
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
    data.append(dict(name=name, share=round(d['station_passed_share_mean'] * 100, 1), lo=round(d['station_passed_share_min'] * 100, 1), hi=round(d['station_passed_share_max'] * 100, 1),
                     mae=d['station_MAE_per_15min'], all=round(d['all_39_stations_passed_share_mean'] * 100, 1), counted=d['station_counted_vehicles'],
                     o=f('counted'), m=f('simulated_mean'), a=f('simulated_min'), b=f('simulated_max')))
json.dump(data, open('/var/tmp/site4/showcase.json', 'w'), separators=(',', ':'))
for x in data: print(x['name'], x['share'], x['lo'], x['hi'], x['mae'], x['all'], x['counted'])

# the lane-to-lane connections of each rung, as `astra review junctions` draws them over the aerial photo
# (request: the junction of the approach, margin_m 12, width_px 2400; cropped to 16:10)
import glob
for (k, name) in RUNGS:
    g = glob.glob(f'/var/tmp/site5/rev/{name}/**/network.png', recursive=True)
    if g:
        im = Image.open(g[0]).convert('RGB').crop((0, 250, 1920, 1450))   # the approach and the inside of the junction
        im.resize((2560, 1600), Image.LANCZOS).save(O + f'links-{name}.webp', quality=74, method=6); im.resize((1600, 1000), Image.LANCZOS).save(O + f'links-{name}-1600.webp', quality=72, method=6)
