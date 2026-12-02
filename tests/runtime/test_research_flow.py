"""Continue research through the same service from a fresh agent connection."""
import asyncio
import importlib.util
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from ai4instruments.iop import Client, IOPError, cli, mcp
from . import test_service as fixture


def call(server, tool, **arguments):
    found = asyncio.run(server.call_tool(tool, arguments))
    content = found[0] if isinstance(found, tuple) else getattr(found, 'content', found)
    return json.loads(content[0].text)


class FileCase(unittest.TestCase):
    setUp = fixture.ServiceCase.setUp
    tearDown = fixture.ServiceCase.tearDown

    def test_text_pages_keep_unicode_and_raw_files(self):
        run = self.client.start_experiment()
        text = 'a光学🌈\nμm ΔT 𐀀' * 3
        record = run.save_file('research.md', text)
        offset, chunks = 0, []
        while offset is not None:
            page = run.read_file(record['id'], offset, limit=7)
            self.assertEqual(page['offset'], offset)
            self.assertLessEqual(len(page['text'].encode()), 7)
            self.assertEqual(page['size'], len(text.encode()))
            if page['next_offset'] is not None:
                self.assertGreater(page['next_offset'], offset)
            chunks.append(page['text'])
            offset = page['next_offset']
        self.assertEqual(''.join(chunks), text)
        self.assertEqual(run.read_file(record['id'], len(text.encode()))['text'], '')
        target = Path(self.temp.name) / 'download.md'
        run.download(record['id'], target)
        self.assertEqual(target.read_bytes(), text.encode())
        run.finish()
        self.assertEqual(run.read_file(record['id'])['text'], text)

    def test_text_pages_report_wrong_offsets_files_and_binary_data(self):
        run = self.client.start_experiment()
        other = self.client.start_experiment()
        record = run.save_file('text.md', '光学')
        for offset, limit in ((-1, 4), (0, 3), (0, 65537), (10, 4), (1, 4)):
            with self.assertRaises(IOPError):
                run.read_file(record['id'], offset, limit)
        with self.assertRaisesRegex(IOPError, 'another experiment'):
            other.read_file(record['id'])
        for name, content in (('invalid.dat', b'\xff\xfe'), ('binary.dat', b'\x00abcd')):
            record = run.save_file(name, content)
            with self.assertRaisesRegex(IOPError, 'binary'):
                run.read_file(record['id'])
        empty = run.save_file('empty.md', '')
        self.assertEqual((run.read_file(empty['id'])['text'], run.read_file(empty['id'])['next_offset']), ('', None))
        run.finish()
        other.finish()

    def test_search_pages_keep_the_file_cursor_and_cli_reads_the_same_text(self):
        run = self.client.start_experiment()
        for name in ('raw.bin', 'research-1.md', 'measurement.csv', 'Research-2.md', 'research-100%.md'):
            run.save_file(name, name)
        first = run.file_page(limit=1, search='RESEARCH')
        second = run.file_page(first['cursor'], limit=1, search='research')
        third = run.file_page(second['cursor'], limit=1, search='research')
        self.assertEqual([p['files'][0]['name'] for p in (first, second, third)],
                         ['output/research-1.md', 'output/Research-2.md', 'output/research-100%.md'])
        self.assertEqual([p['has_more'] for p in (first, second, third)], [True, True, False])
        self.assertEqual(run.file_page(search='%')['files'], third['files'])
        self.assertEqual(run.file_page(third['cursor'], search='research')['files'], [])
        output = io.StringIO()
        with patch.dict(os.environ, {'IOP_TOKEN': self.config['token']}), patch('sys.argv', ['iop', '--home', self.temp.name, '--endpoint', self.client.endpoint,
                                'files', run.id, '--read', first['files'][0]['id']]), redirect_stdout(output):
            cli.main()
        self.assertEqual(json.loads(output.getvalue())['text'], 'research-1.md')
        run.finish()


@unittest.skipUnless(importlib.util.find_spec('mcp'), 'Install the agent extra to exercise MCP')
class ResearchFlowCase(unittest.TestCase):
    setUp = fixture.ServiceCase.setUp
    tearDown = fixture.ServiceCase.tearDown

    def test_a_new_http_agent_finds_and_reads_the_previous_research(self):
        first = mcp.create_server(self.client, http=True)
        run = call(first, 'start_experiment', name='Material response', project='Long study', request_id='round-one')
        text = 'Observed a change in response; next vary the duration.\n' * 200 + '光学 μm 🌈'
        call(first, 'save_experiment_file', run_id=run['id'], name='research.md', text=text)
        call(first, 'finish_experiment', run_id=run['id'])
        fresh = Client(self.client.endpoint, token=self.config['token'])
        second = mcp.create_server(fresh, http=True)
        found = call(second, 'find_experiments', search='Long study')['experiments'][0]
        self.assertEqual(found['id'], run['id'])
        files = call(second, 'experiment_files', run_id=found['id'], search='research')['files']
        offset, chunks = 0, []
        while offset is not None:
            page = call(second, 'experiment_files', run_id=found['id'], artifact_id=files[0]['id'],
                        offset=offset, byte_limit=4096)
            chunks.append(page['text'])
            offset = page['next_offset']
        self.assertEqual(''.join(chunks), text)
        self.assertNotIn('download_file', {t.name for t in asyncio.run(second.list_tools())})
        self.assertEqual(fresh.run(found['id']).operations()['operations'], [])

    def test_methods_are_searched_and_paged_without_executing_them(self):
        for i in range(25):
            self.client.save_operation({'id': f'method.{i:02}', 'layer': 'standard',
                'description': 'Read a reference' if i % 2 else 'Measure a sample',
                'steps': [{'id': 'read', 'device': 'stage', 'operation': 'position'}]})
        server = mcp.create_server(self.client)
        self.assertEqual(len(self.client.saved_operations()), 25)
        first = call(server, 'saved_operations')
        second = call(server, 'saved_operations', offset=20)
        self.assertEqual([r['id'] for r in first + second], [f'method.{i:02}' for i in range(25)])
        selected = call(server, 'saved_operations', search='REFERENCE', offset=2, limit=3)
        self.assertEqual([r['id'] for r in selected], ['method.05', 'method.07', 'method.09'])
        self.assertEqual(call(server, 'saved_operations', search='method.24')[0]['id'], 'method.24')
        self.assertEqual(call(server, 'saved_operations', search='unwritten method'), [])
        self.assertIn('steps', call(server, 'saved_operations', operation=selected[0]['id']))
        self.assertEqual(self.client.runs(), [])
        for offset, limit in ((-1, 1), (0, 0), (0, 1001)):
            with self.assertRaises(IOPError):
                self.client.saved_operations(offset=offset, limit=limit)

    def test_maintenance_acts_on_the_named_condition_and_errors_keep_the_missing_resources(self):
        for device in ('axis', 'other'):
            self.client.register({'id': device, 'driver': 'simulated', 'config': {'kind': 'stage'},
                'conditions': [{'id': 'position', 'description': 'Position is in range',
                    'verify': {'operation': 'position'},
                    'accept': {'value': ['angle_actual'], 'minimum': -90, 'maximum': 90}}]})
        self.client.configure_platform({'schema_version': 1, 'id': 'bench', 'devices': ['axis', 'other']})
        server = mcp.create_server(self.client)
        job = call(server, 'operating_conditions', platform='bench', condition='axis.position',
                   maintain=True, request_id='one-condition', wait=5)
        self.assertEqual(job['conditions'], ['axis.position'])
        self.assertTrue(job['holds'])
        self.assertNotEqual(self.client.condition('other.position')['state'], 'holds')
        rows = call(server, 'operating_conditions', conditions=['axis.position', 'other.position'], condition='axis.position')
        self.assertEqual([r['id'] for r in rows], ['axis.position', 'other.position'])
        operations = self.client.run(job['run_id']).operations()['operations']
        self.assertEqual({op['device'] for op in operations}, {'axis'})
        run = self.client.start_experiment(resources=['axis'])
        try:
            with self.assertRaisesRegex(Exception, 'maintenance_resources') as failure:
                call(server, 'operating_conditions', condition='other.position', maintain=True, run_id=run.id)
            self.assertIn('device:other', str(failure.exception))
            self.assertIn(run.id, str(failure.exception))
            self.assertEqual(run.operations()['operations'], [])
        finally:
            run.finish()

    def test_laboratory_resource_is_as_brief_as_the_tool(self):
        server = mcp.create_server(self.client)
        resource = list(asyncio.run(server.read_resource('iop://laboratory')))[0]
        found = json.loads(resource.content)
        brief = call(server, 'lab_context')
        for key in ('devices', 'operations', 'platforms', 'active_runs'):
            self.assertEqual(found[key], brief[key])
        self.assertTrue(all('operations' not in device for device in found['devices']))
