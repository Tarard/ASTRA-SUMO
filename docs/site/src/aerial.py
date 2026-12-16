import json, os, pyproj, urllib.request
T = pyproj.Transformer.from_crs(4326, 25832, always_xy=True)
W, H = 2560, 1600
for view, (lon, lat, width) in json.load(open(os.environ.get('VIEWS','/var/tmp/site2/views.json'))).items():
    x, y = T.transform(lon, lat); h = width * H / W
    u = ('https://geodienste.hamburg.de/wms_dop_zeitreihe_unbelaubt?SERVICE=WMS&VERSION=1.3.0&REQUEST=GetMap&LAYERS=dop_zeitreihe_unbelaubt'
         f'&STYLES=&CRS=EPSG:25832&BBOX={x-width/2:.1f},{y-h/2:.1f},{x+width/2:.1f},{y+h/2:.1f}&WIDTH={W}&HEIGHT={H}&FORMAT=image/jpeg')
    d = urllib.request.urlopen(urllib.request.Request(u, headers={'User-Agent': 'curl/8'}), timeout=90).read()
    open(f'/var/tmp/site2/raw/{view}--aerial.jpg', 'wb').write(d); print(view, len(d))
