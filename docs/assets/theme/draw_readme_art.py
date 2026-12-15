"""Draws the README art of ASTRA as SVG: logo, banner, framework diagram, three section icons.
draw.py OUT_DIR   (pure Python; a browser or any SVG renderer turns the files into PNG)"""
import math, sys, pathlib
OUT = pathlib.Path(sys.argv[1]); OUT.mkdir(parents=True, exist_ok=True)
SANS = "Inter, -apple-system, 'SF Pro Display', 'Helvetica Neue', 'Segoe UI', Arial, sans-serif"
MONO = "'SF Mono', ui-monospace, 'DejaVu Sans Mono', Menlo, Consolas, monospace"
THEMES = {
 'light': dict(ink='#1d1d1f', sub='#6e6e73', faint='#a1a8a4', panel='#f4f9f6', card='#ffffff', line='#dfe9e3', tint='#e9f7ef',
               tint2='#d6f0e1', accent='#2fa56f', deep='#17694a', chip='#f2f6f4', shadow='0.10', bg='#ffffff', net='#cfe9db'),
 'dark':  dict(ink='#f5f5f7', sub='#a1a1a6', faint='#6e6e73', panel='#111614', card='#1a211e', line='#2a3530', tint='#17302a',
               tint2='#1d3d33', accent='#6fdca6', deep='#a8efcb', chip='#222b27', shadow='0.45', bg='#0d1110', net='#1f3a30'),
}
def squircle(cx, cy, r, n=5.0, k=96):
    pts = []
    for i in range(k):
        t = 2 * math.pi * i / k; c, s = math.cos(t), math.sin(t)
        pts.append((cx + r * math.copysign(abs(c) ** (2 / n), c), cy + r * math.copysign(abs(s) ** (2 / n), s)))
    return 'M' + ' L'.join(f'{x:.2f},{y:.2f}' for x, y in pts) + 'Z'
def sparkle(cx, cy, r, w=0.16):
    """Four-point star with concave sides."""
    q = r * w
    return (f'M{cx},{cy-r} Q{cx+q},{cy-q} {cx+r},{cy} Q{cx+q},{cy+q} {cx},{cy+r} '
            f'Q{cx-q},{cy+q} {cx-r},{cy} Q{cx-q},{cy-q} {cx},{cy-r}Z')
def logo_body(uid='l'):
    """512x512: a road that runs to its vanishing point (the letter A), a star where it ends."""
    dashes = ''.join(f'<rect x="{256-w/2:.1f}" y="{y0}" width="{w}" height="{y1-y0}" rx="{w/2:.1f}" fill="url(#{uid}g2)"/>'
                     for y0, y1, w in [(372, 418, 17), (312, 346, 13), (266, 290, 10), (231, 249, 7.5), (205, 218, 5.5)])
    return f'''<defs>
<linearGradient id="{uid}g1" x1="0" y1="0" x2="0.35" y2="1"><stop offset="0" stop-color="#d9f6e6"/><stop offset="0.55" stop-color="#9fe3c0"/><stop offset="1" stop-color="#5fca98"/></linearGradient>
<linearGradient id="{uid}g2" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#8fdcb6"/><stop offset="1" stop-color="#3fb682"/></linearGradient>
<radialGradient id="{uid}g3" cx="0.5" cy="0.24" r="0.42"><stop offset="0" stop-color="#ffffff" stop-opacity="0.85"/><stop offset="1" stop-color="#ffffff" stop-opacity="0"/></radialGradient>
<linearGradient id="{uid}g4" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#ffffff"/><stop offset="1" stop-color="#ffffff" stop-opacity="0.90"/></linearGradient>
<filter id="{uid}f1" x="-30%" y="-30%" width="160%" height="160%"><feGaussianBlur stdDeviation="9"/></filter>
<clipPath id="{uid}c"><path d="{squircle(256,256,236)}"/></clipPath></defs>
<path d="{squircle(256,256,236)}" fill="url(#{uid}g1)"/>
<g clip-path="url(#{uid}c)">
<rect width="512" height="512" fill="url(#{uid}g3)"/>
<path d="M232,186 Q256,150 280,186 L392,452 Q396,466 380,466 L132,466 Q116,466 120,452 Z" fill="url(#{uid}g4)"/>
{dashes}
<path d="{sparkle(256,124,74)}" fill="#ffffff" opacity="0.55" filter="url(#{uid}f1)"/>
<path d="{sparkle(256,124,66)}" fill="#ffffff"/>
<path d="{sparkle(352,92,22)}" fill="#ffffff" opacity="0.95"/>
<path d="{sparkle(170,150,13)}" fill="#ffffff" opacity="0.85"/>
</g>'''
def svg(w, h, body, extra=''):
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" {extra}>{body}</svg>\n'
def text(x, y, s, size, fill, weight=400, anchor='start', font=SANS, ls=0, op=1):
    s = s.replace('&', '&amp;')
    return (f'<text x="{x}" y="{y}" font-family="{font}" font-size="{size}" font-weight="{weight}" fill="{fill}" '
            f'text-anchor="{anchor}" letter-spacing="{ls}" opacity="{op}">{s}</text>')
def shadow(T, uid='s', dy=10, blur=18):
    return (f'<filter id="{uid}" x="-20%" y="-20%" width="140%" height="150%"><feDropShadow dx="0" dy="{dy}" stdDeviation="{blur}" '
            f'flood-color="#0b3d2a" flood-opacity="{T["shadow"]}"/></filter>')

def logo():
    (OUT / 'astra-logo.svg').write_text(svg(512, 512, logo_body()), encoding='utf-8')

def banner(name):
    T = THEMES[name]; W, H = 1600, 560
    import random; rnd = random.Random(7)
    # a faint street network behind the mark: a few long curves and their nodes
    net = ''
    for i in range(9):
        y = 40 + i * 62 + rnd.uniform(-14, 14); a = rnd.uniform(-70, 70); b = rnd.uniform(-70, 70)
        net += f'<path d="M-20,{y:.0f} C400,{y+a:.0f} 1100,{y+b:.0f} 1620,{y+rnd.uniform(-40,40):.0f}" fill="none" stroke="{T["net"]}" stroke-width="2"/>'
    for i in range(11):
        x = 60 + i * 150 + rnd.uniform(-30, 30); a = rnd.uniform(-90, 90)
        net += f'<path d="M{x:.0f},-20 C{x+a:.0f},180 {x-a:.0f},380 {x+rnd.uniform(-60,60):.0f},580" fill="none" stroke="{T["net"]}" stroke-width="2"/>'
    body = f'''<defs>{shadow(T,'bs',14,22)}
<radialGradient id="bfade" cx="0.5" cy="0.5" r="0.62"><stop offset="0" stop-color="{T["bg"]}" stop-opacity="1"/><stop offset="0.55" stop-color="{T["bg"]}" stop-opacity="0.92"/><stop offset="1" stop-color="{T["bg"]}" stop-opacity="0.25"/></radialGradient>
<linearGradient id="bbg" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{T["bg"]}"/><stop offset="1" stop-color="{T["panel"]}"/></linearGradient>
<clipPath id="bclip"><rect width="{W}" height="{H}" rx="40"/></clipPath></defs>
<g clip-path="url(#bclip)"><rect width="{W}" height="{H}" fill="url(#bbg)"/>{net}<rect width="{W}" height="{H}" fill="url(#bfade)"/></g>
<rect x="1" y="1" width="{W-2}" height="{H-2}" rx="40" fill="none" stroke="{T["line"]}" stroke-width="2"/>
<g transform="translate(722,72) scale(0.3047)" filter="url(#bs)">{logo_body('b')}</g>
{text(W/2+9, 352, 'ASTRA', 92, T['ink'], 650, 'middle', ls=18)}
{text(W/2, 412, 'Automated Simulation of TRAnsportation networks for SUMO', 27, T['sub'], 400, 'middle', ls=0.2)}
{text(W/2, 478, 'BUILD   ·   CALIBRATE   ·   SIMULATE', 17, T['accent'], 600, 'middle', ls=4)}'''
    (OUT / f'astra-banner-{name}.svg').write_text(svg(W, H, body), encoding='utf-8')

def framework(name):
    T = THEMES[name]; W, H = 1600, 870
    o = [f'<defs>{shadow(T,"cs",8,16)}{shadow(T,"ps",4,8)}'
         f'<marker id="ah" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="9" markerHeight="9" orient="auto-start-reverse">'
         f'<path d="M1.5,1.5 L8.5,5 L1.5,8.5" fill="none" stroke="{T["accent"]}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></marker></defs>',
         f'<rect width="{W}" height="{H}" rx="44" fill="{T["panel"]}"/>']
    card = lambda x, y, w, h, r=28, fill=None, f='cs': o.append(
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{fill or T["card"]}" stroke="{T["line"]}" stroke-width="1.5" filter="url(#{f})"/>')
    flat = lambda x, y, w, h, r=18, fill=None, stroke=None: o.append(
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{fill or T["tint"]}"' + (f' stroke="{stroke}" stroke-width="1.5"' if stroke else '') + '/>')
    t = lambda *a, **k: o.append(text(*a, **k))
    arrow = lambda d, both=False: o.append(f'<path d="{d}" fill="none" stroke="{T["accent"]}" stroke-width="2.4" stroke-linecap="round" marker-end="url(#ah)"' + (' marker-start="url(#ah)"' if both else '') + '/>')
    eyebrow = lambda x, y, s: t(x, y, s, 14, T['accent'], 650, ls=2.2)
    def rows(x, y, w, items, step=66):
        for i, (a, b) in enumerate(items):
            yy = y + i * step
            if i: o.append(f'<line x1="{x}" y1="{yy-22}" x2="{x+w}" y2="{yy-22}" stroke="{T["line"]}" stroke-width="1.5"/>')
            o.append(f'<circle cx="{x+7}" cy="{yy-1}" r="5" fill="{T["accent"]}"/>')
            t(x + 26, yy + 5, a, 19, T['ink'], 550)
            t(x + 26, yy + 29, b, 15, T['sub'])
    # the person, top
    card(602, 34, 396, 62, 31, f='ps')
    o.append(f'<circle cx="640" cy="57" r="7" fill="none" stroke="{T["accent"]}" stroke-width="2.4"/><path d="M627,80 Q640,62 653,80" fill="none" stroke="{T["accent"]}" stroke-width="2.4" stroke-linecap="round"/>')
    t(668, 72, 'A task in plain language', 20, T['ink'], 550)
    arrow('M800,104 L800,136')
    # left: inputs
    card(48, 240, 340, 290)
    eyebrow(80, 284, 'OPEN DATA')
    rows(80, 330, 276, [('OpenStreetMap', 'a place, a bbox or an OSM file'), ('Detector counts', 'observations on the network'), ('Signal states', 'optional')])
    arrow('M396,385 L440,385')
    # centre: the plugin
    card(448, 144, 704, 566, 34)
    eyebrow(484, 190, 'ASTRA PLUGIN')
    flat(484, 210, 632, 132)
    t(512, 250, 'Agent', 22, T['ink'], 600); t(584, 250, 'reads the task, follows a skill, calls commands', 16, T['sub'])
    for i, s in enumerate(['astra-build', 'astra-calibrate', 'astra-simulate', 'astra-report']):
        x = 506 + i * 148
        o.append(f'<rect x="{x}" y="276" width="144" height="40" rx="20" fill="{T["card"]}" stroke="{T["line"]}" stroke-width="1.5"/>')
        t(x + 72, 301, s, 13.5, T['deep'], 500, 'middle', font=MONO)
    arrow('M800,350 L800,374')
    flat(484, 382, 632, 58, 16, fill=T['chip'])
    t(642, 418, 'astra', 17, T['deep'], 500, 'middle', font=MONO); t(672, 418, 'command line', 16.5, T['sub'])
    o.append(f'<line x1="800" y1="396" x2="800" y2="426" stroke="{T["line"]}" stroke-width="1.5"/>')
    t(872, 418, 'astra-sumo', 17, T['deep'], 500, 'middle', font=MONO); t(926, 418, 'MCP server', 16.5, T['sub'])
    arrow('M800,448 L800,472')
    for i, (a, b, c) in enumerate([('Build', 'OSM to a', 'reviewable network'), ('Calibrate', 'demand from', 'detector counts'), ('Twin', 'replay and', 'comparison')]):
        x = 484 + i * 220
        flat(x, 480, 192, 124, 20, fill=T['card'], stroke=T['tint2'])
        o.append(f'<circle cx="{x+30}" cy="{516}" r="13" fill="{T["tint2"]}"/>'); t(x + 30, 521.5, str(i + 1), 14.5, T['deep'], 650, 'middle')
        t(x + 52, 523, a, 21, T['ink'], 600); t(x + 20, 558, b, 15.5, T['sub']); t(x + 20, 580, c, 15.5, T['sub'])
        if i < 2: arrow(f'M{x+198},542 L{x+214},542')
    flat(484, 622, 632, 54, 16, fill=T['tint'])
    t(800, 656, 'Review at each stage', 18, T['deep'], 600, 'middle')
    # right: SUMO and outputs
    card(1212, 144, 340, 196)
    eyebrow(1244, 190, 'ECLIPSE SUMO')
    for i, s in enumerate(['netconvert', 'sumo', 'netedit']):
        x = 1244 + [0, 122, 196][i]; w = [112, 64, 86][i]
        o.append(f'<rect x="{x}" y="214" width="{w}" height="40" rx="20" fill="{T["chip"]}"/>'); t(x + w / 2, 239, s, 14.5, T['deep'], 500, 'middle', font=MONO)
    t(1244, 292, 'builds, runs and shows', 15.5, T['sub']); t(1244, 314, 'the network and the traffic', 15.5, T['sub'])
    arrow('M1160,242 L1204,242', both=True)
    card(1212, 380, 340, 330)
    eyebrow(1244, 424, 'OUTPUTS')
    rows(1244, 468, 276, [('Network', 'master and per-mode layers'), ('Audits and review page', 'with the project record'), ('Fitted demand', 'and the fit report'), ('Replay', 'and comparison reports')], step=62)
    arrow('M1160,545 L1204,545')
    # the person again, bottom
    arrow('M800,718 L800,750')
    card(480, 758, 640, 62, 31, f='ps')
    o.append(f'<path d="M514,789 l8,8 l15,-17" fill="none" stroke="{T["accent"]}" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"/>')
    t(552, 796, 'A person reviews: every open question stays a review gate', 18.5, T['ink'], 550)
    (OUT / f'astra-framework-{name}.svg').write_text(svg(W, H, ''.join(o)), encoding='utf-8')

def icons():
    T = THEMES['light']; a = T['accent']
    st = f'fill="none" stroke="{a}" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"'
    bodies = {
     'build': f'<path d="M30,84 L60,60 L92,70 M60,60 L54,30" {st}/>' + ''.join(f'<circle cx="{x}" cy="{y}" r="8" fill="#fff" stroke="{a}" stroke-width="5"/>' for x, y in [(30, 84), (60, 60), (92, 70), (54, 30)]),
     'calibrate': f'<path d="M24,74 C40,74 42,40 60,40 S80,66 96,58" {st}/>' + ''.join(f'<circle cx="{x}" cy="{y}" r="5.5" fill="{a}"/>' for x, y in [(34, 62), (60, 34), (84, 68)]) + f'<path d="M24,94 L96,94" {st} opacity="0.35"/>',
     'simulate': f'<circle cx="60" cy="60" r="36" {st}/><path d="M51,44 L77,60 L51,76 Z" fill="{a}" stroke="{a}" stroke-width="5" stroke-linejoin="round"/>',
    }
    for k, b in bodies.items():
        body = f'<path d="{squircle(60,60,56)}" fill="#e9f7ef"/>' + b
        (OUT / f'icon-{k}.svg').write_text(svg(120, 120, body), encoding='utf-8')

logo(); icons()
for n in THEMES: banner(n); framework(n)
