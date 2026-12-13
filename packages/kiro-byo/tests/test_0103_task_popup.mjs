import test from 'node:test'
import {readAllUi} from './_ui_sources.mjs'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
const src=readAllUi()
const common=readFileSync(new URL('../ui/ui_common.mjs',import.meta.url),'utf8')
const css=readFileSync(new URL('../ui/styles.mjs',import.meta.url),'utf8')
const workspace=readFileSync(new URL('../ui/workspace.mjs',import.meta.url),'utf8')
const geometry=new Function(common.slice(common.indexOf('function taskSelectPlacement('),common.indexOf('function KSelect('))+'\nreturn taskSelectPlacement')()
const viewport={left:100,top:20,right:900,bottom:620}
const anchor=(top,bottom,left=400,width=300)=>({top,bottom,left,right:left+width,width})
test('schedule popup opens below when it fits and flips above when space is limited',()=>{
 assert.deepEqual(geometry(anchor(110,150),viewport,320,'bottom'),{placement:'bottom',left:400,top:154,bottom:null,maxHeight:360})
 assert.deepEqual(geometry(anchor(480,520),viewport,320,'bottom'),{placement:'top',left:400,top:null,bottom:476,maxHeight:360})
})
test('decision menu opens below even when space is limited; popup respects bounds and width',()=>{
 const p=geometry(anchor(480,520,830,250),viewport,500,'bottom-only')
 assert.deepEqual(p,{placement:'bottom',left:644,top:524,bottom:null,maxHeight:90})
})
test('shared picker escapes clipping ancestors, with internal scrolling and explicit decision direction',()=>{
 const page=src.slice(src.indexOf('function TasksPage('),src.indexOf('\nfunction ',src.indexOf('function TasksPage(')+10))
 assert.equal((page.match(/h\(KSelect,\{floating:true/g)||[]).length,4)
 assert.ok(page.includes("side:'bottom-only'"))
 assert.match(src,/createPortal\(menu,root\)/)
 assert.doesNotMatch(src,/HTMLElement\.prototype\.showPopover/)
 assert.match(src,/menu\.scrollTop\+=/)
 assert.match(workspace,/\.ka-root>\.ka-select-overlay\{\s*position:absolute/)
 assert.match(workspace,/\.ka-root>\.ka-select-overlay\{[^}]*overflow-y:auto;\s*overscroll-behavior:contain/)
})

test('upward floating arrow points right when closed and up only when expanded',()=>{
 assert.ok(css.includes('.ka-select-up .ka-select-arrow svg{transform:rotate(0)}'))
 assert.ok(css.includes('.ka-task-dashboard .ka-select-floating[data-placement="top"] .ka-select-trigger[aria-expanded="true"] .ka-select-arrow svg{transform:rotate(-90deg)}'))
 assert.ok(!css.includes('.ka-task-dashboard .ka-select-floating[data-placement="top"] .ka-select-arrow svg{'))
 assert.ok(css.includes('.ka-select-trigger[aria-expanded="true"] .ka-select-arrow svg{transform:rotate(90deg)}'))
})

test('provider selection uses stable widths and an independent scroll overlay',()=>{
 assert.match(workspace,/ka-provider-add-form>\.ka-select-wrap>\.ka-select-trigger\{box-sizing:border-box;width:100%;min-width:0;max-width:100%/)
 assert.match(workspace,/ka-provider-add>\.ka-panel-body\{overflow-x:hidden;overflow-y:auto;scrollbar-gutter:stable/)
 assert.match(src,/menuRef\.current\?\.contains\(e.target\)/)
 assert.match(src,/menuRef\.current\?\.querySelectorAll\('\.ka-select-option'\)/)
})


test('all app dropdowns use shared picker; picker buttons never submit a form',()=>{
 assert.doesNotMatch(src,/h\(['"]select['"]/)
 const component=common.slice(common.indexOf('function KSelect('))
 assert.match(component,/h\('button',\{type:'button',key:String\(o.value\)/)
 assert.match(component,/h\('button',\{type:'button',ref:triggerRef/)
 assert.doesNotMatch(src,/function AccountAuthorization\(|\/accounts\/authorization/)
})
