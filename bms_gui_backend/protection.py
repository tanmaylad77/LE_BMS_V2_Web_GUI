"""Atomic Central PRMS payload and snapshot validation."""
import re

BASE_FIELDS = ('slcv', 'shcv', 'cnam', 'csam', 'dnam', 'dsam')
RAMP_FIELDS = ('ramp', 'dsoc', 'csoc')
TEMP_FIELDS = ('dstl', 'dsth', 'cstl', 'csth')
LEGACY_KEYS = tuple(k.upper() for k in (*BASE_FIELDS, "clcv", "chcv", "ccam", "dcam"))
LEGACY_TEMP_KEYS = tuple(k.upper() for k in (*TEMP_FIELDS, "dctl", "dcth", "cctl", "ccth"))
MAX_REV = 0xffffffff


def editable(profile, *, hard=False):
    fields = ('clcv', 'slcv', 'shcv', 'chcv', *BASE_FIELDS[2:]) if hard else BASE_FIELDS
    return fields + (TEMP_FIELDS if profile == 'v2' else ())


def integer(token):
    if not re.fullmatch(r'0|-?[1-9][0-9]{0,9}', token):
        raise ValueError('Settings require whole numbers in canonical decimal.')
    return int(token)


def validate(data, *, modern_limits=False):
    profile = data['profile']
    if profile not in ('v1', 'v2') or not 0 <= data['rev'] <= MAX_REV:
        raise ValueError('Invalid settings profile or revision.')
    if not 2500 <= data.get('clcv', 2500) < data['slcv'] < data['shcv'] < data.get('chcv', 3650) <= 3650:
        raise ValueError('Hard cutoffs must be within 2.500–3.650 V, with both taper thresholds strictly between them.')
    if 'clcv' in data and (data['clcv'] * 16 + 99) // 100 > data['chcv'] * 16 // 100:
        raise ValueError('Widen the cutoff range to include a representable pack voltage (0.1 V steps).')
    extended = 'ramp' in data
    if extended and (data['ramp'] not in (0, 1) or not 0 < data['dsoc'] < data['csoc'] < 10000):
        raise ValueError('Use increasing SoC thresholds strictly between 0 and 100%.')
    for normal, taper, ceiling in [('cnam', 'csam', 200), ('dnam', 'dsam', 250)]:
        limit = (300 if normal == 'cnam' else 400) if extended or modern_limits else (300 if profile == 'v2' else ceiling)
        if not 0 <= data[taper] < data[normal] <= limit:
            raise ValueError('Taper current must be below the normal limit and within controller bounds.')
    if profile == 'v2' and not (-20 < data['dstl'] < data['dsth'] < 55 and 0 < data['cstl'] < data['csth'] < 45):
        raise ValueError('Temperature thresholds must increase within the fixed cutoffs.')
    return data


def parse_payload(value, *, hard=False, modern_limits=False):
    profile, *items = value.split(':')
    keys = ('rev', *editable(profile, hard=hard))
    if len(items) == len(keys) + len(RAMP_FIELDS):
        keys += RAMP_FIELDS
    if len(keys) != len(items):
        raise ValueError('Incomplete protection settings.')
    return validate({'profile': profile, **dict(zip(keys, map(integer, items)))}, modern_limits=modern_limits)


def parse_snapshot(value):
    data = {}
    for item in value.split(','):
        key, sep, token = item.partition('=')
        if not sep or key in data:
            raise ValueError('Malformed protection settings.')
        data[key] = token if key == 'profile' else integer(token)
    profile = data.get('profile')
    fixed = dict(ccam=0, dcam=0, cmax=200 if profile == 'v1' else 300,
                 dmax=250 if profile == 'v1' else 300)
    if profile == 'v2':
        fixed.update(dctl=-20, dcth=55, cctl=0, ccth=45)
    ramp = RAMP_FIELDS if 'ramp' in data else ()
    if ramp:
        fixed.update(cmax=300, dmax=400)
    if (set(data) != {'profile', 'rev', 'fault', *ramp, *fixed, *editable(profile, hard=True)}
            or data['fault'] not in (0, 1) or any(data[key] != val for key, val in fixed.items())):
        raise ValueError('Invalid protection settings or cutoffs.')
    return validate(data)
