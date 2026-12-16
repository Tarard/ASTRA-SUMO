"""Still pictures of the page: the sumo-gui screenshot of ASTRA's network half transparent over the aerial photo."""
from PIL import Image, ImageFilter, ImageEnhance, ImageOps
import numpy as np, os, shutil
R, O = '/var/tmp/site2/raw/', '/var/tmp/site3/page/img/'
def still(view, out, far):
    a = Image.open(f'{R}{view}--aerial.jpg').convert('RGB')
    n = np.asarray(Image.open(f'{R}{view}--astra--traffic.png').convert('RGB')).astype(int); r, g, b = n[..., 0], n[..., 1], n[..., 2]
    ground = (g > r + 40) & (g > b + 40)
    alpha = Image.fromarray(((~ground) * 255).astype('uint8')).filter(ImageFilter.GaussianBlur(0.8))
    rgb = Image.fromarray(n.astype('uint8'))
    if far:      # city scale: the photo darkened, the screenshot inverted so that its black roads read as white
        a = ImageEnhance.Brightness(ImageEnhance.Color(a).enhance(0.55)).enhance(0.62); rgb = ImageOps.invert(rgb); k = 0.86
    else: k = 0.8
    alpha = alpha.point(lambda v: int(v * k))
    a.paste(rgb, (0, 0), alpha)
    a.save(O + out + '.webp', quality=72, method=6)
    a.resize((1600, 1000), Image.LANCZOS).save(O + out + '-1600.webp', quality=70, method=6)
for view, out, far in [('z0', 'city', True), ('z2', 'district', True), ('z3', 'streets', False), ('z5', 'junction-1', False), ('j1', 'junction-2', False), ('j2', 'junction-3', False), ('j5', 'junction-4', False)]:
    still(view, out, far)
shutil.copy('/var/tmp/site/page/img/logo.svg', O + 'logo.svg')
for f in sorted(os.listdir(O)): print(os.path.getsize(O + f) // 1024, f)
