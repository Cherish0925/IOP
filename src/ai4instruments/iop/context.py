"""A compact laboratory description shared by people and agent clients."""
from __future__ import annotations
import json
import platform
import sys
from pathlib import Path
from .config import VERSION
from .plugins import adapters
from .store import dumps, now


SCHEMAS = ('device', 'platform', 'workflow', 'instrument-profile', 'operation')


def schema_document(name):
    if name not in SCHEMAS:
        raise KeyError('Unknown schema: ' + name)
    path = Path(__file__).with_name('schema') / (name + '.schema.json')
    if not path.exists():
        path = Path(__file__).resolve().parents[3] / 'iop/schema' / path.name
    return json.loads(path.read_text(encoding='utf-8'))


# Overviews list this many operation names per device; describe_instrument returns all of them.
SUMMARY_OPERATIONS = 24
# Names of saved Standard and Workflow Operations listed per layer; saved_operations returns all of them.
SAVED_OPERATIONS = 50
CONDITIONS = 20
BRIEF_DEVICES = 20


def operation_names(names):
    names = list(names)
    if len(names) <= SUMMARY_OPERATIONS:
        return {'operations': names}
    return {'operations': names[:SUMMARY_OPERATIONS], 'operations_omitted': len(names) - SUMMARY_OPERATIONS}


def laboratory(engine, refresh=False, detail='summary'):
    if detail not in ('brief', 'summary', 'full'):
        raise ValueError('Context detail must be brief, summary or full')
    if refresh:
        engine.scan()
    with engine.lock:
        inventory = engine.inventory()
        devices = [{key: value for key, value in record.items() if key != 'operations'} |
                   {'operations': list(record['operations'])}
                   for record in engine.descriptions.values()]
        platforms = engine.list_platforms()
        assigned = {d for p in platforms for d in p['definition']['devices']}
        unassigned = sorted(engine.devices.keys() - assigned)
        pending = [c for c in inventory.get('groups', inventory.get('connections', []))
                   if c.get('status') != 'registered' and c.get('transport') != 'usb']
        # An experiment with data in doubt names the conditions; its operations in doubt are listed with in_doubt=true.
        active = [{k: r[k] for k in ('id', 'name', 'kind', 'state') if k in r} |
                  ({'in_doubt': sorted(r['in_doubt'])} if r.get('in_doubt') else {})
                  for r in engine.runs.values()]
        result = {
            'schema_version': 1, 'generated': now(),
            'service': {'name': 'IOP Runtime', 'version': VERSION, 'endpoint': engine.endpoint,
                        'system': platform.system(), 'architecture': platform.machine(),
                        'python': platform.python_version()},
            'status': engine.metrics(), 'devices': devices, 'platforms': platforms,
            'discovery': inventory, 'resources': engine.resource_info(),
            'active_runs': active,
            'cursor': engine.store.cursor(),
            'setup': {'unassigned_devices': unassigned, 'unregistered_connections': len(pending),
                      'offline_devices': dict(engine.offline),
                      'missing_platform_devices': {p['id']: p['missing_devices'] for p in platforms if p['missing_devices']}},
        }
    result['adapters'] = adapters()
    result['schemas'] = {name: '/v1/schemas/' + name for name in SCHEMAS}
    result['next_steps'] = []
    holds = result['status']['resource_holds']
    if holds:
        origins = {row['operation_id'] for row in holds}
        result['next_steps'].append({'action': 'resolve_resources',
            'resources': sorted({row['resource'] for row in holds}),
            'operation_ids': sorted(origin for origin in origins if not origin.startswith('monitor:')),
            **({'monitors': sorted(origin.removeprefix('monitor:') for origin in origins if origin.startswith('monitor:'))}
               if any(origin.startswith('monitor:') for origin in origins) else {}),
            'read': 'Read the operation or monitor record, then observe the instrument state before resolving its resources.',
            'submit': '/v1/resources/resolve'})
    if engine.instrument_catalog.errors:
        result['next_steps'].append({'action': 'read_instrument_catalog',
                                    'errors': len(engine.instrument_catalog.errors), 'details': '/v1/instrument-catalog'})
    for instrument in inventory.get('instruments', []):
        if instrument.get('required') and instrument.get('present') is not False and instrument.get('transport') != 'usb':
            if instrument['required'] == ['identity_format']:
                result['next_steps'].append({'action':'read_identity_reply', 'connection':instrument['key'],
                    'device_id':instrument.get('device_id'), 'reply':instrument.get('identity_response'),
                    'communication':instrument.get('communication'), 'details':'/v1/discovery?cached=true'})
                continue
            if instrument['required'] == ['instrument_profile']:
                from urllib.parse import urlencode
                result['next_steps'].append({'action': 'select_instrument_profile', 'device_id': instrument.get('device_id'),
                    'catalog': '/v1/instrument-catalog?' + urlencode(instrument.get('identity', {})),
                    'configuration': '/v1/devices/' + instrument['device_id'] + '/configuration',
                    'history': '/v1/devices/' + instrument['device_id'] + '/history'})
                continue
            result['next_steps'].append({'action':'complete_instrument_setup', 'connection':instrument['key'],
                                         'identity':instrument.get('identity', {}), 'required':instrument['required'],
                                         'device_id':instrument.get('device_id'),
                                         'schema':'/v1/schemas/instrument-profile' if instrument['required'] == ['model_operations'] else '/v1/schemas/device',
                                         'submit':'/v1/instrument-profiles' if instrument['required'] == ['model_operations'] else '/v1/devices',
                                         'documentation': instrument.get('documentation', [])})
    if not devices and not inventory.get('updated'):
        result['next_steps'].append({'action': 'discover', 'reason': 'The first connection inventory is not available yet.'})
    if result['setup']['offline_devices']:
        result['next_steps'].append({'action': 'reconnect', 'devices': sorted(result['setup']['offline_devices'])})
    monitors = engine.monitors.summary()
    alerts = [{'device': m['device'], 'monitor': m['id'], 'state': m['state']} for m in monitors if m['state'] in ('violation', 'error')]
    if alerts:
        result['next_steps'].append({'action': 'inspect_monitors', 'monitors': alerts,
                                     'resolve': '/v1/resources/resolve' if engine.resource_holds else None})
    from .manual import tasks
    waiting = tasks(engine)
    if waiting:
        result['next_steps'].append({'action': 'manual_tasks', 'count': len(waiting)})
    from .calibration import expired
    stale = sorted(d['id'] for d in devices if expired(d.get('calibration')))
    if stale:
        result['next_steps'].append({'action': 'renew_calibration', 'devices': stale})
    for platform_id, missing in result['setup']['missing_platform_devices'].items():
        result['next_steps'].append({'action': 'restore_platform_devices', 'platform': platform_id, 'devices': missing})
    # Experiments left interrupted in the last week that can continue from where they stopped, the latest twenty.
    stopped = [run for run in engine.left_interrupted()[-20:] if engine.run_info(run['id'], details=False)['can_resume']]
    if stopped:
        held = sorted(engine.resource_holds)
        result['next_steps'].append({'action': 'continue_experiments', 'runs': stopped, 'submit': '/v1/runs/{id}/resume',
                                     **({'resolve_first': held, 'resolve': '/v1/resources/resolve'} if held else {})})
    result['operation'] = {
        'device_description': '/v1/devices/{id}',
        'submission': '/v1/runs', 'program_submission': '/v1/packages',
        'continuous_experiment': 'Start with kind=external; submit operations or batches to that run; finish after saving results.',
        'batch': '/v1/runs/{id}/batches', 'acquisition': '/v1/runs/{id}/acquisitions',
        'configuration_executes_actions': False,
        'client_disconnect': 'Accepted experiments continue while the service remains running.',
        'service_restart': 'Queued work is restored. Started work is recorded as interrupted; through /v1/runs/{id}/resume a step graph continues from where it stopped and a program declaring resume:true from its saved progress.',
        'physical_setup': 'Reuse saved platform descriptions. Ask only for missing wiring, sample details and experimental requirements.',
        'request_id': 'Reuse the same request_id when retrying the same experiment submission.',
        'changes': '/v1/context/changes?after={cursor}',
        'instrument_catalog': '/v1/instrument-catalog',
        'saved_operations': '/v1/library; a step without device uses one by name',
        'conditions': '/v1/conditions; requires names what an experiment relies on',
        'guides': '/v1/guides lists them; /v1/guides/{topic} gives the working method (overview) or one part with examples',
    }
    # The three roles of operations: device operations are Basic; saved methods are Standard and Workflow.
    saved = engine.saved_operations()
    result['operations'] = {'basic': sum(len(d['operations']) for d in devices)}
    for layer in ('standard', 'workflow'):
        names = [o['id'] for o in saved if o['layer'] == layer]
        result['operations'][layer] = names[:SAVED_OPERATIONS]
        if len(names) > SAVED_OPERATIONS:
            result['operations'][layer + '_omitted'] = len(names) - SAVED_OPERATIONS
    # Platform conditions that do not hold now; those that hold cost the agent nothing.
    lacking = {row['id']: row for row in engine.conditions.listing() if row['state'] != 'holds'}
    if lacking:
        result['setup']['conditions'] = {state: sorted(c for c, row in lacking.items() if row['state'] == state)[:CONDITIONS]
                                         for state in ('lost', 'due', 'unknown') if any(row['state'] == state for row in lacking.values())}
        # One pass per platform covers its instruments; an instrument outside every platform is maintained alone.
        covered, alone = set(), {}
        with engine.lock:
            scopes = {platform_id: engine.conditions.scope(platform_id) for platform_id in sorted(engine.platforms)}
        for platform_id, names in scopes.items():
            names = sorted(set(names) & lacking.keys())
            if names:
                covered.update(names)
                upkept = engine.platforms[platform_id]['definition'].get('upkeep') is not None
                result['next_steps'].append({'action': 'maintain_conditions', 'platform': platform_id,
                                             'conditions': names[:CONDITIONS], 'submit': '/v1/conditions/maintain',
                                             **({'upkeep': 'the Runtime maintains these when the platform is idle'} if upkept else {})})
        for condition_id, row in sorted(lacking.items()):
            if condition_id not in covered and 'device' in row:
                alone.setdefault(row['device'], []).append(condition_id)
        for device_id, names in sorted(alone.items()):
            result['next_steps'].append({'action': 'maintain_conditions', 'device': device_id,
                                         'conditions': names[:CONDITIONS], 'submit': '/v1/conditions/maintain'})
    # Platforms whose conditions the Runtime keeps: the next foreseen pass, what it waits for, the last one.
    upkept = engine.conditions.upkeep_status()
    if upkept:
        result['setup']['upkeep'] = {row.get('platform') or row['run']: {**{k: row[k] for k in ('next', 'waiting') if row.get(k)},
                                                       **({'pending': sorted(row['pending'])} if row['pending'] else {}),
                                                       **({'last': row['last']} if 'last' in row else {})}
                                     for row in upkept}
    unavailable = {o['id']: o['unavailable'] for o in saved if o.get('unavailable')}
    if unavailable:
        result['setup']['unavailable_operations'] = unavailable
        result['next_steps'].append({'action': 'repair_saved_operations', 'operations': sorted(unavailable),
                                     'details': '/v1/library/{id}'})
    if detail in ('brief', 'summary'):
        states = engine.device_states()
        result['devices'] = [{k: v for k, v in d.items() if k in
            ('id', 'name', 'driver', 'mode', 'identity', 'revision')} | operation_names(d['operations']) |
            {'status': states.get(d['id'], {}), 'description': '/v1/devices/' + d['id']} |
            ({'calibration': {k: d['calibration'][k] for k in ('id', 'valid_until') if k in d['calibration']}}
             if d.get('calibration') else {})
            for d in devices[:100]]
        if len(devices) > 100:
            result['devices_page'] = {'total': len(devices), 'next': '/v1/context/devices?offset=100'}
        result['platforms'] = [{k: p[k] for k in ('id', 'revision', 'updated', 'active_runs', 'missing_devices') if k in p} |
            {'name': p['definition'].get('name', p['id']), 'devices': p['definition']['devices'],
             'description': '/v1/platforms/' + p['id']} for p in platforms]
        result['discovery'] = {k: inventory[k] for k in
            ('scanning', 'phase', 'updated', 'summary', 'identification_summary', 'pending_providers', 'error') if k in inventory}
        result['discovery']['details'] = '/v1/discovery?cached=true'
        result['adapters'] = '/v1/adapters'
        result['status'] = {k: v for k, v in result['status'].items() if k != 'resources'}
    if detail == 'brief':
        return brief(result)
    return result


def brief(summary):
    """Render an existing summary without repeated operation names or installation metadata."""
    total = summary.get('devices_page', {}).get('total', len(summary['devices']))
    result = {k: v for k, v in summary.items() if k not in ('operation', 'schemas', 'adapters', 'discovery', 'resources')}
    result['devices'] = [{k: d[k] for k in ('id', 'name', 'status', 'description') if k in d} |
                         {'operation_count': len(d['operations']) + d.get('operations_omitted', 0)}
                         for d in summary['devices'][:BRIEF_DEVICES]]
    if total > BRIEF_DEVICES:
        result['devices_page'] = {'total': total, 'next': f'/v1/context/devices?offset={BRIEF_DEVICES}'}
    result['platforms'] = [{k: p[k] for k in ('id', 'name', 'active_runs', 'missing_devices', 'description') if k in p} |
                           {'device_count': len(p['devices'])} for p in summary['platforms']]
    result['service'] = {k: summary['service'][k] for k in ('name', 'endpoint')}
    result['setup'] = {k: v for k, v in summary['setup'].items() if v}
    return result


def device_page(engine, offset=0, limit=100):
    offset, limit = max(0, int(offset)), min(max(1, int(limit)), 1000)
    with engine.lock:
        rows = list(engine.descriptions.values())
        states = engine.device_states()
        devices = [{k: v for k, v in row.items() if k in ('id', 'name', 'driver', 'mode', 'identity', 'revision')} |
                   operation_names(row['operations']) | {'status': states.get(row['id'], {}),
                    'description': '/v1/devices/' + row['id']} for row in rows[offset:offset + limit]]
        return {'devices': devices, 'total': len(rows), 'offset': offset,
                'next': f'/v1/context/devices?offset={offset + limit}&limit={limit}' if offset + limit < len(rows) else None}


def changes(engine, after=0, limit=100, wait=0):
    """Summarize a bounded event page; arrays and operation results stay at their URLs."""
    events = engine.store.events(after, limit=limit, wait=wait, summary=True)
    records = []
    for event in events:
        row = {k: event[k] for k in ('sequence', 'time', 'kind', 'run_id', 'device_id', 'devices',
                                    'connection', 'revision', 'operation_id', 'stream', 'artifact_id', 'size',
                                    'chunk_sequence', 'transition_sequence', 'condition') if event.get(k) is not None}
        if event.get('run_id'):
            row['details'] = '/v1/runs/' + event['run_id'] + '?details=false'
        elif event.get('device_id'):
            row['details'] = '/v1/devices/' + event['device_id']
        records.append(row)
    return {'changes': records, 'cursor': events[-1]['sequence'] if events else int(after)}


def agent_configuration(home, endpoint=None, toolsets=None):
    args = ['-m', 'ai4instruments.iop', '--home', str(home)]
    if endpoint:
        args += ['--endpoint', endpoint]
    args += ['mcp']
    if toolsets:
        from .mcp import toolsets as chosen
        args += ['--toolsets', ','.join(chosen(toolsets))]
    return {'mcpServers': {'iop': {'command': sys.executable, 'args': args}}}
