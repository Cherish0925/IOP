import test from 'node:test';
import assert from 'node:assert/strict';
import {spawn, execFileSync} from 'node:child_process';
import {mkdtemp, readFile, writeFile, rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join, resolve} from 'node:path';
import {fileURLToPath} from 'node:url';
import {IOP} from '../dist/index.js';

test('TypeScript experiment package calls the running service and streams results', {timeout:30000}, async()=>{
  const root = fileURLToPath(new URL('../../../../', import.meta.url));
  const home = await mkdtemp(join(tmpdir(),'iop-typescript-'));
  const python = process.env.IOP_TEST_PYTHON || 'python3';
  const env = {...process.env, PYTHONPATH:join(root,'src')};
  let child, client;
  try {
    const program = `import {IOP} from './iop.mjs';
const client = new IOP(process.env.IOP_ENDPOINT, process.env.IOP_TOKEN);
const run = client.run(process.env.IOP_RUN_ID);
const previous = await run.checkpoints();
if (!previous.main) { await run.checkpoint({next:0}); process.exit(17); }
const op = await run.invokeRecord('stage','position');
const result = op.result;
const episode = await run.beginEpisode('position', {task:{id:'positioning',version:'1'}, observation:result});
await episode.record({sequence:0,action:'read',observation:result,reward:null,terminated:true,truncated:false,operation_ids:[op.id]});
if ((await episode.transitions()).transitions.length !== 1) throw Error('Missing episode transition');
const stream = await run.stream('signal',{format:'uint8',channels:[{name:'sample'}]});
await stream.append(new Blob([new Uint8Array(4096).fill(7)]),0);
await stream.append(new Blob([new Uint8Array(4096).fill(7)]),0);
await run.upload('samples.bin',new Blob([new Uint8Array(1048577).fill(42)]));
await run.saveResult({angle:result.angle_actual});
`;
    await writeFile(join(home,'experiment.mjs'),program);
    await writeFile(join(home,'iop.mjs'),await readFile(new URL('../dist/index.js', import.meta.url)));
    execFileSync(python,['-c',`import json,zipfile,sys
from pathlib import Path
p=Path(sys.argv[1])
with zipfile.ZipFile(p/'package.zip','w') as z:
 z.writestr('package.json',json.dumps({'command':['node','experiment.mjs'],'resume':True}))
 for name in ('experiment.mjs','iop.mjs'): z.write(p/name,name)
`,home],{env});
    child = spawn(python,['-u','-c',`import sys, array
from ai4instruments.iop import Driver, arrays
from ai4instruments.iop.config import initialize,save_json,home_path
from ai4instruments.iop.cli import serve
class Analyzer(Driver):
    def describe(self): return {'operations':{'sweep':{'parameters':{},'effect':'observe'}}}
    def invoke(self, operation, arguments, context):
        dip = array.array('d', [1 - 0.8 / (1 + ((i - 600) / 20) ** 2) for i in range(1001)])
        axis = {'name':'frequency','unit':'Hz','start':1e9,'step':1e5}
        return arrays.result(dip.tobytes(), arrays.check_result({'dtype':'float64','axes':[axis]}), context, 'trace')
p=home_path(sys.argv[1]); c=initialize(p,True,0);c['discovery_interval']=0;save_json(p/'config.json',c)
serve(p)
`,home],{env,stdio:['ignore','pipe','pipe']});
    let errors = '';
    child.stderr.on('data',data=>{errors += data.toString();});
    const endpoint = await new Promise((resolve,reject)=>{
      let output = '';
      child.stdout.on('data',data=>{output += data.toString(); const found=output.match(/http:\/\/127\.0\.0\.1:\d+/);if(found)resolve(found[0]);});
      child.once('exit',code=>reject(Error('Service exited: '+code+' '+errors)));
    });
    const config = JSON.parse(await readFile(join(home,'config.json'),'utf8'));
    client = new IOP(endpoint,config.token);
    await client.configureResources({cpu:4});
    assert.ok((await client.adapters()).some(item=>item.name==='command'));
    assert.match(await client.guide('sweeps'), /^# Sweeps/);
    const catalog = await client.instrumentCatalog({model:'SR830'});
    assert.equal(catalog.total, 1);
    assert.ok(catalog.profiles[0].operations.includes('read_x'));
    const run = await client.submitPackage(new Uint8Array(await readFile(join(home,'package.zip'))),{resources:['stage']});
    assert.equal((await run.wait()).state, 'failed');
    assert.deepEqual((await client.runs({search:'device:stage',state:'failed'})).map(found=>found.id), [run.id]);
    assert.deepEqual(await client.runs({search:'nothing-named-so'}), []);
    assert.equal((await run.checkpoints()).main.state.next, 0);
    assert.equal((await run.resume('next-attempt')).attempt, 2);
    assert.deepEqual(await run.result(),{angle:0});
    assert.equal((await (await run.stream('signal')).info()).chunks, 1);
    assert.deepEqual((await run.streams()).map((s) => [s.name, s.chunks, s.bytes]), [['signal', 1, 4096]]);
    const signal = await (await run.stream('signal')).readArray({points: 4});
    assert.deepEqual([signal.summary.count, signal.summary.min, signal.summary.max, signal.envelope?.mean], [4096, 7, 7, [7, 7, 7, 7]]);
    const whole = new Uint8Array(await (await (await run.stream('signal')).arrayFile()).arrayBuffer());
    assert.deepEqual([String.fromCharCode(...whole.subarray(1, 6)), whole.length % 64, whole.subarray(-4096).every((v) => v === 7)], ['NUMPY', 0, true]);
    const context = await client.context();
    assert.ok(!('connections' in context.discovery));
    const brief = await client.context(false, 'brief');
    assert.deepEqual(brief.operations, context.operations);
    assert.ok(brief.devices.every(device => !('operations' in device) && device.operation_count > 0));
    const history = await client.deviceHistory('stage');
    const definition = {...history[0].definition, config:{...history[0].definition.config, name:'Translation'}};
    await client.configureDevice('stage', definition, history[0].revision);
    const changes = await client.changes(context.cursor);
    assert.ok(changes.changes.some(e => e.kind === 'device.configured'));
    await assert.rejects(client.configureDevice('stage', definition, history[0].revision), e => e.code === 'configuration_changed');
    const external = await client.startExperiment({name:'External scan', resources:['stage'], request_id:'external-scan'});
    const measured = await external.invokeRecord('stage','position',{}, {requestId:'external-read'});
    assert.equal(measured.run_id, external.id);
    const attached = client.run(external.id);
    assert.equal((await attached.invokeRecord('stage','position',{}, {requestId:'external-read'})).id, measured.id);
    await attached.upload('position.json', new Blob([JSON.stringify(measured.result)]), undefined, [measured.id]);
    await attached.saveResult({points:1});
    await attached.finish();
    assert.deepEqual(await external.result(), {points:1});
    assert.equal((await external.operations()).operations.length, 1);
    const continuous = await client.startExperiment({resources:['stage','aux'],request_id:'continuous'});
    const steps = [
      {id:'move',device:'stage',operation:'move_to',arguments:{angle_deg:21}},
      {id:'read',device:'stage',operation:'position'},
      {id:'other',device:'aux',operation:'position',after:[]}
    ];
    const batch = await continuous.batch(steps,{requestId:'point-21'});
    assert.equal(batch[1].result.angle_actual,21);
    assert.deepEqual((await continuous.batch(steps,{requestId:'point-21'})).map(op=>op.id),batch.map(op=>op.id));
    const acquisition = await continuous.saveAcquisition('point.json',[batch[1].id],{sample:'example'},{accepted:true});
    const stored = await (await continuous.download(acquisition.id)).json();
    assert.deepEqual(stored.operations[0].result,batch[1].result);
    await continuous.finish();
    await client.release('stage');
    await assert.rejects(client.invoke('stage','position'),e=>e.code==='device_released');
    await client.reconnect('stage');
    await client.saveOperation({id:'axis.position',layer:'standard',description:'Move the stage and read where it arrived',
      parameters:{angle:{type:'number',minimum:-90,maximum:90}},
      steps:[{id:'move',device:'stage',operation:'move_to',arguments:{angle_deg:'${angle}'}},{id:'read',device:'stage',operation:'position'}],
      result:{angle:{step:'read',path:['angle_actual']}}});
    assert.deepEqual((await (await client.submit([{id:'p',operation:'axis.position',arguments:{angle:7}}])).result()).p,{angle:7});
    assert.equal((await client.savedOperation('axis.position')).uses.completed,1);
    assert.deepEqual((await client.savedOperations()).map(o=>o.id),['axis.position']);
    assert.deepEqual((await client.savedOperations({search:'MOVE',limit:1})).map(o=>o.id),['axis.position']);
    assert.deepEqual(await client.savedOperations({search:'move',offset:1,limit:1}),[]);
    const note = await run.upload('research.md',new Blob(['Observed ΔT = 3 K. Next change the duration.']));
    assert.equal((await run.filePage(0,1,'RESEARCH')).files[0].id,note.id);
    let text = '', offset = 0;
    do {
      const page = await run.readFile(note.id,offset,7);
      text += page.text; offset = page.next_offset;
    } while (offset !== null);
    assert.equal(text,'Observed ΔT = 3 K. Next change the duration.');
    await client.configurePlatform({schema_version:1,id:'ts-bench',devices:['stage'],conditions:[{id:'stage.in_range',kind:'operating_point',
      description:'The stage reads inside its range',verify:{device:'stage',operation:'position'},accept:{value:['angle_actual'],minimum:-90,maximum:90}}]});
    const relying = [{id:'read',device:'stage',operation:'position'}];
    await assert.rejects(client.submit(relying,{requires:['stage.in_range']}),e=>e.code==='conditions_not_held');
    const pass = await client.maintain({platform:'ts-bench'});
    assert.deepEqual([pass.holds,pass.report[0].result],[true,'verified']);
    assert.equal((await client.conditions('ts-bench'))[0].state,'holds');
    assert.equal((await (await client.submit(relying,{requires:['stage.in_range']})).wait()).state,'completed');
    assert.equal((await client.condition('stage.in_range')).statistics.verifications,1);
    assert.equal((await client.invalidate(['stage.in_range'],'the stage was touched'))[0].state,'due');
    await client.register({id:'analyzer',driver:'__main__:Analyzer'});
    const sweep = await client.submit([{id:'sweep',device:'analyzer',operation:'sweep'}]);
    assert.equal((await sweep.wait()).state,'completed');
    const swept = (await sweep.operations()).operations[0].id;
    const view = await client.readArray(swept,{points:8});
    assert.deepEqual([view.summary.min_index, view.envelope?.min.length, view.along.unit],[[600],8,'Hz']);
    assert.ok(Math.abs((view.summary.min_at ?? 0) - 1.06e9) < 1);
    assert.equal((await client.readArray(swept,{low:1.0598e9,high:1.0602e9})).values?.length,5);
    assert.deepEqual((await client.readArray(swept,{level:0.6})).crossings?.map(c=>[c.at,c.rising]),[[1.058e9,false],[1.062e9,true]]);
    assert.equal((await client.readArray(swept,{low:1.0598e9,high:1.0602e9,fit:'line'})).fit?.slope,0);
    const turned = await client.submit([{id:'turn',device:'stage',operation:'move_to',arguments:{duration:0},sweep:{angle_deg:{start:0,stop:30,points:4}}}]);
    const gathered = await turned.result();
    assert.deepEqual(gathered.turn.angle_actual.values,[0,10,20,30]);
    const along = await turned.readArray({field:'turn.angle_actual'});
    assert.deepEqual([along.summary.max_at,along.along.unit,along.unit],[30,'deg','deg']);
    const stopped = await client.submit([{id:'turn',device:'stage',operation:'move_to',arguments:{duration:0},
      sweep:{angle_deg:{start:0,stop:30,points:4}},until:{path:['angle_actual'],above:15}}]);
    assert.deepEqual((await stopped.result()).turn.angle_actual.values,[0,10,20,null]);
    await client.register({id:'bench',driver:'manual',config:{operations:{mount:{instruction:'Mount {sample}',
      parameters:{sample:{type:'string'}},readings:{mass_g:{type:'number',minimum:0}}}}}});
    const mounting = await client.submit([{id:'mount',device:'bench',operation:'mount',arguments:{sample:'S-1'}}]);
    let tasks = [];
    for (let i = 0; i < 100 && !tasks.length; i++) { tasks = await client.manualTasks(); if (!tasks.length) await new Promise(r=>setTimeout(r,50)); }
    assert.equal(tasks[0].instruction,'Mount S-1');
    await client.reportManual(tasks[0].operation_id,'done',{mass_g:2.5},'','ts');
    assert.deepEqual((await mounting.result()).mount.readings,{mass_g:2.5});
    const slipped = await client.submit([{id:'mount',device:'bench',operation:'mount',arguments:{sample:'S-2'}}]);
    for (tasks = []; !tasks.length;) { tasks = await client.manualTasks(); if (!tasks.length) await new Promise(r=>setTimeout(r,50)); }
    await client.reportManual(tasks[0].operation_id,'unsure');
    assert.equal((await slipped.wait()).state,'failed');
    assert.deepEqual(await client.resolveResources(['device:bench'],'S-2 seated'),{released:['device:bench']});
    assert.deepEqual((await external.files()).find(f => f.name === 'output/position.json').operation_ids, [measured.id]);
    const file = (await run.files()).find(item=>item.name==='output/samples.bin');
    assert.equal(file.size,1048577);
    const response = await run.download(file.id);
    const bytes = new Uint8Array(await response.arrayBuffer());
    assert.equal(bytes.length,1048577); assert.equal(bytes[bytes.length-1],42);
    const events=[]; for await (const event of run.watch()) events.push(event);
    assert.ok(events.some(event=>event.kind==='operation.completed'));
    assert.ok(events.some(event=>event.kind==='run.completed'));
  } finally {
    if (client) await client.request('/v1/shutdown',{}).catch(()=>{});
    if (child && child.exitCode===null) await new Promise(resolve=>{
      const timer=setTimeout(()=>child.kill(),3000);
      child.once('exit',()=>{clearTimeout(timer);resolve();});
    });
    await rm(home,{recursive:true,force:true});
  }
});
