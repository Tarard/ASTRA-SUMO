"""Writes the pipeline section, the quality table and the twin table of the page from the reports of the runs."""
import json, csv, collections, pathlib, re, os
A = '/root/exp/next/step1/prod/big26r-j0-s1/'
m = json.load(open(A + 'twin.manifest.json')); s = m['stages']; r = s['run']; c = r['calibrators']
def find(d, k):
    if isinstance(d, dict):
        if k in d: return d[k]
        for v in d.values():
            x = find(v, k)
            if x is not None: return x
pi = find(m, 'per_interval')
# observed and simulated counts per section and 15 minutes, for the chart
D = collections.OrderedDict()
for row in csv.DictReader(open(A + 'run/field-comparison.csv')):
    D.setdefault(row['detector_id'], []).append([int(float(row['expected_total'])), int(float(row['measured_nVehContrib']))])
assert len(D) == 22 and all(len(v) == 96 for v in D.values())
chart = json.dumps([[k.replace('hh_', ''), [a for a, b in v], [b for a, b in v]] for k, v in D.items()], separators=(',', ':'))
n = lambda v: f'{v:,}'
steps = [
 ('Build', '建网', f"<code>astra build</code> turns the OpenStreetMap extract into a SUMO network with audits and a review page: {n(5525)} edges for cars, {n(s['signal_replan']['controllers'])} signal controllers, in about 8 to 9 minutes.",
  f"<code>astra build</code> 把 OpenStreetMap 数据变成带审计结果和审阅页面的 SUMO 路网：{n(5525)} 条小汽车路段，{n(s['signal_replan']['controllers'])} 个信号控制器，用时约 8 到 9 分钟。"),
 ('Place the detectors', '放传感器', f"The city's counting stations are bound to lanes of the network by position and direction of travel: {s['mapping']['detectors']} stations, {s['mapping']['active']} bound, {s['mapping']['needs_review']} left for review. {s['counts']['detectors_with_counts']} of them counted on that day; they sit on {s['counts']['constrained_edges']} road sections.",
  f"按位置和行驶方向把城市的计数站绑定到路网的车道上：{s['mapping']['detectors']} 个站，绑定 {s['mapping']['active']} 个，{s['mapping']['needs_review']} 个留待审阅。其中 {s['counts']['detectors_with_counts']} 个在当天有计数，分布在 {s['counts']['constrained_edges']} 个断面上。"),
 ('Read the counts', '读入计数', f"{n(s['counts']['edge_constraints'])} counts of 15 minutes, {n(c['counted'])} vehicles. An interval without a count stays unknown, not zero ({s['counts']['unknown_detector_bins']} of them).",
  f"{n(s['counts']['edge_constraints'])} 个 15 分钟计数，共 {n(c['counted'])} 辆。没有计数的区间保持未知，不当作零（共 {s['counts']['unknown_detector_bins']} 个）。"),
 ('Check the signals', '检查信号', f"Before any vehicle drives, the counted peak of each section is set against the green its next signal can give ({s['capacity']['detectors_checked']} checked, {s['capacity']['above_capacity_as_written']} above the program as written, {s['capacity']['above_capacity_at_most']} above the longest green). {s['signal_replan']['programs_with_unserved_phases']} of {s['signal_replan']['controllers']} signal programs held phases serving no link, so the programs were planned again for the run network.",
  f"在任何车辆行驶之前，先把每个断面的计数高峰与下游信号能给出的绿灯作比较（检查 {s['capacity']['detectors_checked']} 个，{s['capacity']['above_capacity_as_written']} 个超过现有配时，{s['capacity']['above_capacity_at_most']} 个超过最长绿灯）。{s['signal_replan']['controllers']} 个信号配时中有 {s['signal_replan']['programs_with_unserved_phases']} 个含有不服务任何连接的相位，所以为运行用的路网重新规划了配时。"),
 ('Calibrate', '标定', f"A SUMO calibrator on each of the {s['fit']['calibrated_edges']} counted sections holds the counted flow there; the vehicles get routes that go on through the network ({n(s['fit']['random_routes'])} routes to choose from).",
  f"{s['fit']['calibrated_edges']} 个计数断面各放一个 SUMO 校准器，把实测流量保持在那里；车辆得到继续穿过路网的路径（可选路径 {n(s['fit']['random_routes'])} 条）。"),
 ('Run the day', '跑完一天', f"{n(r['vehicles']['inserted'])} vehicles drive, on average {r['trip_statistics']['routeLength']/1000:.2f} km in {r['trip_statistics']['duration']/60:.1f} minutes; {n(r['teleports'])} teleports and {r['collisions']} collisions in 24 hours.",
  f"{n(r['vehicles']['inserted'])} 辆车行驶，平均 {r['trip_statistics']['routeLength']/1000:.2f} 公里、{r['trip_statistics']['duration']/60:.1f} 分钟；24 小时内 {n(r['teleports'])} 次瞬移、{r['collisions']} 次碰撞。"),
 ('Compare', '对比', f"An induction loop on every counted lane counts what passes: {c['passed_share']*100:.1f} % of the counted vehicles came onto their section, the mean absolute error is {pi['MAE']:.1f} vehicles per 15 minutes (mean count {pi['observed_mean']:.0f}), {pi['GEH_lt5_percent']:.1f} % of the intervals have GEH below 5.",
  f"每条计数车道上的感应线圈统计通过的车辆：{c['passed_share']*100:.1f} % 的计数车辆驶上了它的断面，平均绝对误差为每 15 分钟 {pi['MAE']:.1f} 辆（平均计数 {pi['observed_mean']:.0f}），{pi['GEH_lt5_percent']:.1f} % 的区间 GEH 小于 5。"),
]
pipe = '\n'.join(f'<li><span class="num">{i+1}</span><div><h3 data-zh="{zt}">{t}</h3><p data-zh=\'{zh}\'>{en}</p></div></li>' for i, (t, zt, en, zh) in enumerate(steps))
# network quality
Q = {}
for k in ['astra', 'plainsel', 'human']:
    lm = json.load(open(f'/var/tmp/site/q/lm/{k}/lane-movements.json')); st = lm['approach_states']; ap = len(lm['approaches']); assert ap == sum(st.values())
    au = json.load(open(f'/var/tmp/site/q/audit-{k}.json'))['payload']; cm = au['connection_mode']; tp = au['topology']
    Q[k] = dict(found=f"{lm['observed_lanes']-lm['observed_lanes_without_an_approach_edge']} ({(1-lm['observed_lanes_without_an_approach_edge']/lm['observed_lanes'])*100:.0f} %)", ap=str(ap),
                same=f"{ap-st['fewer_lanes_than_observed']-st['more_lanes_than_observed']} ({(ap-st['fewer_lanes_than_observed']-st['more_lanes_than_observed'])/ap*100:.0f} %)", conn=f"{st['as_observed']} ({st['as_observed']/ap*100:.0f} %)",
                fewer=f"{st['fewer_lanes_than_observed']} ({st['fewer_lanes_than_observed']/ap*100:.0f} %)", more=f"{st['more_lanes_than_observed']} ({st['more_lanes_than_observed']/ap*100:.0f} %)",
                clusters=n(tp['suspicious_cluster_count']), big=str(tp['max_cluster_node_count']), noconn=str(cm['finding_category_counts'].get('incoming_motorized_lane_without_connection', 0)), fail=str(cm['structural_failure_count']))
rp = {x['name']: x for x in json.load(open('/var/tmp/site/q/replay.json'))['networks']}
Q['astra'].update(replay=f"{n(rp['astra']['arrived_count'])} of {n(rp['astra']['trip_count'])}, {rp['astra']['collision_count']} collisions", zreplay=f"{n(rp['astra']['trip_count'])} 辆中 {n(rp['astra']['arrived_count'])} 辆到达，{rp['astra']['collision_count']} 次碰撞")
Q['plainsel'].update(replay=f"{rp['plain']['arrived_count']} of {rp['plain']['trip_count']}, {rp['plain']['collision_count']} collisions; {rp['plain']['skipped_trip_count']} trips start or end on an edge it does not have", zreplay=f"{rp['plain']['trip_count']} 辆中 {rp['plain']['arrived_count']} 辆到达，{rp['plain']['collision_count']} 次碰撞；另有 {rp['plain']['skipped_trip_count']} 个行程的起点或终点路段在它里面不存在")
Q['human'].update(replay='cannot be replayed: its edges have other names', zreplay='无法重放：它的路段编号不同')
ra = {k: json.load(open(f'/var/tmp/site/q/route-{k}/routeability_audit_routeability_audit.json'))['routeability_status'] for k in Q}
X = {'astra': dict(time=('about 8 to 9 minutes', '约 8 到 9 分钟'), hand=('none; the open questions are listed for review', '无；没把握的地方列出待审阅'), sig='9', short='1,210 (22 %)', join='11'),
     'plainsel': dict(time=('5 seconds', '5 秒'), hand=('none', '无'), sig='43', short='1,332 (26 %)', join='25'),
     'human': dict(time=('not known', '未知'), hand=('built and cleaned by a person', '由人建模和清理'), sig='3', short='52 (9 %)', join='2')}
K = ['astra', 'plainsel', 'human']
def row(en, zh, cells): return f'<tr><td data-zh="{zh}">{en}</td>' + ''.join(cells) + '</tr>'
def plain(key): return [f'<td>{Q[k][key]}</td>' for k in K]
def group(en, zh): return f'<tr class="g"><td colspan="4" data-zh="{zh}">{en}</td></tr>'
quality = '\n'.join([
 group('Coverage and cost', '覆盖范围和成本'),
 row('Time to build', '建网用时', [f'<td data-zh="{X[k]["time"][1]}">{X[k]["time"][0]}</td>' for k in K]),
 row('Work by hand', '人工步骤', [f'<td data-zh="{X[k]["hand"][1]}">{X[k]["hand"][0]}</td>' for k in K]),
 row('City lanes at stop lines that the network has an approach for, of 908', '路网中找得到对应进口道的官方停车线车道数（共 908 条）', plain('found')),
 group('Does it run as built', '建出来能不能直接跑'),
 row('The same 1,350 trips, no teleporting (seed 42)', '同一批 1,350 个行程，不允许瞬移（种子 42）', [f'<td data-zh="{Q[k]["zreplay"]}">{Q[k]["replay"]}</td>' for k in K]),
 row('Routeability audit with 100 random vehicles', '100 辆随机车辆的可通行性审计', [f'<td><code>{ra[k]}</code></td>' for k in K]),
 row('Junctions whose connections fail the structural check', '连接未通过结构检查的路口', plain('fail')),
 row('Car lanes that arrive at a junction and lead nowhere', '到达路口却没有任何去向的小汽车车道', plain('noconn')),
 group('One junction per real intersection', '一个真实路口是不是一个节点'),
 row('Car edges under 7.5 m between two signalised junctions', '两个信号节点之间短于 7.5 米的小汽车路段', [f'<td>{X[k]["sig"]}</td>' for k in K]),
 row('Car edges under 7.5 m in all', '全网短于 7.5 米的小汽车路段', [f'<td>{X[k]["short"]}</td>' for k in K]),
 row('Places with three or more junctions within 30 m (candidates for a look at the map)', '30 米内有三个以上节点的地方（需要看地图复核的候选）', plain('clusters')),
 row('… of which the audit calls one junction', '……其中审计明确认为应是一个路口的', [f'<td>{X[k]["join"]}</td>' for k in K]),
 group("Against the city's lane table (96 signalised intersections)", '对照汉堡市的车道数据（96 个信控路口）'),
 row('Approaches compared', '参与比较的进口道', plain('ap')),
 row('… with the same number of car lanes as the city records', '……车道数与官方数据相同', plain('same')),
 row('… whose lanes also lead to the same roads as the city records', '……车道通向的道路也与官方数据相同', plain('conn')),
 row('… with fewer lanes than the city records', '……车道数比官方数据少', plain('fewer')),
 row('… with more lanes than the city records', '……车道数比官方数据多', plain('more')),
])
# twin table
def col(path):
    if not os.path.exists(path): return None
    x = json.load(open(path)); assert x['status'] == 'measured' and x['window']['simulation_end'] == 88200 and 'signal_replan' in x['stages'], path
    rr = x['stages']['run']; cc = rr['calibrators']; p = find(x, 'per_interval'); assert cc['counted'] == 296445 and len(cc['edges']) == 22 and p['bins'] == 2112
    return [f"{cc['passed_share']*100:.1f} %", f"{p['MAE']:.1f}", f"{p['GEH_lt5_percent']:.1f} %", str(cc['edges_passing_under_90_percent']), n(rr['teleports']), n(rr['collisions']), f"{rr['trip_statistics']['routeLength']/1000:.2f} km", f"{rr['trip_statistics']['duration']/60:.1f} min"]
cols = [col(A + 'twin.manifest.json'), col('/var/tmp/site/plainsel/twin/twin.manifest.json'), col('/var/tmp/site/human/twin/twin.manifest.json')]
labels = [('Counted vehicles that came onto their section', '驶上其计数断面的计数车辆占比'), ('Mean absolute error at the detectors, in vehicles (mean count 140)', '检测器处的平均绝对误差，单位：辆（平均计数 140）'), ('Intervals with GEH below 5', 'GEH 小于 5 的区间占比'),
          ('Sections that pass under 90 % of their count, of 22', '通过量低于计数 90 % 的断面数（共 22 个）'), ('Teleports in the day', '全天的瞬移次数'), ('Collisions in the day', '全天的碰撞次数'), ('Mean route length of a vehicle', '车辆的平均路径长度'), ('Mean trip duration', '平均行程时间')]
pend = '<span data-zh="仿真还没跑完">run not finished</span>'
twin = '\n'.join(f'<tr><td data-zh="{zh}">{en}</td>' + ''.join(f'<td>{x[i] if x else pend}</td>' for x in cols) + '</tr>' for i, (en, zh) in enumerate(labels))
json.dump(dict(pipe=pipe, quality=quality, twin=twin, chart=chart), open('/var/tmp/site/sections.json', 'w'))
print(cols[1], len(chart))
