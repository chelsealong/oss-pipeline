import { createQaGatewayChild } from './extensions/qa-lab/src/gateway-child.ts';
import { startQaMockOpenAiServer } from './extensions/qa-lab/src/providers/mock-openai/server.ts';
import { getFreePort } from './src/test-utils/ports.ts';
import { setTimeout as sleep } from 'node:timers/promises';
import path from 'node:path';
const phase=process.argv[2], repoRoot=process.cwd(), mock=await startQaMockOpenAiServer();
const host=createQaGatewayChild(),port=await getFreePort();
let stage='startup';
try {
 const g=await host.start({repoRoot,
    command:{executablePath:process.execPath,cwd:repoRoot,argsPrefix:[path.join(repoRoot,'dist/index.js')],usePackagedPlugins:true},
    providerBaseUrl:mock.baseUrl+'/v1',providerMode:'mock-openai',
    transportBaseUrl:'http://127.0.0.1',controlUiEnabled:false,
    enabledPluginIds:['voice-call'],
    mutateConfig: cfg=>({...cfg,plugins:{...cfg.plugins,enabled:true,
      allow:[...new Set([...(cfg.plugins?.allow??[]),'voice-call'])],
      entries:{...cfg.plugins?.entries,'voice-call':{enabled:true,config:{
        enabled:true,provider:'mock',reports:{enabled:true},serve:{port,bind:'127.0.0.1',path:'/voice/webhook'}
      }}}}})
 });
 stage='reload-voice-service';
 const config=await g.call('config.get',{});
 const nextPort=await getFreePort();
 if (nextPort===port)throw Error('same port');
 const raw=JSON.stringify({plugins:{entries:{'voice-call':{config:{serve:{port:nextPort}}}}}});
 const changed=await g.call('config.patch',{baseHash:config.hash,raw},{timeoutMs:50000});
 if(!changed.ok)throw Error('patch not accepted');
 stage='observe-new-service';
 let moved=false;
 for(let i=0;i<80;i++) {
  try {
    await fetch('http://127.0.0.1:'+nextPort+'/voice/webhook',{method:'GET',signal:AbortSignal.timeout(500)});
    moved=true;break;
  } catch {}
  await sleep(500);
 }
 if(!moved)throw Error('new service not listening');
 await sleep(1500);
 await g.call('config.get',{});
 console.log('PROOF',JSON.stringify({phase,configPatched:changed.ok,newServiceListening:moved}));
 stage='create-session';
 const requesterSessionKey='agent:qa:summary-proof';
 await g.call('sessions.create',{key:requesterSessionKey,agentId:'qa'});
 stage='start-call';
 const started=await g.call('voicecall.initiate',{requesterSessionKey,to:'+15550101234',message:'Local QA synthetic call',mode:'conversation'});
 if(!started.callId)throw Error('missing callId');
 stage='stop-call';
 await g.call('voicecall.end',{callId:started.callId});
 stage='observe-report';
 let report=false,unavailable=false;
 for(let i=0;i<60;i++) {
  const history=JSON.stringify(await g.call('chat.history',{sessionKey:requesterSessionKey,limit:15}));
  if(history.includes('Voice call '+started.callId)){report=true;unavailable=history.includes('Summary unavailable');break;}
  await sleep(500);
 }
 const reqs=JSON.stringify(await fetch(mock.baseUrl+'/debug/requests').then(x=>x.json()));
 const traced=reqs.includes('endReason');
 const drain=/GatewayDrainingError|[Gg]ateway is draining/.test(g.logs());
 console.log('PROOF',JSON.stringify({phase,report,unavailable,traced,drain}));
 if(phase==='candidate'&&(!report||unavailable||!traced))process.exitCode=1;
} catch(err) {
 const msg=String(err?.message??err).split('\n')[0].replace(/[a-f0-9]{20,}/gi,'[redacted]').slice(0,140);
 console.log('PROOF categories', [...new Set((String(err?.message??'').match(/schema|plugin|invalid|timeout|ENOENT|not found|missing|permission|refused|listening|exited|disabled|unsupported/gi)??[]))]);
 console.log('PROOF failure',phase,stage,msg);
 process.exitCode=1;
} finally {
 await host.stop().catch(()=>{});
 await mock.stop();
}
