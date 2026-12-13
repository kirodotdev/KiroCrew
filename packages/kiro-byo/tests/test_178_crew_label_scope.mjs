import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';
import test from 'node:test';
const asset = n => readFileSync(new URL('../src/kiro_byo/assets/'+n, import.meta.url),'utf8');
const labels = asset('crew11_model_labels.js');
const groups = asset('crew11_provider_groups.js');
const part = (s,a,b) => s.slice(s.indexOf(a),s.indexOf(b,s.indexOf(a)+a.length));
const wire = 'kiro-byo-type:tiga:multi';
function el({control=false, excluded=false, title='', value=''}={}) {
  const attrs = {title, value};
  return {attrs, closest(sel) { if(sel.startsWith('script,')) return excluded ? this : null; return control ? this : null; }, getAttribute(k){return attrs[k]??null},setAttribute(k,v){attrs[k]=v}};
}
test('no composer: exact and compound labels are shortened, wire values and content remain intact',()=>{
  const model = el({control:true,title:wire,value:wire});
  const nodes = [
    {nodeValue:wire,parentElement:el()},
    {nodeValue:'Model: '+wire,parentElement:model},
    {nodeValue:'byo:dyna:strong',parentElement:el()},
    {nodeValue:wire,parentElement:el({excluded:true})},
    {nodeValue:'User text '+wire,parentElement:el()},
    {nodeValue:wire,parentElement:el({excluded:true})},
  ].map(n=>({...n,nodeType:3}));
  let i=0;
  const context = {document:{body:{},querySelector:()=>null,querySelectorAll:()=>[model],createTreeWalker:()=>({nextNode:()=>nodes[i++]})},NodeFilter:{SHOW_TEXT:4}};
  const source = `var PREFIX='kiro-byo-type:'; var TYPE=/^(?:kiro-byo-type:|byo:)([a-z0-9_-]+):([a-z0-9_-]+)$/; var LABELS={};`+
    part(groups,'    function title(','    // The React row')+
    part(labels,'    function replaceWire(','    // The conversation pin')+
    part(labels,'    function safeLabelElement(','    // A model selected')+'visibleLabels();';
  runInNewContext(source,context);
  assert.deepEqual(nodes.map(n=>n.nodeValue),['Tiga · Multi','Model: Tiga · Multi','Dyna · Strong',wire,'User text '+wire,wire]);
  assert.equal(model.attrs.title,'Tiga · Multi');
  assert.equal(model.attrs.value,wire);
});

test('message metadata only: exact wire leaf shortens while message prose is protected',()=>{
  const meta = {closest:()=>null};
  const body = {closest:()=>({})};
  const nodes=[{nodeValue:wire,parentElement:meta},{nodeValue:wire,parentElement:body},{nodeValue:'text '+wire,parentElement:meta}];
  let i=0;
  const context={document:{querySelectorAll:()=>[meta],createTreeWalker:()=>({nextNode:()=>nodes[i++]})},NodeFilter:{SHOW_TEXT:4}};
  const source = `var PREFIX='kiro-byo-type:'; var TYPE=/^(?:kiro-byo-type:|byo:)([a-z0-9_-]+):([a-z0-9_-]+)$/; var LABELS={};`+
    part(groups,'    function title(','    // The React row')+
    part(labels,'    function messageMetadataLabels(','    function safeLabelElement(')+'messageMetadataLabels();';
  runInNewContext(source,context);
  assert.deepEqual(nodes.map(n=>n.nodeValue),['Multi Type',wire,'text '+wire]);
});

test('Bot native unsupported-effort hint uses short Type label but never changes prose',()=>{
  const nodes=[
    {nodeType:3,nodeValue:wire+' 不接受推理强度，所以没有可设置的。'},
    {nodeType:3,nodeValue:'普通文字 '+wire},
    {nodeType:3,nodeValue:wire+' 不接受推理强度，所以没有可设置的。'},
  ];
  for (let i=0;i<nodes.length;i++) nodes[i].parentElement={textContent:nodes[i].nodeValue,closest:s=>s.startsWith('script,')&&i===2?{}:null};
  const doc={body:{},createTreeWalker:()=>{let i=0;return{nextNode:()=>nodes[i++]}}};
  const root={parentElement:doc.body,querySelectorAll:()=>[trigger]};
  const trigger={closest:()=>root};
  const context={document:doc,trigger,NodeFilter:{SHOW_TEXT:4}};
  const source=`var PREFIX='kiro-byo-type:'; var TYPE=/^(?:kiro-byo-type:|byo:)([a-z0-9_-]+):([a-z0-9_-]+)$/; var LABELS={};`+
    part(groups,'    function title(','    // The React row')+
    part(labels,'    function replaceWire(','    // The conversation pin')+
    part(labels,'    function safeLabelElement(','    // The composer alone')+
    part(labels,'    function mateEffortHintLabels(','    function mateLabels(')+'mateEffortHintLabels(trigger);';
  runInNewContext(source,context);
  assert.deepEqual(nodes.map(n=>n.nodeValue),['Multi Type 不接受推理强度，所以没有可设置的。','普通文字 '+wire,wire+' 不接受推理强度，所以没有可设置的。']);
});

test('RC1 turn-model inside chat log shortens ID plus middle dot, without touching prose',()=>{
  const meta={closest:s=>s.includes('turn-model')?meta:s==='[role="log"]'?{}:null};
  const prose={closest:()=>({})};
  const nodes=[{nodeValue:wire+' · ',parentElement:meta},{nodeValue:wire,parentElement:prose}];
  let i=0;
  const context={document:{querySelectorAll:s=>{assert.ok(s.includes('[data-testid="turn-model"]'));return[meta]},createTreeWalker:()=>({nextNode:()=>nodes[i++]})},NodeFilter:{SHOW_TEXT:4}};
  const source=`var PREFIX='kiro-byo-type:'; var TYPE=/^(?:kiro-byo-type:|byo:)([a-z0-9_-]+):([a-z0-9_-]+)$/; var LABELS={};`+
    part(groups,'    function title(','    // The React row')+
    part(labels,'    function messageMetadataLabels(','    function safeLabelElement(')+'messageMetadataLabels();';
  runInNewContext(source,context);
  assert.deepEqual(nodes.map(n=>n.nodeValue),['Multi Type · ',wire]);
});
