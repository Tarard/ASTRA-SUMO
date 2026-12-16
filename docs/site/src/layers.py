"""Aerial photos and half-transparent sumo-gui layers of the full-screen page, as WebP."""
from PIL import Image, ImageFilter
import numpy as np, json, os, shutil
R, O = '/var/tmp/site2/raw/', '/var/tmp/site2/page/img/'
for k in json.load(open('/var/tmp/site2/views.json')):
    Image.open(f'{R}{k}--aerial.jpg').convert('RGB').resize((2048, 1280), Image.LANCZOS).save(f'{O}{k}-aerial.webp', quality=36 if k in ('z0', 'z1', 'z2') else 46, method=6)
    n = np.asarray(Image.open(f'{R}{k}--astra--traffic.png').convert('RGB')).astype(int); r, g, b = n[..., 0], n[..., 1], n[..., 2]
    ground = (g > r + 40) & (g > b + 40)
    a = np.asarray(Image.fromarray(((~ground) * 255).astype('uint8')).filter(ImageFilter.GaussianBlur(0.8))).astype(float) * 0.8
    rgb = n.copy(); rgb[ground] = (0, 0, 0)
    Image.fromarray(np.dstack([rgb, a]).astype('uint8'), 'RGBA').save(f'{O}{k}-astra.webp', quality=62, alpha_quality=70, method=6)
shutil.copy('/var/tmp/site/page/img/logo.svg', O + 'logo.svg')
print(sum(os.path.getsize(O + f) for f in os.listdir(O)) // 1024, 'KB', len(os.listdir(O)))
