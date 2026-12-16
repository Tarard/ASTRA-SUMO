"""Turns the sumo-gui screenshots into half-transparent layers: the green ground becomes clear, the rest keeps its colours."""
from PIL import Image, ImageFilter
import numpy as np, glob, os
R, O = '/var/tmp/site/raw/', '/var/tmp/site/page/img/'
def layer(src, dst, alpha=0.78):
    n = np.asarray(Image.open(src).convert('RGB')).astype(int); r, g, b = n[..., 0], n[..., 1], n[..., 2]
    ground = (g > r + 40) & (g > b + 40)
    a = Image.fromarray(((~ground) * 255).astype('uint8')).filter(ImageFilter.GaussianBlur(0.7))
    a = np.asarray(a).astype(float) * alpha
    rgb = n.copy(); rgb[ground] = (0, 0, 0)
    im = Image.fromarray(np.dstack([rgb, a]).astype('uint8'), 'RGBA')
    im.quantize(96, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE).save(dst, optimize=True)
for i in range(5):
    Image.open(f'{R}z{i}--aerial.jpg').convert('RGB').save(f'{O}z{i}-aerial.jpg', quality=76, optimize=True, progressive=True)
    layer(f'{R}z{i}--astra--traffic.png', f'{O}z{i}-astra.png')
for k, tag in [('astra', 'empty'), ('human', 'empty'), ('plain', 'empty'), ('human', 'traffic')]:
    layer(f'{R}z4--{k}--{tag}.png', f'{O}z4-{k}-{tag}.png')
print(sum(os.path.getsize(f) for f in glob.glob(O + '*')) // 1024, 'KB')
for z in ['z0', 'z4']:
    a = Image.open(f'{O}{z}-aerial.jpg').convert('RGBA'); a.alpha_composite(Image.open(f'{O}{z}-astra.png').convert('RGBA')); a.convert('RGB').resize((1000, 625)).save(f'/var/tmp/site/check-{z}.jpg', quality=80)
a = Image.open(f'{O}z4-aerial.jpg').convert('RGBA'); a.alpha_composite(Image.open(f'{O}z4-plain-empty.png').convert('RGBA')); a.convert('RGB').resize((1000, 625)).save('/var/tmp/site/check-plain.jpg', quality=80)
