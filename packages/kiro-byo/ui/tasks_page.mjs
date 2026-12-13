import {createElement as h, useCallback, useEffect, useRef, useState} from 'react'
import {ACTIVE_UI_LOCALE,tr,dateLabel,when,KSelect,Spinner,DataSkeleton,NavIcon,Panel,appVisible} from './ui_common.mjs'

export function createTasksPage({api,warmReads}){
function scheduleLabel(task){
  const spec=task.schedule_spec||{}
  if(spec.kind==='every'&&Number.isSafeInteger(spec.seconds)&&spec.seconds>0){
    const seconds=spec.seconds
    const [unit,divisor]=seconds%3600===0?['hour',3600]:seconds%60===0?['minute',60]:['second',1]
    const interval=new Intl.NumberFormat(ACTIVE_UI_LOCALE,{style:'unit',unit,unitDisplay:'long'}).format(seconds/divisor)
    return tr('task_view.schedule_every',{v0:interval})
  }
  if(spec.kind==='at'&&spec.timestamp&&spec.timezone){
    try{
      const time=dateLabel(spec.timestamp,{dateStyle:'medium',timeStyle:'short',timeZone:spec.timezone})
      if(time!=='—')return tr('task_view.schedule_at',{v0:time})
    }catch(_){/* Use Crew's supplied description when the WebView lacks the zone. */}
  }
  if(spec.kind==='cron'&&spec.expression){
    const clock=/^(\d{1,2})\s+(\d{1,2})\s+\*\s+\*\s+([0-7]|\*)$/.exec(spec.expression.trim())
    if(clock&&Number(clock[1])<60&&Number(clock[2])<24){
      const time=dateLabel(Date.UTC(2000,0,2,Number(clock[2]),Number(clock[1]))/1000,
        {hour:'numeric',minute:'2-digit',timeZone:'UTC'})
      if(clock[3]==='*')return tr('task_view.schedule_daily',{v0:time})
      const day=dateLabel(Date.UTC(2000,0,2+(Number(clock[3])%7))/1000,{weekday:'long',timeZone:'UTC'})
      return tr('task_view.schedule_weekly',{v0:day,v1:time})
    }
    return `Cron · ${spec.expression}`
  }
  return task.schedule||'—'
}

const TASK_SOURCE_GROUPS=['chat','system','knowledge','collaboration','automation','unknown']
function TaskFormScope({onNavigate}){
  return h(Panel,{title:tr('task_scope.title'),className:'ka-task-scope',action:onNavigate?h('button',{className:'ka-btn ghost small',onClick:()=>onNavigate('records')},tr('task_console.open_records')):null},
    h('div',{className:'ka-task-scope-grid'},TASK_SOURCE_GROUPS.map(group=>
      h('article',{className:'ka-card ka-task-scope-card',key:group},
        h('div',{className:'ka-task-scope-card-head'},
          h('span',{className:'ka-task-scope-name'},tr('records.group.'+group))),
        h('p',{className:'ka-task-console-helper'},tr('task_scope.desc.'+group))))))
}
function TasksPage({providers=[],onNavigate,onDecisionSaved}){
  const [data,setData]=useState(()=>warmReads.value('tasks')||{tasks:[],models:[],background:{model:''}})
  const [busy,setBusy]=useState(''),[error,setError]=useState(''),[writeError,setWriteError]=useState('')
  const [loaded,setLoaded]=useState(()=>!!warmReads.value('tasks')),[loading,setLoading]=useState(()=>!warmReads.value('tasks'))
  const pendingTasks=useRef(null)
  const lastTaskRefresh=useRef(warmReads.stamp('tasks'))
  const taskBusy=useRef(false)
  taskBusy.current=!!busy
  const load=useCallback(()=>{
    if(pendingTasks.current)return pendingTasks.current
    setLoading(true)
    const promise=(async()=>{
      try{const generation=warmReads.epoch('tasks');const tasks=await warmReads.read('tasks',()=>api('/tasks'));if(generation===warmReads.epoch('tasks')){setData(tasks);setLoaded(true);setError('')}}
      catch(e){setError(e.message||String(e))}
    })().finally(()=>setLoading(false))
    pendingTasks.current=promise
    promise.finally(()=>{if(pendingTasks.current===promise)pendingTasks.current=null}).catch(()=>{})
    return promise
  },[])
  useEffect(()=>{
    const refresh=()=>{
      if(!appVisible()||taskBusy.current||Date.now()-lastTaskRefresh.current<15000)return
      lastTaskRefresh.current=Date.now();load().catch(()=>{})
    }
    refresh()
    const timer=setInterval(refresh,30000) // visible only, not a 12 s polling loop
    window.addEventListener('focus',refresh)
    document.addEventListener('visibilitychange',refresh)
    return()=>{clearInterval(timer);window.removeEventListener('focus',refresh);document.removeEventListener('visibilitychange',refresh)}
  },[load])
  const tasks=Array.isArray(data.tasks)?data.tasks:[]
  const models=Array.isArray(data.models)?data.models:[]
  const background=data.background||{}
  const backgroundPin=value=>String(value||'').trim().toLowerCase()==='auto'?'':String(value||'').trim()
  const configuredBackground=backgroundPin(background.model)
  const mainBackend=data.main_backend||'unknown'
  const byoSelected=mainBackend==='kiro-byo'
  const editable=byoSelected&&!error
  const backendName=id=>id==='kiro-byo'?'Kiro BYO':id==='kas'?'Kiro Agent':id==='kiro'?'Kiro CLI':id==='unknown'?'—':id||'—'
  const known=new Set(models.map(m=>m.id))
  // Only the active BYO catalogue is selectable.  Historical Crew pins from
  // the official Harness are displayed separately, never reinserted as choices.
  const foreignPin=value=>!!value&&value!=='auto'&&(!known.has(value)||!models.some(m=>m.id===value&&m.kind==='concrete'))
  const concreteModels=models.filter(m=>m.kind==='concrete')
  const modelGroups=(()=>{const map=new Map();for(const m of concreteModels){const key=String(m.provider_group||m.provider_id||'');if(!map.has(key))map.set(key,[]);map.get(key).push({value:m.id,label:m.id})}return [...map.entries()].map(([label,options])=>({label,options}))})()
  const formDecision=data.form_decision||{mode:'local',model:''}
  const decisionValue=formDecision.mode==='ai'?formDecision.model:''
  const optionsForDecision=[{value:'',label:tr('task_decision.local')}]
  const saveDecision=model=>update('form:decision','/tasks/form-decision',{mode:model?'ai':'local',model,expected:formDecision},result=>{if(result.form_decision)onDecisionSaved?.(result.form_decision)})
  const modelLabel=value=>{const id=String(value||'').trim();if(!id)return tr('linkage.inherit_model');if(id==='auto')return 'Auto';return id}
  const update=async(key,url,payload,onSaved)=>{
    setBusy(key);setWriteError('')
    try{const result=await api(url,{method:'PUT',body:JSON.stringify(payload)});onSaved?.(result)}
    catch(e){setWriteError(e.message)}
    finally{
      if(pendingTasks.current)await pendingTasks.current.catch(()=>{})
      await load();setBusy('')
    }
  }
  const statusText=t=>{const status=t.last_status_visible??t.last_status;return !t.enabled?tr('ui.6c7dcbb73a59'):t.last_history_cleared?tr('task_console.history_cleared'):status==='ok'?tr('ui.35b15d3f3fdc'):status==='error'?tr('ui.ec2121fd63ee'):tr('ui.2c77b2ddf86e')}
  const approvalOptions=[{value:'',label:tr('task_console.approval_default')},{value:'auto',label:tr('task_console.approval_auto')}]
  const saveApproval=(t,v)=>update(`approval:${t.id}`,`/tasks/${encodeURIComponent(t.id)}/execution`,{approval_mode:v,expected_approval_mode:t.approval_mode})
  const saveHidden=(t,v)=>update(`hidden:${t.id}`,`/tasks/${encodeURIComponent(t.id)}/execution`,{hide_in_chat:v,expected_hide_in_chat:t.hide_in_chat})
  const taskCard=t=>{
    const noModel=t.execution_kind==='script'||t.execution_kind==='command'
    const lastStatus=t.last_status_visible??t.last_status
    const title=t.name&&!t.name_missing?t.name:tr('ui.91234e26743e')
    return h('article',{className:'ka-card ka-task-console-job',key:t.id},
      h('div',{className:'ka-task-card-head'},
        h('div',null,h('div',{className:'ka-task-title'},title),
          h('div',{className:'ka-task-id',title:t.schedule},scheduleLabel(t),t.timezone?` · ${t.timezone}`:'')),
        h('span',{className:`ka-badge ${!t.last_history_cleared&&lastStatus==='error'?'err':!t.enabled?'warn':''}`,title:t.last_history_cleared?tr('task_console.history_note'):''},statusText(t))
      ),
      h('div',{className:'ka-task-console-model-row'},
        h('div',{className:'ka-task-console-model-copy'},
          h('div',{className:'ka-task-field-label'},tr('ui.f86c1057e625')),
          h('div',{className:'ka-task-console-helper'},noModel?tr('linkage.no_acp_model'):t.model?tr('task_console.explicit'):tr('task_console.inherited'))
        ),
        noModel?h('span',{className:'ka-chip'},tr('linkage.no_acp_model')):!byoSelected?
          h('span',{className:'ka-chip'},modelLabel(t.model)):
          h(KSelect,{floating:true,
            value:t.model||'',groups:modelGroups,options:[{value:'',label:tr('linkage.inherit_model')}],placeholder:tr('linkage.foreign_model'),
            disabled:!editable||!!busy,onChange:v=>update(`model:${t.id}`,`/tasks/${encodeURIComponent(t.id)}/model`,{model:v,expected_model:t.model||''}),
            ariaLabel:tr('task_view.model_for',{v0:title})
          })
      ),
      !noModel&&byoSelected&&foreignPin(t.model)?h('div',{className:'ka-task-console-helper ka-err'},`${tr('linkage.foreign_model')}: ${t.model}`):null,
      !noModel?h('details',{className:'ka-task-console-details'},
        h('summary',null,tr('task_console.advanced')),
        h('div',{className:'ka-task-console-advanced'},
          h('div',{className:'ka-task-console-setting'},
            h('div',{className:'ka-task-console-model-copy'},
              h('div',{className:'ka-task-field-label'},tr('task_console.approval')),
              h('div',{className:'ka-task-console-helper'},tr('task_console.approval_help'))),
            t.approval_mode==null?h('span',{className:'ka-muted'},tr('task_console.setting_unavailable')):
              h(KSelect,{floating:true,value:t.approval_mode,disabled:!editable||!!busy,onChange:v=>saveApproval(t,v),options:approvalOptions,ariaLabel:tr('task_console.approval')})
          ),
          h('div',{className:'ka-task-console-setting'},
            h('div',{className:'ka-task-console-model-copy'},
              h('div',{className:'ka-task-field-label'},tr('task_console.hide_chat')),
              h('div',{className:'ka-task-console-helper'},tr('task_console.hide_chat_help'))),
            typeof t.hide_in_chat!=='boolean'?h('span',{className:'ka-muted'},tr('task_console.setting_unavailable')):
              h('button',{type:'button',className:'ka-task-console-switch',role:'switch','aria-checked':t.hide_in_chat,'aria-label':tr('task_console.hide_chat'),disabled:!editable||!!busy,onClick:()=>saveHidden(t,!t.hide_in_chat)})
          )
        )
      ):null,
      !t.last_history_cleared&&lastStatus==='error'&&t.last_error?h('div',{className:'ka-task-error'},t.last_error):null
    )
  }
  const taskNotice=(message,key)=>message?h('div',{className:'ka-task-error',key,role:'alert'},message):null
  const knownBackend=mainBackend!=='unknown'
  return h('div',{className:'ka-page ka-task-page ka-task-dashboard'},
    h('div',{className:'ka-scroll ka-task-console-scroll'},
      h('div',{className:'ka-task-console-hero'},
        h('div',{className:'ka-task-backend'},
          h('div',{className:'ka-task-backend-icon'},h(NavIcon,{name:'tasks'})),
          h('div',null,
            h('span',{className:'ka-muted'},tr('task_console.harness')),
            h('div',{className:'ka-task-console-hero-title'},backendName(mainBackend)))),
        h('div',{className:'ka-task-backend-actions'},
          knownBackend?h('span',{className:`ka-chip ${editable?'ok':'warn'}`},editable?tr('task_view.editable'):tr('task_console.readonly')):null,
          h('button',{type:'button',className:'ka-btn',disabled:!!busy||loading,onClick:load},loading?tr('records.center.loading'):tr('linkage.refresh')))),
      taskNotice(error,'read'),taskNotice(writeError,'write'),
      h('div',{className:'ka-task-dashboard-grid'},
        h(Panel,{title:tr('task_console.schedules'),description:tr('task_view.schedule_help'),className:'fill ka-task-schedules',
          action:loaded?h('span',{className:'ka-chip'},tr('linkage.schedule_count',{v0:tasks.length})):null},
          tasks.length?h('div',{className:'ka-task-console-job-list'},tasks.map(taskCard))
            :!loaded&&loading?h('div',{className:'ka-task-console-empty',role:'status','aria-busy':true},h(Spinner),tr('records.center.loading'),h(DataSkeleton))
            :loaded&&!error?h('div',{className:'ka-task-console-empty'},tr('ui.053fb5e4fe52')):null),
        h(Panel,{title:tr('task_workspace.models'),className:'fill ka-task-models'},
          h('section',{className:'ka-task-model-section ka-task-background'},
            h('div',{className:'ka-task-model-section-head'},h('h3',null,tr('task_view.background_model')),h('p',null,tr('task_view.background_help'))),
          loaded?h('div',{className:'ka-task-background-fields'},
            h('div',{className:'ka-task-field-label'},tr('task_console.configured')),
            byoSelected?h(KSelect,{floating:true,value:configuredBackground,disabled:!editable||!!busy||!concreteModels.length,
              placeholder:tr(configuredBackground?'linkage.foreign_model':'task_view.background_unset'),
              onChange:v=>update('background:model','/tasks/background-model',{model:v,expected_model:configuredBackground}),
              groups:modelGroups,options:[],ariaLabel:tr('task_view.background_model')})
              :h('strong',null,configuredBackground?modelLabel(configuredBackground):tr('task_view.background_unset')),
            byoSelected&&!configuredBackground?h('div',{className:'ka-task-console-helper'},tr('task_view.background_requires_model')):null,
            byoSelected&&background.commercial_scope_blocked===true?h('div',{className:'ka-task-console-helper ka-warn',role:'status'},tr('task_decision.background_scope_blocked')):null,
            byoSelected&&foreignPin(configuredBackground)?h('div',{className:'ka-task-console-helper ka-err'},`${tr('linkage.foreign_model')} · ${configuredBackground}`):null,
            !byoSelected?h('p',{className:'ka-task-console-helper'},tr('task_console.sync_official')):null)
            :loading?h('div',{className:'ka-task-console-empty',role:'status'},tr('records.center.loading')):null),
          h('section',{className:'ka-task-model-section ka-task-decision'},
            h('div',{className:'ka-task-model-section-head'},h('h3',null,tr('task_decision.title')),h('p',null,tr('task_decision.description'))),
          loaded?h('div',{className:'ka-task-background-fields'},
            h('div',{className:'ka-task-field-label'},tr('task_decision.model')),
            h(KSelect,{floating:true,value:decisionValue,disabled:!editable||!!busy,groups:modelGroups,options:optionsForDecision,side:'bottom-only',
              placeholder:tr('linkage.foreign_model'),ariaLabel:tr('task_decision.model'),onChange:saveDecision}))
            :loading?h('div',{className:'ka-task-console-empty',role:'status'},tr('records.center.loading')):null))),
      h(TaskFormScope,{onNavigate}))
  )
}

return {TasksPage}
}
