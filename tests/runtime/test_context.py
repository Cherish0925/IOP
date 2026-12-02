"""First connection, configuration reuse and MCP communication with a running service."""
import importlib.util
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from . import test_service as fixture
from ai4instruments.iop import IOPError, desktop
from ai4instruments.iop.context import agent_configuration
from ai4instruments.iop.config import initialize, save_json
from ai4instruments.iop.engine import Engine
from ai4instruments.iop.drivers import Simulated


class ContextCase(unittest.TestCase):
    setUp = fixture.ServiceCase.setUp
    tearDown = fixture.ServiceCase.tearDown

    def test_context_reuses_configuration_and_contains_no_connection_token(self):
        self.client.configure_platform({'schema_version': 1, 'id': 'bench', 'devices': ['stage', 'meter', 'aux']})
        with patch.object(self.engine, 'scan', side_effect=AssertionError('Cached context must not scan')):
            context = self.client.context()
        self.assertEqual(context['setup']['unassigned_devices'], [])
        self.assertEqual(context['platforms'][0]['revision'], 1)
        self.assertEqual(context['devices'][0]['operations'], list(self.engine.descriptions['stage']['operations']))
        self.assertNotIn(self.config['token'], json.dumps(context))
        self.assertFalse(context['operation']['configuration_executes_actions'])
        self.assertEqual(self.client.request('/v1/runs'), [])

    def test_context_refresh_is_explicit(self):
        with patch.object(self.engine, 'scan') as scan:
            self.client.context(refresh=True)
            scan.assert_called_once()

    def test_schemas_are_available_through_the_installed_service(self):
        for name in ('device', 'platform', 'workflow'):
            document = self.client.schema(name)
            self.assertEqual(document['type'], 'object')
            self.assertIn('$schema', document)
        with self.assertRaises(IOPError):
            self.client.schema('../config')

    def test_repeated_registration_reuses_the_existing_driver(self):
        record = {'id': 'extra', 'driver': 'simulated', 'config': {'kind': 'stage'}}
        first = self.client.register(record)
        driver = self.engine.devices['extra']
        self.assertEqual(self.client.register(record), first)
        self.assertIs(self.engine.devices['extra'], driver)
        with self.assertRaises(IOPError):
            self.client.register(dict(record, config={'kind': 'meter'}))
        self.assertIs(self.engine.devices['extra'], driver)

    def test_remote_environment_never_starts_a_local_service(self):
        with patch.dict(os.environ, {'IOP_ENDPOINT': self.client.endpoint, 'IOP_TOKEN': self.config['token']}):
            with patch('ai4instruments.iop.cli.start', side_effect=AssertionError('Do not start locally')):
                client = desktop.ensure_service(self.engine.home)
        self.assertEqual(client.endpoint, self.client.endpoint)

    def test_agent_launcher_uses_exact_paths_and_does_not_export_credentials(self):
        config = agent_configuration(Path('/path with spaces/lab'), self.client.endpoint)
        entry = config['mcpServers']['iop']
        self.assertEqual(entry['command'], sys.executable)
        self.assertIn(str(Path('/path with spaces/lab')), entry['args'])
        self.assertEqual(entry['args'][-1], 'mcp')
        self.assertNotIn(self.config['token'], json.dumps(config))


class DeviceRecoveryCase(unittest.TestCase):
    def test_failed_startup_device_survives_other_registrations_and_can_reconnect(self):
        with tempfile.TemporaryDirectory() as directory:
            config = initialize(directory)
            config['discovery_interval'] = 0
            record = {'id': 'camera', 'driver': 'vendor-camera'}
            config['devices'] = [record]
            save_json(Path(directory) / 'config.json', config)
            with patch('ai4instruments.iop.engine.make_driver', side_effect=OSError('SDK is not installed')):
                engine = Engine(directory, config)
            try:
                engine.register({'id': 'axis', 'driver': 'simulated'})
                saved = json.loads((Path(directory) / 'config.json').read_text())
                self.assertEqual({d['id'] for d in saved['devices']}, {'camera', 'axis'})
                self.assertIn('camera', engine.offline)
                with patch('ai4instruments.iop.engine.make_driver', side_effect=lambda r, registry: Simulated(r['id'], {}, registry)):
                    self.assertEqual(engine.reconnect('camera')['state'], 'connected')
                self.assertIn('camera', engine.devices)
                self.assertNotIn('camera', engine.offline)
                self.assertFalse(engine.metrics()['errors'])
            finally:
                engine.close()


@unittest.skipUnless(importlib.util.find_spec('mcp'), 'Install the agent extra to exercise MCP')
class MCPCase(unittest.TestCase):
    setUp = fixture.ServiceCase.setUp
    tearDown = fixture.ServiceCase.tearDown

    def test_invalidation_resolves_the_selected_condition_platform_or_device(self):
        import asyncio
        from ai4instruments.iop import mcp
        server = mcp.create_server(self.client)
        for device in ('axis', 'other'):
            self.client.register({'id': device, 'driver': 'simulated', 'config': {'kind': 'stage'},
                'conditions': [{'id': 'position', 'description': 'Position is in range',
                    'verify': {'operation': 'position'},
                    'accept': {'value': ['angle_actual'], 'minimum': -90, 'maximum': 90}}]})
            self.client.configure_platform({'schema_version': 1, 'id': device + '-bench', 'devices': [device]})
            self.assertTrue(self.client.maintain(device=device)['holds'])

        def invalidate(**selection):
            found = asyncio.run(server.call_tool('operating_conditions',
                dict(invalidate='The mount was adjusted', **selection)))
            content = found[0] if isinstance(found, tuple) else getattr(found, 'content', found)
            return json.loads(content[0].text)

        for selection in ({'condition': 'axis.position'}, {'platform': 'axis-bench'}, {'device': 'axis'}):
            rows = invalidate(**selection)
            self.assertEqual([row['id'] for row in rows], ['axis.position'])
            self.assertEqual(rows[0]['reason'], 'The mount was adjusted')
            self.assertEqual(self.client.condition('other.position')['state'], 'holds')
        rows = invalidate(condition='axis.position', conditions=['axis.position', 'other.position'])
        self.assertEqual({row['id'] for row in rows}, {'axis.position', 'other.position'})
        self.assertEqual(len(rows), 2)

    def test_guides_are_read_when_needed_and_name_what_exists(self):
        import asyncio
        import re
        from ai4instruments.iop import library, mcp
        from ai4instruments.iop.connector import guides
        server = mcp.create_server(self.client)
        tools = asyncio.run(server.list_tools())
        names = {tool.name for tool in tools}
        self.assertEqual(sorted(guides()), sorted(mcp.GUIDES))
        found = asyncio.run(server.call_tool('guide', {'topic': 'sweeps'}))
        content = found[0] if isinstance(found, tuple) else getattr(found, 'content', found)
        self.assertEqual(content[0].text, mcp.guide_text('sweeps'))
        texts = {topic: mcp.guide_text(topic) for topic in ('overview', *mcp.GUIDES)}
        for topic, text in texts.items():
            # Each tool a guide calls exists, each topic it points to has a guide, and its examples are JSON.
            called = set(re.findall(r'`([a-z_]+)\(', text))
            self.assertEqual(called - names, set(), topic)
            self.assertLessEqual(set(re.findall(r'guide\("([a-z]+)"\)', text)), set(mcp.GUIDES), topic)
            for block in re.findall(r'```json\n(.*?)```', text, re.S):
                example = json.loads(block)
                for step in example if isinstance(example, list) else [example]:
                    if isinstance(step, dict) and step.keys() & {'sweep', 'repeat', 'seek'}:
                        self.assertEqual(len(library.swept(step)), 3, step['id'])
        # Every tool is named in some guide, so an agent that reads them learns of each.
        self.assertEqual({name for name in names if not any(f'`{name}' in text for text in texts.values())}, set())
        with self.assertRaisesRegex(ValueError, 'Unknown guide: wiring; choose from overview, steps'):
            mcp.guide_text('wiring')
        # The program guide names what the SDK has, and its program is Python.
        from ai4instruments.iop.client import Run
        self.assertEqual({name for name in re.findall(r'run\.([a-z_]+)\(', texts['programs']) if not hasattr(Run, name)}, set())
        for block in re.findall(r'```python\n(.*?)```', texts['programs'], re.S):
            compile(block, 'programs guide', 'exec')
        # Every interface reads the same text.
        for topic in ('sweeps', 'research'):
            self.assertEqual(self.client.guide(topic), texts[topic])
        self.assertEqual(self.client.request('/v1/guides')['guides'], ['overview', *mcp.GUIDES])
        with self.assertRaisesRegex(IOPError, 'Unknown guide: wiring'):
            self.client.guide('wiring')
        # What every turn carries stays small: descriptions point to the guides for the rest.
        listing = sum(len(json.dumps(tool.model_dump(by_alias=True, exclude_none=True), separators=(',', ':'))) for tool in tools)
        self.assertLess(listing, 24000)
        self.assertLess(len(server.instructions), 900)

    def test_an_argument_a_tool_does_not_take_is_refused(self):
        import asyncio
        from ai4instruments.iop import mcp
        server = mcp.create_server(self.client)
        steps = [{'id': 'read', 'device': 'stage', 'operation': 'position'}]
        # Left out without a word, require for requires would run the experiment without requiring anything.
        for tool, arguments, extra in (('submit_experiment', {'steps': steps, 'request_id': 'misspelt', 'require': ['aligned']}, 'require'),
                                       ('lab_context', {'refesh': True}, 'refesh')):
            with self.assertRaisesRegex(Exception, extra + r'\s+Extra inputs are not permitted'):
                asyncio.run(server.call_tool(tool, arguments))
        self.assertEqual(self.client.request('/v1/runs'), [])
        for tool in asyncio.run(server.list_tools()):
            self.assertEqual(server._tool_manager.get_tool(tool.name).fn_metadata.arg_model.model_config['extra'], 'forbid', tool.name)
            self.assertIs(tool.model_dump(by_alias=True)['inputSchema']['additionalProperties'], False, tool.name)

    def test_experiments_are_found_again_by_what_they_were_named_and_used(self):
        import asyncio
        from ai4instruments.iop import mcp
        server = mcp.create_server(self.client)

        def call(name, arguments):
            found = asyncio.run(server.call_tool(name, arguments))
            return json.loads((found[0] if isinstance(found, tuple) else getattr(found, 'content', found))[0].text)
        scan = call('submit_experiment', {'steps': [{'id': 'scan', 'device': 'stage', 'operation': 'move_to',
                                                     'sweep': {'angle_deg': [1, 2]}}],
                                          'request_id': 'linewidth-a', 'name': 'Linewidth scan', 'project': 'laser'})
        named = self.client.submit([{'id': 'read', 'device': 'aux', 'operation': 'position'}], name='线宽扫描', project='激光器')
        self.client.run(scan['id']).result(10), named.result(10)
        held = call('start_experiment', {'request_id': 'by-hand', 'project': 'laser', 'resources': ['stage']})

        def found(*args, **kwargs):
            return [run['id'] for run in self.client.runs(*args, **kwargs)]
        # Newest first; text in the name, project, request ID, ID or an instrument used, whatever its case.
        self.assertEqual(found(), [held['id'], named.id, scan['id']])
        self.assertEqual((found('LINEWIDTH'), found('线宽'), found('激光')), ([scan['id']], [named.id], [named.id]))
        self.assertEqual((found('laser'), found('device:aux'), found(scan['id'][4:14])),
                         ([held['id'], scan['id']], [named.id], [scan['id']]))
        self.assertEqual((found(state='completed'), found('laser', state='running'), found(before=named.id)),
                         ([named.id, scan['id']], [held['id']], [scan['id']]))
        self.assertNotIn('result', self.client.runs('linewidth')[0])
        with self.assertRaisesRegex(IOPError, 'state is one of queued, running, completed, failed, cancelled, interrupted'):
            self.client.runs(state='done')
        with self.assertRaisesRegex(IOPError, 'run_missing'):
            self.client.runs(before='run_missing')
        # An agent reads what tells one from another, and the ID to pass for older ones.
        listed = call('find_experiments', {'search': 'laser', 'limit': 1})
        self.assertEqual({key: listed['experiments'][0].get(key) for key in ('id', 'name', 'project', 'request_id', 'kind', 'state')},
                         {'id': held['id'], 'name': 'Experiment', 'project': 'laser', 'request_id': 'by-hand',
                          'kind': 'external', 'state': 'running'})
        self.assertEqual(listed['before'], held['id'])
        older = call('find_experiments', {'search': 'laser', 'limit': 1, 'before': listed['before']})
        self.assertEqual((older['experiments'][0]['id'], older['experiments'][0]['involved_resources']),
                         (scan['id'], ['device:stage']))
        self.assertNotIn('before', call('find_experiments', {'search': 'laser'}))
        self.client.run(held['id']).finish()
        # Search matches text values, not JSON nulls or escaped punctuation in their serialization.
        self.assertEqual(found('null'), [])
        quoted = self.client.submit([{'id': 'read', 'device': 'aux', 'operation': 'position'}],
                                    name='Line "A"\\B\nscan', project='null detector')
        quoted.result(10)
        for search in ('"A"', '\\B', '\nscan', 'null'):
            self.assertEqual(found(search), [quoted.id])

    def test_prompts_start_work_with_the_tools_offered(self):
        import asyncio
        import re
        from ai4instruments.iop import mcp
        server = mcp.create_server(self.client)
        names = {tool.name for tool in asyncio.run(server.list_tools())}
        run = self.client.submit([{'id': 'read', 'device': 'stage', 'operation': 'position'}])
        run.result(5)

        def text(name, **arguments):
            return asyncio.run(server.get_prompt(name, arguments)).messages[0].content.text
        texts = {'begin': text('begin'), 'connect': text('connect'), 'measure': text('measure', goal='the linewidth at 1550 nm'),
                 'research': text('research', question='Does the linewidth depend on the pump power?'),
                 'report': text('report', run_id=run.id), 'keep': text('keep', run_id=run.id)}
        self.assertEqual(sorted(prompt.name for prompt in asyncio.run(server.list_prompts())), sorted(texts))
        for name, body in texts.items():
            self.assertEqual(set(re.findall(r'`([a-z_]+)`', body)) - names, set(), name)
        self.assertTrue(texts['measure'].startswith('Goal: the linewidth at 1550 nm\n'))
        self.assertTrue(texts['research'].startswith('Question: Does the linewidth depend on the pump power?\n'))
        # Connecting names the guide it follows and verifies each instrument by what it does.
        self.assertIn('topic setup', texts['connect'])
        for kind in ('a sensor', 'an actuator', 'a controller'):
            self.assertIn(kind, texts['connect'])
        # The steps submitted are in front of the agent that turns them into a saved operation.
        self.assertIn('[{"id":"read","device":"stage","operation":"position"}]', texts['keep'])
        with patch.object(mcp, 'PROMPT_STEPS', 10):
            self.assertIn('experiment.json among its files', text('keep', run_id=run.id))
        with self.client.start_experiment(request_id='by-hand', resources=['stage']) as session:
            self.assertIn('Read what it did with `experiment`', text('keep', run_id=session.id))
        # A connection without the experiment tools offers the prompt that needs none of them.
        partial = mcp.create_server(self.client, selection='setup')
        self.assertEqual([prompt.name for prompt in asyncio.run(partial.list_prompts())], ['begin'])
        # Connecting registers instruments and verifies them in an experiment, so it needs both toolsets.
        for selection, offered in (('experiments', False), ('setup,experiments', True)):
            server_ = mcp.create_server(self.client, selection=selection)
            self.assertEqual('connect' in {prompt.name for prompt in asyncio.run(server_.list_prompts())}, offered, selection)

    def test_http_saved_methods_do_not_upload_gateway_paths(self):
        import asyncio
        from ai4instruments.iop import mcp
        server = mcp.create_server(self.client, http=True)
        with patch.object(self.client, 'save_operation') as save:
            with self.assertRaisesRegex(Exception, 'HTTP MCP cannot read gateway paths'):
                asyncio.run(server.call_tool('saved_operations', {
                    'definition': {'id': 'local-program'}, 'program': self.temp.name}))
            save.assert_not_called()
        method = {'id': 'read.position', 'layer': 'standard', 'description': 'Read the stage position',
                  'steps': [{'id': 'read', 'device': 'stage', 'operation': 'position'}]}
        asyncio.run(server.call_tool('saved_operations', {'definition': method}))
        self.assertEqual(self.client.saved_operation('read.position')['id'], 'read.position')

    def test_toolsets_offer_part_of_the_tools(self):
        import asyncio
        from ai4instruments.iop import mcp

        def names(selection):
            server = mcp.create_server(self.client, selection=selection)
            return {tool.name for tool in asyncio.run(server.list_tools())}, server.instructions
        every, instructions = names(None)
        grouped = [name for tools in mcp.TOOLSETS.values() for name in tools] + list(mcp.ALWAYS)
        # A new tool must be placed in one toolset.
        self.assertEqual(sorted(grouped), sorted(every))
        self.assertNotIn('toolsets', instructions)
        chosen, instructions = names('experiments, attention')
        self.assertEqual(chosen, set(mcp.ALWAYS) | set(mcp.TOOLSETS['experiments']) | set(mcp.TOOLSETS['attention']))
        self.assertIn('toolsets experiments, attention', instructions)
        self.assertIn('setup, episodes', instructions)
        with patch.dict(os.environ, {'IOP_MCP_TOOLSETS': 'episodes'}):
            self.assertEqual(names(None)[0], set(mcp.ALWAYS) | set(mcp.TOOLSETS['episodes']))
            self.assertEqual(names('all')[0], every)
        with self.assertRaisesRegex(ValueError, 'Unknown toolsets: experiment; choose from all, setup'):
            mcp.toolsets('experiment')
        args = agent_configuration(Path('/lab'), toolsets='attention,experiments')['mcpServers']['iop']['args']
        self.assertEqual(args[-3:], ['mcp', '--toolsets', 'experiments,attention'])

    def test_real_stdio_tools_configure_execute_and_retain_the_service(self):
        environment = dict(os.environ, IOP_TOKEN=self.config['token'])
        responses = queue.Queue()
        with tempfile.TemporaryFile(mode='w+', encoding='utf-8') as error_log:
            process = subprocess.Popen([sys.executable, '-m', 'ai4instruments.iop', '--endpoint',
                                        self.client.endpoint, 'mcp'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=error_log, text=True, encoding='utf-8', env=environment)
            def read():
                for line in process.stdout:
                    try:
                        responses.put(json.loads(line))
                    except ValueError:
                        responses.put({'unexpected_stdout': line})
            reader = threading.Thread(target=read, daemon=True)
            reader.start()
            sequence = 0
            def request(method, params):
                nonlocal sequence
                sequence += 1
                process.stdin.write(json.dumps({'jsonrpc':'2.0', 'id':sequence, 'method':method, 'params':params}) + '\n')
                process.stdin.flush()
                while True:
                    try:
                        response = responses.get(timeout=15)
                    except queue.Empty:
                        error_log.seek(0)
                        self.fail('MCP did not reply: ' + error_log.read())
                    self.assertNotIn('unexpected_stdout', response)
                    if response.get('id') == sequence:
                        self.assertNotIn('error', response, response)
                        return response['result']
            def call(name, arguments):
                value = request('tools/call', {'name':name, 'arguments':arguments})
                self.assertFalse(value.get('isError'), value)
                return value.get('structuredContent') or json.loads(value['content'][0]['text'])
            try:
                result = request('initialize', {'protocolVersion':'2025-11-25', 'capabilities':{},
                                                'clientInfo':{'name':'iop-integration', 'version':'1'}})
                self.assertEqual(result['serverInfo']['name'], 'IOP Runtime')
                process.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
                process.stdin.flush()
                tools = {t['name']: t for t in request('tools/list', {})['tools']}
                self.assertIn('submit_program', tools)
                self.assertIn('request_id', tools['submit_experiment']['inputSchema']['required'])
                context = call('lab_context', {})
                selected = call('describe_instrument', {'device':'stage', 'operations':['pos*']})
                missing = request('tools/call', {'name':'describe_instrument', 'arguments':{'device':'absent'}})
                self.assertTrue(missing['isError'])
                self.assertIn('not_found: Not found', missing['content'][0]['text'])
                self.assertEqual(list(selected['operations']), ['position'])
                self.assertEqual(context['status']['devices'], 3)
                self.assertNotIn(self.config['token'], json.dumps(context))
                # MCP starts brief; the previous summary is still explicitly available.
                self.assertEqual(self.client.context(detail='brief').keys(), context.keys())
                self.assertTrue(all('operations' not in device for device in context['devices']))
                summary = call('lab_context', {'detail': 'summary'})
                self.assertEqual(self.client.context().keys() - summary.keys(), {'operation', 'schemas'})
                definition = {'schema_version':1, 'id':'mcp-bench', 'devices':['stage']}
                self.assertEqual(call('configure_platform', {'definition':definition})['revision'], 1)
                self.assertEqual(call('describe_platform', {'platform':'mcp-bench'})['definition']['devices'], ['stage'])
                self.assertEqual(self.client.request('/v1/runs'), [])
                parameters = {'steps':[{'id':'read', 'device':'stage', 'operation':'position'}],
                              'platform':'mcp-bench', 'request_id':'mcp-read'}
                run = call('submit_experiment', parameters)
                self.assertEqual(call('submit_experiment', parameters)['id'], run['id'])
                self.client.run(run['id']).result(5)
                inspected = call('experiment', {'run_id':run['id'], 'include_result':True, 'limit':1})
                self.assertIn('read', inspected['result'])
                self.assertNotIn('next', inspected)
                # An experiment that stopped says, where it is read, how it continues.
                stopped = call('submit_experiment', {'request_id': 'mcp-stopped', 'steps': [
                    {'id': 'hold', 'device': 'stage', 'operation': 'wait', 'arguments': {'duration': 5}}]})
                self.client.run(stopped['id']).cancel()
                self.client.run(stopped['id']).wait(5, details=False)
                self.assertIn('continue_program', call('experiment', {'run_id': stopped['id']})['next'])
                self.assertEqual((len(inspected['operations']['operations']), inspected['more_files']), (1, False))
                external = call('start_experiment', {'request_id':'adaptive-scan', 'resources':['stage']})
                operation = {'run_id':external['id'], 'device':'stage', 'operation':'position', 'request_id':'adaptive-read'}
                accepted_op = call('invoke_operation', operation)
                waited = call('invoke_operation', dict(operation, request_id='adaptive-read-waited', wait=5))
                self.assertEqual((waited['state'], waited['result']['unit']), ('completed', 'deg'))
                self.assertNotIn('resources', waited)
                completed_op = self.client.run(external['id']).invoke_record('stage', 'position', request_id='adaptive-read')
                self.assertEqual(completed_op['id'], accepted_op['id'])
                saved = call('save_experiment_file', {'run_id':external['id'], 'name':'point.json',
                             'text':json.dumps(completed_op['result']), 'operation_ids':[completed_op['id']]})
                self.assertEqual(saved['operation_ids'], [completed_op['id']])
                batch_steps = [{'id':'first','device':'stage','operation':'position'},
                               {'id':'second','device':'stage','operation':'position'}]
                submitted = call('submit_operations', {'run_id':external['id'], 'steps':batch_steps, 'request_id':'mcp-batch'})
                batch = self.client.run(external['id']).batch(batch_steps, request_id='mcp-batch')
                self.assertEqual(submitted['operations'][0]['id'], batch[0]['id'])
                waited_batch = call('submit_operations', {'run_id':external['id'], 'steps':batch_steps,
                                                          'request_id':'mcp-batch-waited', 'wait':5})
                self.assertTrue(waited_batch['complete'])
                self.assertEqual([op['result']['unit'] for op in waited_batch['operations']], ['deg', 'deg'])
                acquired = call('save_acquisition', {'run_id':external['id'], 'name':'acquisition.json',
                    'operation_ids':[batch[-1]['id']], 'analysis':{'accepted':True}})
                self.assertEqual(acquired['operation_ids'], [batch[-1]['id']])
                episode = call('begin_episode', {'run_id': external['id'], 'episode_id': 'measurement',
                    'task': {'id': 'position', 'version': '1'}, 'observation': completed_op['result']})
                self.assertEqual(episode['next_sequence'], 0)
                record = {'sequence': 0, 'action': {'measure': True}, 'observation': batch[-1]['result'],
                    'reward': None, 'terminated': True, 'truncated': False, 'operation_ids': [batch[-1]['id']]}
                call('record_transition', {'run_id': external['id'], 'episode_id': 'measurement', 'transition': record})
                saved_episode = call('research_episodes', {'run_id': external['id'], 'episode_id': 'measurement'})
                self.assertEqual(saved_episode['episode']['state'], 'ended')
                self.assertEqual(saved_episode['transitions'][0]['operation_ids'], [batch[-1]['id']])
                self.assertIn('connection_parameters', call('available_adapters', {})['adapters'][0])
                self.assertIn('instruction', call('available_adapters', {'adapter':'manual'})['operation'])
                self.assertEqual(call('finish_experiment', {'run_id':external['id']})['state'], 'completed')
                self.assertEqual(call('release_instrument', {'device':'stage'})['state'], 'released')
                self.assertEqual(call('reconnect_instrument', {'device':'stage'})['state'], 'connected')
                self.client.register({'id':'hands', 'driver':'manual', 'config':{'operations':{'mount':{
                    'instruction':'Mount the {part}', 'parameters':{'part':{'type':'string'}},
                    'readings':{'seated':{'type':'boolean'}}}}}})
                step = self.client.submit([{'id':'mount', 'device':'hands', 'operation':'mount', 'arguments':{'part':'lens'}}])
                waiting = []
                for _ in range(100):
                    waiting = call('manual_tasks', {})
                    if waiting:
                        break
                    time.sleep(0.05)
                self.assertEqual(waiting[0]['instruction'], 'Mount the lens')
                call('report_manual_step', {'operation_id':waiting[0]['operation_id'], 'status':'done',
                                            'readings':{'seated':True}, 'by':'operator'})
                self.assertEqual(step.result(5)['mount']['readings'], {'seated':True})
                method = {'id':'axis.position', 'layer':'standard', 'description':'Move the stage and read where it arrived',
                    'parameters':{'angle':{'type':'number', 'minimum':-90, 'maximum':90}},
                    'steps':[{'id':'move', 'device':'stage', 'operation':'move_to', 'arguments':{'angle_deg':'${angle}'}},
                             {'id':'read', 'device':'stage', 'operation':'position'}],
                    'result':{'angle':{'step':'read', 'path':['angle_actual']}}}
                self.assertEqual(call('saved_operations', {'definition':method})['revision'], 1)
                self.assertEqual([item['id'] for item in call('saved_operations', {})], ['axis.position'])
                self.assertEqual(call('lab_context', {})['operations']['standard'], ['axis.position'])
                used = call('submit_experiment', {'steps':[{'id':'p', 'operation':'axis.position', 'arguments':{'angle':3}}],
                                                  'request_id':'mcp-saved-operation'})
                self.assertEqual(self.client.run(used['id']).result(5)['p'], {'angle':3})
                self.assertEqual(call('saved_operations', {'operation':'axis.position'})['uses']['completed'], 1)
                with tempfile.TemporaryDirectory() as folder:
                    Path(folder, 'experiment.py').write_bytes(b'from ai4instruments.iop import Client\n')
                    saved = call('saved_operations', {'definition':{'id':'stage.scan', 'layer':'workflow',
                                 'description':'Scan the stage'}, 'program':folder})
                self.assertEqual(saved['program']['files'], [{'name':'experiment.py', 'size':38}])
                self.assertIn('Client', call('saved_operations', {'operation':'stage.scan', 'file':'experiment.py'})['text'])
                ready = {'id':'aux.in_range', 'kind':'operating_point', 'description':'The auxiliary axis reads inside its range',
                         'verify':{'device':'aux', 'operation':'position'},
                         'accept':{'value':['angle_actual'], 'minimum':-90, 'maximum':90}}
                call('configure_platform', {'definition':{'schema_version':1, 'id':'aux-bench', 'devices':['aux'],
                                                         'conditions':[ready]}})
                self.assertEqual([(c['id'], c['state']) for c in call('operating_conditions', {})], [('aux.in_range', 'unknown')])
                self.assertIn({'action':'maintain_conditions', 'platform':'aux-bench', 'conditions':['aux.in_range'],
                               'submit':'/v1/conditions/maintain'}, call('lab_context', {})['next_steps'])
                relying = {'steps':[{'id':'read', 'device':'aux', 'operation':'position'}], 'request_id':'mcp-relying',
                           'requires':['aux.in_range']}
                refused = request('tools/call', {'name':'submit_experiment', 'arguments':relying})
                self.assertTrue(refused['isError'])
                self.assertIn('conditions_not_held: aux.in_range is unknown', refused['content'][0]['text'])
                maintained = call('operating_conditions', {'maintain':True, 'platform':'aux-bench',
                                                           'request_id':'mcp-maintain', 'wait':25})
                self.assertEqual((maintained['complete'], maintained['holds'], maintained['report'][0]['result']),
                                 (True, True, 'verified'))
                self.assertEqual(call('operating_conditions', {'maintenance':maintained['id']})['state'], 'completed')
                self.assertEqual(self.client.run(call('submit_experiment', relying)['id']).wait(5)['state'], 'completed')
                self.assertEqual(call('operating_conditions', {'condition':'aux.in_range'})['statistics']['verifications'], 1)
                due = call('operating_conditions', {'invalidate':'the mount was touched', 'conditions':['aux.in_range']})
                self.assertEqual((due[0]['state'], due[0]['reason']), ('due', 'the mount was touched'))
                touched = {'mount_touched': {'description': 'Someone touched the mount', 'conditions': ['aux.in_range']}}
                call('configure_platform', {'definition':{'schema_version':1, 'id':'aux-bench', 'devices':['aux'],
                                                         'conditions':[ready], 'disturbances':touched}, 'expected_revision':1})
                due = call('operating_conditions', {'disturbance':'mount_touched', 'platform':'aux-bench'})
                self.assertEqual((due[0]['state'], due[0]['reason']), ('due', 'mount_touched: Someone touched the mount'))
                # A program is named, and relies on conditions, as the other forms of experiment do.
                with tempfile.TemporaryDirectory() as folder:
                    Path(folder, 'experiment.py').write_bytes(b'')
                    program = {'path': folder, 'request_id': 'mcp-program', 'name': 'Dark count', 'project': 'detector'}
                    refused = request('tools/call', {'name': 'submit_program', 'arguments': dict(program, requires=['aux.in_range'])})
                    self.assertIn('conditions_not_held: aux.in_range is due', refused['content'][0]['text'])
                    submitted = call('submit_program', program)
                self.assertEqual(call('find_experiments', {'search': 'detector'})['experiments'][0]['id'], submitted['id'])
                accepted = call('submit_experiment', {'steps':[{'id':'wait', 'device':'aux', 'operation':'wait',
                                 'arguments':{'duration':0.5}}], 'request_id':'continue-after-agent'})
                process.stdin.close()
                process.wait(timeout=10)
                self.assertEqual(self.client.run(accepted['id']).wait(5)['state'], 'completed')
                self.assertEqual(self.client.request('/v1/status')['devices'], 4)
                self.assertEqual(process.returncode, 0)
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=10)
                reader.join(timeout=2)
                process.stdout.close()
                if not process.stdin.closed:
                    process.stdin.close()
