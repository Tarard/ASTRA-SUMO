"""The zoom levels: from the whole area to one junction group. Prints views.json."""
import json
C0, J = (9.9813, 53.5563), (9.9688, 53.5511)
W = [4400, 2400, 1300, 700, 380]
v = {}
for i, w in enumerate(W):
    f = (w - W[-1]) / (W[0] - W[-1])
    v[f'z{i}'] = [J[0] + (C0[0] - J[0]) * f, J[1] + (C0[1] - J[1]) * f, w]
json.dump(v, open('/var/tmp/site/views.json', 'w'), indent=1); print(v)
