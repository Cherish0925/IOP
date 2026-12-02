"""Agent-facing views stay small; programs keep full results."""
import asyncio
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from ai4instruments.iop import arrays
from ai4instruments.iop import Driver, mcp
from ai4instruments.iop.execution import Context
from ai4instruments.iop.mcp import AGENT_VALUES, compact
from . import test_service as fixture


class CompactCase(unittest.TestCase):
    def test_long_arrays_become_a_count_and_short_ones_remain(self):
        trace = {'data': {'dtype': 'float64', 'count': 802, 'shape': [401, 2]}, 'values': [[0.0, 1.0]] * 401}
        axis = {'data': {'dtype': 'float64', 'count': AGENT_VALUES}, 'values': list(range(AGENT_VALUES))}
        page = {'operations': [{'id': 'op-1', 'result': {**trace, 'setpoints': [axis]}}], 'cursor': 3}
        reduced = compact(page)
        result = reduced['operations'][0]['result']
        self.assertEqual((result['values_omitted'], 'values' in result), (802, False))
        self.assertEqual(result['setpoints'][0]['values'], list(range(AGENT_VALUES)))
        self.assertEqual(compact(page, values=True), page)
        self.assertEqual(compact({'value': 3, 'values': [1, 2]}), {'value': 3, 'values': [1, 2]})


class ArrayResultCase(unittest.TestCase):
    def test_saved_large_arrays_are_not_decoded(self):
        spec = arrays.check_result({'dtype': 'float32', 'inline_limit': 4})
        payload = arrays.encode([float(i) for i in range(1000)], 'float32')
        with tempfile.TemporaryDirectory() as folder, patch.object(arrays, 'decode', side_effect=AssertionError('decoded')):
            fields = arrays.result(payload, spec, Context('run', 'op', Path(folder), lambda _: None), 'trace')
        self.assertEqual((fields['data']['count'], 'values' in fields), (1000, False))
        with self.assertRaisesRegex(ValueError, 'whole float32 elements'):
            arrays.result(payload[:-1], spec)


class OverviewCase(unittest.TestCase):
    setUp = fixture.ServiceCase.setUp
    tearDown = fixture.ServiceCase.tearDown

    def test_long_operation_lists_end_with_a_count(self):
        operations = {f'read_channel_{n:02d}': {'path': f'/ch/{n}', 'parameters': {}} for n in range(30)}
        self.client.register({'id': 'logger', 'driver': 'http', 'config': {'base_url': 'http://192.0.2.5', 'operations': operations}})
        summary = next(d for d in self.client.context()['devices'] if d['id'] == 'logger')
        self.assertEqual((len(summary['operations']), summary['operations_omitted']), (24, 6))
        stage = next(d for d in self.client.context()['devices'] if d['id'] == 'stage')
        self.assertNotIn('operations_omitted', stage)
        self.assertEqual(len(self.client.request('/v1/devices/logger')['operations']), 30)

    def test_brief_context_keeps_work_and_detail_routes_without_reading_instruments(self):
        operations = {f'read_channel_{n:02d}': {'path': f'/ch/{n}', 'parameters': {}} for n in range(40)}
        for n in range(24):
            self.client.register({'id': f'logger{n}', 'driver': 'http',
                'config': {'base_url': 'http://192.0.2.5', 'operations': operations}})
        self.client.save_operation({'id': 'read.position', 'layer': 'standard', 'description': 'Read stage position',
            'steps': [{'id': 'read', 'device': 'stage', 'operation': 'position'}]})
        run = self.client.start_experiment(name='Pending research', request_id='brief-context')
        try:
            with patch.object(self.engine, 'scan', side_effect=AssertionError('unexpected scan')):
                brief = self.client.context(detail='brief')
                summary = self.client.context()
                full = self.client.context(detail='full')
                found = list(brief['devices'])
                next_page = brief.get('devices_page', {}).get('next')
                while next_page:
                    page = self.client.request(next_page)
                    found.extend(page['devices'])
                    next_page = page['next']
                for device in brief['devices']:
                    described = self.client.request(device['description'])
                    self.assertEqual(device['operation_count'], len(described['operations']))
                    self.assertNotIn('operations', device)
            self.assertEqual({d['id'] for d in found}, {d['id'] for d in full['devices']})
            self.assertEqual(len(found), len({d['id'] for d in found}))
            self.assertEqual(brief['operations'], summary['operations'])
            self.assertIn('read.position', brief['operations']['standard'])
            self.assertIn(run.id, [r['id'] for r in brief['active_runs']])
            self.assertEqual(brief['cursor'], self.engine.store.cursor())
            self.assertEqual(run.operations()['operations'], [])
            self.assertLess(len(json.dumps(brief)), len(json.dumps(summary)) * 0.6)
        finally:
            run.finish()


class FailedReading(Driver):
    def describe(self):
        return {'operations': {'read': {'parameters': {}, 'effect': 'observe'}}}

    def invoke(self, operation, arguments, context):
        try:
            raise TimeoutError('measurement reply did not arrive')
        except TimeoutError as error:
            raise RuntimeError('reading could not finish') from error


@unittest.skipUnless(importlib.util.find_spec('mcp'), 'mcp is not installed')
class MCPViewsCase(unittest.TestCase):
    setUp = fixture.ServiceCase.setUp
    tearDown = fixture.ServiceCase.tearDown

    def call(self, server, name, arguments):
        found = asyncio.run(server.call_tool(name, arguments))
        content = found[0] if isinstance(found, tuple) else getattr(found, 'content', found)
        return json.loads(content[0].text)

    def test_overview_is_brief_and_failed_details_are_read_on_request(self):
        self.client.register({'id': 'sensor', 'driver': FailedReading.__module__ + ':FailedReading'})
        server = mcp.create_server(self.client)
        current_context = self.client.context
        def older_context(refresh=False, detail='summary'):
            if detail not in ('summary', 'full'):
                raise ValueError('Context detail must be summary or full')
            return current_context(refresh, detail)
        with patch.object(self.client, 'context', side_effect=older_context):
            context = self.call(server, 'lab_context', {})
        self.assertTrue(all('operations' not in d for d in context['devices']))
        summary = self.call(server, 'lab_context', {'detail': 'summary'})
        self.assertTrue(all('operations' in d for d in summary['devices']))
        run = self.client.submit([{'id': 'read', 'device': 'sensor', 'operation': 'read',
                                  'retry': {'times': 1, 'after_s': 0}}])
        self.assertEqual(run.wait(5, details=False)['state'], 'failed')
        page = self.call(server, 'experiment_updates', {'run_id': run.id})
        self.assertNotIn('error_details', json.dumps(page))
        op = page['operations'][0]
        self.assertEqual(op['error'], 'RuntimeError: reading could not finish')
        experiment = self.call(server, 'experiment', {'run_id': run.id})
        self.assertNotIn('error_details', json.dumps(experiment))
        self.assertEqual(len(experiment['operations']['operations'][0]['attempts']), 1)
        record = self.call(server, 'operation_result', {'operation_id': op['id']})
        for item in (record, record['attempts'][0]):
            self.assertIn('TimeoutError: measurement reply did not arrive', item['error_details'])
            self.assertIn('RuntimeError: reading could not finish', item['error_details'])
        next_page = self.call(server, 'experiment_updates', {'run_id': run.id, 'after': page['cursor']})
        self.assertEqual(next_page['operations'], [])
        self.assertEqual(next_page['changes'], [])


if __name__ == '__main__':
    unittest.main()
