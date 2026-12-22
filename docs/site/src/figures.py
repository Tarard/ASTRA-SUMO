"""Last step of build_page.py: the twin's figures as README.md and docs/experiment-log.md give them.

The twin tables and the run figures of the first page came from a build that has been superseded. This step takes them
out and writes the current ones; the comparison of three networks stays, marked as the earlier build, until it is
measured again. Every number of the twin below stands in README.md (section "Hamburg Digital Twin") or in
docs/experiment-log.md; change them there first.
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
    _t('p', "The city counts 39 road sections in this area, and it also counts single lanes at signals. Those lanes were kept out of the fit; 56 whole road sections among them share nothing with a station.",
       '城市在这片区域有 39 个计数断面，另外还统计信号路口的单条车道。这些车道没有参与拟合；其中 56 个完整的道路断面与任何计数站都没有共用的数据。'),
    _table([('Hourly traffic at the 56 sections, 1 December 2026, five seeds', '56 个断面的每小时流量，2026 年 12 月 1 日，五个种子'),
            ('Hourly error (WAPE)', '每小时误差（WAPE）'), ('Total', '总量')], [
        [('Twin for traffic volumes, <code>fit_method: whole_trips</code>', '交通量孪生，<code>fit_method: whole_trips</code>'),
         ('39.0 % (37.9 to 40.2 %)', '39.0 %（37.9 到 40.2 %）'), '-4.2 %'],
        [('Twin with calibrators, <code>fit_method: calibrators</code>', '带校准器的孪生，<code>fit_method: calibrators</code>'),
         ('63.0 % (62.3 to 64.0 %)', '63.0 %（62.3 到 64.0 %）'), '-57.6 %'],
        [("A guess without a simulation: the stations' mean per lane, by road class", '不做仿真的猜测：按道路等级取计数站的每车道平均值'), '55.6 %', '+32.6 %'],
        [('The same sections one week later', '同样的断面，一周之后'), '9.7 %', '+2.5 %']]),
    _t('p', '<b>The volume twin beats the guess at these sections, not everywhere, and it is still far from a real day.</b> It gives volumes, not queues or travel times: junctions hold almost nobody back there. The twin with calibrators meets its stations, because a calibrator holds the count on each of them, and loses the traffic between them.',
       '<b>交通量孪生在这些断面上比猜测更接近，但并非处处如此，而且离真实的一天仍然很远。</b>它给出的是交通量，不是排队或行程时间：在那里路口几乎不会拦住任何车。带校准器的孪生能满足计数站，是因为每个站上都有校准器强制计数；站与站之间的车流则丢失了。'),
    _table([('Counting stations left out in turn: hourly error of the volumes', '把计数站轮流留出：流量的每小时误差'),
            ('Volume twin, its fitted routes', '交通量孪生（拟合路径）'), ('Guess by road class', '按道路等级的猜测')], [
        [('Hamburg, the 39 stations, 1 December 2026: no lead', '汉堡，39 个计数站，2026 年 12 月 1 日：没有领先'), '45.7 %', '46.9 %'],
        [('Paris, 24 November 2026, same settings: far worse', '巴黎，2026 年 11 月 24 日，同样的设置：差得多'), '80.2 %', '39.8 %']]),
    _t('p', 'One seed; these are the volumes of the fitted routes, before any simulation. The mean of all counted roads together is a better guess still for Hamburg, 44.5 %. In Paris the simulated runs stood in gridlock from the morning. Do not trust the volume twin in a new city without this check. Counts of Paris: Ville de Paris, Direction de la Voirie et des Déplacements, ODbL.',
       '一个随机种子；这里是拟合路径的流量，尚未仿真。在汉堡，把所有计数道路合在一起取平均是更好的猜测，误差 44.5 %。在巴黎，仿真从早晨起就锁死。在一个新城市里，没有做过这项检查，就不要相信交通量孪生。巴黎的计数数据：Ville de Paris, Direction de la Voirie et des Déplacements，ODbL。', 'note'),
    _t('p', 'A microscopic run that drives the whole trips locks in the morning peak, so queues and travel times of the whole area are not available yet. These figures were made before long runs of zeros were read as unknown, which drops one of the 56 sections and the evening of another.',
       '让车辆走完整个行程的微观仿真会在早高峰锁死，所以整片区域的排队和行程时间目前还给不出。这些数字是在“长时间连续为零按未知处理”之前得到的；那条规则会去掉 56 个断面中的一个，以及另一个断面的晚间。', 'note'),
    _t('h3', "At the stations, with the city's open data", '在计数站上，用上城市的开放数据'),
    _table([('All 39 counted sections of the area, 1 December 2026, five seeds', '全部 39 个计数断面，2026 年 12 月 1 日，五个种子'),
            ('Counted vehicles that came onto their section', '驶上其计数断面的计数车辆占比'),
            ('Mean absolute error, vehicles per 15 minutes (mean count 118)', '平均绝对误差，辆 / 15 分钟（平均计数 118）')], [
        [("ASTRA's build as it comes", 'ASTRA 的默认构建'), ('96.1 % (95.7 to 96.5 %)', '96.1 %（95.7 到 96.5 %）'), '5.8'],
        [("with the city's lane connections", '加上汉堡市的车道连接数据'), ('99.1 % (99.0 to 99.1 %)', '99.1 %（99.0 到 99.1 %）'), '2.2']]),
    _t('p', "Every one of these sections is enforced by a calibrator, so this is no validation: it shows what the network can carry. Both rows were made while a calibrator took only the 60 most used of its onward routes; without that limit ASTRA's build as it comes passes 97.2 % (96.7 to 97.6 %).",
       '这些断面全部由校准器强制，所以这不是验证：它说明的是路网能承载多少。两行都是在校准器只取最常用的 60 条后续路径时得到的；去掉这个限制后，ASTRA 的默认构建通过 97.2 %（96.7 到 97.6 %）。', 'note'),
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
         "Mean and range of five seeds, 1 December 2026, all 39 stations in the run, on the build before December's three lane rules.</p>")
    swap('数字为五个种子的均值与范围，2026 年 12 月 1 日，全部 39 个计数站一起运行。">',
         '数字为五个种子的均值与范围，2026 年 12 月 1 日，全部 39 个计数站一起运行，用的是 12 月三条车道规则之前的构建。">')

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
