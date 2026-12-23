"""Glossies morning robot.

Runs in GitHub Actions every morning (see .github/workflows/daily.yml).
1. Picks new words: first any in queue.txt, then ones from this week's tech and AI news (web search).
2. Writes a glossy for each, in the same shape as the hand-made ones.
3. Finds a Wikipedia picture for each, shrinks it, saves it in img/.
4. Adds them to cards.json. The workflow then commits, and GitHub Pages republishes.

Needs the ANTHROPIC_API_KEY secret. Never print or log it.
Run locally without spending anything:  python3 bot/daily.py --dry
"""
import datetime
import io
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CARDS = os.path.join(HERE, 'cards.json')
QUEUE = os.path.join(HERE, 'queue.txt')
IMG = os.path.join(HERE, 'img')
N = int(os.environ.get('GLOSSIES_PER_DAY', '5'))      # moved from the stock into the deck each morning
BATCH = int(os.environ.get('GLOSSIES_PER_BATCH', '20'))  # written at half price when the stock runs low
LOW = 30                                                  # refill the stock below this
STOCK = os.path.join(HERE, 'stock.json')
PENDING = os.path.join(HERE, 'bot', 'pending.json')
MODEL = 'claude-opus-5-5'
UA = 'GlossiesBot/1.0 (personal learning app)'
TODAY = datetime.date.today().isoformat()

RULES = """You write "glossies": short learning cards about tech, AI, business and data words, for a product designer with no coding background.
Rules:
- Only concepts useful to a designer working in tech and AI. No plain English words. No niche jargon from one field (a drug-trial term, a chemistry term).
- General ideas from other fields are fine when they help think about tech (S-curves, regulatory capture).
- Example first, then the idea. Plain words, short sentences, one idea per sentence.
- Explain any technical word in brackets, or put it in "related".
- Never invent products, numbers, quotes or links. If you are not sure of a URL, leave it "". Mark a claim from a single source as "reported".
- The cards are public: no private company names or internal project names.
- British spelling is fine; no emoji."""

TRACKS = ['world', 'work', 'people', 'tricks', 'base']
TAGS = ['Around the World', 'Foundation', 'Writing', 'Your work', 'Claude tricks']

PICK_SCHEMA = {
    'type': 'object', 'additionalProperties': False, 'required': ['picks'],
    'properties': {'picks': {'type': 'array', 'items': {
        'type': 'object', 'additionalProperties': False,
        'required': ['term', 'track', 'why', 'source_url', 'source_title', 'source_who', 'source_date'],
        'properties': {
            'term': {'type': 'string'}, 'track': {'type': 'string', 'enum': TRACKS}, 'why': {'type': 'string'},
            'source_url': {'type': 'string'}, 'source_title': {'type': 'string'},
            'source_who': {'type': 'string'}, 'source_date': {'type': 'string'}}}}}}

S = {'type': 'string'}
CARD_SCHEMA = {
    'type': 'object', 'additionalProperties': False, 'required': ['cards'],
    'properties': {'cards': {'type': 'array', 'items': {
        'type': 'object', 'additionalProperties': False,
        'required': ['id', 'track', 'level', 'term', 'from', 'hook', 'plain', 'eli5', 'like', 'you', 'deeper',
                     'examples', 'uses', 'related', 'tags', 'picture'],
        'properties': {
            'id': S, 'track': {'type': 'string', 'enum': TRACKS},
            'level': {'type': 'string', 'enum': ['word', 'idea', 'big']},
            'term': S, 'from': S, 'hook': S, 'plain': S, 'eli5': S, 'like': S, 'you': S,
            'deeper': {'type': 'array', 'items': S},
            'examples': {'type': 'array', 'items': {'type': 'object', 'additionalProperties': False,
                                                    'required': ['name', 'what', 'url'],
                                                    'properties': {'name': S, 'what': S, 'url': S}}},
            'uses': {'type': 'array', 'items': S}, 'related': {'type': 'array', 'items': S},
            'tags': {'type': 'array', 'items': {'type': 'string', 'enum': TAGS}},
            'picture': S}}}}}

CARD_GUIDE = """Write one glossy per pick. Fields:
- id: kebab-case, short, unique. term: the short name (add the expansion in brackets for an acronym).
- from: where it came up, e.g. "The Verge · <headline>" or "Your queue".
- hook: a concrete everyday scene, 1-2 sentences, no definition yet.
- plain: 2-3 short sentences, what it is.
- eli5: 3-4 short sentences for someone who knows nothing about the field. First the background (what world this lives in and why it exists), then the idea with an everyday picture (a sandpit, a recipe card, a light switch), then why it matters. No jargon; explain any word a newcomer would not know.
- like: one comparison to design work.
- you: 1-2 sentences, what it means for a designer building AI products.
- deeper: 2-3 short paragraphs, one level deeper.
- examples: 1-3 real products or events; url only if certain, else "". For a news pick, the news source goes first.
- uses: 3-4 short places it is used. related: 3-5 words they will meet next.
- tags: 1-3 of the allowed tags. Add "Foundation" to any foundational word worth knowing anyway. News picks get "Around the World".
- picture: the title of an English Wikipedia article whose lead photo shows an everyday object or scene that matches the hook (e.g. "Walkie-talkie", "Conveyor belt"). Never a logo, a person or a company."""


def norm(t):
    return re.sub(r'[^a-z0-9]+', ' ', re.sub(r'\(.*?\)', '', str(t).lower())).strip()


def load():
    with open(CARDS) as fh:
        cards = json.load(fh)
    queue = []
    if os.path.exists(QUEUE):
        with open(QUEUE) as fh:
            queue = [l.strip() for l in fh if l.strip() and not l.lstrip().startswith('#')]
    return cards, queue


def ask_json(client, prompt, schema, tools=None, effort='medium'):
    """One request that returns JSON matching the schema. Handles web-search pauses and refusals."""
    messages = [{'role': 'user', 'content': prompt}]
    kw = dict(model=MODEL, max_tokens=32000, system=RULES,
              output_config={'effort': effort, 'format': {'type': 'json_schema', 'schema': schema}},
              betas=['server-side-fallback-2026-07-01'], fallbacks='default')
    if tools:
        kw['tools'] = tools
    with client.beta.messages.stream(messages=messages, **kw) as st:
        res = st.get_final_message()
    for _ in range(5):
        if res.stop_reason != 'pause_turn':
            break
        messages.append({'role': 'assistant', 'content': res.content})
        with client.beta.messages.stream(messages=messages, **kw) as st:
            res = st.get_final_message()
    if res.stop_reason == 'refusal':
        raise SystemExit('The model declined this request.')
    if res.stop_reason == 'max_tokens':
        raise SystemExit('Ran out of room before finishing; lower GLOSSIES_PER_DAY.')
    u = res.usage
    print(f'  tokens: in {u.input_tokens}, out {u.output_tokens}')
    texts = [b.text for b in res.content if b.type == 'text']
    for t in reversed(texts):
        try:
            return json.loads(t)
        except ValueError:
            pass
    return json.loads(''.join(texts))


def pick(client, queue, have_terms, n):
    tools = [{'type': 'web_search_20260318', 'name': 'web_search', 'max_uses': 8}]
    prompt = f"""Today is {TODAY}. Pick exactly {n} new words for glossies.
First take these words from the reader's own list, in order (skip any that break the rules): {json.dumps(queue[:n])}
About a third should come from tech, AI, design-tool and business news of the last 7 days: search the web, read the stories, and pick concepts the stories use that a designer should know (a technique, a pattern, a business idea, a kind of model or tool). Not product launches as such. The rest: foundations and ideas a designer working on AI products should know, mixed across AI, data, business and design practice.
Do NOT pick any of these, or close variants of them: {json.dumps(sorted(have_terms))}
For each pick give the track (world = news, base = foundation, work = design and product practice, tricks = clever ways to use Claude, people = from a writer's post), why it matters in one line, and the source story (url, title, publication or author, date). For a queue word with no story, leave the source fields "" and use track "base" or "work"."""
    return ask_json(client, prompt, PICK_SCHEMA, tools=tools)['picks'][:n]


def write_prompt(picks, examples):
    return f"""{CARD_GUIDE}

Two existing glossies, for tone and length:
{json.dumps(examples, ensure_ascii=False)}

The picks:
{json.dumps(picks, ensure_ascii=False)}"""


def wiki_picture(title, cid):
    """Lead photo of a Wikipedia article -> img/<id>.jpg. Returns (path, credit, creditUrl) or None."""
    from PIL import Image
    if not title:
        return None
    url = 'https://en.wikipedia.org/api/rest_v1/page/summary/' + urllib.parse.quote(title.replace(' ', '_'))
    try:
        req = urllib.request.Request(url, headers={'User-Agent': UA})
        info = json.load(urllib.request.urlopen(req, timeout=20))
        orig, thumb = info.get('originalimage') or {}, info.get('thumbnail') or {}
        if not orig.get('source') or re.search(r'\.svg', orig['source'], re.I) or orig.get('width', 0) < 320:
            return None
        tries = ([re.sub(r'/\d+px-', '/960px-', thumb['source'])] if thumb.get('source') and orig.get('width', 0) > 960 else []) + [orig['source']]
        raw = None
        for src in tries:
            try:
                raw = urllib.request.urlopen(urllib.request.Request(src, headers={'User-Agent': UA}), timeout=30).read()
                break
            except Exception:
                continue
        if not raw:
            return None
        im = Image.open(io.BytesIO(raw)).convert('RGB')
        im.thumbnail((900, 900))
        os.makedirs(IMG, exist_ok=True)
        path = os.path.join(IMG, cid + '.jpg')
        im.save(path, 'JPEG', quality=72, optimize=True)
        page = (info.get('content_urls') or {}).get('desktop', {}).get('page', '')
        return 'img/' + cid + '.jpg', 'Wikipedia · ' + info.get('title', title), page
    except Exception as e:  # a missing picture is fine: the card shows its letter
        print(f'  no picture for {cid}: {type(e).__name__}')
        return None


def jload(path, default):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def jsave(path, data):
    with open(path, 'w') as fh:
        json.dump(data, fh, ensure_ascii=False, separators=(',', ':'))


def submit(client, picks, cards):
    """Send the writing to the Batch API (half price, done within the day, usually within the hour)."""
    sample = [{k: v for k, v in c.items() if k not in ('img', 'credit', 'creditUrl', 'ask', 'order')}
              for c in cards if c.get('track') in ('world', 'base')][-2:]
    reqs = []
    for i in range(0, len(picks), 5):  # 5 glossies per request
        reqs.append({'custom_id': f'w{i // 5}', 'params': {
            'model': MODEL, 'max_tokens': 32000, 'system': RULES,
            'output_config': {'effort': 'medium', 'format': {'type': 'json_schema', 'schema': CARD_SCHEMA}},
            'messages': [{'role': 'user', 'content': write_prompt(picks[i:i + 5], sample)}]}})
    b = client.messages.batches.create(requests=reqs)
    jsave(PENDING, {'batch': b.id, 'picks': picks, 'sent': TODAY})
    print(f'Sent {len(picks)} words to the batch {b.id}.')


def collect(client, wait=0):
    """Fetch a finished batch. Returns the new glossies (without ids or pictures yet), or None if not ready."""
    pend = jload(PENDING, None)
    if not pend:
        return None
    end = time.time() + wait
    while True:
        b = client.messages.batches.retrieve(pend['batch'])
        if b.processing_status == 'ended' or time.time() > end:
            break
        time.sleep(30)
    if b.processing_status != 'ended':
        print('Batch still writing; next run collects it.')
        return None
    made = []
    for r in client.messages.batches.results(pend['batch']):
        if r.result.type != 'succeeded':
            print(f'  {r.custom_id}: {r.result.type}')
            continue
        m = r.result.message
        u = m.usage
        print(f'  {r.custom_id}: in {u.input_tokens}, out {u.output_tokens} (half price)')
        if m.stop_reason in ('refusal', 'max_tokens'):
            print(f'  {r.custom_id}: {m.stop_reason}, skipped')
            continue
        try:
            made += json.loads(next(b.text for b in m.content if b.type == 'text'))['cards']
        except (StopIteration, ValueError, KeyError):
            print(f'  {r.custom_id}: unreadable, skipped')
    os.remove(PENDING)
    return made, pend['picks']


def finish(made, picks, taken_ids, have):
    """Give new glossies ids, sources and pictures."""
    src_by = {norm(p['term']): p for p in picks}
    out = []
    for c in made:
        k = norm(c.get('term', ''))
        if not k or k in have:
            continue
        cid = re.sub(r'[^a-z0-9-]+', '-', str(c.get('id', '')).lower()).strip('-')[:60] or 'g-' + str(int(time.time()))
        while cid in taken_ids:
            cid += '-2'
        c['id'] = cid
        c['bot'] = True
        p = src_by.get(k)
        if p and p.get('source_url', '').startswith('https://'):
            c['src'] = {'who': p['source_who'], 'title': p['source_title'], 'url': p['source_url'], 'date': p['source_date']}
        pic = wiki_picture(c.pop('picture', ''), cid) or wiki_picture(re.sub(r'\s*\(.*\)', '', c['term']), cid)
        if pic:
            c['img'], c['credit'], c['creditUrl'] = pic
        time.sleep(2)
        out.append(c)
        have.add(k)
        taken_ids.add(cid)
    return out


def main(dry=False):
    cards, queue = load()
    stock = jload(STOCK, [])
    if dry:
        print(f'{len(cards)} cards, {len(stock)} in stock, pending {bool(jload(PENDING, None))}, queue {queue[:BATCH]}; dry run.')
        return
    import anthropic
    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
    have = {norm(c.get('term', '')) for c in cards + stock}
    ids = {c.get('id') for c in cards + stock}

    def gather(wait):
        got = collect(client, wait)
        if got:
            stock.extend(finish(*got, ids, have))
            print(f'Stock now {len(stock)}.')

    gather(0)
    if len(stock) < LOW and not jload(PENDING, None):
        print('Picking words…')
        pend_terms = [c.get('term', '') for c in cards + stock]
        picks = [p for p in pick(client, queue, pend_terms, BATCH) if norm(p['term']) not in have]
        if picks:
            submit(client, picks, cards)
    if len(stock) < N and jload(PENDING, None):
        gather(12 * 60)  # first day: wait for the batch, up to 12 minutes

    # move today's glossies from the stock into the deck: your list first, then news, then oldest
    mine = {norm(q) for q in queue}
    stock.sort(key=lambda c: (norm(c.get('term', '')) not in mine, c.get('track') != 'world'))
    today, rest = stock[:N], stock[N:]
    top = {t: max([c.get('order') or 0 for c in cards if c.get('track') == t] or [0]) for t in TRACKS}
    for c in today:
        top[c['track']] = top.get(c['track'], 0) + 1
        c['order'] = top[c['track']]
        c['added'] = TODAY
        cards.append(c)
    jsave(CARDS, cards)
    jsave(STOCK, rest)
    used = {norm(c['term']) for c in today + rest}
    if os.path.exists(QUEUE):
        with open(QUEUE) as fh:
            lines = fh.readlines()
        with open(QUEUE, 'w') as fh:
            fh.writelines(l for l in lines if l.lstrip().startswith('#') or not any(norm(l) and norm(l) in u for u in used))
    print('Added today:', ', '.join(c['term'] for c in today) or 'nothing', f'| left in stock: {len(rest)}')


if __name__ == '__main__':
    main(dry='--dry' in sys.argv)
