"""Builds the full-screen version of the page from the tables of the current one and the new scroll part."""
import json, pathlib, re, pyproj
old = pathlib.Path('/var/tmp/site/page/index.html').read_text(encoding='utf-8')
style = old[old.index('<style>') + 7:old.index('</style>')]
tables = old[old.index('<section class="text">'):old.index('</footer>') + 9]
chartjs = old[old.index('// the day at the counted sections'):old.index('const en=new Map();')]
T = pyproj.Transformer.from_crs(4326, 25832, always_xy=True)
views = json.load(open('/var/tmp/site2/views.json'))
V = [[round(v, 1) for v in T.transform(lon, lat)] + [w] for k, (lon, lat, w) in views.items() if k.startswith('z')]
J = [k for k in views if k.startswith('j')]
css = '''
.track{position:relative;background:#000}
.sticky{position:sticky;top:0;height:100vh;height:100svh;overflow:hidden;background:#000;display:block;padding:0;max-width:none}
.stage{position:absolute;left:50%;top:50%;width:max(100vw,160vh);max-width:none;aspect-ratio:16/10;transform:translate(-50%,-50%);border-radius:0;box-shadow:none;background:#000;overflow:visible}
.lvl,.jl{position:absolute;inset:0;transform-origin:50% 50%;will-change:transform,opacity;opacity:0}
.lvl img,.jl img{position:absolute;inset:0;width:100%;height:100%;display:block}
.shade{position:absolute;inset:0;pointer-events:none;background:linear-gradient(to top,rgba(0,0,0,.78) 0,rgba(0,0,0,.28) 34%,rgba(0,0,0,0) 58%),linear-gradient(to bottom,rgba(0,0,0,.5) 0,rgba(0,0,0,0) 20%)}
.title{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;color:#fff;padding:0 24px;pointer-events:none}
.title img{width:92px;height:92px;filter:drop-shadow(0 14px 30px rgba(0,0,0,.45))}
.title h1{font-size:clamp(40px,7.4vw,112px);line-height:1.02;letter-spacing:-.03em;font-weight:680;margin:28px 0 18px;max-width:13em;text-shadow:0 2px 40px rgba(0,0,0,.5)}
.title p{font-size:clamp(17px,2vw,24px);color:rgba(255,255,255,.82);max-width:32em;margin:0 0 30px}
.title .eyebrow,.cap .eyebrow{color:#7fe3b4}
.hint{font-size:13px;color:rgba(255,255,255,.7);margin-top:34px;animation:bob 2.2s ease-in-out infinite}
.cap{position:absolute;inset:auto auto clamp(70px,10vh,120px) clamp(18px,4.5vw,72px);max-width:min(600px,calc(100vw - 36px));color:#fff;opacity:0;transform:translateY(22px);transition:opacity .45s ease,transform .45s ease;pointer-events:none}
.cap.on{opacity:1;transform:none}
.cap .big{font-size:clamp(56px,10.5vw,160px);line-height:.95;letter-spacing:-.04em;font-weight:680;font-variant-numeric:tabular-nums;text-shadow:0 2px 40px rgba(0,0,0,.55);margin:10px 0 0}
.cap .unit{font-size:clamp(15px,1.5vw,20px);font-weight:600;color:#7fe3b4;letter-spacing:.02em;margin:6px 0 14px}
.cap h2{font-size:clamp(22px,2.5vw,36px);line-height:1.12;letter-spacing:-.02em;margin:0 0 10px;font-weight:650;color:#fff}
.cap p{color:rgba(255,255,255,.84);font-size:clamp(14.5px,1.25vw,17px);margin:0;max-width:34em;text-shadow:0 1px 14px rgba(0,0,0,.6)}
.badge{left:auto;right:16px;top:66px;bottom:auto;background:rgba(20,26,23,.55);color:#fff;border:1px solid rgba(255,255,255,.16)}
.credit{right:14px;bottom:14px;left:auto;max-width:calc(100vw - 28px);background:rgba(20,26,23,.55);color:rgba(255,255,255,.86);display:block!important}
.bar{position:absolute;left:0;top:52px;height:2px;background:#7fe3b4;width:0;border-radius:0;z-index:6}
nav.dark{background:rgba(10,14,12,.38);border-bottom-color:rgba(255,255,255,.1)}nav.dark b{color:#fff}nav.dark a,nav.dark button{color:rgba(255,255,255,.78)}
.fade{height:140px;background:linear-gradient(#000,var(--bg))}
@media (max-width:700px){.cap{bottom:64px}.credit{font-size:9px;white-space:normal;text-align:right;border-radius:10px}}
@media (prefers-reduced-motion:reduce){.cap,.hint{transition:none;animation:none}}
'''
cap = lambda eb, ebz, big, unit, unitz, h, hz, p, pz: (f'<div class="cap"><div class="eyebrow" data-zh="{ebz}">{eb}</div><div class="big" {big}></div><div class="unit" data-zh="{unitz}">{unit}</div>'
                                                      f'<h2 data-zh="{hz}">{h}</h2><p data-zh="{pz}">{p}</p></div>')
num = lambda v, dec=0, suf='': f'data-v="{v}" data-d="{dec}" data-s="{suf}"'
caps = [
 cap('Central Hamburg', '汉堡市中心', num(4.4, 1, ' km') + ' data-c="0"', 'across, from the air', '横向宽度，从空中看', 'One city, one network', '一座城市，一张路网',
     'The white lines are the network ASTRA built from OpenStreetMap, as sumo-gui draws it, laid over the city\'s aerial photo.', '白色线条是 ASTRA 从 OpenStreetMap 构建的路网，按 sumo-gui 画出的样子，叠在汉堡市的航拍影像上。'),
 cap('Build', '建网', num(5525), 'edges for cars, built in about 8 to 9 minutes', '条小汽车路段，约 8 到 9 分钟建成', 'Streets become edges with lanes', '街道变成带车道的路段',
     'Photo and screenshot share one projection and one extent, so they line up without warping.', '航拍和截图使用同一个投影和范围，所以不需要任何变形就能对齐。'),
 cap('Signals', '信号', num(281), 'signal controllers', '个信号控制器', 'Crossings become junctions', '路口变成节点',
     'The build joins the nodes of one real intersection into one junction where it can.', '构建时会把属于同一个真实路口的节点尽量合并成一个节点。'),
 cap('Detectors', '传感器', num(27), 'counting stations of the city, each bound to its lanes', '个城市计数站，全部绑定到车道', 'The counts come from the street', '计数来自真实街道',
     '22 of them counted on 1 December 2026: 296,445 vehicles in 2,112 intervals of 15 minutes.', '其中 22 个在 2026 年 12 月 1 日有计数：2,112 个 15 分钟区间，共 296,445 辆。'),
 cap('Traffic', '车流', num(154132), 'vehicles driven in the simulated day', '辆车在仿真的这一天里行驶', 'The yellow marks are vehicles', '黄色的是车',
     'One instant of that day: 08:30, one seed. The colours are sumo-gui\'s own from here on.', '这一天里的一个时刻：08:30，一个随机种子。从这里开始是 sumo-gui 的原始配色。'),
 cap('Junction 1 of 4', '路口 1 / 4', num(96.7, 1, ' %'), 'of the counted vehicles came onto their section', '的计数车辆驶上了它的断面', '320 metres across', '横向 320 米',
     'The orange boxes are calibrators: they hold the counted flow on the counted roads, so this share is no validation.', '橙色方块是校准器：它们把实测流量保持在被计数的道路上，所以这个比例不是验证。'),
] + [cap(f'Junction {n+2} of 4', f'路口 {n+2} / 4', num(340, 0, ' m') + ' data-c="0"', 'across, the same run at 08:30', '横向宽度，同一次运行的 08:30', 'Another junction', '另一个路口',
         f'{views[k][1]:.4f}° N, {views[k][0]:.4f}° E.', f'北纬 {views[k][1]:.4f}°，东经 {views[k][0]:.4f}°。') for n, k in enumerate(J)]
top = f'''<nav id="nav" class="dark"><img src="img/logo.svg" alt=""><b>ASTRA</b><span></span>
<a href="https://github.com/Tarard/ASTRA-SUMO" data-zh="GitHub 仓库">GitHub</a><button id="lang">中文</button></nav>

<div class="track" id="track">
<div class="sticky">
<div class="stage" id="stage"><div id="levels"></div><div id="more"></div></div>
<div class="shade"></div>
<div class="title" id="title"><img src="img/logo.svg" alt="ASTRA">
<h1 data-zh="从汉堡的地图，到一个路口">From the map of Hamburg to one junction</h1>
<p data-zh="ASTRA 将真实交通数据和自然语言任务转换为 SUMO 仿真。">ASTRA turns real-world traffic data and natural-language tasks into SUMO simulations.</p>
<div class="eyebrow" data-zh="构建 · 校准 · 仿真">Build · Calibrate · Simulate</div>
<div class="hint" data-zh="向下滚动 ↓">Scroll ↓</div></div>
{chr(10).join(caps)}
<div class="badge" id="badge"></div>
<div class="credit" data-zh="航拍影像：Freie und Hansestadt Hamburg, LGV, dl-de/by-2-0 · 路网 © OpenStreetMap contributors">Aerial photo: Freie und Hansestadt Hamburg, LGV, dl-de/by-2-0 · Network © OpenStreetMap contributors</div>
<div class="bar" id="bar"></div>
</div>
</div>
<div class="fade"></div>
'''
js = '''<script>
let zh=false;
const V=%s;                     // [x, y, width] in EPSG:25832, one per zoom level
const J=%s;                              // further junctions, shown after the zoom
const NZ=V.length, NJ=J.length, STILL=matchMedia('(prefers-reduced-motion: reduce)').matches;
const track=document.getElementById('track'), levels=document.getElementById('levels'), more=document.getElementById('more'), nav=document.getElementById('nav');
const caps=[...document.querySelectorAll('.cap')], bigs=caps.map(c=>c.querySelector('.big')), badge=document.getElementById('badge'), bar=document.getElementById('bar'), title=document.getElementById('title');
const STEPS=1+(NZ-1)+1+NJ;               // the opening, the zoom segments, a rest at the first junction, one step per further junction
track.style.height=(STEPS*95+100)+'vh';
const layer=(cls,name,parent)=>{const d=document.createElement('div');d.className=cls;d.dataset.n=name;d.innerHTML='<img alt=""><img alt="">';parent.appendChild(d);return d};
const L=V.map((v,i)=>layer('lvl','z'+i,levels)), JL=J.map(j=>layer('jl',j,more));
const load=d=>{if(d.dataset.on)return;d.dataset.on=1;d.children[0].src=SRC(d.dataset.n+'-aerial');d.children[1].src=SRC(d.dataset.n+'-astra')};
const SRC=n=>'img/'+n+'.webp';
const ease=t=>t*t*(3-2*t), clamp=(v,a,b)=>Math.min(b,Math.max(a,v)), lerp=(a,b,t)=>a+(b-a)*t;
const fmt=(v,d)=>v.toLocaleString('en-US',{minimumFractionDigits:d,maximumFractionDigits:d});
let last=-1;
function frame(){
  const r=track.getBoundingClientRect(), total=r.height-innerHeight;
  const p=clamp(-r.top/total,0,1)*STEPS;
  nav.classList.toggle('dark',r.bottom>60);
  bar.style.width=(p/STEPS*100)+'%%';
  let z=clamp(p-1,0,NZ-1); if(STILL)z=Math.round(z);
  const i=Math.min(Math.floor(z),NZ-2), f=ease(z-i);
  const w=V[i][2]*Math.pow(V[i+1][2]/V[i][2],f);    // camera width in metres
  const t=(Math.log(w)-Math.log(V[i][2]))/(Math.log(V[i+1][2])-Math.log(V[i][2]));
  const u=(w-V[i][2])/(V[i+1][2]-V[i][2]), cx=V[i][0]+(V[i+1][0]-V[i][0])*u, cy=V[i][1]+(V[i+1][1]-V[i][1])*u;
  const far=clamp((Math.log(w)-Math.log(800))/(Math.log(1250)-Math.log(800)),0,1);   // 1 at city scale, 0 at street scale
  const intro=STILL?1:clamp(p/.9,0,1);                // the opening: the photo comes up, then the network
  const bright=lerp(1,lerp(.3,.64,ease(intro)),far), net=ease(clamp((intro-.3)/.6,0,1));
  L.forEach((d,j)=>{
    if(j<=i+2)load(d);
    if(j!==i&&j!==i+1){d.style.opacity=0;return}
    const s=V[j][2]/w, tx=(V[j][0]-cx)/w*100, ty=-(V[j][1]-cy)/w*100*1.6;   // %% of the stage; the stage is 16:10
    d.style.transform=`translate(${tx}%%,${ty}%%) scale(${s})`;
    d.style.opacity=j===i?1:clamp((t-.35)/.5,0,1);
    d.children[0].style.filter=`brightness(${bright}) saturate(${lerp(1,.55,far)})`;
    d.children[1].style.filter=far>0?`invert(${far})`:'none';
    d.children[1].style.opacity=net*lerp(1,.86,far);
  });
  title.style.opacity=clamp(1-p/.45,0,1);
  const c=p-1-NZ;                                     // < 0 before the further junctions
  JL.forEach((d,k)=>{if(c>k-1.6)load(d);const a=clamp((c-k+.5)/.5,0,1);d.style.opacity=a;d.style.transform=STILL?'none':`scale(${1.16-.16*ease(clamp((c-k+.5)/1.4,0,1))})`});
  const jn=c<=-.25?-1:Math.min(NJ-1,Math.floor(c+.25));
  badge.textContent=jn>=0?'340 m':(w>=1000?(w/1000).toFixed(1)+' km':Math.round(w/10)*10+' m');
  badge.style.opacity=p<.5?0:1;
  const ci=p<.55?-1:jn>=0?NZ+jn:Math.min(NZ-1,Math.round(z));
  caps.forEach((e,k)=>e.classList.toggle('on',k===ci));
  if(ci!==last){last=ci;if(ci>=0)count(bigs[ci])}
}
// a number counts up once when its caption comes in, over 0.7 s; what stays on screen is always the exact value
function count(b){const v=+b.dataset.v, d=+b.dataset.d, s=b.dataset.s, t0=performance.now();
  if(STILL||b.dataset.c==='0'){b.textContent=fmt(v,d)+s;return}
  const step=now=>{if(bigs[last]!==b){b.textContent=fmt(v,d)+s;return}const k=clamp((now-t0)/700,0,1);b.textContent=fmt(k>=1?v:v*ease(k),d)+s;if(k<1)requestAnimationFrame(step)};
  requestAnimationFrame(step)}
bigs.forEach(b=>b.textContent=fmt(+b.dataset.v,+b.dataset.d)+b.dataset.s);
addEventListener('scroll',()=>requestAnimationFrame(frame),{passive:true});addEventListener('resize',frame);frame();
''' % (json.dumps(V), json.dumps(J))
tail = '''const en=new Map();
document.getElementById('lang').onclick=function(){zh=!zh;document.documentElement.lang=zh?'zh-CN':'en';this.textContent=zh?'English':'中文';
  document.querySelectorAll('[data-zh]').forEach(e=>{if(!en.has(e))en.set(e,e.innerHTML);e.innerHTML=zh?e.dataset.zh:en.get(e)})};
</script>
</body>
</html>
'''
foot = tables.replace("Screenshots are sumo-gui's \"real world\" scheme; the green ground is removed, everything else keeps its colours and is made half transparent.", "Screenshots are sumo-gui's \"real world\" scheme; the green ground is removed and the rest is made half transparent. At city scale the screenshot is shown inverted, so the black roads read as white over the darkened photo; at street scale it has its own colours.").replace('截图来自 sumo-gui 的 “real world” 配色；绿色地面被去掉，其余保持原色并设为半透明。', '截图来自 sumo-gui 的 “real world” 配色；绿色地面被去掉，其余设为半透明。在城市尺度上截图以反色显示，所以黑色道路在压暗的航拍图上呈白色；在街道尺度上是它的原始配色。')
assert 'shown inverted' in foot
head = old[:old.index('<style>') + 7] + style + css + '</style>\n</head>\n<body>\n'
pathlib.Path('/var/tmp/site2/page/index.html').write_text(head + top + '\n' + foot + '\n\n' + js + chartjs + tail, encoding='utf-8')
print('ok', len(caps))
