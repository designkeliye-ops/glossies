"""Pack Glossies for the home-screen web app.

Reads the cards in learn/seed/*.json and their pictures in learn/pull/img/,
and writes learn/site/cards.json and learn/site/img/. Run it after new cards
are added, then push learn/site to GitHub.

    python3 -I learn/site/build.py
"""
import json, os, glob, shutil, subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
LEARN = os.path.dirname(HERE)
OUT_IMG = os.path.join(HERE, 'img')
os.makedirs(OUT_IMG, exist_ok=True)

cards, used = [], set()
for f in sorted(glob.glob(os.path.join(LEARN, 'seed', '*.json'))):
    try:
        d = json.load(open(f))
    except Exception:
        continue
    if not isinstance(d, dict) or not d.get('term') or str(d.get('id', '')).startswith('_'):
        continue
    src = os.path.join(LEARN, 'pull', 'img', d['id'] + '.jpg')
    if os.path.exists(src):
        name = d['id'] + '.jpg'
        dst = os.path.join(OUT_IMG, name)
        if not os.path.exists(dst) or os.path.getmtime(dst) < os.path.getmtime(src):
            # same size the artifact used: 900 px, jpeg 72
            subprocess.run(['sips', '-s', 'format', 'jpeg', '-s', 'formatOptions', '72', '-Z', '900', src, '--out', dst],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        d['img'] = 'img/' + name
        used.add(name)
    else:
        d['img'] = ''
    for c in d.get('cards', []) or []:
        c['img'] = ''
    d.pop('ask', None)          # no Ask in the home-screen app
    cards.append(d)

# keep what the morning robot added in the cloud (they have no seed file here)
try:
    seen = {c['id'] for c in cards}
    for c in json.load(open(os.path.join(HERE, 'cards.json'))):
        if c.get('bot') and c.get('id') not in seen:
            cards.append(c)
            if str(c.get('img', '')).startswith('img/'):
                used.add(c['img'][4:])
except (OSError, ValueError):
    pass

for c in json.load(open(os.path.join(HERE, 'stock.json'))) if os.path.exists(os.path.join(HERE, 'stock.json')) else []:
    if str(c.get('img', '')).startswith('img/'):  # pictures of glossies waiting in the stock
        used.add(c['img'][4:])

for name in os.listdir(OUT_IMG):  # pictures of removed cards
    if name not in used:
        os.remove(os.path.join(OUT_IMG, name))

with open(os.path.join(HERE, 'cards.json'), 'w') as fh:
    json.dump(cards, fh, ensure_ascii=False, separators=(',', ':'))
# stamp the page, so phones holding an old copy notice the new one
import re, time
page = os.path.join(HERE, 'index.html')
html = open(page).read()
stamp = time.strftime('%Y%m%d%H%M%S')
open(page, 'w').write(re.sub(r'<meta name="build" content="[^"]*">', f'<meta name="build" content="{stamp}">', html, count=1))
print(len(cards), 'cards,', len(used), 'pictures, build', stamp)
