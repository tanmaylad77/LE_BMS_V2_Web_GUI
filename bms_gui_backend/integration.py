"""Read-only, nullable measurements for consumers; held values remain browser-only."""
from datetime import datetime, timezone, timedelta
import math


def integration_snapshot(state, now=None):
    now = now or datetime.now(timezone.utc)
    connected = state.connection.connected and state.connection.verified and not state.connection.disconnecting
    def recent(key, seconds=2):
        try:
            at = datetime.fromisoformat(state.updated_at[key])
            started = datetime.fromisoformat(state.connection.last_connected_at) if state.connection.last_connected_at else None
            return connected and at.utcoffset() is not None and 0 <= (now-at).total_seconds() <= seconds and (not started or at >= started)
        except (KeyError, ValueError, TypeError):
            return False
    def number(value):
        return type(value) in (int, float) and math.isfinite(value)
    def deadline(keys):
        try:
            return min(datetime.fromisoformat(state.updated_at[key]) + timedelta(seconds=seconds) for key,seconds in keys).isoformat()
        except (KeyError, ValueError, TypeError):
            return None
    source = state.telemetry.get('SOUR') if recent('SOUR', 6) else None
    source = source if isinstance(source, dict) else None
    source_known = source is not None or not state.profile.source_status_supported
    fault = source.get('settings_fault') if source and source.get('settings_fault') is not None else state.settings_fault_latched
    fault_ok = source.get('settings_fault') is False if source else not state.profile.source_status_supported and fault is not True
    raw = state.profile.current_source == 'legacy_raw_host'
    channels = []
    for shunt in state._shunt_snapshot():
        address = shunt['address']
        value = shunt.get('raw_amps' if raw else 'cumulative_amps')
        valid = source_known and fault_ok and recent('ISHN') and recent('CFRESH') and shunt.get('raw_fresh' if raw else 'cumulative_fresh') is True and number(value)
        if raw:
            valid = valid and source and source.get('cfresh') is True and source.get('shunt') == address
        channels.append({'address':address,'value_a':value if valid else None,'quality':'fresh' if valid else 'unavailable', 'valid_until':deadline([('ISHN',2),('CFRESH',2)] + ([('SOUR',6)] if source else [])) if valid else None})
    values = state.telemetry
    voltage_valid = source_known and recent('VPCK') and recent('VCEL') and recent('VFRESH') and state.complete_pack_voltage(state._cell_snapshot())
    if source:
        voltage_valid = voltage_valid and source.get('vfresh') is True
    current_valid = source_known and fault_ok and recent('IPCK') and recent('ISHN') and recent('CFRESH') and recent('ICLK', 6) and values.get('ICLK') is False and number(values.get('IPCK')) and abs(values['IPCK']) <= 21474836.48
    current_valid = current_valid and any(row['quality']=='fresh' for row in channels)
    if source:
        selected = source.get('shunt')
        current_valid = current_valid and source.get('cfresh') is True and type(selected) is int and 0 <= selected < len(channels) and channels[selected]['quality']=='fresh'
    soc_valid = source_known and recent('PSOC',6) and number(values.get('PSOC')) and 0 <= values['PSOC'] <= 100
    if raw:
        # A legacy counter can have a valid anchor while both operating limits remain inhibited.
        source_trusted = (source is not None and source.get('soc') == 'runtime_estimate'
                          and (state.profile.legacy_counting or source.get('commissioned') is True)
                          and source.get('cfresh') is True and type(source.get('shunt')) is int)
    else:
        source_trusted = source is None or source.get('soc') == 'cumulative'
    trusted = bool(soc_valid and fault_ok and source_trusted and recent('SVAL', 6) and values.get('SVAL') is True)
    voltage_until = deadline([('VPCK', 2), ('VCEL', 2), ('VFRESH', 2)] + ([('SOUR', 6)] if source else [])) if voltage_valid else None
    current_until = deadline([('IPCK', 2), ('ISHN', 2), ('CFRESH', 2), ('ICLK', 6)] + ([('SOUR', 6)] if source else [])) if current_valid else None
    watts = None
    if voltage_until and current_until:
        # Both serial measurements have 0.01 resolution. Truncate once to whole watts.
        watts = math.trunc(round(values['VPCK'] * 100) * round(values['IPCK'] * 100) / 10000)
    return {
        'schema_version':1, 'observed_at':now.isoformat(), 'connected_verified':bool(connected),
        'current_source':state.profile.current_source, 'temperature_source':state.profile.temperature_source,
        'source_status_available':source_known, 'settings_fault':fault, 'commissioned':False if fault is True else source.get('commissioned') if source and fault_ok else None,
        'voltage':{'value_v':values.get('VPCK') if voltage_valid else None,'quality':'fresh' if voltage_valid else 'unavailable','valid_until':voltage_until},
        'current':{'value_a':values.get('IPCK') if current_valid else None,'quality':'fresh' if current_valid else 'unavailable','valid_until':current_until},
        'power':{'value_w':watts, 'quality':'fresh' if watts is not None else 'unavailable',
                 'valid_until':min(current_until, voltage_until) if watts is not None else None},
        'capacity_ah':values.get('CAPA') if recent('CAPA', 60) and number(values.get('CAPA')) else None,
        'channels':channels,
        'soc':{'value_percent':values.get('PSOC') if soc_valid else None,'trusted':trusted,'valid_until':deadline([('PSOC',6)] + ([('SVAL',6)] if trusted else []) + ([('SOUR',6)] if source else [])) if soc_valid else None,'quality':'unavailable' if not soc_valid else 'runtime_estimate' if trusted and raw else 'trusted_cumulative' if trusted else 'untrusted'},
        'victron_temperature':{'value_c':state.profile.victron_temperature_default_c,'quality':'configured_default' if state.profile.victron_temperature_default_c is not None else 'unavailable','measured':False},
        'temperature':{'value_c':None,'quality':'external_monitor' if state.profile.temperature_source=='external' else 'see_channel_telemetry'},
    }
