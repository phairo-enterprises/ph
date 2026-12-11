import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {test} from 'node:test';
import vm from 'node:vm';

const html = await readFile(new URL('./phone.html', import.meta.url), 'utf8');
const script = html.split('<script>')[1].split('</script>')[0];
const deviceOrigin = 'http://192.168.42.10:12783';
const gameOrigin = 'https://backupstrats.com';
const id = '1234567890abcdef1234567890abcdef';

test('paired website discovery grants no transfer, URL forwarding or direct live access', async () => {
  const elements = new Map(), listeners = new Map(), posts = [], reads = [];
  const target = {closed:false, postMessage(message, origin) { posts.push({message,origin}); }};
  let opened, valid = true;
  function get(name) {
    if (!elements.has(name)) elements.set(name, {hidden:true, getContext:()=>({clearRect(){}}), replaceChildren(){}});
    return elements.get(name);
  }
  const app = vm.createContext({
    document:{getElementById:get}, Option:class {}, URL, URLSearchParams, Uint8Array,
    crypto:{getRandomValues(buffer){buffer.fill(2);return buffer;}}, location:{origin:deviceOrigin},
    window:{open(url){opened=new URL(url);return target;}},
    addEventListener:(name, listen)=>listeners.set(name,listen), setInterval(){},
    async fetch(url) {
      reads.push(url);
      return valid ? {ok:true,status:200,json:async()=>({runs:[],more:false})} :
        {ok:false,status:401,json:async()=>({error:'Pair again'})};
    }
  });
  vm.runInContext(script,app);
  await new Promise(resolve=>setImmediate(resolve));
  get('game').onclick();
  const pair = new URLSearchParams(opened.hash.slice(1)).get('pair');
  const discover = (source=target, origin=gameOrigin, key=pair, type='wf.comma.discover') =>
    listeners.get('message')({source,origin,data:{type,pair:key,url:'/wf-trails/live?details=1'}});
  discover({});
  discover(target,deviceOrigin);
  discover(target,gameOrigin,'0'.repeat(32));
  discover(target,gameOrigin,pair,'wf.comma.ready.v2');
  target.closed=true;
  discover();
  assert.equal(posts.length,0);
  target.closed=false;
  discover();
  assert.deepEqual(JSON.parse(JSON.stringify(posts)), [{origin:gameOrigin,message:{
    type:'wf.comma.capabilities',pair,capabilities:{
      schema:'wf.comma.capabilities.v1',transport:'bridge',
      chunk:{schema:'wf.comma.trail.v1',maxSamples:512,ack:true,liveHintMs:1500}
    }
  }}]);
  assert.equal(vm.runInContext('ready',app),false);
  assert.deepEqual(reads,['/wf-trails/runs?offset=0']);
  valid=false;
  listeners.get('visibilitychange')();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(get('pairing').hidden,false);
  discover();
  assert.equal(posts.length,1);
});

test('offline plot and exact-origin handoff survive a suspended tab, lost acknowledgement and duplicate', async () => {
  let now = 1000, count = 0, extraRuns = [];
  const second = 'c'.repeat(32), third = 'd'.repeat(32);
  const posts = [], strokes = [], fills = [], starts = [], elements = new Map(), listeners = new Map();
  const child = {closed:false, postMessage(message, origin) { posts.push({message,origin}); }};
  const ctx = {clearRect(){}, beginPath(){}, moveTo(){}, lineTo(){},
    fill() { fills.push(this.fillStyle); }, stroke() { strokes.push(this.strokeStyle); }};
  const framePosts = [];
  const frameWindow = {closed:false,postMessage:(message,origin)=>framePosts.push({message,origin})};
  const element = () => ({hidden:false,getContext:()=>ctx,replaceChildren(){},scrollIntoView(){},
    removeAttribute(name){delete this[name];}});
  function get(id) {
    if (!elements.has(id)) {
      elements.set(id,element());
      if (id === 'embedded') elements.get(id).contentWindow = frameWindow;
      if (id === 'liveGame') elements.get(id).hidden = true;
    }
    return elements.get(id);
  }
  function sample(i) {
    return {tMs:i*250,xMm:i*2,yMm:i,zMm:1,yawMrad:3,
      telemetry:{preview:{path:[[0,0,0],[2500,0,0]],lanes:[[[0,-1400,0],[2500,-1400,0]]]}}};
  }
  function fetch(url) {
    const u = new URL(url,deviceOrigin);
    let data;
    if (u.pathname === '/wf-trails/capabilities') data = {schema:'wf.comma.capabilities.v1',chunk:{schema:'wf.comma.trail.v1'}};
    else if (u.pathname === '/wf-trails/runs') data = {runs:count ? [...extraRuns,{trip:id,segments:[{segment:0,count}]}] : [],more:false};
    else if (u.pathname === '/wf-trails/chunk') {
      const start = Number(u.searchParams.get('start')); starts.push(start);
      const trip = u.searchParams.get('trip');
      const n = trip === id ? count : extraRuns.find(r=>r.trip===trip).segments[0].count;
      data = {chunk:{schema:'wf.comma.trail.v1',trip,segment:0,start,
        samples:Array.from({length:Math.min(512,n-start)}, (_,i)=>sample(start+i))}};
      if (start + data.chunk.samples.length === n) data.live = true;
    } else throw Error('unexpected request '+url);
    return Promise.resolve({ok:true,status:200,json:async()=>data});
  }
  let opened;
  const app = vm.createContext({
    document:{getElementById:get}, Option: class {}, fetch,
    Date:{now:()=>now}, URL, URLSearchParams, Uint8Array,
    crypto:{getRandomValues(buffer){buffer.fill(3);return buffer;}}, location:{origin:deviceOrigin},
    window:{open(url){ opened=new URL(url);return child; }},
    addEventListener:(name, listen)=>listeners.set(name,listen), setInterval(){},
  });
  vm.runInContext(script,app);
  const settle = () => new Promise(resolve=>setImmediate(resolve));
  await settle();
  assert.equal(get('game').disabled, false, 'prepare the phone while parked before the first drive');
  assert.equal(get('embed').disabled, false);
  assert.equal(posts.length, 0);
  get('game').onclick();
  const pair = new URLSearchParams(opened.hash.slice(1)).get('pair');
  assert.equal(new URLSearchParams(opened.hash.slice(1)).get('source'), deviceOrigin);
  assert.equal(opened.origin, gameOrigin);
  assert.equal(opened.searchParams.get('open'),'comma');
  const notify = (type, extra={}, source=child, origin=gameOrigin, key=pair) =>
    listeners.get('message')({source,origin,data:{type,pair:key,...extra}});
  notify('wf.comma.ready', {}, {}, gameOrigin);
  notify('wf.comma.ready', {}, child, deviceOrigin);
  notify('wf.comma.ready', {}, child, gameOrigin, 'b'.repeat(32));
  assert.equal(posts.length,0);
  notify('wf.comma.ready');
  await settle();
  assert.equal(posts.length,0, 'wait for the first motion without a second connection gesture');
  count = 513;
  now += 2100;
  await vm.runInContext('tick()',app);
  assert.ok(strokes.includes('#ffa956'), 'driven trail drawn without internet');
  assert.ok(strokes.includes('#71d3f8') && strokes.includes('#7fabc4'), 'future path and lanes drawn');
  assert.ok(fills.includes('#ceeb7c'), 'vehicle marker drawn');
  assert.match(html,/canvas\{display:block;width:100%;height:auto;/);
  assert.equal(posts.length,1);
  assert.equal(posts[0].origin,gameOrigin);
  assert.equal(posts[0].message.chunk.start,0);
  assert.equal(posts[0].message.chunk.samples.length,512);
  assert.equal(posts[0].message.pair,pair);
  assert.equal(posts[0].message.live,undefined);
  assert.equal(posts[0].message.observedAtMs,undefined);

  // Simulate resuming after a hidden mobile tab stopped running timers; the recorder progressed.
  count=540; now+=90000;
  listeners.get('visibilitychange')();
  await settle();
  assert.equal(posts.length,2);
  assert.deepEqual(posts[1].message,posts[0].message);  // unacknowledged bytes are retried
  notify('wf.comma.ack',{trip:id,segment:1,next:512});
  notify('wf.comma.ack',{trip:id,segment:0,next:511});
  await settle();
  assert.equal(posts.length,2);
  notify('wf.comma.ack',{trip:id,segment:0,next:512});
  await settle();
  assert.equal(posts[2].message.chunk.start,512);
  assert.equal(posts[2].message.chunk.samples.length,28);
  assert.equal(posts[2].message.live,true);
  assert.equal(posts[2].message.observedAtMs,now);
  notify('wf.comma.ack',{trip:id,segment:0,next:512});  // old ack cannot skip newer data
  await settle();
  assert.equal(posts.length,3);
  notify('wf.comma.ack',{trip:id,segment:0,next:540});
  await settle();
  assert.match(get('status').textContent,/received the recorded drive/);
  count=541; now+=2300;
  await vm.runInContext('tick()',app);
  assert.equal(posts[3].message.chunk.start,540);
  notify('wf.comma.ack',{trip:id,segment:0,next:541});
  await settle();
  // Two subsequent ignition cycles appeared during another suspension. Finish them in order.
  extraRuns = [third,second].map(trip=>({trip,segments:[{segment:0,count:1}]}));
  now += 20000;
  listeners.get('visibilitychange')();
  await settle();
  assert.equal(posts[4].message.chunk.trip,second);
  notify('wf.comma.ack',{trip:second,segment:0,next:1});
  await settle();
  now += 2100;
  await vm.runInContext('tick()',app);
  assert.equal(posts[5].message.chunk.trip,third);
  notify('wf.comma.error',{message:'Storage full'});
  await settle();
  assert.match(get('status').textContent,/Storage full/);
  get('embed').onclick();
  assert.equal(get('liveGame').hidden,false);
  const frameURL = new URL(get('embedded').src);
  const frameParams = new URLSearchParams(frameURL.hash.slice(1));
  assert.equal(frameParams.get('mode'),'embedded');
  assert.equal(frameParams.get('source'),deviceOrigin);
  assert.equal(frameURL.origin,gameOrigin);
  assert.equal(frameURL.searchParams.get('open'),'comma');
  const framePair = frameParams.get('pair');
  notify('wf.comma.ready',{},child,gameOrigin,framePair);   // former game tab cannot access the frame's run
  notify('wf.comma.ready',{},frameWindow,deviceOrigin,framePair);
  await settle();
  assert.equal(framePosts.length,0);
  notify('wf.comma.ready',{},frameWindow,gameOrigin,framePair);
  await settle();
  assert.equal(framePosts[0].origin,gameOrigin);
  assert.equal(framePosts[0].message.chunk.trip,third);
  assert.equal(framePosts[0].message.pair,framePair);
  const observedAt = now;
  assert.equal(framePosts[0].message.observedAtMs,observedAt);
  now += 400;
  notify('wf.comma.ready',{},frameWindow,gameOrigin,framePair);
  await settle();
  assert.equal(framePosts[1].message.observedAtMs,observedAt); // retries retain the original observation time
  now -= 100; // wall clock moved backward since last send
  notify('wf.comma.ready',{},frameWindow,gameOrigin,framePair);
  await settle();
  assert.equal(framePosts[2].message.live,undefined);
  assert.deepEqual(framePosts[2].message.chunk,framePosts[0].message.chunk);
  now += 90000;
  notify('wf.comma.ready',{},frameWindow,gameOrigin,framePair);
  await settle();
  assert.equal(framePosts[3].message.live,undefined);
  assert.equal(framePosts[3].message.observedAtMs,undefined);
  notify('wf.comma.ack',{trip:third,segment:0,next:1},frameWindow,gameOrigin,framePair);
  await settle();
  assert.match(get('status').textContent,/received the recorded drive/);
  get('leave').onclick();
  assert.equal(get('liveGame').hidden,true);
  assert.equal(get('embedded').src,undefined);
  notify('wf.comma.ready',{},frameWindow,gameOrigin,framePair);
  await settle();
  assert.equal(framePosts.length,4);
  get('embed').onclick();
  const nextPair = new URLSearchParams(new URL(get('embedded').src).hash.slice(1)).get('pair');
  notify('wf.comma.ready',{},frameWindow,gameOrigin,nextPair);
  await settle();
  assert.equal(framePosts[4].message.live,true);
  now += 90000;
  listeners.get('visibilitychange')();
  await settle();
  assert.equal(framePosts[5].message.live,undefined);
  assert.equal(framePosts[5].message.observedAtMs,undefined);
  assert.deepEqual(framePosts[4].message.chunk,framePosts[5].message.chunk);
});

test('retry rechecks authorization, resumes after receiver recovery and discards superseded requests', async () => {
  for (const result of [200,401,403,503,'replaced','unsupported']) {
    const posts=[],elements=new Map(),reads=[];
    const child={closed:false,postMessage(data){posts.push(data);}};
    const ctx={clearRect(){},beginPath(){},moveTo(){},lineTo(){},fill(){},stroke(){}};
    function get(name) {
      if (!elements.has(name)) elements.set(name,{hidden:true,getContext:()=>ctx,replaceChildren(){}});
      return elements.get(name);
    }
    let opened, message, complete;
    const auth = new Promise(resolve=>{complete=resolve;});
    async function fetch(url, options) {
      const path=new URL(url,deviceOrigin);
      reads.push(path.pathname);
      assert.equal(options.redirect,'error');
      assert.equal(options.mode,'same-origin');
      if (path.pathname==='/wf-trails/capabilities') return auth;
      if (path.pathname==='/wf-trails/runs')
        return {status:200,ok:true,json:async()=>({runs:[{trip:id,segments:[{segment:0,count:513}]}],more:false})};
      assert.equal(path.pathname,'/wf-trails/chunk');
      const start=Number(path.searchParams.get('start'));
      return {status:200,ok:true,json:async()=>({chunk:{trip:id,segment:0,start,schema:'wf.comma.trail.v1',
        samples:Array.from({length:Math.min(512,513-start)},(_,i)=>({xMm:i,yMm:0,zMm:0,yawMrad:0,tMs:250*(start+i)}))}})};
    }
    const app=vm.createContext({document:{getElementById:get},Option:class {},URL,URLSearchParams,Uint8Array,
      location:{origin:deviceOrigin},fetch,crypto:{getRandomValues(a){a.fill(3);return a;}},
      window:{open(url){opened=new URL(url);return child;}},setInterval(){},
      addEventListener(name,fn){if(name==='message')message=fn;}});
    vm.runInContext(script,app);
    const settle=()=>new Promise(resolve=>setImmediate(resolve));
    await settle();
    get('game').onclick();
    const pair=new URLSearchParams(opened.hash.slice(1)).get('pair');
    const notify=(type,fields={})=>message({origin:gameOrigin,source:child,data:{type,pair,...fields}});
    notify('wf.comma.ready');
    await settle();
    assert.equal(posts.length,1);
    notify('wf.comma.error',{message:'Fitting paused'});
    notify('wf.comma.ready');
    notify('wf.comma.ready');
    assert.equal(posts.length,1,'no resend before authorization');
    assert.equal(reads.filter(path=>path==='/wf-trails/capabilities').length,1);
    if (result==='replaced') get('game').onclick();
    const code=typeof result==='number'?result:200;
    complete({status:code,ok:code===200,json:async()=>({error:'Access expired',
      schema:result==='unsupported'?'wf.comma.capabilities.v2':'wf.comma.capabilities.v1',chunk:{schema:'wf.comma.trail.v1'}})});
    await settle();
    if (result===200) {
      assert.equal(posts.length,2);
      assert.deepEqual(posts[1],posts[0]);
      notify('wf.comma.ack',{trip:id,segment:0,next:512});
      await settle();
      assert.equal(posts[2].chunk.start,512);
    } else {
      assert.equal(posts.length,1);
      if (code!==200) {
        notify('wf.comma.ready');
        await settle();
        assert.equal(posts.length,1);
        assert.equal(get('pairing').hidden,false);
      }
    }
  }
});
