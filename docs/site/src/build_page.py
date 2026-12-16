"""Builds the still-picture page from the tables of the current page and the stills."""
import pathlib
old = pathlib.Path('/var/tmp/site/page/index.html').read_text(encoding='utf-8')
style = old[old.index('<style>') + 7:old.index('</style>')]
tables = old[old.index('<section class="text">'):old.index('</footer>') + 9]
chartjs = old[old.index('// the day at the counted sections'):old.index('const en=new Map();')]
CRED = ('Aerial photo: Freie und Hansestadt Hamburg, Landesbetrieb Geoinformation und Vermessung, dl-de/by-2-0 · Network © OpenStreetMap contributors', '航拍影像：Freie und Hansestadt Hamburg, Landesbetrieb Geoinformation und Vermessung, dl-de/by-2-0 · 路网 © OpenStreetMap contributors')
css = '''
.top{background:#0b0f0d;color:#fff;padding:120px 24px 40px;text-align:center}
.top img{width:92px;height:92px;filter:drop-shadow(0 14px 30px rgba(0,0,0,.5))}
.top h1{font-size:clamp(40px,7vw,104px);line-height:1.02;letter-spacing:-.03em;font-weight:680;margin:28px auto 18px;max-width:13em}
.top p{font-size:clamp(17px,2vw,23px);color:rgba(255,255,255,.8);max-width:32em;margin:0 auto 26px}
.top .eyebrow,.shot .eyebrow{color:#7fe3b4}
.shots{background:#0b0f0d;color:#fff;padding:20px 0 90px}
.shot{max-width:1680px;margin:0 auto;padding:44px clamp(0px,2.2vw,36px) 0}
.shot a{display:block}.shot img{display:block;width:100%;height:auto;aspect-ratio:16/10;border-radius:clamp(0px,1.6vw,26px);background:#111;box-shadow:0 30px 80px rgba(0,0,0,.55)}
.shot figcaption{display:grid;grid-template-columns:minmax(0,5fr) minmax(0,7fr);gap:10px 40px;align-items:start;padding:26px clamp(18px,2vw,8px) 0}
.shot .big{font-size:clamp(52px,8.4vw,128px);line-height:.95;letter-spacing:-.04em;font-weight:680;font-variant-numeric:tabular-nums;margin:8px 0 0}
.shot .unit{font-size:clamp(15px,1.4vw,19px);font-weight:600;color:#7fe3b4;margin:8px 0 0}
.shot h2{font-size:clamp(23px,2.5vw,36px);line-height:1.12;letter-spacing:-.02em;margin:6px 0 10px;font-weight:650}
.shot p{color:rgba(255,255,255,.8);font-size:clamp(15px,1.25vw,17.5px);margin:0;max-width:36em}
.shot small{grid-column:1/-1;color:rgba(255,255,255,.5);font-size:11.5px}
.trio{max-width:1680px;margin:0 auto;padding:64px clamp(0px,2.2vw,36px) 0;display:grid;grid-template-columns:repeat(3,1fr);gap:clamp(8px,1.4vw,22px)}
.trio figure{margin:0}.trio img{display:block;width:100%;height:auto;aspect-ratio:16/10;border-radius:clamp(0px,1.2vw,18px);background:#111}
.trio figcaption{padding:12px 6px 0;font-size:13.5px;color:rgba(255,255,255,.72)}.trio b{color:#fff}
.trio small{grid-column:1/-1;color:rgba(255,255,255,.5);font-size:11.5px;padding:0 6px}
nav.dark{background:rgba(10,14,12,.5);border-bottom-color:rgba(255,255,255,.1)}nav.dark b{color:#fff}nav.dark a,nav.dark button{color:rgba(255,255,255,.78)}
.fade{height:120px;background:linear-gradient(#0b0f0d,var(--bg))}
@media (max-width:820px){.shot figcaption{grid-template-columns:1fr}.trio{grid-template-columns:1fr}.top{padding-top:96px}}
'''
def shot(img, eb, ebz, big, unit, unitz, h, hz, p, pz, alt):
    return (f'<figure class="shot"><a href="img/{img}.webp"><img src="img/{img}-1600.webp" srcset="img/{img}-1600.webp 1600w, img/{img}.webp 2560w" sizes="(max-width:1680px) 100vw, 1680px" loading="lazy" alt="{alt}"></a>'
            f'<figcaption><div><div class="eyebrow" data-zh="{ebz}">{eb}</div><div class="big">{big}</div><div class="unit" data-zh="{unitz}">{unit}</div></div>'
            f'<div><h2 data-zh="{hz}">{h}</h2><p data-zh="{pz}">{p}</p></div><small data-zh="{CRED[1]}">{CRED[0]}</small></figcaption></figure>')
shots = [
 shot('city', 'Central Hamburg', '汉堡市中心', '4.4 km', 'across, from the air', '横向宽度，从空中看', 'One city, one network', '一座城市，一张路网',
      'The white lines are the network ASTRA built from OpenStreetMap, as sumo-gui draws it, laid over the city\'s aerial photo: 5,525 edges for cars and 281 signal controllers, built in about 8 to 9 minutes.',
      '白色线条是 ASTRA 从 OpenStreetMap 构建的路网，按 sumo-gui 画出的样子，叠在汉堡市的航拍影像上：5,525 条小汽车路段、281 个信号控制器，约 8 到 9 分钟建成。',
      'The network ASTRA built of central Hamburg, drawn in white over the darkened aerial photo'),
 shot('district', 'Closer', '拉近', '1.5 km', 'across', '横向宽度', 'Streets become edges with lanes', '街道变成带车道的路段',
      'Photo and screenshot share one projection and one extent, so they line up without warping. The build joins the nodes of one real intersection into one junction where it can.',
      '航拍和截图使用同一个投影和范围，所以不需要任何变形就能对齐。构建时会把属于同一个真实路口的节点尽量合并成一个节点。',
      'A district of central Hamburg with ASTRA\'s network in white over the aerial photo'),
 shot('streets', 'Traffic', '车流', '154,132', 'vehicles driven in the simulated day', '辆车在仿真的这一天里行驶', 'The yellow marks are vehicles', '黄色的是车',
      'One instant of that day, 08:30, one seed, 910 metres across. From here on the colours are sumo-gui\'s own: black asphalt, yellow vehicles.',
      '这一天里的一个时刻：08:30，一个随机种子，横向 910 米。从这里开始是 sumo-gui 的原始配色：黑色路面、黄色车辆。',
      'Streets of central Hamburg with the sumo-gui view of ASTRA\'s network and its vehicles over the aerial photo'),
 shot('junction-1', 'One junction group, 320 m across', '一组路口，横向 320 米', '96.7 %', 'of the counted vehicles came onto their section', '的计数车辆驶上了它的断面', 'Counted flow, on the counted roads', '实测流量，放在被计数的道路上',
      'The orange boxes are calibrators: they hold the flow of the city\'s counting stations on the counted roads (27 stations bound to lanes, 22 of them with counts on 1 December 2026). The stations are enforced, so this share is no validation.',
      '橙色方块是校准器：它们把城市计数站的流量保持在被计数的道路上（27 个站绑定到车道，其中 22 个在 2026 年 12 月 1 日有计数）。计数站是强制的输入，所以这个比例不是验证。',
      'One junction group with lanes, vehicles and calibrators of the sumo-gui view over the aerial photo'),
]
trio = '<div class="trio">' + ''.join(f'<figure><a href="img/junction-{n}.webp"><img src="img/junction-{n}-1600.webp" loading="lazy" alt="Another junction of the same run over the aerial photo"></a><figcaption><b data-zh="路口 {n} / 4">Junction {n} of 4</b> · <span data-zh="横向 340 米，同一次运行的 08:30">340 m across, the same run at 08:30</span></figcaption></figure>' for n in (2, 3, 4)) + f'<small data-zh="这些图没有修饰。看起来不自然的地方，比如路口 3 里错开的进口道和中央分隔带上的楔形路口面，正是对照航拍复核路口时要找的。">The pictures are not retouched. A place that looks unnatural, such as the stepped approach and the wedge across the median in junction 3, is what the review of junctions over the aerial photo is for.</small><small data-zh="{CRED[1]}">{CRED[0]}</small></div>'
top = f'''<nav id="nav" class="dark"><img src="img/logo.svg" alt=""><b>ASTRA</b><span></span>
<a href="https://github.com/Tarard/ASTRA-SUMO" data-zh="GitHub 仓库">GitHub</a><button id="lang">中文</button></nav>
<header class="top"><img src="img/logo.svg" alt="ASTRA">
<h1 data-zh="从汉堡的地图，到一个路口">From the map of Hamburg to one junction</h1>
<p data-zh="ASTRA 将真实交通数据和自然语言任务转换为 SUMO 仿真。">ASTRA turns real-world traffic data and natural-language tasks into SUMO simulations.</p>
<div class="eyebrow" data-zh="构建 · 校准 · 仿真">Build · Calibrate · Simulate</div></header>
<div class="shots">
{chr(10).join(shots)}
{trio}
</div>
<div class="fade"></div>
'''
foot = tables.replace('Screenshots are sumo-gui\'s "real world" scheme; the green ground is removed, everything else keeps its colours and is made half transparent.', 'Screenshots are sumo-gui\'s "real world" scheme; the green ground is removed and the rest is made half transparent. In the two pictures at city scale the photo is darkened and the screenshot is shown inverted, so its black roads read as white; the others have sumo-gui\'s own colours.').replace('截图来自 sumo-gui 的 “real world” 配色；绿色地面被去掉，其余保持原色并设为半透明。', '截图来自 sumo-gui 的 “real world” 配色；绿色地面被去掉，其余设为半透明。城市尺度的两张图里，航拍被压暗、截图以反色显示，所以黑色道路呈白色；其余几张是 sumo-gui 的原始配色。')
assert 'shown inverted' in foot
js = '''<script>
let zh=false;
const nav=document.getElementById('nav'), dark=document.querySelector('.shots');
const onScroll=()=>nav.classList.toggle('dark',dark.getBoundingClientRect().bottom>60);addEventListener('scroll',onScroll,{passive:true});onScroll();
'''
tail = '''const en=new Map();
document.getElementById('lang').onclick=function(){zh=!zh;document.documentElement.lang=zh?'zh-CN':'en';this.textContent=zh?'English':'中文';
  document.querySelectorAll('[data-zh]').forEach(e=>{if(!en.has(e))en.set(e,e.innerHTML);e.innerHTML=zh?e.dataset.zh:en.get(e)})};
</script>
</body>
</html>
'''
head = old[:old.index('<style>') + 7] + style + css + '</style>\n</head>\n<body>\n'
pathlib.Path('/var/tmp/site3/page/index.html').write_text(head + top + '\n' + foot + '\n\n' + js + chartjs + tail, encoding='utf-8'); print('ok')
