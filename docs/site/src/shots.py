"""sumo-gui screenshots at the views of views.json. shots.py NAME NET_OR_RUN_DIR [TIME_S]
A run directory gives traffic at TIME_S; a .net.xml gives the empty network."""
import sys, shutil, json, os, subprocess
import sumolib, traci
import xml.etree.ElementTree as ET
name, src = sys.argv[1], sys.argv[2]; when = int(sys.argv[3]) if len(sys.argv) > 3 else None
W, H = 2560, 1600
tmp = f'/var/tmp/site2/{name}-run'; shutil.rmtree(tmp, ignore_errors=True)
if when is None:
    os.makedirs(tmp); netf = src; args = ['-n', netf]
else:
    shutil.copytree(src, tmp); netf = ET.parse(tmp + '/twin.sumocfg').getroot().find('input/net-file').get('value'); args = ['-c', tmp + '/twin.sumocfg']
net = sumolib.net.readNet(netf)
open(tmp + '/view.xml', 'w').write('<viewsettings><scheme name="real world"/><delay value="0"/></viewsettings>')
traci.start(['/root/ASTRA-build/.venv/bin/sumo-gui', *args, '--start', '--window-size', f'{W},{H}', '--gui-settings-file', tmp + '/view.xml', '--no-warnings', 'true'])
def shoot(tag):
    for view, (lon, lat, width) in json.load(open(os.environ.get('VIEWS','/var/tmp/site2/views.json'))).items():
        x, y = net.convertLonLat2XY(lon, lat); h = width * H / W
        traci.gui.setBoundary('View #0', x - width / 2, y - h / 2, x + width / 2, y + h / 2)
        traci.gui.screenshot('View #0', f'/var/tmp/site2/raw/{view}--{name}--{tag}.png', W, H)
        traci.simulationStep()
shoot('empty')
if when is not None:
    traci.simulationStep(when); shoot('traffic')
print('done', name, flush=True)
os._exit(0)
