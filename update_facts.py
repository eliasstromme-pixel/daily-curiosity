#!/usr/bin/env python3
"""Add compact Norwegian facts from openly downloadable scientific data.
No AI, paid API, API key, or copied news article text. Python standard library only.
"""
import argparse
import csv
import datetime as dt
import gzip
import io
import json
import math
import re
import sys
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

BANK = Path(__file__).resolve().with_name('facts.json')
OEC = 'https://raw.githubusercontent.com/OpenExoplanetCatalogue/oec_gzip/master/systems.xml.gz'
OEC_SOURCE = 'https://github.com/OpenExoplanetCatalogue/open_exoplanet_catalogue'
USGS = 'https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/4.5_month.csv'
MAX_DOWNLOAD = 32 * 1024 * 1024


def fetch(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'DailyCuriosity/3.0 (weekly educational data update)'})
    with urllib.request.urlopen(req, timeout=35) as response:
        data = response.read(MAX_DOWNLOAD + 1)
    if len(data) > MAX_DOWNLOAD:
        raise ValueError('Download exceeds size limit')
    return data


def normalize(text):
    return ' '.join(re.findall(r'\w+', unicodedata.normalize('NFKC', text).casefold()))


def valid(f):
    return isinstance(f, dict) and all(isinstance(f.get(k), str) and f[k].strip() for k in ('category','text','source','url')) and 20 <= len(f['text']) <= 190 and f['url'].startswith('https://')


def number(el, tag):
    x = el.find(tag)
    if x is None or x.attrib.get('upperlimit') or x.attrib.get('lowerlimit'):
        return None
    try:
        v = float(x.text)
        return v if math.isfinite(v) else None
    except (ValueError, TypeError):
        return None


def norwegian(v, decimals=1):
    return f'{v:.{decimals}f}'.replace('.', ',').rstrip('0').rstrip(',') if decimals else str(round(v))


def planet_facts(xml_bytes, today):
    # Catalogue fields: period = days; radius = Jupiter equatorial radii.
    # The input may also contain candidate planets: explicitly require an established method,
    # a discovery year and no candidate/retraction flags in the name/description/list.
    root = ET.fromstring(xml_bytes)
    candidates = []
    for p in root.iter('planet'):
        name = (p.findtext('name') or '').strip()
        try:
            year = int(p.findtext('discoveryyear') or '')
        except ValueError:
            continue
        if not today.year - 1 <= year <= today.year or not re.fullmatch(r'[\w .+−-]{2,70}', name):
            continue
        lists = {(x.text or '').strip().casefold() for x in p.findall('list')}
        if 'confirmed planets' not in lists:
            continue
        desc = ' '.join([name, *lists]).casefold()
        if re.search(r'candidate|controversial|retracted|unconfirmed|false positive', desc):
            continue
        method = (p.findtext('discoverymethod') or '').lower().strip()
        if method not in {'transit','rv','timing','imaging','microlensing','radial velocity','astrometry'}:
            continue
        period = number(p, 'period')
        radius = number(p, 'radius')
        text = None
        score = 0
        if period is not None and 0.05 <= period < 1:
            text = f'Eksoplaneten {name}, oppdaget i {year}, bruker bare omtrent {norwegian(period*24)} jordtimer på én runde rundt stjernen sin.'
            score = 3 + (1-period)
        elif period is not None and 3650 <= period <= 100000:
            text = f'Eksoplaneten {name}, oppdaget i {year}, har en beregnet omløpstid på omtrent {norwegian(period/365.25)} jordår.'
            score = 2
        elif radius is not None and 1.65 <= radius <= 2.5:
            text = f'Eksoplaneten {name}, oppdaget i {year}, har en estimert radius omtrent {norwegian(radius)} ganger så stor som Jupiters.'
            score = 1
        if text:
            fact = {'category':'Forskningsfunn – verdensrommet','text':text,'source':'Open Exoplanet Catalogue','url':OEC_SOURCE,'auto_id':'oec:'+normalize(name),'discovery_year':year}
            if valid(fact): candidates.append((year,score,fact))
    return [f for _,_,f in sorted(candidates,key=lambda x:(x[0],x[1],x[2]['text']),reverse=True)]


def earthquake_facts(csv_text, today):
    # Deep earthquakes are interesting because they occur inside the mantle.
    # Only reviewed observations, no casualty reports or claims of new research.
    candidates=[]
    for row in csv.DictReader(io.StringIO(csv_text)):
        try:
            date=dt.date.fromisoformat(row['time'][:10]); depth=float(row['depth']); mag=float(row['mag']); event=row['id']
        except (KeyError,ValueError,TypeError):
            continue
        if not (0 <= (today-date).days <= 21 and 400<=depth<=750 and 4.5<=mag<6.0 and row.get('status')=='reviewed' and row.get('type')=='earthquake' and re.fullmatch(r'[a-zA-Z0-9_-]{4,50}',event)):
            continue
        text=f'Den {date.day}.{date.month}.{date.year} registrerte USGS et jordskjelv omtrent {round(depth)} km under jordoverflaten, dypt nede i mantelen.'
        f={'category':'Geologi – ny observasjon','text':text,'source':'USGS','url':f'https://earthquake.usgs.gov/earthquakes/eventpage/{event}/executive','auto_id':'usgs:'+event}
        if valid(f):candidates.append((depth,f))
    return [f for _,f in sorted(candidates,key=lambda x:x[0],reverse=True)]


def merge(bank, groups):
    seen_text = {normalize(f['text']) for f in bank}
    seen_id = {f.get('auto_id') for f in bank if f.get('auto_id')}
    # Bound repetitive automatic categories: max 100 planet facts and 24 deep earthquakes.
    additions=[]
    for candidates, prefix, weekly, overall in groups:
        count=sum(str(f.get('auto_id','')).startswith(prefix) for f in bank)
        added=0
        for f in candidates:
            if count+added>=overall or added>=weekly: break
            if not valid(f) or normalize(f['text']) in seen_text or f['auto_id'] in seen_id: continue
            seen_text.add(normalize(f['text']));seen_id.add(f['auto_id']); additions.append(f);added+=1
    return additions


def update(path, dry_run=False):
    data=json.loads(path.read_text(encoding='utf-8'))
    bank=data.get('facts') if isinstance(data,dict) else None
    if not isinstance(bank,list) or not bank or not all(valid(f) for f in bank):
        raise ValueError('Existing bank is not valid. No files changed.')
    today=dt.datetime.now(dt.timezone.utc).date()
    groups=[]; failures=0
    for label, fn, prefix, weekly, overall in [
        ('OEC',lambda:planet_facts(gzip.decompress(fetch(OEC)),today),'oec:',3,100),
        ('USGS',lambda:earthquake_facts(fetch(USGS).decode('utf-8-sig'),today),'usgs:',1,24),
    ]:
        try:
            candidates=fn(); groups.append((candidates,prefix,weekly,overall)); print(f'{label}: {len(candidates)} candidates')
        except Exception as e:
            failures+=1; print(f'{label}: skipped ({type(e).__name__}: {e})',file=sys.stderr)
    additions=merge(bank,groups)
    for f in additions: print(f"+ {f['text']}")
    if additions and not dry_run:
        data['facts']=bank+additions
        tmp=path.with_suffix('.json.tmp'); tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8'); tmp.replace(path)
    print(f'{len(additions)} additions; existing bank: {len(bank)}; dry run: {dry_run}')
    if failures==2: raise RuntimeError('Both downloads failed; bank left untouched.')


def self_test():
    today=dt.date(2026,12,25)
    xml=b'''<systems><system><star><planet><name>Test b</name><list>Confirmed planets</list><discoveryyear>2026</discoveryyear><discoverymethod>transit</discoverymethod><period>0.25</period></planet><planet><name>Candidate c</name><discoveryyear>2026</discoveryyear><discoverymethod>transit</discoverymethod><period>0.5</period></planet><planet><name>Old d</name><list>Confirmed planets</list><discoveryyear>2000</discoveryyear><discoverymethod>transit</discoverymethod><period>0.2</period></planet></star></system></systems>'''
    planets=planet_facts(xml,today)
    assert len(planets)==1 and '6 jordtimer' in planets[0]['text']
    eq=earthquake_facts('time,depth,mag,id,status,type\n2026-12-22T12:00:00Z,510.5,5.2,us12345,reviewed,earthquake\n2026-12-22T12:00:00Z,12,5.2,us99999,reviewed,earthquake\n',today)
    assert len(eq)==1 and '510 km' in eq[0]['text']
    assert len(merge([],[(planets,'oec:',3,100),(eq,'usgs:',1,24)]))==2
    assert merge(planets,[(planets,'oec:',3,100)])==[]
    assert merge([],[(planets,'oec:',0,100)])==[]
    assert not valid({'text':'short'})
    print('Self-test passed: filters, units, deduplication, caps and schema.')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run',action='store_true');parser.add_argument('--self-test',action='store_true');parser.add_argument('--bank',type=Path,default=BANK)
    args=parser.parse_args()
    if args.self_test:self_test()
    else:update(args.bank,args.dry_run)
