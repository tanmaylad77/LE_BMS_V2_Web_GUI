"""Additive Central protocol v2; unsolicited measurements are never transaction ACKs."""
import re
from .profiles import negotiated_profile

WRITE_CAPS = {'RTCT': 'txn_rtct', 'CAPA': 'txn_capa', 'PSOC': 'txn_psoc', 'SDIR': 'txn_sdir', 'PC10': 'txn_pc10', 'PCFG': 'txn_pcfg', 'OPER': 'txn_oper', 'PRMS': 'txn_prms', 'HPRM': 'txn_hprm'}


def fields(line, prefix, names):
    if not line.startswith(prefix):
        return None
    parts = line[len(prefix):].split(',')
    result = {}
    for part in parts:
        key, sep, value = part.partition('=')
        if not sep or key in result or key not in names or not value or len(value) > (512 if key == "caps" else 160):
            return None
        result[key] = value
    return result if set(result) == set(names) else None


def parse_identity(line, nonce):
    data = fields(line, 'OK+IDEN=', ('nonce', 'model', 'uid', 'boot', 'proto', 'fw', 'caps', 'last'))
    if not data or data['nonce'].lower() != nonce.lower() or data['proto'] != '2':
        return None
    if not re.fullmatch('[0-9a-fA-F]{12}', data['uid']) or not re.fullmatch('[0-9a-fA-F]{32}', data['boot']) or not re.fullmatch('[0-9a-fA-F]{16}', data['last']):
        return None
    caps = data['caps'].split('|')
    if 'id_nonce' not in caps or len(caps) != len(set(caps)) or not re.fullmatch('[a-zA-Z0-9_.-]{1,64}', data['fw']):
        return None
    if negotiated_profile(data['model'], set(caps)) is None:
        return None
    return {**data, 'uid':data['uid'].lower(), 'boot':data['boot'].lower(), 'last':int(data['last'], 16), 'caps':set(caps)}


def parse_ack(line, transaction):
    data = fields(line, 'OK+TXN1=', ('boot', 'id', 'key', 'status', 'ram', 'rtc', 'nvs', 'value', 'reason'))
    if not data or data['boot'].lower() != transaction['boot'] or data['id'].lower() != transaction['id'] or data['key'] != transaction['key']:
        return None
    requested = transaction['value']
    if data['key'] in {'PRMS', 'HPRM'}:
        scopes = (data['status'], data['ram'], data['rtc'], data['nvs'])
        if scopes == ('applied', 'verified', 'na', 'verified'):
            rev = int(requested.split(':')[1]) + 1
            return data if rev <= 0xffffffff and data['value'] == str(rev) and data['reason'] == 'ok' else None
        if data['value'] != '0':
            return None
        if scopes == ('uncertain', 'unchanged', 'na', 'unverified'):
            return data if data['reason'] in {'nvs_write_failed', 'nvs_readback_failed'} else None
        rejections = {'invalid_value', 'revision_conflict', 'revision_exhausted', 'inhibit_required', 'settings_fault',
                      'wrong_boot', 'id_conflict', 'zero_id', 'old_id', 'unsupported_key'}
        if scopes == ('rejected', 'unchanged', 'na', 'na') and data['reason'] in rejections:
            return data
        return None
    expected = int(requested.split(':')[0]) * int(requested.split(':')[2]) if transaction['key'] in {'PCFG', 'PC10'} else int(requested)
    ram_failure = data['key'] in {'CAPA', 'PSOC', 'SDIR', 'PCFG', 'PC10'} and data['status'] == 'uncertain' and data['ram'] == 'unverified' and data['rtc'] == 'na' and data['nvs'] == 'na' and data['reason'] == 'ram_readback_failed'
    rejected_geometry = data['key'] in {'PCFG', 'PC10'} and data['status'] == 'rejected' and data['ram'] in {'unchanged','na'} and data['rtc'] == 'na' and data['nvs'] == 'na' and data['value'] == '0'
    if not re.fullmatch('[0-9]{1,10}', data['value']) or int(data['value']) > 0xffffffff or not (ram_failure or rejected_geometry) and int(data['value']) not in ({expected, expected + 1} if data['key'] == 'RTCT' and data['status'] == 'applied' else {expected}):
        return None
    if data['status'] not in {'applied', 'partial', 'rejected', 'uncertain'} or data['ram'] not in {'verified', 'unverified', 'unchanged', 'na'} or data['rtc'] not in {'verified', 'unverified', 'na'} or data['nvs'] not in {'verified', 'unverified', 'na'} or not re.fullmatch('[a-zA-Z0-9_.|-]{1,96}', data['reason']):
        return None
    if data['key'] == 'OPER':
        if data['rtc'] != 'na' or data['nvs'] != 'na' or data['value'] != requested:
            return None
        if data['status'] == 'applied':
            return data if data['ram'] == 'verified' and data['reason'] == 'ok' else None
        return data if data['status'] == 'rejected' and data['ram'] == 'unchanged' else None
    if data['key'] == 'RTCT':
        if data['status'] == 'partial' or data['status'] == 'uncertain' and data['rtc'] != 'unverified' or data['ram'] != 'na' or data['nvs'] != 'na' or data['status'] == 'applied' and data['rtc'] != 'verified':
            return None
    else:
        if data['rtc'] != 'na' or data['status'] == 'applied' and (data['ram'] != 'verified' or data['nvs'] != 'verified') or data['status'] == 'partial' and (data['ram'] != 'verified' or data['nvs'] != 'unverified'):
            return None
    if data['key'] != 'RTCT' and data['status'] == 'uncertain' and not ram_failure:
        return None
    if data['status'] == 'rejected' and (data['ram'] not in {'na','unchanged'} or data['rtc'] != 'na' or data['nvs'] != 'na'):
        return None
    return data
