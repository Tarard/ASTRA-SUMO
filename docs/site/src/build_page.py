"""Builds the still-picture page from the tables of the current page and the stills."""
import pathlib
old = pathlib.Path('/var/tmp/site/page/index.html').read_text(encoding='utf-8')
style = old[old.index('<style>') + 7:old.index('</style>')]
tables = old[old.index('<section class="text">'):old.index('</footer>') + 9]
chartjs = old[old.index('// the day at the counted sections'):old.index('const en=new Map();')]
CRED = ('Aerial photo: Freie und Hansestadt Hamburg, Landesbetrieb Geoinformation und Vermessung, dl-de/by-2-0 · Network © OpenStreetMap contributors', '航拍影像：Freie und Hansestadt Hamburg, Landesbetrieb Geoinformation und Vermessung, dl-de/by-2-0 · 路网 © OpenStreetMap contributors')
CASE_CSS = r'''
.case{max-width:1680px;margin:0 auto;padding:110px clamp(16px,2.6vw,44px) 30px}
.case>h2{font-size:clamp(34px,5.2vw,76px);line-height:1.04;letter-spacing:-.03em;font-weight:680;margin:14px 0 18px;max-width:14em}
.case>p{color:rgba(255,255,255,.8);font-size:clamp(16px,1.4vw,20px);max-width:46em;margin:0 0 12px}
.ladder{display:grid;grid-template-columns:repeat(4,1fr);gap:clamp(8px,1.2vw,18px);margin:40px 0 18px}
.ladder div{background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.1);border-radius:22px;padding:20px 22px;position:relative;overflow:hidden}
.ladder i{position:absolute;left:0;bottom:0;height:4px;background:#7fe3b4;border-radius:0 4px 0 0}
.ladder b{display:block;font-size:clamp(34px,5vw,76px);letter-spacing:-.035em;font-weight:680;line-height:1;font-variant-numeric:tabular-nums}
.ladder span{display:block;font-size:13.5px;color:rgba(255,255,255,.74);margin-top:10px}
.ladder em{display:block;font-style:normal;font-size:12px;color:#7fe3b4;font-weight:650;letter-spacing:.14em;text-transform:uppercase;margin-bottom:10px}
.seen{display:grid;grid-template-columns:minmax(0,5fr) minmax(0,7fr);gap:clamp(16px,3vw,48px);align-items:center;margin:54px 0 10px}
.seen img{width:100%;height:auto;border-radius:22px;display:block}
.seen h3{font-size:clamp(22px,2.4vw,34px);letter-spacing:-.02em;margin:0 0 12px}.seen p{color:rgba(255,255,255,.8);font-size:clamp(15px,1.25vw,17.5px);margin:0 0 10px;max-width:38em}
.rung{display:grid;grid-template-columns:minmax(0,8fr) minmax(0,5fr);gap:clamp(16px,2.4vw,40px);align-items:start;margin:64px 0 0}
.rung .pics{display:grid;gap:14px}.rung .ne{display:grid;grid-template-columns:1fr 1fr;gap:12px}.rung .ne img{aspect-ratio:2020/1484;background:#fff;box-shadow:none}.rung figure{margin:0}.rung figcaption{font-size:12.5px;color:rgba(255,255,255,.62);padding:8px 4px 0}.rung figcaption code{color:#7fe3b4}
.rung img{display:block;width:100%;height:auto;aspect-ratio:16/10;border-radius:clamp(10px,1.4vw,24px);background:#111;box-shadow:0 30px 80px rgba(0,0,0,.55)}
.rung .big{font-size:clamp(56px,7.4vw,116px);line-height:.95;letter-spacing:-.04em;font-weight:680;font-variant-numeric:tabular-nums;margin:8px 0 6px}
.rung .unit{font-size:15px;font-weight:600;color:#7fe3b4}
.rung h3{font-size:clamp(20px,2vw,28px);letter-spacing:-.02em;margin:18px 0 8px}
.rung p{color:rgba(255,255,255,.8);font-size:15.5px;margin:0 0 10px}
.rung dl{display:grid;grid-template-columns:auto 1fr;gap:4px 14px;font-size:13.5px;color:rgba(255,255,255,.7);margin:14px 0 0}.rung dt{color:rgba(255,255,255,.5)}.rung dd{margin:0}
.curve{position:relative;margin-top:18px;background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.1);border-radius:16px;padding:12px 14px 8px;--obs:#8fb0ff;--sim:#5fd39e}
.curve svg{display:block;width:100%;height:120px;overflow:visible}.curve .ax{display:flex;justify-content:space-between;font-size:10.5px;color:rgba(255,255,255,.5)}
.curve .lg{display:flex;gap:16px;font-size:11.5px;color:rgba(255,255,255,.7);margin-bottom:6px}.curve .lg i{display:inline-block;width:14px;height:3px;border-radius:2px;margin-right:6px;vertical-align:middle}
.curve .tip{transform:translate(-50%,-115%);background:#fff;color:#111}
.case small{display:block;color:rgba(255,255,255,.5);font-size:11.5px;margin-top:12px}
.case details.more{margin-top:14px;color:rgba(255,255,255,.6);font-size:13px;max-width:60em}.case details.more summary{cursor:pointer;color:#7fe3b4;font-weight:600}.case details.more p{font-size:13px;color:rgba(255,255,255,.62);margin:10px 0 0;max-width:60em}
.case .note{color:rgba(255,255,255,.66)!important;max-width:60em;margin-top:40px}
@media (max-width:900px){.ladder{grid-template-columns:1fr 1fr}.seen,.rung{grid-template-columns:1fr}}
'''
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

import json as _json
CASE = _json.load(open('/var/tmp/site4/showcase.json'))
RT = [
 ('OpenStreetMap only', '只用 OpenStreetMap', 'Before', '之前',
  'OpenStreetMap does not record where each lane leads, so the import had to guess. Of the three lanes of this approach it let one turn right only, one go straight on, and the middle one lead nowhere: click it in NetEdit and no lane lights up green. Measured at the stop line in the run: a lane lets a vehicle through about every 2.1 seconds and has green for 34 % of the peak hour, about 585 vehicles an hour, and the counted peak hour is 1,108. One lane carries about half of that, so the simulated loop reads about half of what the city counted; three lanes carry 1,755.',
  'OpenStreetMap 不记录每条车道通向哪里，所以导入时只能猜。这条进口道的三条车道里，一条只能右转，一条直行，中间那条没有任何去向：在 NetEdit 里点它，没有任何车道亮起绿色。在运行中于停车线处测得：一条车道大约每 2.1 秒放行一辆车，高峰小时里有 34 % 的时间是绿灯，约合每小时 585 辆，而计数的高峰小时是 1,108 辆。一条车道只能承载其中一半左右，所以仿真线圈的读数只有城市实测的一半左右；三条车道能承载 1,755 辆。',
  'OpenStreetMap and the city\'s station counts', 'OpenStreetMap 和城市的计数站计数'),
 None, None,
 ('ASTRA with the city\'s open data', 'ASTRA 用上城市的开放数据', 'After', '之后',
  'Hamburg publishes, as open data from its signal service, which lane at each stop line leads to which road. ASTRA reads that table and restates the connections: all three lanes now go straight on, as they do on the street, and the queue stands on three lanes instead of one: the simulated loop now follows the count through the day. One more connection, which the twin\'s diagnosis found by following a queue further downstream, is in this network as well.',
  '汉堡市把信号服务里“每条停车线车道通向哪条路”的数据作为开放数据公开。ASTRA 读入这张表并据此重写车道连接：三条车道现在全部直行，和街上的实际情况一致，排队从一条车道变成三条车道。这个路网里还包含孪生的诊断顺着排队在更下游找到的一处连接。',
  'OpenStreetMap, the station counts, and the city\'s lane table (dl-de/by-2-0)', 'OpenStreetMap、计数站计数，以及城市的车道表（dl-de/by-2-0）'),
]
def rung(i):
    c = CASE[i]; t, tz, eb, ebz, p, pz, du, duz = RT[i]
    return (f'<div class="rung"><div class="pics"><div class="ne"><figure><a href="img/ne-conn-{c["name"]}.webp"><img src="img/ne-conn-{c["name"]}-1200.webp" loading="lazy" alt="NetEdit connection mode with the middle lane of the approach selected, in the network of this tier"></a><figcaption data-zh="NetEdit 连接模式，点选进口道的中间车道：青色是被选中的车道，亮绿色是它连到的车道">NetEdit, connection mode, the middle lane of the approach clicked: cyan is the lane, bright green the lane it leads to</figcaption></figure>'
            f'<figure><a href="img/ne-inspect-{c["name"]}.webp"><img src="img/ne-inspect-{c["name"]}-1200.webp" loading="lazy" alt="NetEdit inspect mode with the connections of the junction shown, in the network of this tier"></a><figcaption data-zh="NetEdit 检查模式，显示连接：路口内的青色线是车道之间的连接">NetEdit, inspect mode with connections shown: the cyan lines inside the junction are the connections between lanes</figcaption></figure></div>'
            f'<figure><a href="img/approach-{c["name"]}.webp"><img src="img/approach-{c["name"]}-1600.webp" loading="lazy" alt="The approach of station 0296911 in the network of this tier, sumo-gui view with traffic over the aerial photo"></a><figcaption data-zh="同一个地方的 sumo-gui 视图，种子 1 的 08:30">The same place in sumo-gui, 08:30 of seed 1</figcaption></figure></div>'
            f'<div><div class="eyebrow" data-zh="{ebz}">{eb}</div><div class="big">{c["agree"]:.1f} %</div><div class="unit" data-zh="仿真传感器与真实计数的吻合度，逐个 15 分钟比较（五个种子的范围 {c["agree_lo"]:.1f} 到 {c["agree_hi"]:.1f} %）">agreement of the simulated sensor with the real count, 15 minutes by 15 minutes ({c["agree_lo"]:.1f} to {c["agree_hi"]:.1f} % over five seeds)</div>'
            f'<h3 data-zh="{tz}">{t}</h3><p data-zh="{pz}">{p}</p>'
            f'<div class="curve" data-i="{i}"></div>'
            f'<dl><dt data-zh="仿真传感器全天读数占真实计数的比例">The simulated sensor\'s count of the day, of the real one</dt><dd>{c["read"]:.1f} %</dd><dt data-zh="平均绝对误差">Mean absolute error</dt><dd>{c["mae"]:.1f} <span data-zh="辆 / 15 分钟（平均计数 {c["mean"]}）">vehicles per 15 minutes (mean count {c["mean"]})</span></dd>'
            f'<dt data-zh="GEH 小于 5 的区间">Intervals with GEH below 5</dt><dd>{c["geh5"]:.1f} % <span data-zh="（全天 96 个区间）">of the day\'s 96</span></dd><dt data-zh="驶上被计数路段的计数车辆">Counted vehicles that got onto the counted road</dt><dd>{c["share"]:.1f} % ({c["lo"]:.1f}–{c["hi"]:.1f} %)</dd><dt data-zh="用到的数据">Data used</dt><dd data-zh="{duz}">{du}</dd><dt data-zh="全部 39 个站：驶上被计数路段的比例">All 39 stations: got onto their road</dt><dd>{c["all"]:.1f} %</dd></dl></div></div>')
case = f'''<section class="case">
<div class="eyebrow" data-zh="一个计数站，用开放数据之前和之后">One counting station, before and after open data</div>
<h2 data-zh="同一条进口道：只用 OpenStreetMap，和 ASTRA 用上城市数据之后">The same approach: from OpenStreetMap alone, and with the city's data</h2>
<p data-zh="计数站 0296911 数的是从西北方向进入这个路口的车流：2026 年 12 月 1 日共 {CASE[0]["counted"]:,} 辆。下面是同一条进口道在两个路网里的样子。">Station 0296911 counts the traffic that comes to this junction from the north-west: {CASE[0]["counted"]:,} vehicles on 1 December 2026. Below is the same approach in two networks.</p>
<div class="seen"><img src="img/approach-photo.webp" loading="lazy" alt="Aerial photo of the stop line of the approach with three queues of vehicles side by side">
<div><h3 data-zh="航拍图上看到的">What the aerial photo shows</h3><p data-zh="停车线前并排三列排队的车，路口对面是三条出口车道。汉堡市的车道表也是同样的记录：三条车道全部直行。">Three queues side by side at the stop line, and three exit lanes on the far side of the junction. The city's lane table records the same: all three lanes go straight on.</p>
<small data-zh="航拍影像：Freie und Hansestadt Hamburg, Landesbetrieb Geoinformation und Vermessung, dl-de/by-2-0">Aerial photo: Freie und Hansestadt Hamburg, Landesbetrieb Geoinformation und Vermessung, dl-de/by-2-0</small></div></div>
{{rungs}}
<small data-zh="{CRED[1]} · 计数：Freie und Hansestadt Hamburg，dl-de/by-2-0。NetEdit 图片是 NetEdit 1.27.1 未经修饰的截图，在路网的副本上截取；为了让 NetEdit 画出连接，在内存里计算了路口，没有保存任何东西。sumo-gui 图片是种子 1 在 08:30 的一个时刻；曲线和数字是五个种子。">{CRED[0]} · Counts: Freie und Hansestadt Hamburg, dl-de/by-2-0. The NetEdit pictures are unretouched screenshots of NetEdit 1.27.1 on copies of the networks; the junctions were computed in memory so that NetEdit draws the connections, and nothing was saved. The sumo-gui pictures are one instant (08:30) of seed 1; the curves and numbers are of five seeds.</small>
<p class="note" data-zh="小字：每个计数站都由校准器强制，这个站也是，所以吻合度高说明的是路网在这里能承载实测流量，而不是模型能预测它：这不是验证。吻合度 = 100 % 减去全天 96 个区间里仿真与真实计数之差的总和占真实计数的比例。GEH 按每小时流量计算。数字是 2026 年 12 月 1 日、区域内全部 39 个计数站一起运行、五个种子的平均值和范围。更多细节：不用城市的车道表、只按航拍图读出五处连接，这个站有 82.1 % 的计数车辆驶上了路段（误差 29.7）；只用车道表、不加诊断找到的那处连接，是 89.6 %（误差 19.5）；换成城市记录的信号配时（另一天，12 月 8 日）没有让这个站变好（构建的配时 90.8 %，记录的配时 77.4 %）。">Small print: every station is enforced by a calibrator, this one too, so a high agreement shows that the network can carry the counted flow here, not that the model predicts it: this is no validation. The agreement is 100 % minus the sum of the differences between simulated and real count over the day's 96 intervals, as a share of the real count. GEH is taken on flows per hour. The numbers are the mean (and range) of five seeds on 1 December 2026, with all 39 stations of the area in the run. More detail: without the city's lane table, with five connections read off the aerial photo instead, 82.1 % of this station's counted vehicles got onto its road (error 29.7); with the lane table alone, without the connection the diagnosis found, 89.6 % (error 19.5); the signal programs the city recorded (another day, 8 December) did not improve it (90.8 % with the built programs, 77.4 % with the recorded ones).</p>
</section>'''.replace('{rungs}', chr(10).join(rung(i) for i in (0, 3)))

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
{shots[0]}
{case}
{chr(10).join(shots[1:])}
{trio}
</div>
<div class="fade"></div>
'''
foot = tables.replace('Screenshots are sumo-gui\'s "real world" scheme; the green ground is removed, everything else keeps its colours and is made half transparent.', 'Screenshots are sumo-gui\'s "real world" scheme; the green ground is removed and the rest is made half transparent. In the two pictures at city scale the photo is darkened and the screenshot is shown inverted, so its black roads read as white; the others have sumo-gui\'s own colours.').replace('截图来自 sumo-gui 的 “real world” 配色；绿色地面被去掉，其余保持原色并设为半透明。', '截图来自 sumo-gui 的 “real world” 配色；绿色地面被去掉，其余设为半透明。城市尺度的两张图里，航拍被压暗、截图以反色显示，所以黑色道路呈白色；其余几张是 sumo-gui 的原始配色。')
assert 'shown inverted' in foot
_n1 = 'and sections left out of the calibration are not reproduced.</p>'
assert _n1 in foot
foot = foot.replace(_n1, 'and sections left out of the calibration are not reproduced. Where the green line stays under the blue one, the network could not take the counted flow: at station 0296911 this run, on the network from OpenStreetMap alone, let 8,624 of 14,515 counted vehicles onto the section, because the middle lane of its approach leads nowhere. The section on that approach above shows that place with more data.</p>')
_z1 = '没有参与校准的断面不会被复现。">Each panel'
assert _z1 in foot
foot = foot.replace(_z1, '没有参与校准的断面不会被复现。绿线低于蓝线的地方，说明路网承载不了实测流量：在计数站 0296911，这次运行用的是只靠 OpenStreetMap 建出的路网，14,515 辆计数车辆里只有 8,624 辆驶上了断面，因为它进口道的中间车道没有去向。上面关于这条进口道的一节展示了这个地方用上更多数据之后的样子。">Each panel')

CURVE_JS = r'''
// the day at station 0296911 on each tier: counted, simulated mean and the range of the five seeds
const CASE=__CASE__;
document.querySelectorAll('.curve').forEach(el=>{const c=CASE[+el.dataset.i], mx=Math.max(...c.o,...c.b,1), W=400, H=120, x=i=>i/95*W, y=v=>H-2-v/mx*(H-8);
  const path=a=>a.map((v,i)=>(i?'L':'M')+x(i).toFixed(1)+','+y(v).toFixed(1)).join('');
  const band=c.b.map((v,i)=>(i?'L':'M')+x(i).toFixed(1)+','+y(v).toFixed(1)).join('')+c.a.map((v,i)=>[x(i),y(v)]).reverse().map(p=>'L'+p[0].toFixed(1)+','+p[1].toFixed(1)).join('')+'Z';
  el.innerHTML=`<div class="lg"><span><i style="background:var(--obs)"></i><span data-zh="实测">counted</span></span><span><i style="background:var(--sim)"></i><span data-zh="仿真（五个种子的平均和范围）">simulated (mean and range of five seeds)</span></span><span style="margin-left:auto">${mx} max</span></div><svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none"><line x1="0" x2="${W}" y1="${H-2}" y2="${H-2}" stroke="rgba(255,255,255,.18)" vector-effect="non-scaling-stroke"/><path d="${band}" fill="var(--sim)" opacity=".22"/><path d="${path(c.o)}" fill="none" stroke="var(--obs)" stroke-width="2" vector-effect="non-scaling-stroke" stroke-linejoin="round"/><path d="${path(c.m)}" fill="none" stroke="var(--sim)" stroke-width="2" vector-effect="non-scaling-stroke" stroke-linejoin="round"/><line class="cur" y1="0" y2="${H}" stroke="rgba(255,255,255,.6)" stroke-width="1" vector-effect="non-scaling-stroke" visibility="hidden"/></svg><div class="ax"><span>0</span><span>6</span><span>12</span><span>18</span><span>24 h</span></div><div class="tip"></div>`;
  const sv=el.querySelector('svg'), cur=el.querySelector('.cur'), tip=el.querySelector('.tip');
  sv.addEventListener('pointermove',e=>{const r=sv.getBoundingClientRect(), i=Math.max(0,Math.min(95,Math.round((e.clientX-r.left)/r.width*95))), b=el.getBoundingClientRect();
    cur.setAttribute('x1',x(i));cur.setAttribute('x2',x(i));cur.setAttribute('visibility','visible');
    tip.innerHTML=String(Math.floor(i/4)).padStart(2,'0')+':'+String(i%4*15).padStart(2,'0')+` · ${zh?'实测':'counted'} ${c.o[i]} · ${zh?'仿真':'simulated'} ${c.m[i]} (${c.a[i]}–${c.b[i]})`;tip.style.display='block';tip.style.left=(e.clientX-b.left)+'px';tip.style.top=(r.top-b.top)+'px'});
  sv.addEventListener('pointerleave',()=>{tip.style.display='none';cur.setAttribute('visibility','hidden')})});
'''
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
head = old[:old.index('<style>') + 7] + style + css + CASE_CSS + '</style>\n</head>\n<body>\n'
# the shorter copy: Gemini's edit of the top part, checked and corrected by hand (copy-final.json holds old and new text)
import json as _j, html as _h
page = head + top + '\n' + foot + '\n\n' + js + CURVE_JS.replace('__CASE__', open('/var/tmp/site4/showcase.json').read()) + chartjs + tail
_more = []
for it in _j.load(open('/var/tmp/site3/copy-final.json', encoding='utf-8')):
    assert it['old_en'] in page and it['old_zh'] in page, it['id']
    page = page.replace(it['old_en'], it['en']).replace(it['old_zh'], it['zh'])
    if it['id'] in (11, 16): _more.append(it)
_d = '<details class="more"><summary data-zh="更多细节">More detail</summary>' + ''.join(f'<p data-zh="{it["old_zh"]}">{it["old_en"]}</p>' for it in _more) + '</details>'
_k = page.index('</section>', page.index('class="note"', page.index('<section class="case">')))
page = page[:_k] + _d + '\n' + page[_k:]
# the figures as the README and the experiment log give them
from figures import current_figures
page = current_figures(page)
pathlib.Path('/var/tmp/site3/page/index.html').write_text(page, encoding='utf-8'); print('ok')
