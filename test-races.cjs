const vm=require('vm'),fs=require('fs'),assert=require('assert');
let src=fs.readFileSync(__dirname+'/../web/app.js','utf8');src=src.replace('setInterval(tick,1000);route();','');
let responses=[],rejects=[],calls=0,paint=0;
const ctx={console,AbortController,URLSearchParams,setTimeout,clearTimeout,setInterval:()=>0,clearInterval(){},document:{hidden:false,addEventListener(){},querySelector(){return null},querySelectorAll(){return[]}},window:{addEventListener(){}},fetch(){calls++;return new Promise((resolve,reject)=>{rejects.push(reject);responses.push(j=>resolve(j?.rawResponse||{ok:true,json:async()=>j}))})}};
vm.createContext(ctx);vm.runInContext(src+'\n globalThis.state=app; updateStudent=()=>{globalThis.paints=(globalThis.paints||0)+1};',ctx);
(async()=>{ctx.state.mode='student';ctx.state.token='test';ctx.state.data={readyCount:0};
const read=vm.runInContext('refresh()',ctx);await vm.runInContext('refresh()',ctx);assert.equal(calls,1,'polls must serialize');
const write=vm.runInContext("api('student/ready',{ready:true})",ctx);responses[1]({readyCount:5,submission:{correct:true}});ctx.state.data=await write;
responses[0]({readyCount:1,submission:null});await read;assert.equal(ctx.state.data.readyCount,5,'old poll must not roll back write');assert.equal(ctx.state.polling,false);
const oldRoute=vm.runInContext('refresh()',ctx);ctx.state.generation++;ctx.state.mode='teacher';ctx.state.data={title:'next room'};responses[2]({readyCount:2});await oldRoute;assert.equal(ctx.state.data.title,'next room');
for(const failure of ['network','http','json']){const n=calls;const request=vm.runInContext("api('student')",ctx);ctx.state.generation++;if(failure==='network')rejects[n](new Error('network failed'));else if(failure==='http')responses[n]({rawResponse:{ok:false,json:async()=>({error:'invalid token'})}});else responses[n]({rawResponse:{ok:true,json:async()=>{throw new Error('invalid JSON')}}});await assert.rejects(request,err=>err.stale===true,'stale '+failure+' failure is suppressed');}
console.log('PASS: serialized polling, stale read after write/route, stale network/HTTP/JSON errors');
})().catch(e=>{console.error(e);process.exit(1)});
