const fs = require('fs');
const vm = require('vm');
const assert = require('assert/strict');
const elements = new Map();
let focused = null;
function element(id) {
  if (!elements.has(id)) elements.set(id, {value:'', hidden:id==='keyboard-panel', disabled:true, listeners:{}, attrs:{},
    addEventListener(k,fn){this.listeners[k]=fn}, setAttribute(k,v){this.attrs[k]=v},
    focus(){focused=id}, blur(){if(focused===id)focused=null}, replaceChildren(){}});
  return elements.get(id);
}
const requests = [], windowEvents = {}, documentEvents = {};
let currentRfb;
class FakeRFB {
 constructor(){currentRfb=this;this.events={};this.keys=[]}
 addEventListener(k,fn){this.events[k]=fn}
 disconnect(){if(this.events.disconnect)this.events.disconnect()}
 sendKey(...args){this.keys.push(args)}
}
const document = {hidden:false, getElementById:element, querySelector:()=>({content:'synthetic-csrf'}), addEventListener:(k,fn)=>documentEvents[k]=fn};
const context = vm.createContext({RFB:FakeRFB, document, location:{origin:'https://synthetic.example.test',search:'',pathname:'/'},URLSearchParams,history:{replaceState(){}},
 window:{addEventListener:(k,fn)=>windowEvents[k]=fn}, setInterval:()=>{},
 fetch:async(url,options)=>{requests.push({url,options});return {ok:true,json:async()=>({ok:true,mode:'user_control',detail:'Synthetic status'})}}});
vm.runInContext(fs.readFileSync('handoff/app.js','utf8').replace(/^import .*;\n/gm,''),context);
(async()=>{
 await new Promise(setImmediate);
 assert.equal(element('keyboard').disabled,true);
 await element('open').onclick();
 currentRfb.events.connect();
 assert.equal(element('keyboard').disabled,false);
 element('keyboard').onclick();
 assert.equal(focused,'remote-text');
 assert.equal(element('keyboard-panel').hidden,false);
 element('remote-text').value='Synthetic!€';
 element('send-text').onclick();
 assert.equal(element('remote-text').value,'');
 assert.deepEqual(currentRfb.keys.map(k=>k[0]),[...Array.from('Synthetic!').map(c=>c.codePointAt(0)),0x010020ac]);
 element('next-field').onclick();element('backspace').onclick();element('enter').onclick();
 assert.deepEqual(currentRfb.keys.slice(-3),[[0xff09,'Tab'],[0xff08,'Backspace'],[0xff0d,'Enter']]);
 assert.equal(JSON.stringify(requests).includes('Synthetic!'),false);
 element('remote-text').value='Synthetic private input';
 windowEvents.pagehide();assert.equal(element('remote-text').value,'');
 element('remote-text').value='Synthetic private input';
 document.hidden=true;documentEvents.visibilitychange();assert.equal(element('remote-text').value,'');
 element('remote-text').value='Synthetic private input';
 await element('close').onclick();
 assert.equal(element('remote-text').value,'');
 assert.equal(element('keyboard-panel').hidden,true);
 assert.equal(element('keyboard').disabled,true);
 const count=currentRfb.keys.length;
 element('remote-text').value='Not connected';element('send-text').onclick();
 assert.equal(currentRfb.keys.length,count);assert.equal(element('remote-text').value,'');
 console.log('Mobile keyboard checks passed.');
})().catch(()=>{console.error('Mobile keyboard checks failed.');process.exit(1)});
