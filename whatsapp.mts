import assert from 'node:assert/strict';
import { once } from 'node:events';
import fs from 'node:fs';
import { createServer } from 'node:net';
import { setTimeout as sleep } from 'node:timers/promises';
import { setRuntimeConfigSnapshot } from './src/plugin-sdk/runtime-config-snapshot.ts';
import { setLoggerOverride } from './src/plugin-sdk/runtime-env.ts';
import { monitorWebChannel } from './extensions/whatsapp/src/auto-reply/monitor.ts';

import { createRuntimeChannel } from './src/plugins/runtime/runtime-channel.ts';
import { setWhatsAppRuntime } from './extensions/whatsapp/src/runtime.ts';
const channelRuntime=createRuntimeChannel();
setWhatsAppRuntime({channel:channelRuntime});
const phase = process.argv[2];
const folder = process.env.OPENCLAW_STATE_DIR!;
const logfile = folder + '/events.log';
fs.mkdirSync(folder,{recursive:true});
setLoggerOverride({level:'info', file:logfile});
setRuntimeConfigSnapshot({channels:{whatsapp:{accounts:{east:{},west:{}}}}});
let connections=0;
const sockets = new Set();
const server = createServer((socket)=>{
  connections++;
  sockets.add(socket);
  socket.on("error",()=>{});
  socket.on("close",()=>sockets.delete(socket));
});
server.listen(0,'127.0.0.1');
await once(server,'listening');
process.env.OPENCLAW_WHATSAPP_WEB_SOCKET_URL='ws://127.0.0.1:'+server.address().port;
try {
 for (const id of ['east','west']) {
   await monitorWebChannel(false,undefined,true,undefined,undefined,undefined,{
     accountId:id, channelRuntime, socketTiming:{connectTimeoutMs:700},reconnect:{maxAttempts:2,initialMs:250,jitter:0}
   });
 }
 await sleep(200);
 const log = fs.readFileSync(logfile,'utf8').split('\n').filter(line=>line.includes("web reconnect: setup status error"));
 const tags=log.map(line=>JSON.parse(line)).map(row=>Object.values(row).find((v)=>v&&typeof v==='object'&&v.accountId)?.accountId ?? null);
 console.log('PROOF',JSON.stringify({phase,connections,records:log.length,accountIds:tags}));
 assert.equal(connections,4);
 assert.deepEqual(tags,phase==='base'?[null,null,null,null]:['east','east','west','west']);
} finally {
 for(const socket of sockets) socket.destroy();
 server.close();
}
process.exit(0);
