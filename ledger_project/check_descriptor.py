"""Formula fixtures ONLY. Never feeds future samples into an agent."""
import argparse,json
from core import price_at,dec
ap=argparse.ArgumentParser(); ap.add_argument('descriptor'); a=ap.parse_args()
m=json.load(open(a.descriptor)); m=m.get('model',m)
for days,expected in [(0,'67000.36767791'),(30,'69404.90274610'),(365,'91475.89718627')]:
    actual=dec(price_at(m,'BTC',m['epoch_unix']+days*86400))
    if abs(actual-dec(expected))>dec('0.00000001'): raise SystemExit(f'FAIL day {days}: {actual}. These fixtures apply ONLY to the course default descriptor.')
    print(f'PASS default-descriptor BTC day {days}: {actual}')
