"""Last step of build_page.py: the twin's figures as README.md and docs/experiment-log.md give them.

The twin tables and the run figures of the first page came from a build that has been superseded. This step takes them
out and writes the current ones; the comparison of three networks stays, marked as the earlier build, until it is
measured again. Every number of the twin below stands in README.md (section "Hamburg Digital Twin") or in
docs/hamburg-twin.md; change them there first.
"""
import re


def _t(tag: str, en: str, zh: str, cls: str = "") -> str:
    assert '"' not in zh, zh
    return f'<{tag}{f" class={chr(34)}{cls}{chr(34)}" if cls else ""} data-zh="{zh}">{en}</{tag}>'


def _table(head, rows) -> str:
    line = lambda cells, tag: '<tr>' + ''.join(_t(tag, *c) if isinstance(c, tuple) else f'<{tag}>{c}</{tag}>' for c in cells) + '</tr>'
    return '<div class="tw"><table>\n' + '\n'.join([line(head, 'th'), *(line(r, 'td') for r in rows)]) + '\n</table></div>'


STEPS = [
    ('Build', '建网', '<code>astra build</code> turns the OpenStreetMap extract into a SUMO network with audits and a review page.',
     '<code>astra build</code> 把 OpenStreetMap 数据变成带审计结果和审阅页面的 SUMO 路网。'),
    ('Place the detectors', '放传感器', "The city's counting stations are bound to lanes of the network by position and direction of travel.",
     '按位置和行驶方向把城市的计数站绑定到路网的车道上。'),
    ('Read the counts', '读入计数', 'Counts of 15 minutes. An interval without a count stays unknown, not zero.',
     '读入 15 分钟计数。没有计数的区间保持未知，不当作零。'),
    ('Check the signals', '检查信号', 'Before any vehicle drives, the counted peak of each section is set against the green its next signal can give.',
     '在任何车辆行驶之前，先把每个断面的计数高峰与下游信号能给出的绿灯作比较。'),
    ('Calibrate', '标定', 'A SUMO calibrator on each counted section holds the counted flow there; the vehicles get routes that go on through the network.',
     '每个计数断面各放一个 SUMO 校准器，把实测流量保持在那里；车辆得到继续穿过路网的路径。'),
    ('Run the day', '跑完一天', 'SUMO drives the whole day.', '由 SUMO 仿真一整天。'),
    ('Compare', '对比', 'An induction loop on every counted lane counts what passes. The stations are held by calibrators, so this shows what the network can carry; how close the twin is elsewhere is the next section.',
     '每条计数车道上的感应线圈统计通过的车辆。计数站由校准器强制，所以这里看到的是路网能承载多少；孪生在别处有多接近，见下一节。'),
]
PIPE = '\n'.join(f'<li><span class="num">{i}</span><div>{_t("h3", en, zh)}{_t("p", p, pz)}</div></li>'
                 for i, (en, zh, p, pz) in enumerate(STEPS, 1))

CLOSE = '\n'.join([
    '<section class="text" style="padding-top:0">',
    _t('div', 'How close is it', '有多接近', 'eyebrow'),
    _t('h2', 'How close is it where it was not told?', '在没有告诉它的地方，它有多接近？'),
    _t('p', 'This is central Hamburg, about 4.0 x 3.0 km, not the whole city. The twin gets 39 counting stations. The table compares hourly traffic at 56 road sections it was not told about, on 1 December 2026; mean of five seeds.',
       '这里是汉堡市中心，约 4.0 x 3.0 公里，不是整座城市。孪生得到 39 个计数站的数据。下表比较 56 个没有告诉过它的道路断面在 2026 年 12 月 1 日的每小时流量；五个种子的平均值。'),
    _table(['', ('Twin for volumes', '交通量孪生'), ('Twin with calibrators', '带校准器的孪生'), ('Guess without a simulation', '不做仿真的猜测'), ('12 other real Tuesdays', '另外 12 个真实的星期二')], [
        [('Hourly error (WAPE)', '每小时误差（WAPE）'), '39.0 %', '63.0 %', '55.6 %', ('16.2 % (single days 8.7 to 25.3 %; one week later 9.7 %)', '16.2 %（单个日子 8.7 到 25.3 %；一周之后 9.7 %）')],
        [('Total traffic', '总交通量'), '-4.2 %', '-57.6 %', '+32.6 %', '-0.5 %'],
        [('Hours inside the band of real days', '落在真实日子范围带内的小时'), '48.9 %', '32.8 %', ('not computed', '未计算'), ('94.5 % (lowest day 89.8 %)', '94.5 %（最低的一天 89.8 %）')],
        [('Hours with GEH below 5', 'GEH 小于 5 的小时'), '50.3 %', '28.3 %', '35.5 %', '84.7 %'],
        [('Vehicles that drove to a station themselves', '自己开到计数站的车辆'), ('unknown: no calibrators', '未知：没有校准器'), '50.7 %', '-', '-'],
        [('Gridlock', '锁死'), ('none in 5 runs', '5 次运行中没有'), ('none in 5 runs', '5 次运行中没有'), '-', '-']]),
    _t('p', 'Error: the hourly differences as a share of the counted traffic. Band: where one more real day would lie in 95 % of the hours; it is wide, 39.7 % of the mean to either side, so read it with the total. GEH below 5: the usual engineering limit for an hourly count. The vehicles that did not drive to a station themselves were put there or taken out by a calibrator.',
       '误差：逐小时的差占计数车流的比例。范围带：再来一个真实的日子，95 % 的小时会落在其中；它很宽，向两侧各为平均值的 39.7 %，所以要和总交通量一起看。GEH 小于 5：工程上对每小时计数常用的界限。没有自己开到计数站的车辆，是由校准器放上去或移除的。', 'note'),
    _t('p', '<b>More counters do not help this twin yet.</b> With 76 or 77 counted sections as input instead of 39, the guess by road class improves from 55.6 to 38.3 %, while the volume twin shows no gain: 39.0 % before, 44.0 % after, worse in two of three splits and better in one. 7 of its 15 runs jam. Where a city counts many roads, use the road volume table (<code>road-volumes.csv</code>).',
       '<b>更多的计数断面目前还帮不到这个孪生。</b>用 76 或 77 个计数断面代替 39 个作为输入时，按道路等级的猜测从 55.6 % 改善到 38.3 %，而交通量孪生没有显示出改善：之前 39.0 %，之后 44.0 %，三种划分中两种变差、一种变好。15 次运行中有 7 次锁死。如果一个城市统计了很多道路，请使用道路流量表（<code>road-volumes.csv</code>）。'),
    _t('p', '<b>The volume twin beats the guess here, not everywhere, and it is still far from a real day.</b> It gives volumes, not queues or travel times. The twin with calibrators meets its stations, because a calibrator holds the count on each of them, and loses the traffic between them.',
       '<b>交通量孪生在这里比猜测更接近，但并非处处如此，而且离真实的一天仍然很远。</b>它给出的是交通量，不是排队或行程时间。带校准器的孪生能满足计数站，是因为每个站上都有校准器保持计数；站与站之间的车流则丢失了。'),
    _table([('Counting stations left out in turn: hourly error of the volumes', '把计数站轮流留出：流量的每小时误差'),
            ('Volume twin, its fitted routes', '交通量孪生（拟合路径）'), ('Guess by road class', '按道路等级的猜测')], [
        [('Hamburg, the 39 stations, 1 December 2026: no lead', '汉堡，39 个计数站，2026 年 12 月 1 日：没有领先'), '45.7 %', '46.9 %'],
        [('Paris, 24 November 2026, same settings: far worse', '巴黎，2026 年 11 月 24 日，同样的设置：差得多'), '80.2 %', '39.8 %']]),
    _t('p', 'One seed; these are the volumes of the fitted routes, before any simulation. In Paris the simulated runs stood in gridlock from the morning. Note on Paris: this was measured with a software fault that dropped 10,281 good routes of the 28,148 drawn for Paris (100 of 29,561 for Hamburg). The fault is fixed in <a href="https://github.com/Tarard/ASTRA-SUMO/pull/92">PR #92</a>. These runs have not been repeated with the fix yet. In one pair of runs with calibrators the fix did not help: the jam came earlier (07:00 instead of 08:00). Paris will be run again with the final version. Do not trust the volume twin in a new city without this check. Counts of Paris: Ville de Paris, Direction de la Voirie et des Déplacements, ODbL.',
       '一个随机种子；这里是拟合路径的流量，尚未仿真。在巴黎，仿真从早晨起就锁死。关于巴黎：这是在软件有一处错误时测得的：为巴黎抽取的 28,148 条路径中，有 10,281 条正常路径被丢掉（汉堡是 29,561 条中的 100 条）。该错误已在 PR #92 中修正。这些运行还没有用修正后的版本重做。在一对带校准器的运行中，修正没有带来帮助：拥堵来得更早（07:00，而不是 08:00）。巴黎会用最终版本重新运行。在一个新城市里，没有做过这项检查，就不要相信交通量孪生。巴黎的计数数据：Ville de Paris, Direction de la Voirie et des Déplacements，ODbL。', 'note'),
    _t('h3', 'At the stations: met by construction', '在计数站上：按构造就会满足'),
    _t('p', 'A calibrator holds the count at every station: it puts vehicles in and takes them out. So these numbers are no prediction. They show what the network can carry.',
       '每个计数站上都有校准器保持计数：它放入车辆，也移除车辆。所以这些数字不是预测，它们说明的是路网能承载多少。'),
    _table([('39 stations, 1 December 2026, five seeds', '39 个计数站，2026 年 12 月 1 日，五个种子'),
            ('Counted vehicles that came onto their section', '驶上其计数断面的计数车辆占比'),
            ('Mean absolute error, vehicles per 15 minutes (mean count 118)', '平均绝对误差，辆 / 15 分钟（平均计数 118）')], [
        [('OpenStreetMap alone', '只用 OpenStreetMap'), ('97.2 % (96.7 to 97.6 %)', '97.2 %（96.7 到 97.6 %）'), '4.2'],
        [("with the city's lane table", '加上城市的车道表'), ('99.7 % (99.6 to 99.7 %)', '99.7 %（99.6 到 99.7 %）'), '1.3']]),
    _t('p', 'About 47 % of these vehicles are put there by the calibrators. Networks built on 21 December 2026: 183 km of car road, counted per direction, and 281 signal controllers, pedestrian crossings among them. Between the stations the lane table brings no clear gain yet: 61.0 % error, where the guess is 51.9 % (a slightly different set of 56 sections). <a href="https://github.com/Tarard/ASTRA-SUMO/blob/main/docs/hamburg-twin.md">Details and how to reproduce this</a>.',
       '其中约 47 % 的车辆是由校准器放上去的。路网建于 2026 年 12 月 21 日：183 公里汽车道路（按方向计），281 个信号控制器，其中包括人行横道的信号灯。在计数站之间，车道表还没有带来明确的改善：误差 61.0 %，那里的猜测是 51.9 %（56 个断面的组成略有不同）。细节和复现方法见 GitHub 上的 docs/hamburg-twin.md。', 'note'),
    '</section>'])


EARLIER = _t('p', "<b>Measured on 16 December 2026, on ASTRA's build before December's three lane rules.</b> The two simulated rows are one run each with seed 42; the other rows are counted from the network files and have no seed. The build has changed since then, and this table has not been measured again.",
             '<b>2026 年 12 月 16 日测得，用的是 12 月三条车道规则之前的 ASTRA 构建。</b>两行仿真结果各为一次运行，随机种子 42；其余各行直接从路网文件统计，与种子无关。此后构建有过改动，这张表还没有重新测量。')


def current_figures(page: str) -> str:
    """The page with the superseded figures taken out and the current ones in."""
    def swap(old: str, new: str, count: int = 1) -> None:
        nonlocal page
        assert page.count(old) == count, (page.count(old), old[:90])
        page = page.replace(old, new)

    def cut(start: str, end: str, new: str) -> None:
        nonlocal page
        assert page.count(start) == 1, (page.count(start), start[:90])
        i = page.index(start)
        page = page[:i] + new + page[page.index(end, i):]

    # pictures: what they show, without the figures of that run
    swap('281 signal controllers, built in about 8 to 9 minutes.', '281 signal controllers.')
    swap('281 个信号控制器，约 8 到 9 分钟建成。', '281 个信号控制器。')
    swap('<div class="big">154,132</div><div class="unit" data-zh="辆车在仿真的这一天里行驶">vehicles driven in the simulated day</div>',
         '<div class="big">910 m</div><div class="unit" data-zh="横向宽度">across</div>')
    swap('One instant, 08:30, one seed, 910 metres across;', 'One instant, 08:30, one seed;')
    swap('一个时刻，08:30，一个随机种子，横向 910 米；', '一个时刻，08:30，一个随机种子；')
    swap('<div class="eyebrow" data-zh="一组路口，横向 320 米">One junction group, 320 m across</div><div class="big">96.7 %</div><div class="unit" data-zh="的计数车辆驶上了它的断面">of the counted vehicles came onto their section</div>',
         '<div class="eyebrow" data-zh="一组路口">One junction group</div><div class="big">320 m</div><div class="unit" data-zh="横向宽度">across</div>')

    # station 0296911: GEH of quarter hours is no longer reported, and the share of all 39 stations is in the table below
    page, n = re.subn(r'<dt data-zh="GEH 小于 5 的区间">.*?</dd>', '', page)
    assert n == 2, n
    page, n = re.subn(r'<dt data-zh="全部 39 个站：驶上被计数路段的比例">.*?</dd>', '', page)
    assert n == 2, n
    page, n = re.subn(r'"geh5":[\d.]+,', '', page)
    assert n == 4, n
    page, n = re.subn(r'"all":[\d.]+,', '', page)
    assert n == 4, n
    swap(' GEH is taken on flows per hour.', '')
    swap('GEH 按每小时流量计算。', '')
    swap('Mean and range of five seeds, 1 December 2026, all 39 stations in the run.</p>',
         "Mean and range of five seeds, 1 December 2026, all 39 stations in the run, measured on 16 December 2026 with the build of that time. <b>With the build of 21 December the agreement is 67.8 % (64.7 to 70.9 %) from OpenStreetMap alone and 94.9 % (94.5 to 95.3 %) with the city's lane table, without a hand-made connection.</b></p>")
    swap('数字为五个种子的均值与范围，2026 年 12 月 1 日，全部 39 个计数站一起运行。">',
         '数字为五个种子的均值与范围，2026 年 12 月 1 日，全部 39 个计数站一起运行，2026 年 12 月 16 日用当时的构建测得。<b>用 12 月 21 日的构建，只用 OpenStreetMap 的吻合度是 67.8 %（64.7 到 70.9 %），加上城市的车道表、没有任何手工连接是 94.9 %（94.5 到 95.3 %）。</b>">')

    # the pipeline: the steps, and the chart of that run
    swap('The numbers are those of that one run: the counts of 1 December 2026, seed 1.',
         "They and the chart below show one run: the counts of 1 December 2026, seed 1, on the build before December's three lane rules.")
    swap('数字来自同一次运行：2026 年 12 月 1 日的计数，随机种子 1。',
         '画面和下面的图来自同一次运行：2026 年 12 月 1 日的计数，随机种子 1，用的是 12 月三条车道规则之前的构建。')
    cut('<!--pipe-->', '<!--/pipe-->', '<!--pipe-->' + PIPE)
    swap('at station 0296911 this run, on the network from OpenStreetMap alone, let 8,624 of 14,515 counted vehicles onto the section, because the middle lane of its approach leads nowhere.',
         'at station 0296911, on the network from OpenStreetMap alone, the middle lane of the approach leads nowhere.')
    swap('在计数站 0296911，这次运行用的是只靠 OpenStreetMap 建出的路网，14,515 辆计数车辆里只有 8,624 辆驶上了断面，因为它进口道的中间车道没有去向。',
         '在计数站 0296911，这次运行用的是只靠 OpenStreetMap 建出的路网，它进口道的中间车道没有去向。')

    # how close the twin is comes next; the comparison of three networks stays, marked as the earlier build
    quality = '<section class="text" style="padding-top:0">\n<div class="eyebrow" data-zh="路网质量">'
    swap(quality, CLOSE + '\n\n' + quality)
    head = '<div class="tw"><table>\n<tr><th></th><th>ASTRA</th>'
    swap(head, EARLIER + '\n' + head.replace('<th>ASTRA</th>', _t('th', 'ASTRA, earlier build', 'ASTRA，较早的构建')))
    swap('What the table shows: the number of lanes', 'What the table shows for that earlier build: the number of lanes')
    swap('这张表说明了什么：', '对这个较早的构建，这张表说明了什么：')
    swap('they are not harmless: the one defect that cost two points on the 39 sections below sat in such a chain on a main road.',
         'they are not harmless: one missing connection in such a chain on a main road cost two points at the 39 sections (97.1 against 99.0 % passed, five seeds, the same earlier build with the city\'s lane connections).')
    swap('而且并非无害：下面 39 个断面上损失两个百分点的那一处缺陷，就在主干道上这样一串短路段里。',
         '而且并非无害：主干道上这样一串短路段里缺少的一处连接，让 39 个断面损失了两个百分点（通过率 97.1 % 对 99.0 %，五个种子，同一较早的构建加上城市的车道连接数据）。')
    # the one-seed twin table and the table of the old build at the 39 stations are superseded
    cut('<h3 data-zh="数字孪生：同一天的计数">', '<pre>netconvert', _t('p', 'The plain import was made with this command:', '直接导入使用的命令：', 'note') + '\n')
    return page
