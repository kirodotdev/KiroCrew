// Kiro BYO UI stylesheet. Kept separate from React state and page logic.
export const CSS=`
.ka-provider-list-row{display:flex;align-items:center;gap:8px;padding:8px 9px;border:1px solid transparent;border-radius:9px;min-width:0}
.ka-provider-list-row:hover{background:var(--ka-hover)}.ka-provider-list-row.on{border-color:color-mix(in srgb,var(--ka-accent) 42%,var(--ka-border));background:color-mix(in srgb,var(--ka-accent) 9%,transparent)}
.ka-provider-list-copy{display:block;flex:1;min-width:0;text-align:left;padding:0;border:0;background:transparent;cursor:pointer}.ka-provider-list-copy .title{font-size:10px;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.ka-provider-list-copy .sub{font-size:9px;color:var(--ka-muted);margin-top:3px}.ka-provider-list-copy .ka-chip{display:inline-block;margin-top:3px}.ka-provider-list-row.off .title{color:var(--ka-muted)}
.ka-provider-switch{position:relative;width:34px;height:20px;flex:0 0 34px;padding:0;border:1px solid var(--ka-border);border-radius:999px;background:var(--ka-surface-2);cursor:pointer;transition:background .15s}.ka-provider-switch.on{background:var(--ka-ok);border-color:var(--ka-ok)}.ka-provider-switch span{display:block;position:absolute;top:2px;left:2px;width:14px;height:14px;border-radius:50%;background:var(--ka-muted);transition:transform .15s}.ka-provider-switch.on span{transform:translateX(14px);background:#fff}.ka-provider-switch:disabled{opacity:.5;cursor:wait}.ka-provider-switch:focus-visible,.ka-provider-list-copy:focus-visible{outline:2px solid var(--ka-accent);outline-offset:2px}
.ka-provider-disabled-group{margin-top:8px;padding-top:8px;border-top:1px solid var(--ka-border-soft)}.ka-provider-disabled-group>summary{font-size:11px;color:var(--ka-muted);cursor:pointer;padding:7px 3px}.ka-provider-disabled-group>.ka-list{margin-top:4px}
@media(prefers-reduced-motion:reduce){.ka-provider-switch,.ka-provider-switch span{transition:none}}



/* Model cards are navigable surfaces; the thinking selector keeps its own action. */
.ka-model-card.is-openable{cursor:pointer;transition:border-color .12s,box-shadow .12s}
.ka-model-card.is-openable:hover{border-color:var(--ka-accent);box-shadow:0 2px 9px rgba(0,0,0,.035)}
.ka-model-card.is-openable:focus-visible{outline:2px solid var(--ka-accent);outline-offset:2px}
.ka-cap-verify{margin-top:21px;border-top:1px solid var(--ka-border-soft);padding-top:14px}
.ka-cap-verify>summary{font-size:12px;font-weight:650;cursor:pointer;padding:5px 0}
.ka-cap-verify-actions{display:flex;align-items:center;gap:7px;flex-wrap:wrap;padding:11px 0 4px}
.ka-cap-verify-note{font-size:10px;color:var(--ka-muted);line-height:1.6}
.ka-root{--ka-accent:var(--accent,var(--text));--ka-accent-fg:var(--accent-fg,var(--bg));--ka-border:var(--border,var(--text));--ka-border-soft:color-mix(in srgb,var(--ka-border) 66%,transparent);--ka-surface:var(--card,var(--bg));--ka-surface-2:var(--panel,var(--card,var(--bg)));--ka-hover:var(--bg-hover,var(--panel,var(--card,var(--bg))));--ka-input:var(--input,var(--card,var(--bg)));--ka-text:var(--text,var(--accent));--ka-muted:color-mix(in srgb,var(--ka-text) 60%,var(--bg));--ka-ok:var(--ok,var(--accent));--ka-warn:var(--warn,var(--accent));--ka-danger:var(--danger,var(--accent));--ka-ok-bg:color-mix(in srgb,var(--ka-ok) 11%,transparent);--ka-warn-bg:color-mix(in srgb,var(--ka-warn) 11%,transparent);--ka-danger-bg:color-mix(in srgb,var(--ka-danger) 11%,transparent);height:100%;min-height:0;overflow:hidden;color:var(--ka-text);background:var(--bg);font-family:inherit;font-size:14px;font-weight:400;line-height:1.45;color-scheme:light}
.ka-root[data-ka-scheme="dark"]{color-scheme:dark;--ka-muted:color-mix(in srgb,var(--ka-text) 64%,var(--bg))}
.ka-root *{box-sizing:border-box}.ka-root button,.ka-root input,.ka-root textarea{font:inherit}.ka-root select{font:inherit}.ka-root button{color:inherit}.ka-app{height:100%;min-height:0;display:flex;overflow:hidden}
.ka-side{flex:0 0 260px;min-width:0;display:flex;flex-direction:column;gap:3px;padding:16px 11px 22px;border-right:1px solid var(--ka-border);background:color-mix(in srgb,var(--bg) 93%,var(--ka-surface));overflow:hidden}.ka-side-navwrap{flex:1 1 auto;min-height:0;overflow-y:auto;overflow-x:hidden;scrollbar-width:thin;padding-bottom:12px}.ka-side-navwrap .ka-nav{min-height:max-content}
.ka-brand{display:flex;align-items:center;gap:10px;padding:3px 8px 13px;border:0;background:transparent;text-align:left;border-radius:10px;cursor:pointer}.ka-brand:hover{background:var(--ka-hover)}.ka-logo{width:68px;height:36px;flex-shrink:0;display:flex;align-items:center;justify-content:center}.ka-logo img{width:100%;height:100%;display:block;object-fit:contain}.ka-brand-copy b{display:block;font-size:15px}.ka-brand-copy small{display:block;font-size:10px;color:var(--ka-muted);margin-top:2px}
.ka-side-status{margin:0 5px 7px;padding:9px 5px;border-top:1px solid var(--ka-border-soft);border-bottom:1px solid var(--ka-border-soft)}.ka-health-line{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:11px}.ka-health-line strong{font-size:12px}.ka-quick{display:grid;grid-template-columns:1fr 1fr;gap:4px 9px;margin-top:7px;color:var(--ka-muted);font-size:10px}.ka-quick b{color:var(--ka-text)}.ka-quick b.ka-err{color:var(--ka-danger)}
.ka-nav-title{font-size:9px;letter-spacing:.12em;color:var(--ka-muted);padding:9px 9px 5px}.ka-nav{display:flex;flex-direction:column;gap:2px;min-height:0}.ka-navbtn{position:relative;display:flex;align-items:center;gap:9px;padding:8px 9px;border:0;border-radius:9px;background:transparent;color:var(--ka-muted);cursor:pointer;text-align:left;font-size:12px}.ka-navbtn:hover{background:var(--ka-hover);color:var(--ka-text)}.ka-navbtn.on{background:color-mix(in srgb,var(--ka-accent) 13%,transparent);color:var(--ka-text);font-weight:700}.ka-navbtn.on:before{content:"";position:absolute;left:2px;top:50%;transform:translateY(-50%);height:20px;width:3px;background:var(--ka-accent);border-radius:999px}.ka-navbtn.on .ka-ic{color:var(--ka-accent)}.ka-navbtn:focus-visible{outline:2px solid var(--ka-accent);outline-offset:2px}.ka-ic{width:18px;height:18px;display:inline-flex;align-items:center;justify-content:center;flex:0 0 18px}.ka-ic svg{display:block;width:18px;height:18px}.ka-side-config{margin-bottom:10px;margin-top:0;border:1px solid var(--ka-border);border-radius:12px;background:var(--ka-surface);padding:13px 12px;min-width:0;flex:0 0 auto}.ka-side-config-title{font-size:12px;font-weight:750;margin-bottom:11px;display:flex;align-items:center;justify-content:space-between;gap:5px}.ka-side-config-title .ka-chip{font-weight:600}.ka-side-config-mode{font-size:15px;font-weight:750;line-height:1.35;overflow-wrap:anywhere}.ka-side-config-desc{margin-top:9px;font-size:10px;line-height:1.6;color:var(--ka-muted);overflow-wrap:anywhere}.ka-side-config-divider{height:1px;background:var(--ka-border-soft);margin:11px 0}.ka-side-config-integration{display:flex;align-items:center;gap:6px;font-size:10px}.ka-side-config-tools{font-size:9px;color:var(--ka-muted);margin:3px 0 0 13px}.ka-side-config-link{display:block;width:100%;margin-top:11px;padding:8px 10px;border:1px solid var(--ka-border);background:var(--ka-surface-2);border-radius:8px;color:var(--ka-text);font-size:10px;text-align:left;cursor:pointer}.ka-side-config-link:hover{background:var(--ka-hover)}
.ka-main{flex:1 1 auto;min-width:0;min-height:0;overflow:hidden;padding:20px 26px 22px}.ka-shell{height:100%;min-height:0;max-width:1220px;margin:0 auto;display:flex;flex-direction:column;overflow:hidden}.ka-page-head{flex:0 0 auto;display:flex;justify-content:space-between;align-items:flex-start;gap:18px;margin-bottom:13px}.ka-page-copy h1{margin:0 0 3px;font-size:22px;line-height:1.2}.ka-page-copy p{margin:0;color:var(--ka-muted);font-size:11px}.ka-page-actions{display:flex;align-items:center;gap:7px}.ka-content{flex:1 1 auto;min-height:0;overflow:hidden}.ka-page{height:100%;min-height:0;display:flex;flex-direction:column;gap:10px;overflow:hidden}
.ka-dot{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--ka-ok);flex:0 0 auto}.ka-dot.warn{background:var(--ka-warn)}.ka-dot.err{background:var(--ka-danger)}.ka-muted{color:var(--ka-muted)}.ka-ok{color:var(--ka-ok)}.ka-warn{color:var(--ka-warn)}.ka-err{color:var(--ka-danger)}
.ka-badge,.ka-chip{display:inline-flex;align-items:center;gap:5px;border-radius:999px;white-space:nowrap}.ka-badge{font-size:10px;font-weight:700;padding:4px 8px;background:var(--ka-ok-bg);color:var(--ka-ok)}.ka-badge.warn{background:var(--ka-warn-bg);color:var(--ka-warn)}.ka-badge.err{background:var(--ka-danger-bg);color:var(--ka-danger)}.ka-chip{font-size:9px;padding:3px 6px;background:var(--ka-surface-2);color:var(--ka-muted)}.ka-chip.ok{background:var(--ka-ok-bg);color:var(--ka-ok)}.ka-chip.warn{background:var(--ka-warn-bg);color:var(--ka-warn)}.ka-chip.err{background:var(--ka-danger-bg);color:var(--ka-danger)}
.ka-panel{border:1px solid var(--ka-border);background:var(--ka-surface);border-radius:13px;padding:13px;min-width:0}.ka-panel.fill{height:100%;min-height:0;display:flex;flex-direction:column}.ka-panel-head{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;margin-bottom:10px;flex:0 0 auto}.ka-panel-head h2{margin:0;font-size:13px}.ka-panel-head p{margin:3px 0 0;font-size:9px;color:var(--ka-muted)}.ka-panel-actions{display:flex;align-items:center;gap:6px}.ka-panel-body{min-height:0}.ka-panel.fill>.ka-panel-body{flex:1 1 auto;overflow:hidden}
.ka-card{border:1px solid var(--ka-border);background:var(--ka-surface);border-radius:11px;padding:11px;min-width:0}.ka-card.soft{background:var(--ka-surface-2)}.ka-card-title{font-size:11px;font-weight:700}.ka-scroll{height:100%;min-height:0;overflow:auto;scrollbar-gutter:stable}.ka-empty{height:100%;min-height:72px;display:flex;align-items:center;justify-content:center;text-align:center;color:var(--ka-muted);font-size:11px;padding:18px}.ka-row{display:flex;align-items:center;gap:7px;flex-wrap:wrap}.ka-between{display:flex;align-items:center;justify-content:space-between;gap:10px}.ka-col{display:flex;flex-direction:column;gap:8px}.ka-grid2{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
.ka-btn{border:1px solid var(--ka-border);background:var(--ka-surface);border-radius:8px;padding:7px 10px;cursor:pointer;font-size:10px}.ka-btn:hover:not(:disabled){background:var(--ka-hover)}.ka-btn:disabled{opacity:.48;cursor:not-allowed}.ka-btn.primary{background:var(--ka-accent);border-color:var(--ka-accent);color:var(--ka-accent-fg)}.ka-btn.danger{color:var(--ka-danger);border-color:color-mix(in srgb,var(--ka-danger) 40%,var(--ka-border))}.ka-btn.ghost{border-color:transparent;background:transparent}.ka-btn.small{padding:5px 8px;font-size:9px}
.ka-input,.ka-textarea{width:100%;border:1px solid var(--ka-border);background:var(--ka-input);color:var(--ka-text);border-radius:8px;padding:7px 9px;outline:none;font-size:11px}.ka-input:focus,.ka-textarea:focus{border-color:var(--ka-accent)}.ka-textarea{min-height:78px;resize:vertical}.ka-field{display:flex;flex-direction:column;gap:4px;font-size:9px;color:var(--ka-muted)}
/* Manual model-id catalog: match the neighboring provider disclosure summary. */
.ka-provider-manual-catalog{min-width:0}
.ka-provider-manual-catalog>summary{font-size:11px;color:var(--ka-muted);cursor:pointer}
.ka-select-wrap{position:relative;min-width:0}.ka-select-trigger{width:100%;display:flex;align-items:center;justify-content:space-between;gap:9px;border:1px solid var(--ka-border);border-radius:8px;background:var(--ka-input);padding:7px 9px;cursor:pointer;text-align:left;font-size:10px}.ka-select-menu{position:absolute;z-index:50;left:0;right:0;top:calc(100% + 4px);max-height:260px;overflow:auto;border:1px solid var(--ka-border);border-radius:9px;background:var(--ka-surface);box-shadow:0 12px 28px rgba(0,0,0,.14);padding:4px}.ka-select-option{display:flex;width:100%;justify-content:space-between;gap:8px;padding:7px 8px;border:0;background:transparent;border-radius:6px;text-align:left;cursor:pointer;font-size:10px}.ka-select-option:hover,.ka-select-option.focused{background:var(--ka-hover)}.ka-select-option.selected{font-weight:700}.ka-select-group-label{padding:6px 8px 3px;color:var(--ka-muted);font-size:8px;letter-spacing:.08em}.ka-select-arrow{color:var(--ka-muted)}.ka-select-trigger:disabled{opacity:.55;cursor:not-allowed}
.ka-tabs{display:flex;gap:3px;padding:3px;border:1px solid var(--ka-border);background:var(--ka-surface-2);border-radius:9px;flex:0 0 auto;width:max-content;max-width:100%;overflow:auto}.ka-tab{border:0;background:transparent;padding:6px 9px;border-radius:6px;color:var(--ka-muted);cursor:pointer;white-space:nowrap;font-size:9px}.ka-tab.on{background:var(--ka-surface);color:var(--ka-text);font-weight:700;box-shadow:0 0 0 1px var(--ka-border)}
.ka-metrics{display:grid;grid-template-columns:repeat(var(--cols,4),minmax(0,1fr));gap:0;border:1px solid var(--ka-border);background:var(--ka-surface);border-radius:12px;overflow:hidden;flex:0 0 auto}.ka-metric{padding:10px 12px;min-width:0}.ka-metric+.ka-metric{border-left:1px solid var(--ka-border-soft)}.ka-metric .k{font-size:8px;color:var(--ka-muted)}.ka-metric .v{font-size:17px;font-weight:750;margin-top:2px}.ka-metric .sub{font-size:8px;color:var(--ka-muted);margin-top:1px}
.ka-banner{display:flex;align-items:center;gap:10px;padding:9px 11px;border:1px solid var(--ka-border);border-left:3px solid var(--ka-ok);background:var(--ka-surface);border-radius:10px;flex:0 0 auto}.ka-banner.warn{border-left-color:var(--ka-warn)}.ka-banner.err{border-left-color:var(--ka-danger)}.ka-banner strong{display:block;font-size:11px}.ka-banner small{display:block;color:var(--ka-muted);font-size:9px;margin-top:1px}.ka-banner-icon{width:28px;height:28px;border-radius:8px;background:var(--ka-surface-2);display:flex;align-items:center;justify-content:center;font-weight:800}
.ka-list{display:flex;flex-direction:column;gap:5px}.ka-list-item{width:100%;border:1px solid transparent;background:transparent;border-radius:9px;padding:8px 9px;text-align:left;cursor:pointer;min-width:0}.ka-list-item:hover{background:var(--ka-hover)}.ka-list-item.on{border-color:color-mix(in srgb,var(--ka-accent) 42%,var(--ka-border));background:color-mix(in srgb,var(--ka-accent) 9%,transparent)}.ka-list-item .title{font-size:10px;font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.ka-list-item .sub{font-size:8px;color:var(--ka-muted);margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ka-table{width:100%;border-collapse:collapse;font-size:9px}.ka-table th{text-align:left;color:var(--ka-muted);font-weight:650;padding:7px 8px;border-bottom:1px solid var(--ka-border);position:sticky;top:0;background:var(--ka-surface);z-index:1}.ka-table td{padding:7px 8px;border-bottom:1px solid var(--ka-border-soft);vertical-align:top}.ka-table tr:last-child td{border-bottom:0}.ka-table .wrap{max-width:220px;white-space:normal;word-break:break-word}.ka-table-wrap{height:100%;min-height:0;overflow:auto}
.ka-kv{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:7px 14px;margin:0;font-size:10px}.ka-kv dt{color:var(--ka-muted)}.ka-kv dd{margin:0;min-width:0;word-break:break-word}.ka-sep{height:1px;background:var(--ka-border-soft);margin:8px 0}.ka-note{padding:8px 9px;border-left:2px solid var(--ka-border);background:var(--ka-surface-2);border-radius:0 7px 7px 0;font-size:9px;color:var(--ka-muted)}.ka-note.warn{border-left-color:var(--ka-warn);background:var(--ka-warn-bg);color:var(--ka-text)}.ka-note.err{border-left-color:var(--ka-danger);background:var(--ka-danger-bg);color:var(--ka-text)}
.ka-overview-main{display:grid;grid-template-columns:minmax(0,1.45fr) minmax(250px,.75fr);gap:10px;flex:1 1 auto;min-height:0}.ka-overview-trend-layout{flex:0 0 auto;align-items:start}.ka-overview-trend-layout>.ka-panel{height:auto;min-height:0}.ka-overview-trend-layout>.ka-panel>.ka-panel-body{overflow:visible;min-height:0}.ka-overview-trends{display:flex;flex-direction:column;gap:13px;height:auto;min-height:0}.ka-overview-trend-metrics{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;padding:8px 0}.ka-overview-trend-metrics .value{font-size:18px}.ka-overview-chart-head{display:flex;align-items:center;justify-content:space-between;font-weight:700;font-size:11px}.ka-overview-chart-head span{font-weight:400;font-size:9px}.ka-latency-chart{width:100%;height:auto;max-height:260px;display:block;overflow:visible;color:var(--ka-muted)}.ka-overview-single-note{color:var(--ka-muted);font-size:10px;line-height:1.45;margin-top:-5px}.ka-overview-chart-axis{display:flex;justify-content:space-between;color:var(--ka-muted);font-size:9px}.ka-overview-latencies{display:flex;flex-wrap:wrap;gap:10px 18px;color:var(--ka-muted);font-size:10px}.ka-overview-latencies b{color:var(--ka-text)}.ka-perf-item{min-width:0}.ka-perf-item .label{font-size:9px;color:var(--ka-muted)}.ka-perf-item .value{font-size:13px;font-weight:700;margin-top:2px}.ka-provider-health-list{display:flex;flex-direction:column;gap:10px}.ka-provider-health-row{padding:2px 0 10px;border-bottom:1px solid var(--ka-border-soft)}.ka-provider-health-row:last-child{border-bottom:0}.ka-provider-health-name{display:flex;align-items:center;gap:7px;font-size:12px;font-weight:700}.ka-provider-health-meta{font-size:10px;color:var(--ka-muted);margin:4px 0 0 14px;line-height:1.55}
.ka-provider-layout{display:grid;grid-template-columns:minmax(260px,.82fr) minmax(0,1.72fr);gap:10px;flex:1;min-height:0}.ka-provider-left{display:grid;grid-template-rows:auto minmax(0,1fr);gap:10px;min-height:0}.ka-provider-add .ka-panel-body{overflow:visible}.ka-provider-add-form{display:flex;flex-direction:column;gap:8px}.ka-provider-add-fields{display:flex;flex-direction:column;gap:8px;padding-top:2px}.ka-provider-add-meta{display:grid;grid-template-columns:62px minmax(0,1fr);gap:4px 10px;font-size:9px}.ka-provider-add-meta .k{color:var(--ka-muted)}.ka-provider-add-meta .v{min-width:0;word-break:break-word}.ka-provider-add-actions{display:flex;align-items:center;gap:7px;flex-wrap:wrap}.ka-provider-test-ok{font-size:9px;color:var(--ka-ok)}.ka-provider-test-err{font-size:9px;color:var(--ka-danger)}.ka-provider-detail{height:100%;min-height:0;display:flex;flex-direction:column}.ka-provider-models{flex:1;min-height:0;overflow:auto;margin-top:8px}.ka-model-row{display:grid;grid-template-columns:minmax(0,1.35fr) 74px 74px minmax(140px,.95fr);gap:8px;padding:7px 3px;border-bottom:1px solid var(--ka-border-soft);font-size:9px;align-items:center}.ka-model-evidence{display:block;font-size:8px;line-height:1.4;color:var(--ka-muted);margin-top:2px}.ka-provider-models .ka-model-row{min-width:0}.ka-provider-models .ka-model-row>span{min-width:0;overflow-wrap:anywhere}@media(max-width:1150px){.ka-provider-models .ka-model-row{grid-template-columns:minmax(0,1fr) 66px 66px minmax(120px,.85fr)}}@media(max-width:760px){.ka-provider-models .ka-model-row{grid-template-columns:minmax(0,1fr) 60px 60px}.ka-provider-models .ka-model-row>span:last-child{grid-column:1/-1}}

.ka-cap-overlay{position:fixed;inset:0;z-index:90;background:rgba(10,15,25,.45);display:flex;justify-content:flex-end}
.ka-cap-drawer{height:100%;max-width:min(640px,100vw);width:100%;display:flex;flex-direction:column;background:var(--ka-surface);color:var(--ka-text);box-shadow:-10px 0 35px rgba(0,0,0,.18)}
.ka-cap-drawer-head{flex:0 0 auto;padding:17px 22px 16px;border-bottom:1px solid var(--ka-border);display:flex;flex-direction:column;gap:13px}
.ka-cap-drawer-headline{display:flex;align-items:center;justify-content:space-between;gap:12px}.ka-cap-drawer-headline h2{font-size:16px;margin:0}
.ka-cap-identity{display:flex;align-items:center;justify-content:space-between;gap:15px;min-width:0;flex-wrap:wrap}
.ka-cap-model-info{min-width:140px;flex:1 1 190px}.ka-cap-model-info .ka-model-card-name{overflow-wrap:anywhere}
.ka-cap-actions{display:flex;gap:7px;align-items:center;flex:0 1 auto;flex-wrap:wrap;justify-content:flex-end}
.ka-cap-actions .ka-btn{font-size:11px;min-height:34px}.ka-cap-actions .ka-btn.on{background:color-mix(in srgb,var(--ka-accent) 11%,var(--ka-surface));border-color:var(--ka-accent);font-weight:700}
.ka-cap-actions .ka-btn.primary{min-width:64px}.ka-cap-drawer-content{flex:1 1 auto;min-height:0;overflow-y:auto;padding:13px 22px 24px;scrollbar-gutter:stable}
.ka-cap-explanation{font-size:11px;color:var(--ka-muted);margin:3px 0 10px;line-height:1.65}
.ka-cap-group{margin-top:18px}.ka-cap-group-title{font-size:12px;font-weight:750;margin:0 0 6px;padding-bottom:9px;border-bottom:1px solid var(--ka-border)}
.ka-cap-field{display:grid;grid-template-columns:minmax(140px,.65fr) minmax(0,1.5fr);gap:8px 18px;align-items:start;padding:11px 0;border-bottom:1px solid var(--ka-border-soft);min-width:0}
.ka-cap-field-meta{min-width:0;align-self:start}
.ka-cap-field-name{display:flex;align-items:baseline;gap:6px;flex-wrap:wrap;font-size:11px;font-weight:650;line-height:1.5}
.ka-cap-field-value{min-width:0;display:flex;align-items:flex-start;gap:9px;flex-wrap:wrap;justify-content:flex-start;font-size:12px;line-height:1.5}
.ka-cap-field-value>span{min-width:0;line-height:1.5;overflow-wrap:anywhere}
.ka-cap-field-value .ka-select-wrap{width:min(230px,100%);flex:1 1 160px}.ka-cap-field-value .ka-select-trigger{min-height:35px;font-size:11px}
.ka-cap-field-value>.ka-input{width:min(190px,100%);min-height:35px}
.ka-cap-source{font-size:9px;color:var(--ka-muted);margin-top:4px;overflow-wrap:anywhere}
.ka-cap-options-detail{width:100%;border:1px solid var(--ka-border);border-radius:8px;padding:8px 10px;background:var(--ka-input)}
.ka-cap-options-detail>summary{font-size:11px;cursor:pointer;line-height:1.5;overflow-wrap:anywhere}
.ka-cap-options{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:9px 10px;margin-top:11px;padding-top:10px;border-top:1px solid var(--ka-border-soft)}
.ka-cap-choice{display:flex;align-items:start;gap:6px;font-size:10px;line-height:1.4;min-width:0}.ka-cap-choice input{margin:1px 0 0;flex:none}
.ka-cap-feedback{padding:10px 12px;margin:12px 0 0;border-radius:8px;font-size:11px;line-height:1.5;background:var(--ka-surface-2)}
.ka-cap-feedback.error{color:var(--ka-danger);border:1px solid var(--ka-danger)}
.ka-cap-feedback.success{color:var(--ka-ok)}
.ka-cap-confirm-actions{display:flex;justify-content:flex-end;gap:7px;flex-wrap:wrap}.ka-cap-unsaved{margin:0;font-size:11px}


















/* V3 capability drawer: unintrusive, token-driven; no host CSS patch. */
.ka-cap-drawer{max-width:min(660px,100vw)}
.ka-cap-identity{align-items:flex-start}.ka-cap-actions{flex:1 1 420px;justify-content:flex-end;min-width:0}
.ka-cap-more{position:relative}.ka-cap-more-menu{position:absolute;right:0;top:calc(100% + 6px);min-width:175px;background:var(--ka-surface);border:1px solid var(--ka-border);border-radius:9px;box-shadow:0 9px 24px rgba(0,0,0,.13);z-index:4;padding:4px}
.ka-cap-more-menu button{display:block;width:100%;border:0;background:transparent;text-align:left;border-radius:5px;padding:9px 10px;font-size:11px;cursor:pointer}
.ka-cap-more-menu button:hover{background:var(--ka-hover)}.ka-cap-more-menu button.danger{color:var(--ka-danger)}
.ka-cap-more-menu button:disabled{opacity:.45;cursor:not-allowed}
.ka-cap-group-title{font-size:13px;font-weight:700;padding-bottom:8px}
.ka-cap-field:has(.ka-cap-list-editor){display:block}.ka-cap-field:has(.ka-cap-list-editor)>.ka-cap-field-value{margin-top:8px}
.ka-cap-field:has(.ka-cap-list-editor) .ka-cap-field-name{font-size:11px}
.ka-cap-list-editor{width:100%}.ka-cap-check-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,112px),1fr));gap:10px 12px;padding:5px 0 9px}
.ka-cap-choice{font-size:11px;align-items:center;min-height:19px}.ka-cap-choice input{margin:0}
.ka-cap-section-caption{font-weight:650;font-size:11px;margin:6px 0}
.ka-cap-subgroup{padding:11px 0 4px;border-top:1px solid var(--ka-border-soft)}
.ka-cap-hint{font-size:10px;color:var(--ka-muted);line-height:1.6;margin:6px 0}
.ka-cap-detail{margin:10px 0 2px;padding:0;border:0}
.ka-cap-detail>summary,.ka-cap-verify>summary{display:flex;align-items:center;gap:7px;list-style:none;cursor:pointer;font-size:11px;font-weight:650;padding:9px 0}
.ka-cap-detail>summary::-webkit-details-marker,.ka-cap-verify>summary::-webkit-details-marker{display:none}
.ka-cap-options-detail>summary{display:flex;align-items:center;gap:7px;list-style:none}.ka-cap-options-detail>summary::-webkit-details-marker{display:none}
.ka-cap-triangle{flex:0 0 20px;width:20px;height:20px;transform:rotate(0);transform-origin:50% 50%;transition:transform .15s ease;display:block}
.ka-cap-detail[open]>summary .ka-cap-triangle,.ka-cap-verify[open]>summary .ka-cap-triangle,.ka-cap-options-detail[open]>summary .ka-cap-triangle{transform:rotate(90deg)}
.ka-cap-detail .ka-cap-detail{padding-left:0}
/* Semantic modifier on the specialized-task disclosure; visuals come from .ka-cap-detail. */
.ka-cap-special{/* no extra declarations */}
.ka-cap-evidence{border-top:1px solid var(--ka-border-soft)}.ka-cap-evidence-row{display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;padding:9px 0;border-bottom:1px solid var(--ka-border-soft);font-size:10px}
.ka-cap-evidence-row span{overflow-wrap:anywhere}.ka-cap-evidence-row span:nth-child(2){color:var(--ka-muted)}
.ka-cap-source-summary{display:grid;gap:8px;padding:8px 0;font-size:11px}.ka-cap-source-summary>div{display:flex;justify-content:space-between;gap:12px}.ka-cap-source-summary span{color:var(--ka-muted);text-align:right}
.ka-cap-field:has(.ka-cap-list-editor) .ka-cap-source{display:none}
.ka-cap-field-name{font-size:12px}.ka-cap-field-value .ka-select-trigger{font-size:11px}
.ka-select-arrow svg{display:block;transform:rotate(0);transform-origin:center;transition:transform .15s ease}
.ka-select-trigger[aria-expanded="true"] .ka-select-arrow svg{transform:rotate(90deg)}
@media(max-width:650px){.ka-cap-actions{justify-content:flex-start}}

@media(max-width:650px){.ka-cap-drawer-head,.ka-cap-drawer-content{padding-left:16px;padding-right:16px}.ka-cap-identity{align-items:stretch}.ka-cap-actions{justify-content:flex-start}.ka-cap-field{grid-template-columns:1fr;gap:5px}.ka-cap-options{grid-template-columns:repeat(2,minmax(0,1fr))}}
.ka-provider-discovery{display:flex;gap:6px;flex-wrap:wrap;margin:8px 0}.ka-provider-inventory-tabs{display:flex;flex-wrap:wrap;gap:5px;margin:7px 0}
.ka-provider-inventory-tabs button.on{border-color:var(--ka-accent);background:color-mix(in srgb,var(--ka-accent) 12%,transparent)}
@media(max-width:860px){.ka-model-toolbar{grid-template-columns:repeat(2,minmax(130px,1fr))}.ka-cap-drawer{max-width:100vw}.ka-provider-layout{grid-template-columns:1fr}}
.ka-model-toolbar{display:grid;grid-template-columns:repeat(3,minmax(120px,1fr)) minmax(140px,1.4fr) auto;gap:10px;align-items:center;flex:0 0 auto}.ka-model-toolbar .ka-select-trigger,.ka-model-toolbar .ka-input{min-height:42px;padding:9px 11px;border-radius:10px;font-size:13px}.ka-model-toolbar .ka-select-trigger>span:first-child{min-width:0;flex:1 1 auto;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.ka-model-count{display:flex;align-items:center;justify-content:flex-end;min-width:74px;font-size:11px;color:var(--ka-muted);white-space:nowrap}.ka-model-summary{flex:0 0 auto;font-size:12px;color:var(--ka-muted);line-height:1.5;padding:0 1px}.ka-model-catalog{flex:1 1 auto;min-height:0;overflow:auto;scrollbar-gutter:stable;padding-right:3px}.ka-model-provider-group{margin-bottom:13px}.ka-model-provider-head{display:flex;align-items:center;gap:9px;flex-wrap:wrap;margin:1px 1px 8px;font-size:12px;color:var(--ka-muted)}.ka-model-provider-head strong{font-size:14px;color:var(--ka-text)}.ka-model-provider-count{margin-left:auto}.ka-model-card{border:1px solid var(--ka-border);background:var(--ka-surface);border-radius:13px;padding:13px 14px;margin-bottom:9px;min-width:0}.ka-model-card-head{display:flex;align-items:flex-start;justify-content:space-between;gap:12px}.ka-model-card-name{font-size:14px;font-weight:750;line-height:1.3}.ka-model-card-id{font-size:11px;color:var(--ka-muted);margin-top:2px}.ka-model-transport{font-size:10px;padding:4px 8px}.ka-model-cap-grid{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));margin-top:11px;border-top:1px solid var(--ka-border-soft);border-bottom:1px solid var(--ka-border-soft)}.ka-model-cap{padding:9px 11px;border-right:1px solid var(--ka-border-soft);min-width:0}.ka-model-cap:last-child{border-right:0}.ka-model-cap .k{font-size:10px;color:var(--ka-muted);margin-bottom:3px}.ka-model-cap .v{font-size:12px;font-weight:650;line-height:1.35;overflow-wrap:anywhere}.ka-model-think-row{display:flex;align-items:center;gap:12px;flex-wrap:wrap;padding:11px 0 1px}.ka-model-think-label{font-size:11px;color:var(--ka-muted);font-weight:700;min-width:62px}.ka-model-think-note{font-size:10px;color:var(--ka-muted);line-height:1.45;flex:1 1 240px}.ka-model-foot{display:flex;align-items:center;gap:7px;flex-wrap:wrap;margin-top:9px}.ka-model-foot .ka-chip{font-size:10px;padding:4px 7px}.ka-model-source{font-size:10px;color:var(--ka-muted)}.ka-seg{display:flex;border:1px solid var(--ka-border);border-radius:9px;overflow:hidden;width:max-content}.ka-seg button{border:0;border-right:1px solid var(--ka-border);background:var(--ka-surface);padding:7px 12px;font-size:11px;cursor:pointer}.ka-seg button:last-child{border-right:0}.ka-seg button.on{background:color-mix(in srgb,var(--ka-accent) 13%,transparent);font-weight:700}.ka-seg button:disabled{opacity:.5}
.ka-type-grid.ka-type-grid-all{grid-template-columns:repeat(auto-fit,minmax(160px,1fr));align-content:start;max-height:290px;overflow-y:auto;scrollbar-gutter:stable}
.ka-type-grid-all .ka-type-card{min-height:102px;text-align:left;display:flex;flex-direction:column;gap:2px;min-width:0}
.ka-type-card:focus-visible{outline:2px solid var(--ka-accent);outline-offset:2px}
.ka-type-pack{font-size:9px;opacity:.75;font-weight:650;letter-spacing:.02em}
.ka-type-grid-all .ka-type-desc{height:auto;min-height:28px;font-size:10px;line-height:1.4}
.ka-type-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;flex:0 0 auto}.ka-type-card{border:1px solid var(--ka-border);background:var(--ka-surface);border-radius:11px;padding:10px;text-align:left;cursor:pointer}.ka-type-card.ka-preview-type{cursor:default;opacity:.65;background:var(--ka-surface-2)}.ka-mode-preview .ka-type-grid{grid-template-columns:repeat(3,minmax(0,1fr))}.ka-type-card.on{border-color:color-mix(in srgb,var(--ka-accent) 58%,var(--ka-border));box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--ka-accent) 20%,transparent)}.ka-type-name{font-size:11px;font-weight:750}.ka-type-desc{height:27px;margin-top:4px;font-size:8px;color:var(--ka-muted);overflow:hidden}.ka-type-meta{display:flex;gap:5px;flex-wrap:wrap;margin-top:6px}.ka-mode-page{overflow:hidden}.ka-mode-page .ka-mode-body{flex:1 1 auto;min-height:0;height:auto}.ka-mode-body{display:grid;grid-template-columns:minmax(250px,.75fr) minmax(0,1.65fr);gap:10px;flex:1;min-height:0}.ka-profile-bars{display:flex;flex-direction:column;gap:7px}.ka-bar-row{display:grid;grid-template-columns:76px minmax(0,1fr) 34px;gap:8px;align-items:center;font-size:9px}.ka-bar{height:6px;background:var(--ka-surface-2);border-radius:999px;overflow:hidden}.ka-bar i{display:block;height:100%;background:var(--ka-accent);border-radius:999px}
.ka-mode-detail .ka-panel-head p{min-height:27px;max-width:280px}.ka-mode-kv{grid-template-columns:72px minmax(0,1fr);gap:7px 12px}.ka-mode-usage-summary{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));border:1px solid var(--ka-border-soft);border-radius:10px;overflow:hidden}.ka-mode-usage-stat{padding:9px 10px;border-right:1px solid var(--ka-border-soft);display:flex;flex-direction:column;gap:2px}.ka-mode-usage-stat:last-child{border-right:0}.ka-mode-usage-stat span{font-size:9px;color:var(--ka-muted)}.ka-mode-usage-stat b{font-size:14px}.ka-usage-list{display:flex;flex-direction:column;gap:9px;margin-top:9px}.ka-usage-row{display:grid;grid-template-columns:minmax(130px,1.15fr) minmax(120px,1.6fr) 38px 46px;gap:9px;align-items:center;font-size:9px}.ka-usage-name{font-size:10px;font-weight:650;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.ka-usage-pct{text-align:right;font-weight:700}.ka-usage-count{text-align:right;white-space:nowrap}.ka-recent-calls{display:flex;flex-direction:column;margin-top:7px}.ka-recent-call{display:grid;grid-template-columns:62px minmax(130px,1fr) 40px 62px;gap:9px;align-items:center;padding:7px 0;border-bottom:1px solid var(--ka-border-soft);font-size:9px}.ka-recent-call:last-child{border-bottom:0}.ka-recent-model{font-size:10px;font-weight:650;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.ka-recent-duration{text-align:right;white-space:nowrap}.ka-window-note{font-size:9px}.ka-mode-empty{margin-top:9px;padding:18px 10px;border:1px dashed var(--ka-border);border-radius:9px;text-align:center;color:var(--ka-muted);font-size:9px}.ka-mode-empty.compact{padding:11px 10px}
.ka-mode-select{width:112px}.ka-mode-select .ka-select-trigger{position:relative;justify-content:center;min-height:42px;font-size:13px;padding:9px 28px 9px 12px}.ka-mode-select .ka-select-arrow{position:absolute;right:10px;top:50%;transform:translateY(-50%)}
.ka-record-kind{display:inline-flex;align-items:center;border:1px solid var(--ka-border);border-radius:6px;padding:2px 6px;font-size:10px;font-weight:700;color:var(--ka-muted)}.ka-record-scope{flex:0 0 auto;padding:7px 10px;font-size:10px;line-height:1.4}
.ka-record-page .ka-metrics{flex:0 0 auto}.ka-record-usage{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));border:1px solid var(--ka-border);border-radius:11px;overflow:hidden;flex:0 0 auto}.ka-record-usage>div{padding:10px 12px;border-right:1px solid var(--ka-border-soft)}.ka-record-usage>div:last-child{border-right:0}.ka-record-usage span{display:block;font-size:10px;color:var(--ka-muted)}.ka-record-usage b{display:block;font-size:15px;margin-top:2px}.ka-record-actions .ka-select-wrap{width:min(235px,40vw);flex:0 1 235px}.ka-record-actions .ka-select-trigger{min-height:33px;font-size:11px}.ka-record-actions .ka-select-option{font-size:11px}.ka-record-overview-heading{display:flex;justify-content:space-between;align-items:center;gap:10px;margin:12px 0 8px}.ka-record-overview-sections{min-height:0}.ka-record-group-list{display:flex;flex-direction:column;gap:7px}.ka-record-group-row{width:100%;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;text-align:left;background:var(--ka-surface-2);color:var(--ka-text);border:1px solid var(--ka-border-soft);border-radius:8px;padding:11px 12px;font-size:12px;cursor:pointer}.ka-record-group-row:hover{background:var(--ka-hover)}.ka-record-usage small{display:block;font-size:9px;margin-top:3px}.ka-record-list{display:flex;flex-direction:column;gap:9px;padding-right:2px}.ka-record-card{padding:13px 14px}.ka-record-card-head{display:flex;align-items:center;justify-content:space-between;gap:12px}.ka-record-route{font-size:14px;font-weight:750;margin-top:7px}.ka-record-meta{display:flex;gap:13px;flex-wrap:wrap;margin-top:6px;color:var(--ka-muted);font-size:11px}.ka-record-routing{display:flex;flex-direction:column;gap:10px;padding-right:2px}.ka-route-card{padding:14px}.ka-route-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px 18px;margin-top:10px}.ka-route-fact .k{font-size:10px;color:var(--ka-muted)}.ka-route-fact .v{font-size:12px;font-weight:650;margin-top:2px;overflow-wrap:anywhere}.ka-route-signals{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:8px;margin-top:10px}.ka-route-signal{padding:8px 9px;background:var(--ka-surface-2);border-radius:8px}.ka-route-signal span{display:block;font-size:9px;color:var(--ka-muted)}.ka-route-signal b{display:block;font-size:12px;margin-top:2px}.ka-route-candidates{margin-top:10px;border-top:1px solid var(--ka-border-soft)}.ka-route-candidate{display:grid;grid-template-columns:minmax(0,1.5fr) minmax(100px,.8fr) 70px;gap:10px;padding:7px 2px;border-bottom:1px solid var(--ka-border-soft);font-size:10px}.ka-route-candidate.selected{font-weight:700;color:var(--ka-ok)}.ka-r43-note{font-size:11px;color:var(--ka-muted);line-height:1.5;margin-top:7px}.ka-r43-list{display:flex;flex-direction:column;gap:6px;margin-top:8px}.ka-r43-line{display:flex;justify-content:space-between;gap:10px;font-size:11px;overflow-wrap:anywhere}.ka-r43-line strong{font-weight:650}.ka-r43-details{margin-top:12px;border-top:1px solid var(--ka-border-soft);padding-top:10px}.ka-r43-details summary{font-size:12px;font-weight:650;cursor:pointer}.ka-r43-row{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px;border-bottom:1px solid var(--ka-border-soft);padding:6px 0;font-size:11px}.ka-r43-row .meta{grid-column:1/-1;color:var(--ka-muted);font-size:10px;overflow-wrap:anywhere}.ka-r43-excluded{font-size:10px;color:var(--ka-muted);padding:4px 0;overflow-wrap:anywhere}
.ka-record-empty{padding:28px 16px;text-align:center;color:var(--ka-muted);font-size:12px}.ka-raw-event{margin-top:10px}.ka-raw-event summary{cursor:pointer;font-size:10px;color:var(--ka-muted)}.ka-raw-event pre{white-space:pre-wrap;word-break:break-word;font-size:9px;line-height:1.45;padding:9px;border-radius:8px;background:var(--ka-surface-2);overflow:auto;max-height:260px}.ka-record-card.clickable{cursor:pointer}.ka-record-card.clickable:hover{border-color:color-mix(in srgb,var(--ka-accent) 42%,var(--ka-border));background:color-mix(in srgb,var(--ka-accent) 4%,var(--ka-surface))}.ka-record-more{margin-left:auto;color:var(--ka-accent);font-weight:650}.ka-record-table-row{cursor:pointer}.ka-record-table-row:hover td{background:var(--ka-hover)}.ka-record-drawer-backdrop{position:absolute;inset:0;z-index:40;background:rgba(0,0,0,.12);display:flex;justify-content:flex-end}.ka-record-drawer{width:min(430px,46%);height:100%;background:var(--ka-surface);border-left:1px solid var(--ka-border);box-shadow:-12px 0 30px rgba(0,0,0,.12);padding:16px;display:flex;flex-direction:column;gap:12px;overflow:auto}.ka-record-drawer-head{display:flex;justify-content:space-between;gap:12px;align-items:flex-start}.ka-record-drawer-head h2{font-size:18px;margin:0}.ka-record-failure{padding:10px 11px;border:1px solid color-mix(in srgb,var(--ka-danger) 38%,var(--ka-border));border-radius:9px;background:color-mix(in srgb,var(--ka-danger) 7%,var(--ka-surface));color:var(--ka-danger);font-size:11px;line-height:1.5;overflow-wrap:anywhere}.ka-record-failure strong{display:block;margin-bottom:3px}.ka-record-drawer-section{border-top:1px solid var(--ka-border-soft);padding-top:11px}.ka-record-drawer-section h3{margin:0 0 8px;font-size:13px}.ka-record-detail-grid{display:grid;grid-template-columns:120px minmax(0,1fr);gap:7px 12px;font-size:11px}.ka-record-detail-grid .k{color:var(--ka-muted)}.ka-record-detail-grid .v{font-weight:600;overflow-wrap:anywhere}.ka-record-trace{display:flex;flex-direction:column;gap:7px}.ka-record-trace-row{display:grid;grid-template-columns:44px minmax(0,1fr) auto;gap:8px;align-items:start;padding:7px 0;border-bottom:1px solid var(--ka-border-soft);font-size:10px}.ka-record-trace-row:last-child{border-bottom:0}.ka-record-trace-row .seq{color:var(--ka-muted)}.ka-record-trace-row .event{font-weight:650}.ka-record-trace-row .event.ka-err{color:var(--ka-danger)}.ka-record-trace-row .time{color:var(--ka-muted);white-space:nowrap}.ka-record-trace-row details{grid-column:2/-1}.ka-record-trace-row pre{white-space:pre-wrap;word-break:break-word;font-size:9px;line-height:1.45;background:var(--ka-surface-2);padding:8px;border-radius:7px;max-height:220px;overflow:auto}
.ka-settings{display:grid;grid-template-columns:minmax(0,220px) minmax(0,1fr);gap:12px;flex:1;min-height:0;min-width:0}.ka-settings>.ka-panel{min-width:0}.ka-settings .ka-panel-body,.ka-settings .ka-scroll{min-width:0}.ka-settings .ka-kv{grid-template-columns:minmax(0,1fr) minmax(0,1.7fr)}.ka-settings .ka-kv dt,.ka-settings .ka-kv dd{overflow-wrap:anywhere}.ka-settings .ka-between{min-width:0;flex-wrap:wrap}.ka-settings .ka-between>*{min-width:0}.ka-settings .ka-setting-row{grid-template-columns:minmax(0,.85fr) minmax(0,1fr);gap:clamp(10px,2vw,24px)}.ka-settings .ka-setting-row>*{min-width:0;max-width:100%}.ka-settings .ka-setting-row .name,.ka-settings .ka-setting-row .desc{overflow-wrap:anywhere}.ka-settings .ka-setting-row .ka-btn{min-width:0;max-width:100%;white-space:normal;overflow-wrap:anywhere}.ka-settings .ka-panel{padding:16px}.ka-settings .ka-panel-head{margin-bottom:13px}.ka-settings .ka-panel-head h2{font-size:16px}.ka-settings .ka-panel-head p{font-size:12px}.ka-setting-nav{display:flex;flex-direction:column;gap:4px}.ka-setting-nav-divider{height:1px;background:var(--ka-border-soft);margin:10px 6px}.ka-setting-nav button{border:0;background:transparent;border-radius:9px;padding:10px 11px;text-align:left;color:var(--ka-muted);cursor:pointer;font-size:13px;line-height:1.35}.ka-setting-nav button.on{background:color-mix(in srgb,var(--ka-accent) 11%,transparent);color:var(--ka-text);font-weight:700}.ka-setting-row{display:grid;grid-template-columns:minmax(240px,.8fr) minmax(220px,1fr);gap:28px;align-items:center;padding:14px 2px;border-bottom:1px solid var(--ka-border-soft)}.ka-setting-row:last-child{border-bottom:0}.ka-setting-row .name{font-size:14px;font-weight:700}.ka-setting-row .desc{font-size:12px;line-height:1.5;color:var(--ka-muted);margin-top:3px}.ka-settings .ka-chip{font-size:12px;padding:5px 9px}.ka-settings .ka-btn{font-size:12px;padding:8px 11px}.ka-settings .ka-btn.small{font-size:11px}.ka-settings .ka-select-trigger{font-size:13px;padding:9px 11px}.ka-settings .ka-select-option{font-size:12px;padding:9px 10px}.ka-settings .ka-note{font-size:12px;line-height:1.55;padding:10px 11px}.ka-settings .ka-card-title{font-size:14px}.ka-settings .ka-muted{line-height:1.45}.ka-settings .ka-kv{font-size:12px;gap:9px 16px}.ka-settings .ka-check{font-size:12px;padding:8px 0}
.ka-account-page .ka-metric{padding:13px 15px}
.ka-account-page .ka-metric .k{font-size:11px}
.ka-account-page .ka-metric .v{font-size:21px;margin-top:3px}
.ka-account-page .ka-panel-head h2{font-size:16px}
.ka-account-page .ka-panel-head p{font-size:12px;line-height:1.5}
.ka-account-page .ka-btn{font-size:12px;padding:8px 12px}
.ka-account-results{padding-bottom:12px}
.ka-account-list{
  display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,312px),1fr));
  gap:12px;max-width:1224px;
}
.ka-account-provider{
  display:flex;flex-direction:column;width:100%;max-width:400px;
  padding:14px 15px;border-radius:12px;overflow-wrap:anywhere;
}
.ka-account-provider>.ka-between{align-items:flex-start}
.ka-account-provider>.ka-between>div{min-width:0}
.ka-account-provider-name{font-size:15px;font-weight:750}
.ka-account-provider-url{font-size:11px;color:var(--ka-muted);margin-top:3px}
.ka-account-provider .ka-badge{font-size:11px;padding:5px 9px;flex-shrink:0}
.ka-account-balance{margin-top:13px;padding:14px;border:1px solid var(--ka-border-soft);border-radius:10px;background:var(--ka-surface-2)}
.ka-account-balance-label{font-size:11px;color:var(--ka-muted)}
.ka-account-balance-total{font-size:24px;font-weight:760;line-height:1.2;margin-top:3px}
.ka-account-balance-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,108px),1fr));gap:8px;margin-top:10px}
.ka-account-balance-cell{padding:10px 12px;border:1px solid var(--ka-border-soft);border-radius:9px;background:var(--ka-surface)}
.ka-account-balance-cell span{display:block;font-size:11px;color:var(--ka-muted)}
.ka-account-balance-cell b{display:block;font-size:15px;margin-top:3px}
.ka-account-foot{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:4px 12px;margin-top:auto;padding-top:11px;font-size:11px;color:var(--ka-muted)}
.ka-account-unsupported{margin-top:13px;padding:12px 13px;border-radius:9px;background:var(--ka-surface-2);font-size:12px;line-height:1.55}
.ka-account-unsupported b{display:block;font-size:13px;color:var(--ka-text);margin-bottom:3px}
.ka-account-unsupported b.ka-err{color:var(--ka-danger)}
.ka-account-quota-list{display:flex;flex-direction:column;gap:10px;margin-top:13px}
.ka-account-quota-model{padding:13px 14px;border:1px solid var(--ka-border-soft);border-radius:10px;background:var(--ka-surface-2)}
.ka-account-quota-model>strong{font-size:14px}
.ka-account-quota-windows{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,118px),1fr));gap:8px;margin-top:10px}
.ka-account-quota-window{padding:10px 12px;border:1px solid var(--ka-border-soft);border-radius:9px;background:var(--ka-surface)}
.ka-account-quota-window .head{display:flex;justify-content:space-between;gap:10px;align-items:center;font-size:12px}
.ka-account-quota-window .head b{font-size:14px}
.ka-account-quota-window .bar{height:7px;background:var(--ka-surface-2);border-radius:999px;overflow:hidden;margin-top:8px}
.ka-account-quota-window .bar i{display:block;height:100%;background:var(--ka-accent);border-radius:999px}
.ka-account-quota-window .meta{display:flex;flex-wrap:wrap;justify-content:space-between;gap:3px 8px;margin-top:7px;font-size:10px;color:var(--ka-muted)}
.ka-account-summary-note{margin:13px 0 0;font-size:12px;color:var(--ka-muted)}
.ka-task-page .ka-panel{padding:16px}.ka-task-page .ka-panel-head h2{font-size:16px}.ka-task-page .ka-panel-head p{font-size:12px;line-height:1.5}.ka-task-card{padding:16px 17px;border-radius:12px}.ka-task-card-head{display:flex;align-items:flex-start;justify-content:space-between;gap:16px;padding-bottom:13px;border-bottom:1px solid var(--ka-border-soft)}.ka-task-title{font-size:16px;font-weight:760;line-height:1.35}.ka-task-id{font-size:11px;color:var(--ka-muted);margin-top:3px}.ka-task-field{display:flex;flex-direction:column;gap:6px;min-width:0}.ka-task-field-label{font-size:11px;color:var(--ka-muted);font-weight:650}.ka-task-field .ka-select-wrap{width:100%;min-width:0;max-width:100%}.ka-task-field .ka-select-trigger>span:first-child{flex:1 1 auto;min-width:0;white-space:normal;overflow-wrap:anywhere}.ka-task-field .ka-select-arrow{flex:0 0 auto}.ka-task-field .ka-select-trigger{font-size:13px;padding:10px 11px;min-height:40px}.ka-task-field .ka-select-option{font-size:12px;padding:9px 10px}.ka-task-error{margin-top:12px;padding:10px 11px;border:1px solid color-mix(in srgb,var(--ka-danger) 35%,var(--ka-border));border-radius:9px;background:color-mix(in srgb,var(--ka-danger) 7%,var(--ka-surface));color:var(--ka-danger);font-size:11px;line-height:1.5;overflow-wrap:anywhere}.ka-task-page .ka-record-empty{font-size:13px}.ka-task-page .ka-note{font-size:12px;line-height:1.55;padding:10px 11px}
.ka-task-console-scroll{flex:1 1 auto;min-height:0;overflow:auto;display:flex;flex-direction:column;gap:16px;padding:2px 3px 14px 0}.ka-task-console-hero{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:13px 15px;background:var(--ka-surface-2);border:1px solid var(--ka-border-soft);border-radius:11px}.ka-task-console-hero-title{font-size:14px;font-weight:760}.ka-task-console-helper{color:var(--ka-muted);font-size:11px;line-height:1.55;margin-top:4px}.ka-task-console-section{display:flex;flex-direction:column;gap:10px}.ka-task-console-section-head{display:flex;align-items:center;justify-content:space-between;gap:10px}.ka-task-console-section-head h3{font-size:15px;margin:0}.ka-task-console-section-head p{font-size:11px;color:var(--ka-muted);margin:4px 0 0}.ka-task-console-job-list{display:flex;flex-direction:column;gap:9px}.ka-task-console-job{padding:13px 15px}.ka-task-console-job .ka-task-card-head{padding-bottom:9px}.ka-task-console-job .ka-task-title{font-size:14px}.ka-task-console-model-row{display:grid;grid-template-columns:minmax(140px,1fr) minmax(180px,1.5fr);gap:12px;align-items:center;margin-top:11px}.ka-task-console-model-row>.ka-select-wrap{width:100%}.ka-task-console-model-copy{min-width:0}.ka-task-console-details{margin-top:11px;border-top:1px solid var(--ka-border-soft);padding-top:9px}.ka-task-console-details>summary{cursor:pointer;color:var(--ka-muted);font-size:11px}.ka-task-console-advanced{display:flex;flex-direction:column;gap:12px;margin-top:8px}.ka-task-console-setting{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:10px;align-items:center}.ka-task-console-setting>.ka-select-wrap{width:100%;min-width:0}.ka-task-console-switch{justify-self:end;position:relative;width:40px;height:23px;padding:0;border:1px solid var(--ka-border);border-radius:999px;background:var(--ka-border);cursor:pointer;flex-shrink:0}.ka-task-console-switch::after{content:"";position:absolute;top:2px;left:2px;width:17px;height:17px;border-radius:50%;background:white;transition:transform .15s ease}.ka-task-console-switch[aria-checked="true"]{background:var(--ka-accent);border-color:var(--ka-accent)}.ka-task-console-switch[aria-checked="true"]::after{transform:translateX(17px)}.ka-task-console-switch:disabled{opacity:.55;cursor:default}.ka-task-console-switch:focus-visible{outline:2px solid var(--ka-accent);outline-offset:3px}.ka-task-console-background,.ka-task-console-last{padding:14px 16px}.ka-task-console-empty{padding:16px;border:1px dashed var(--ka-border);border-radius:10px;font-size:12px;color:var(--ka-muted)}.ka-task-console-footer{border-top:1px solid var(--ka-border-soft);padding:10px 2px;font-size:10px;color:var(--ka-muted)}@media(max-width:700px){.ka-task-console-model-row{grid-template-columns:minmax(0,1fr)}.ka-task-console-hero{flex-wrap:wrap}}.ka-check-list{display:flex;flex-direction:column;gap:5px}.ka-check{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 2px;border-bottom:1px solid var(--ka-border-soft);font-size:9px}
.ka-modal-backdrop{position:fixed;inset:0;z-index:100;background:rgba(0,0,0,.36);display:flex;align-items:center;justify-content:center;padding:28px}.ka-modal{width:min(760px,96vw);max-height:min(720px,90vh);display:flex;flex-direction:column;border:1px solid var(--ka-border);border-radius:14px;background:var(--ka-surface);box-shadow:0 24px 64px rgba(0,0,0,.28);overflow:hidden}.ka-modal.large{width:min(1060px,96vw);height:min(720px,90vh)}.ka-modal-head{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:12px 14px;border-bottom:1px solid var(--ka-border)}.ka-modal-head h2{margin:0;font-size:13px}.ka-modal-body{flex:1;min-height:0;overflow:auto;padding:13px 14px}.ka-modal-foot{display:flex;justify-content:flex-end;gap:7px;padding:10px 14px;border-top:1px solid var(--ka-border)}
.ka-callout{padding:8px 9px;border-radius:8px;background:var(--ka-surface-2);font-size:9px;color:var(--ka-muted)}.ka-callout.warn{background:var(--ka-warn-bg);color:var(--ka-text)}.ka-callout.err{background:var(--ka-danger-bg);color:var(--ka-text)}.ka-advanced{border-top:1px solid var(--ka-border-soft);padding-top:8px;margin-top:8px}.ka-advanced summary{cursor:pointer;font-size:9px;color:var(--ka-muted)}
@media(max-width:1050px){.ka-side{flex-basis:222px}.ka-main{padding:16px 18px}.ka-type-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.ka-provider-layout,.ka-mode-body{grid-template-columns:minmax(220px,.8fr) minmax(0,1.4fr)}.ka-model-toolbar{grid-template-columns:1fr 1fr minmax(220px,1.2fr) auto}.ka-model-cap-grid{grid-template-columns:repeat(3,minmax(0,1fr))}.ka-model-cap:nth-child(3){border-right:0}.ka-model-cap:nth-child(n+4){border-top:1px solid var(--ka-border-soft)}}
@media(max-width:1240px){.ka-settings{grid-template-columns:minmax(0,1fr);grid-template-rows:auto minmax(0,1fr);overflow:hidden}.ka-settings>.ka-panel:first-child{height:auto}.ka-settings>.ka-panel:first-child .ka-panel-body{overflow:visible;flex:0 0 auto}.ka-settings .ka-setting-nav{flex-direction:row;flex-wrap:wrap}.ka-settings .ka-setting-nav button{padding:6px 9px}.ka-settings .ka-setting-nav-divider{width:1px;height:auto;margin:3px 6px}.ka-settings .ka-panel-head{margin-bottom:8px}}

.ka-task-card{container-type:inline-size}
@container (max-width:620px){.ka-task-meta>.ka-task-field:nth-child(3){grid-column:1/-1}}
/* Setup cards are content-height, not three columns stretched to the bottom of the window.
   Use the embedded app width for both the overview split and card breakpoints. */
.ka-overview-setup{flex:0 0 auto;align-items:start;min-width:0}
.ka-overview-setup>.ka-panel{height:auto;min-height:0;min-width:0}
.ka-overview-setup>.ka-setup-panel{container-type:inline-size}
.ka-setup-steps{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;align-items:stretch}
.ka-setup-step{display:flex;flex-direction:column;gap:12px;min-width:0;padding:11px}
.ka-setup-step-copy{flex:1 1 auto;min-width:0}
.ka-setup-step .ka-card-title{line-height:1.45;overflow-wrap:anywhere}
.ka-setup-step-desc{font-size:9px;line-height:1.6;margin-top:6px;overflow-wrap:anywhere}
.ka-setup-step>.ka-btn{display:block;width:100%;min-height:32px;margin-top:auto;padding:7px 8px;white-space:normal;line-height:1.35}
@container (max-width:580px){.ka-setup-steps{grid-template-columns:repeat(2,minmax(0,1fr))}.ka-setup-step:last-child{grid-column:1/-1}}
@container (max-width:390px){.ka-setup-steps{grid-template-columns:minmax(0,1fr)}.ka-setup-step:last-child{grid-column:auto}}
@container (max-width:700px){.ka-overview-setup{grid-template-columns:minmax(0,1fr)}}
/* Overview uses its own available width, not the outer KiroCrew viewport.
   The host can reserve several sidebars and/or apply WebView zoom. */
.ka-overview-page{container-type:inline-size;overflow-y:auto;overflow-x:hidden}
.ka-overview-trend-layout{grid-template-columns:minmax(0,2.05fr) minmax(240px,.95fr);flex:1 1 auto;align-items:stretch;min-height:0;min-width:0}
.ka-overview-trend-layout>.ka-panel{display:flex;flex-direction:column;height:100%;min-height:0;min-width:0;overflow:hidden}
.ka-overview-trend-layout>.ka-panel>.ka-panel-body{display:flex;flex:1 1 auto;flex-direction:column;min-height:0;min-width:0;overflow:hidden}
.ka-overview-trend-layout>.ka-panel:first-child .ka-overview-trends{flex:1 1 auto;height:100%;min-height:0;min-width:0}
.ka-overview-trends .ka-overview-trend-metrics,.ka-overview-trends .ka-overview-chart-head,.ka-overview-trends .ka-overview-chart-axis,.ka-overview-trends .ka-overview-latencies{flex:0 0 auto}
.ka-latency-chart-wrap{flex:1 1 auto;min-height:150px;min-width:0;width:100%;overflow:hidden}
.ka-latency-chart-wrap>.ka-latency-chart{display:block;width:100%;height:100%;max-height:none;overflow:hidden}
.ka-overview-trend-layout>.ka-panel:last-child>.ka-panel-body{overflow-y:auto;overflow-x:hidden;scrollbar-width:thin;scrollbar-gutter:stable}
.ka-cap-review-evidence{display:flex;flex-direction:column;gap:4px;font-size:11px;overflow-wrap:anywhere;padding:9px 0;border-bottom:1px solid var(--ka-border-soft)}.ka-cap-review-evidence span{color:var(--ka-muted)}.ka-cap-review-evidence a{color:var(--ka-accent);text-decoration:underline}
.ka-provider-health-list{min-height:0;min-width:0}
.ka-provider-health-name,.ka-provider-health-meta{overflow-wrap:anywhere}
@media(min-width:981px){
  .ka-root .ka-models-quiet .ka-model-workspace{flex:1 1 0;grid-template-rows:minmax(0,1fr)}
}
@container (max-width:730px){
  .ka-overview-trend-layout{grid-template-columns:minmax(0,1fr);flex:0 0 auto;height:auto}
  .ka-overview-trend-layout>.ka-panel{height:auto;min-height:0}
  .ka-overview-trend-layout>.ka-panel:first-child .ka-overview-trends{height:auto}
  .ka-latency-chart-wrap{height:clamp(180px,30vh,285px);flex:0 0 auto}
  .ka-overview-trend-layout>.ka-panel:last-child>.ka-panel-body{max-height:270px}
}

/* Provider model inventory: readable, compact, reversible model visibility. */
.ka-provider-section-title{font-size:13px;font-weight:750}
.ka-provider-model-stats{color:var(--ka-muted);font-size:11px;margin:8px 0 10px}
.ka-provider-model-toolbar{display:grid;grid-template-columns:minmax(135px,1fr) 118px auto;gap:8px;align-items:center;margin:6px 0 10px}
.ka-provider-model-toolbar .ka-input{font-size:11px;min-width:0;padding:8px 9px;min-height:33px}
.ka-provider-batch-actions{display:flex;gap:5px;flex-wrap:wrap}
.ka-provider-batch-actions .ka-btn{white-space:nowrap}
.ka-provider-model-scroll{flex:1;min-height:0;overflow:auto;scrollbar-gutter:stable}
.ka-provider-model-head,.ka-provider-model-line{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(0,1.4fr) minmax(0,.85fr) minmax(0,.55fr);gap:8px;align-items:center;padding:10px 6px;border-bottom:1px solid var(--ka-border-soft);min-width:0;overflow-wrap:anywhere}
.ka-provider-model-head{position:sticky;top:0;z-index:1;background:var(--ka-surface);padding:8px 6px;color:var(--ka-muted);font-size:10px;font-weight:650}
/* Align the capabilities heading with the first capability chip below. */
.ka-provider-model-head>span:nth-child(2){padding-left:6px}
.ka-provider-model-line{font-size:11px;line-height:1.5;min-height:52px}
.ka-provider-model-line strong{font-size:12px;font-weight:700;overflow-wrap:anywhere}
.ka-provider-model-line.is-hidden{color:var(--ka-muted)}
.ka-provider-model-name{display:flex;align-items:center;gap:7px;min-width:0;cursor:pointer}
.ka-provider-model-name input{margin:0;flex-shrink:0;accent-color:var(--ka-accent)}
.ka-provider-model-summary,.ka-provider-model-limits{min-width:0;overflow-wrap:anywhere}
.ka-provider-modalities{display:block;color:var(--ka-muted);font-size:11px;margin-top:1px}

/* Supplier capability chips: interactive entry to the existing model drawer.
   Uses the same /status effective projection; no independent capability state. */
.ka-provider-abilities{display:flex;align-items:center;text-align:left;width:100%;min-width:0;min-height:32px;padding:3px 0;border:0;background:transparent;color:inherit;cursor:pointer}
.ka-provider-abilities:hover .ka-provider-ability-tag,.ka-provider-abilities:focus-visible .ka-provider-ability-tag{border-color:var(--ka-accent)}
.ka-provider-abilities:focus-visible{outline:2px solid var(--ka-accent);outline-offset:2px;border-radius:5px}
.ka-provider-ability-tags{display:flex;flex-wrap:wrap;align-items:center;gap:4px;min-width:0}
.ka-provider-ability-tag{display:inline-flex;align-items:center;padding:2px 6px;border-radius:5px;font-size:10px;max-width:100%;border:1px solid var(--ka-border);background:var(--ka-surface);line-height:1.4}
.ka-provider-ability-tag.declared{border-style:dashed;color:var(--ka-muted)}
.ka-provider-ability-more,.ka-provider-ability-unknown{font-size:11px;color:var(--ka-muted)}
.ka-provider-visibility{color:var(--ka-ok);font-weight:650;justify-self:end;text-align:right}
.ka-provider-visibility.hidden{color:var(--ka-muted)}
.ka-provider-model-line .ka-btn{padding:6px 8px;min-width:0;font-size:11px}
.ka-provider-model-footnote{color:var(--ka-muted);font-size:10px;line-height:1.5;margin-top:8px}
.ka-provider-empty-models{color:var(--ka-muted);font-size:12px;padding:24px 10px;text-align:center}
.ka-provider-inventory-line{grid-template-columns:minmax(0,1.2fr) minmax(0,1.4fr) minmax(0,.85fr) minmax(0,.6fr)} .ka-provider-model-head>span:last-child{text-align:right} .ka-provider-inventory-line>span:last-child{text-align:right}
@media(max-width:1250px){.ka-provider-model-toolbar{grid-template-columns:minmax(110px,1fr) 105px}.ka-provider-batch-actions{grid-column:1/-1}}
@media(max-width:820px){.ka-app{flex-direction:column}.ka-side{flex:0 0 auto;padding:8px;border-right:0;border-bottom:1px solid var(--ka-border)}.ka-side-navwrap{flex:1 1 auto;overflow:visible;padding-bottom:0}.ka-brand,.ka-side-status,.ka-nav-title,.ka-side-config{display:none}.ka-nav{flex-direction:row;overflow:auto}.ka-navbtn.on:before{display:none}.ka-main{padding:12px}.ka-page-head{margin-bottom:9px}.ka-content{overflow:auto}.ka-page{height:auto;min-height:100%}.ka-split,.ka-provider-layout,.ka-mode-body,.ka-settings,.ka-conformance,.ka-overview-main{grid-template-columns:1fr;height:auto}.ka-model-toolbar{grid-template-columns:1fr 1fr}.ka-model-toolbar .ka-input{grid-column:1/-1}.ka-model-count{grid-column:1/-1;justify-content:flex-start}.ka-model-cap-grid{grid-template-columns:1fr 1fr}.ka-model-cap{border-top:1px solid var(--ka-border-soft)}.ka-model-cap:nth-child(odd){border-right:1px solid var(--ka-border-soft)}.ka-model-cap:nth-child(even){border-right:0}.ka-overview-trend-metrics{grid-template-columns:repeat(2,minmax(0,1fr))}.ka-scroll{max-height:360px}.ka-main{overflow:auto}.ka-mode-page .ka-mode-body{height:auto;min-height:0;grid-template-columns:1fr}.ka-mode-page .ka-mode-body .ka-panel{min-height:270px;height:270px}}
/* V4: model catalogue management and compact detail disclosure. Host styles untouched. */
/* Keep refresh as a result-list action, not a separate page toolbar. */
.ka-model-v4-meta-actions{display:flex;align-items:center;justify-content:flex-end;gap:12px;min-width:0;flex:0 0 auto}
.ka-model-v4-meta-actions .ka-btn{flex:0 0 auto;box-sizing:border-box;min-height:34px;height:34px;padding:6px 12px;white-space:nowrap}
@media(max-width:580px){.ka-model-v4-meta-actions{align-items:flex-start}.ka-model-v4-meta-actions .ka-btn{min-width:0}}

.ka-model-v4-catalog{border:1px solid var(--ka-border);border-radius:12px;background:var(--ka-surface);padding:8px 12px}
.ka-models-v4 .ka-model-provider-head{border-bottom:1px solid var(--ka-border-soft);padding:10px 4px 9px;margin:0 0 2px}.ka-models-v4 .ka-model-provider-head strong{font-size:13px}
.ka-model-provider-nav{background:transparent;border:0;padding:3px 0;color:var(--ka-text);font-size:13px;font-weight:700;cursor:pointer;text-align:left}.ka-model-provider-nav:hover{text-decoration:underline}.ka-model-provider-nav:focus-visible{outline:2px solid var(--ka-accent);outline-offset:2px}
.ka-model-v4-table{width:100%;min-width:650px}.ka-model-v4-column-head,.ka-model-v4-row{display:grid;grid-template-columns:minmax(180px,1.7fr) minmax(105px,1fr) minmax(105px,1fr) minmax(116px,.9fr) minmax(150px,.95fr);align-items:center;gap:12px;min-height:44px;padding:8px 6px;border-bottom:1px solid var(--ka-border-soft);font-size:12px}
.ka-model-v4-column-head{min-height:37px;font-size:11px;color:var(--ka-muted);font-weight:650;background:var(--ka-surface)}
.ka-model-v4-row:hover{background:var(--ka-hover)}.ka-model-v4-row:last-child{border-bottom:0}
.ka-model-v4-name{display:flex;align-items:center;min-width:0}
.ka-model-v4-link{border:0;background:transparent;padding:5px 0;color:var(--ka-text);font-size:12px;font-weight:700;cursor:pointer;text-align:left;overflow-wrap:anywhere}
.ka-model-v4-link:hover{text-decoration:underline}.ka-model-v4-info{display:flex;flex-wrap:wrap;align-items:center;gap:5px}.ka-model-v4-info .ka-chip{font-size:10px}
/* Model rename (pencil) + reorder — SAO-flavored: cyan accent, thin lines, clipped corner on hover. */
.ka-model-v4-name{gap:6px}
.ka-model-order{display:inline-flex;flex-direction:column;gap:1px;flex:0 0 auto;opacity:0;transition:opacity .14s ease}
.ka-model-v4-row:hover .ka-model-order,.ka-model-v4-row:focus-within .ka-model-order{opacity:1}
.ka-model-name-wrap{display:flex;align-items:center;gap:4px;min-width:0;flex:1 1 auto}
.ka-model-origin-name{font-size:10px;color:var(--ka-muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:120px}
.ka-icon-btn{display:inline-flex;align-items:center;justify-content:center;border:0;background:transparent;color:var(--ka-muted);padding:3px;border-radius:5px;cursor:pointer;line-height:0;transition:color .14s ease,background .14s ease}
.ka-icon-btn:hover:not(:disabled){color:var(--ka-accent,#19b3c7);background:var(--ka-hover)}
.ka-icon-btn:disabled{opacity:.4;cursor:default}
.ka-order-btn{padding:1px 3px}
.ka-rename-pencil{opacity:0;transition:opacity .14s ease,color .14s ease}
.ka-model-v4-row:hover .ka-rename-pencil,.ka-model-v4-row:focus-within .ka-rename-pencil{opacity:.8}
.ka-rename-pencil:hover{opacity:1}
.ka-rename-pencil-static{opacity:.7}.ka-rename-pencil-static:hover{opacity:1}
.ka-cap-model-info .ka-model-name-wrap{display:flex;align-items:center;gap:6px}
.ka-rename-ok{color:var(--ka-accent,#19b3c7)}
.ka-model-rename{display:flex;align-items:center;gap:4px;min-width:0;flex:1 1 auto}
.ka-model-rename-input{min-width:0;flex:1 1 auto;min-height:30px;padding:4px 9px;font-size:12px;font-weight:600;border:1px solid var(--ka-accent,#19b3c7);border-radius:6px;background:var(--ka-surface);color:var(--ka-text);outline:none;box-shadow:0 0 0 2px color-mix(in srgb,var(--ka-accent,#19b3c7) 22%,transparent)}
.ka-model-v4-tasks,.ka-model-v4-thinking,.ka-model-v4-limits{overflow-wrap:anywhere}.ka-model-v4-thinking,.ka-model-v4-limits{min-width:0}.ka-model-v4-thinking{display:flex;justify-content:flex-end;align-items:center}.ka-model-v4-thinking .ka-select-wrap{width:92px;max-width:100%;min-width:0;flex:0 1 92px}.ka-model-v4-thinking .ka-select-trigger{min-width:0;min-height:32px;padding:5px 7px;font-size:11px}.ka-model-v4-thinking-readonly,.ka-model-v4-limits{color:var(--ka-muted);font-size:11px}
.ka-cap-v4-overview{margin-top:10px}.ka-cap-v4-overview-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0 14px;padding:2px 0 6px}
.ka-cap-v4-stat{display:grid;grid-template-columns:minmax(88px,1fr) minmax(0,1fr);gap:7px;align-items:start;padding:7px 0;border-bottom:1px solid var(--ka-border-soft);font-size:11px;line-height:1.5;min-width:0}
.ka-cap-v4-stat span{color:var(--ka-muted)}.ka-cap-v4-stat strong{font-weight:650;overflow-wrap:anywhere;text-align:right;min-width:0}.ka-cap-v4-heading{margin-top:15px}
.ka-cap-v4-section{margin:0;border-bottom:1px solid var(--ka-border-soft)}.ka-cap-v4-section>summary{font-size:12px;padding:10px 0}
.ka-cap-v4-section>.ka-cap-field,.ka-cap-v4-section>.ka-cap-detail,.ka-cap-v4-section>.ka-cap-source-summary,.ka-cap-v4-section>.ka-cap-verify{margin-left:0}
@media(max-width:900px){.ka-model-v4-catalog{overflow-x:auto}}
/* One content baseline for the overview, each detail field, and nested lists.
   Nested groups keep their chevrons/labels, not a second horizontal gutter. */
.ka-cap-drawer-head{padding:14px 18px 12px;gap:9px}
.ka-cap-drawer-content{padding:12px 18px 18px}
.ka-cap-v4-section>.ka-cap-field{padding:8px 0}
.ka-cap-v4-section .ka-cap-check-grid{gap:6px 10px;padding:3px 0 6px}
.ka-cap-v4-section .ka-cap-section-caption{margin:4px 0}
.ka-cap-v4-section .ka-cap-subgroup{padding:7px 0 2px}
.ka-cap-v4-section .ka-cap-detail{margin:5px 0 1px}
.ka-cap-v4-section .ka-cap-detail:not(.ka-cap-v4-section)>summary{padding:7px 0}
@media(max-width:650px){.ka-cap-drawer-head,.ka-cap-drawer-content{padding-left:14px;padding-right:14px}.ka-cap-v4-overview-grid{grid-template-columns:1fr}}


/* BYO SAO Black Swordsman design layer.
   Structural influence only: Crew's color/theme/font ownership is authoritative.
   No fixed black/white palette, no secondary theme selector, no decorative gradient fills. */
.ka-root{
  --ka-metal:color-mix(in srgb,var(--ka-text) 62%,var(--ka-border));
  --ka-metal-soft:color-mix(in srgb,var(--ka-border) 84%,var(--ka-text));
  --ka-metal-hover:color-mix(in srgb,var(--ka-hover) 85%,var(--ka-surface));
  --ka-focus-ring:var(--ka-accent);
  font-size:14px;line-height:1.55;
}
.ka-side{flex-basis:260px;background:color-mix(in srgb,var(--bg) 96%,var(--ka-surface));border-right:1px solid var(--ka-metal-soft);padding:17px 11px 18px}
.ka-brand{border-radius:8px;padding:7px 9px 16px;transition:background-color .16s ease}
.ka-brand-copy b{font-size:16px;font-weight:650;letter-spacing:-.02em}
.ka-brand-copy small{font-size:11px;letter-spacing:.03em}
.ka-nav-title{font-size:10px;letter-spacing:.11em;padding:12px 12px 7px;font-weight:600}
.ka-nav{gap:4px}
.ka-navbtn{min-height:38px;border-radius:7px;padding:9px 12px;font-size:13px;font-weight:450;transition:background-color .16s ease,color .16s ease,border-color .16s ease;border:1px solid transparent}
.ka-navbtn:hover{background:var(--ka-metal-hover);border-color:var(--ka-border-soft)}
.ka-navbtn.on{background:color-mix(in srgb,var(--ka-surface) 70%,var(--ka-hover));border-color:var(--ka-border-soft);font-weight:650}
.ka-navbtn.on:before{left:0;width:2px;height:23px;background:var(--ka-metal);border-radius:1px}
.ka-navbtn.on .ka-ic{color:var(--ka-text)}
.ka-side-status{padding:13px 6px;margin:2px 5px 9px}
.ka-side-config{border-radius:8px;padding:14px 12px;background:color-mix(in srgb,var(--ka-surface) 88%,var(--bg));box-shadow:none}
.ka-side-config-title{font-weight:650}
.ka-side-config-mode{font-weight:650}
.ka-main{padding:24px 29px 26px}
.ka-shell{max-width:1280px}
.ka-page{gap:13px}
.ka-page-head{margin-bottom:17px;gap:20px;align-items:center}
.ka-page-copy h1{font-size:24px;font-weight:650;line-height:1.25;letter-spacing:-.027em;margin-bottom:6px}
.ka-page-copy p{font-size:12px;line-height:1.6}
.ka-panel,.ka-card{border-radius:8px;box-shadow:none}
.ka-panel{padding:17px 18px}
.ka-panel-head{margin-bottom:14px;gap:14px}
.ka-panel-head h2{font-size:15px;font-weight:650;letter-spacing:-.012em}
.ka-panel-head p{font-size:11px;line-height:1.55}
.ka-card{padding:13px 15px}
.ka-card-title{font-size:12px;font-weight:650}
.ka-btn,.ka-select-trigger,.ka-tab,.ka-seg button{transition:background-color .16s ease,border-color .16s ease,color .16s ease,box-shadow .16s ease}
.ka-btn{border-radius:7px;font-size:12px;min-height:34px;padding:8px 11px;font-weight:550}
.ka-btn.small{font-size:11px;min-height:30px;padding:6px 9px}
.ka-btn:hover:not(:disabled){border-color:color-mix(in srgb,var(--ka-metal) 38%,var(--ka-border));background:var(--ka-hover)}
.ka-btn.primary:hover:not(:disabled){background:color-mix(in srgb,var(--ka-accent) 85%,var(--ka-text));border-color:var(--ka-accent);color:var(--ka-accent-fg)}
.ka-input,.ka-textarea,.ka-select-trigger{border-radius:7px;font-size:12px;min-height:34px}
.ka-input:hover:not(:disabled),.ka-textarea:hover:not(:disabled),.ka-select-trigger:hover:not(:disabled){border-color:var(--ka-metal)}
.ka-select-menu{border-radius:8px;box-shadow:0 3px 12px color-mix(in srgb,var(--ka-border) 35%,transparent)}
.ka-select-option{border-radius:6px}
.ka-tabs{gap:4px;border-radius:8px}
.ka-tab{padding:8px 12px;font-size:11px;border-radius:6px}
.ka-tab:hover{background:var(--ka-hover);color:var(--ka-text)}
.ka-tab.on{box-shadow:inset 0 -1px 0 var(--ka-metal-soft),0 0 0 1px var(--ka-border-soft)}
.ka-seg{border-radius:8px}
.ka-metrics{border-radius:8px}
.ka-metric{padding:14px 16px}
.ka-metric .k{font-size:11px;line-height:1.4}
.ka-metric .v{font-size:21px;font-weight:650;font-variant-numeric:tabular-nums;letter-spacing:-.025em;margin-top:5px}
.ka-metric .sub{font-size:10px;margin-top:4px}
.ka-banner{border-radius:8px;padding:12px 14px}
.ka-banner strong{font-size:12px;font-weight:650}
.ka-banner small{font-size:11px}
.ka-badge,.ka-chip{font-weight:600}
/* Preserve the original requests/routes/runtime/recovery/Crew tabs and live backend data. */
.ka-record-usage{border-radius:8px}
.ka-record-usage>div{padding:14px 16px}
.ka-record-usage span{font-size:11px}
.ka-record-usage b{font-size:20px;font-weight:650;font-variant-numeric:tabular-nums;margin-top:5px}
.ka-record-usage small{font-size:10px;line-height:1.5}
.ka-record-scope{font-size:11px;line-height:1.6}
.ka-record-card,.ka-route-card{padding:15px 17px}
.ka-record-kind{font-weight:600;border-radius:6px}
.ka-record-group-row{border-radius:7px;padding:12px 14px;transition:background-color .16s ease,border-color .16s ease}
.ka-record-group-row:hover{border-color:var(--ka-metal-soft)}
/* A linear catalogue and consistent evidence alignment, not nested oversized tiles. */
.ka-model-v4-catalog{border-radius:8px;padding:8px 14px}
.ka-model-v4-column-head{font-size:11px;letter-spacing:.02em}
.ka-model-v4-column-head>span:nth-child(4){text-align:right}.ka-model-v4-column-head>span:last-child,.ka-model-v4-limits{text-align:right}
/* Keep the manual model-list reload control consistent with its neighboring filters. */
.ka-model-v4-row{min-height:48px;transition:background-color .16s ease}
.ka-model-v4-link{font-weight:650;font-size:12px}
.ka-model-card{border-radius:8px}
.ka-model-card.is-openable:hover{border-color:var(--ka-metal);box-shadow:0 2px 6px color-mix(in srgb,var(--ka-border) 30%,transparent)}
.ka-provider-model-line{transition:background-color .16s ease}
.ka-provider-model-line:hover{background:var(--ka-hover)}
.ka-cap-drawer{border-color:var(--ka-metal-soft)}
.ka-cap-drawer-content{padding-top:17px}
.ka-cap-group-title,.ka-cap-v4-heading{font-weight:650}
.ka-cap-field{gap:8px 20px;padding:12px 0}
.ka-cap-field-name{font-size:12px;font-weight:600}
.ka-cap-field-value{font-size:12px}
.ka-cap-source{font-size:10px;line-height:1.5}
.ka-cap-v4-stat strong{font-weight:600}
.ka-type-card{border-radius:8px;padding:13px;transition:background-color .16s ease,border-color .16s ease}
.ka-type-card:not(.ka-preview-type):hover{background:var(--ka-hover);border-color:var(--ka-metal)}
.ka-type-card.on{border-color:var(--ka-metal);box-shadow:inset 0 0 0 1px var(--ka-border-soft)}
.ka-type-name{font-size:12px;font-weight:650}
.ka-type-desc{font-size:10px;line-height:1.4;height:auto;min-height:28px}
/* Shared accessibility feedback, not hover-only UI. */
.ka-root :is(button,input,textarea,select,summary,[role="button"]):focus-visible{outline:2px solid var(--ka-focus-ring);outline-offset:2px}
/* Focus ring stays inside the provider search input: no left-edge clipping by Crew panels.
   Unlike moving the field or expanding its parent, this cannot alter table alignment. */
.ka-provider-model-toolbar .ka-input:focus-visible{outline:2px solid var(--ka-focus-ring);outline-offset:-2px}
.ka-root :is(button,input,textarea,select):disabled{cursor:not-allowed}
@media (prefers-reduced-motion:reduce){.ka-root *,.ka-root *::before,.ka-root *::after{transition-duration:.01ms!important;animation-duration:.01ms!important;scroll-behavior:auto!important}}
@media(max-width:1050px){.ka-side{flex-basis:222px}.ka-main{padding:18px 20px}.ka-page-head{margin-bottom:12px}}
@media(max-width:820px){.ka-side{flex-basis:auto;padding:8px;border-right:0}.ka-main{padding:13px}.ka-page-copy h1{font-size:21px}.ka-panel{padding:14px}.ka-navbtn{min-height:36px;padding:8px 10px}.ka-record-usage{grid-template-columns:repeat(3,minmax(0,1fr))}.ka-record-usage>div:nth-child(3){border-right:0}.ka-record-usage>div:nth-child(n+4){border-top:1px solid var(--ka-border-soft)}}
@media(max-width:560px){.ka-record-usage{grid-template-columns:repeat(2,minmax(0,1fr))}.ka-record-usage>div:nth-child(3){border-right:1px solid var(--ka-border-soft)}.ka-record-usage>div:nth-child(even){border-right:0}.ka-record-usage>div:nth-child(n+3){border-top:1px solid var(--ka-border-soft)}.ka-page-copy h1{font-size:20px}.ka-metric .v{font-size:19px}}


/* Roomy 0.4.7 navigation: the Management caption is fixed between the status
   and scroll container. Only the eight natural-height links scroll. The outer
   frame, type scale, spacing and independent mode card remain unchanged. */
@media(min-width:821px){
  .ka-side{justify-content:flex-start;min-height:0}
  .ka-side>.ka-nav-title{flex:0 0 auto}
  .ka-side-navwrap{
    display:flex;flex-direction:column;flex:1 1 0;min-height:0;
    overflow-y:auto;overflow-x:hidden;scrollbar-width:thin;padding-bottom:12px;overscroll-behavior:contain
  }
  .ka-side-navwrap .ka-nav{
    display:flex;flex-direction:column;flex:0 0 auto;min-height:max-content;
    justify-content:flex-start;gap:4px;
    margin:0
  }
  .ka-side-navwrap .ka-navbtn{flex:0 0 auto;min-width:0}
  .ka-side-config{flex:0 0 auto;margin-top:0}
  /* Keep the same sidebar geometry when the language changes without a
     resize. Long translations may shorten, never resize the rail. */
  .ka-side-status .ka-health-line,.ka-side-status .ka-health-line .ka-row{min-width:0;flex-wrap:nowrap}
  .ka-side-status .ka-health-line .ka-row{flex:1 1 auto}
  .ka-side-status .ka-health-line strong{display:block;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .ka-side-status .ka-health-line>.ka-muted{flex:0 0 auto}
  .ka-side-status .ka-quick>span{min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .ka-side-config-title{min-width:0;flex-wrap:nowrap}
  .ka-side-config-heading{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .ka-side-config-title .ka-chip{flex:0 1 auto;min-width:0;max-width:62%;overflow:hidden;text-overflow:ellipsis}
  .ka-side-config-integration,.ka-side-config-tools,.ka-side-config-link{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .ka-side-config-integration b{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  /* Fixed three-line description (as in 0.3.x) so a language switch never
     moves the mode card. */
  .ka-side-config-desc{display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden;height:calc(3 * 1.6em)}
}
/* Common start-edge alignment for column headers and values in all locales. */
.ka-model-v4-column-head>span:nth-child(4),
.ka-model-v4-column-head>span:last-child{ text-align:left }
.ka-model-v4-thinking{justify-content:flex-start;text-align:left}
.ka-model-v4-limits{text-align:left}
.ka-model-v4-thinking .ka-select-wrap{margin-left:0;margin-right:auto}



/* Form cards are read-only previews. Applying a new chat default is explicit. */

/* Model browser: eight quick choices and a scrollable, grouped deep filter. */


/* SAO 10th × Aincrad: geometry and interaction, NOT an independent palette.
   Only BYO-scoped selectors and Crew-derived semantic tokens; no layout rewrite,
   source artwork, extra theme switch or fake telemetry. */
.ka-root{
  --ka-sao-trace:color-mix(in srgb,var(--ka-accent) 49%,var(--ka-border));
  --ka-sao-hairline:color-mix(in srgb,var(--ka-text) 17%,var(--ka-border));
  --ka-sao-shimmer:color-mix(in srgb,var(--ka-text) 12%,transparent);
  --ka-sao-selected:color-mix(in srgb,var(--ka-accent) 9%,var(--ka-surface));
  --ka-sao-hover:color-mix(in srgb,var(--ka-accent) 6%,var(--ka-hover));
}
/* Aincrad-style menu: circular pictograms + a clearly tracked active choice.
   The navigation's measured height, gap and eight-item structure stay intact. */
.ka-brand{position:relative}
.ka-brand::after{
  content:"";position:absolute;left:8px;right:8px;bottom:2px;
  border-bottom:1px solid var(--ka-sao-hairline);pointer-events:none;
}
.ka-navbtn .ka-ic{
  width:22px;height:22px;flex:0 0 22px;border-radius:50%;
  border:1px solid color-mix(in srgb,var(--ka-border) 58%,transparent);
  background:color-mix(in srgb,var(--ka-surface) 85%,transparent);
  transition:border-color .18s ease,background-color .18s ease;
}
.ka-navbtn .ka-ic svg{width:16px;height:16px}
.ka-navbtn:hover{background:var(--ka-sao-hover)}
.ka-navbtn:hover .ka-ic{border-color:var(--ka-sao-trace)}
.ka-navbtn.on{
  background:var(--ka-sao-selected);border-color:var(--ka-sao-hairline);
  box-shadow:inset 0 1px 0 var(--ka-sao-shimmer);
}
.ka-navbtn.on:before{background:var(--ka-accent);width:2px;height:20px}
.ka-navbtn.on .ka-ic{
  color:var(--ka-accent);
  border-color:var(--ka-sao-trace);
  background:color-mix(in srgb,var(--ka-accent) 10%,var(--ka-surface));
}
/* Anniversary-site typographic hierarchy and small angled cut marks.
   Marks are decorative pseudo-elements, not extra translated strings. */
.ka-page-head{position:relative}
.ka-page-copy h1{display:flex;align-items:center;gap:10px}
.ka-page-copy h1::before{
  content:"";display:block;flex:0 0 5px;width:5px;height:19px;
  border-left:2px solid var(--ka-sao-trace);
  border-right:1px solid var(--ka-sao-hairline);
  transform:skewX(-24deg);pointer-events:none;
}
.ka-page-copy p{letter-spacing:.012em}
.ka-page-head::after{
  content:"";position:absolute;bottom:-7px;left:0;width:min(160px,24%);
  border-bottom:1px solid var(--ka-sao-hairline);pointer-events:none;
}
.ka-panel,.ka-card,.ka-model-v4-catalog,.ka-side-config{
  box-shadow:inset 0 1px 0 var(--ka-sao-shimmer);
}
.ka-panel,.ka-model-v4-catalog,.ka-side-config{position:relative}
.ka-panel::after,.ka-model-v4-catalog::after,.ka-side-config::after{
  content:"";position:absolute;right:17px;top:-1px;width:29px;height:2px;
  background:var(--ka-sao-hairline);transform:skewX(-36deg);
  pointer-events:none;
}
.ka-panel-head h2,.ka-card-title{letter-spacing:.005em}
/* Controls: crisp focus and quiet glint, rather than decorative neon. */
.ka-btn,.ka-select-trigger,.ka-side-config-link{
  box-shadow:inset 0 1px 0 var(--ka-sao-shimmer);
}
.ka-btn:hover:not(:disabled),.ka-select-trigger:hover:not(:disabled),
.ka-side-config-link:hover,.ka-list-item:hover{
  border-color:var(--ka-sao-trace);
  background:var(--ka-sao-hover);
}
.ka-btn.primary:hover:not(:disabled){
  background:var(--ka-accent);color:var(--ka-accent-fg);
  box-shadow:inset 0 1px 0 var(--ka-sao-shimmer),0 0 0 1px var(--ka-sao-trace);
}
.ka-select-option[aria-selected="true"],.ka-select-option.on{
  background:var(--ka-sao-selected);
}
.ka-tabs .ka-tab.on,.ka-seg button.on{
  box-shadow:inset 0 -2px 0 var(--ka-sao-trace);
}
/* Dense data remains flat and readable, but gains section wayfinding. */
.ka-metric .v,.ka-record-usage b{font-variant-numeric:tabular-nums}
.ka-metric{position:relative}
.ka-metric::before{
  content:"";position:absolute;top:0;left:14px;width:24px;
  border-top:1px solid var(--ka-sao-hairline);pointer-events:none;
}
.ka-models-v4 .ka-model-provider-head{position:relative}
.ka-models-v4 .ka-model-provider-head::before{display:none}
.ka-model-v4-row:hover,.ka-provider-model-line:hover,
.ka-record-group-row:hover{background:var(--ka-sao-hover)}
.ka-type-card{position:relative;overflow:hidden}
.ka-type-card::before{
  content:"";position:absolute;top:0;right:16px;width:24px;height:2px;
  background:var(--ka-sao-hairline);transform:skewX(-32deg);
  pointer-events:none;
}
.ka-type-card.on::before{background:var(--ka-sao-trace);height:3px}
.ka-cap-drawer-head{position:relative}
.ka-cap-drawer-head::before{
  content:"";position:absolute;top:0;left:20px;width:42px;
  border-top:2px solid var(--ka-sao-trace);transform:skewX(-32deg);
  pointer-events:none;
}
.ka-cap-v4-section>summary:hover{color:var(--ka-text)}
/* Upper identity/health block: restored 0.3.x natural height (no fixed
   pixel boxes), so the "管理" label is never covered. */
@media(min-width:821px){
  .ka-side .ka-brand{min-width:0;flex:0 0 auto}
  .ka-side .ka-brand-copy{min-width:0}
  .ka-side .ka-brand-copy b,.ka-side .ka-brand-copy small{
    white-space:nowrap;overflow:hidden;text-overflow:ellipsis;
  }
  .ka-side .ka-side-status{flex:0 0 auto}
}

/* Dense records header: return room to the actual records and tabs.
   Constrain changes to records, not global dashboard/metric components. */
.ka-record-page{gap:7px}
.ka-record-page .ka-record-actions{flex:0 0 auto;min-height:42px}
.ka-record-page .ka-record-usage>div{padding:7px 12px}
.ka-record-page .ka-record-usage span{font-size:11px;line-height:1.35}
.ka-record-page .ka-record-usage b{
  font-size:16px;line-height:1.2;font-weight:650;margin-top:2px
}
.ka-record-page .ka-record-usage small{
  font-size:10px;line-height:1.35;margin-top:1px
}
.ka-record-page .ka-metric{padding:7px 12px}
.ka-record-page .ka-metric .k{font-size:11px;line-height:1.35}
.ka-record-page .ka-metric .v{font-size:17px;line-height:1.2;margin-top:3px}
.ka-record-page .ka-metric .sub{font-size:10px;line-height:1.35;margin-top:2px}
.ka-record-page .ka-record-scope{
  padding:4px 8px;font-size:11px;line-height:1.4;
}
.ka-record-page .ka-tabs{padding:2px}
.ka-record-page .ka-tab{padding:5px 9px}
@media(max-width:820px){
  .ka-record-page .ka-record-usage>div{padding:8px 9px}
  .ka-record-page .ka-metric{padding:8px 9px}
}

/* SAO-10th typography: readable data hierarchy at Windows DPI scaling.
   Historic compact records used 9px text; use legible supporting labels
   without increasing the number of cards or changing the host palette. */
.ka-record-page .ka-record-usage>div,
.ka-record-page .ka-metric{min-width:0}
.ka-record-page .ka-record-usage :is(span,small),
.ka-record-page .ka-metric :is(.k,.sub){overflow-wrap:anywhere}



.ka-root :is(button,input,textarea,select,summary,option){font-family:inherit}
.ka-root :is(.ka-navbtn,.ka-side-config,.ka-panel,.ka-card,.ka-table,.ka-record-drawer ){font-family:inherit}
.ka-root .ka-navbtn{font-size:13px;line-height:1.45}
.ka-root .ka-nav-title{font-size:11px;letter-spacing:.06em}
.ka-record-page .ka-tab,.ka-record-page .ka-table,.ka-record-page .ka-note,
.ka-record-page .ka-raw-event summary{font-size:12px;line-height:1.5}
.ka-record-page .ka-panel-head p{font-size:12px;line-height:1.5}



.ka-record-disclosure>summary{font-size:13px;font-weight:650;cursor:pointer;line-height:1.5}




.ka-record-page .ka-panel.fill>.ka-panel-body{overflow-y:auto;overflow-x:hidden;scrollbar-width:thin;min-height:0}
.ka-record-page .ka-panel.fill>.ka-panel-body>.ka-scroll{overflow:visible;height:auto;max-height:none;min-height:0}
.ka-record-page .ka-table-wrap{height:auto;max-height:none;overflow-x:auto;overflow-y:visible}
.ka-record-work-summary{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:9px;margin-bottom:14px}
.ka-record-work-stat{padding:12px;border:1px solid var(--ka-border-soft);border-radius:9px;background:var(--ka-surface-2);min-width:0}
.ka-record-work-stat .k{display:block;color:var(--ka-muted);font-size:12px}
.ka-record-work-stat .v{display:block;font-size:19px;font-weight:700;margin-top:4px}
.ka-record-work-message{padding:14px;border:1px solid var(--ka-border-soft);border-radius:9px;background:var(--ka-surface);font-size:13px;line-height:1.65;overflow-wrap:anywhere}
.ka-record-work-message strong{display:block;margin-bottom:4px;font-size:14px}
.ka-record-work-message small{display:block;margin-top:5px;font-size:12px;color:var(--ka-muted)}
.ka-record-disclosure{margin-top:12px;border-top:1px solid var(--ka-border-soft);padding:11px 0;min-width:0}
.ka-record-disclosure[open]>summary{margin-bottom:12px}
.ka-record-disclosure .ka-note{margin:8px 0}
.ka-record-drawer{width:min(600px,65%);max-width:100%;gap:13px}
.ka-record-drawer-head{position:sticky;top:-16px;background:var(--ka-surface);padding:4px 0 12px;border-bottom:1px solid var(--ka-border-soft);z-index:2}
.ka-record-drawer-hero{border:1px solid var(--ka-border-soft);border-radius:11px;padding:14px;background:var(--ka-surface-2)}
.ka-record-drawer-hero strong{display:block;font-size:17px;line-height:1.5;overflow-wrap:anywhere}
.ka-record-drawer-hero .meta{font-size:12px;color:var(--ka-muted);margin-top:4px}
.ka-record-detail-grid{grid-template-columns:minmax(105px,.43fr) minmax(0,1fr);font-size:12px;gap:8px 13px;line-height:1.55}
.ka-record-detail-grid .v{font-weight:550;overflow-wrap:anywhere}
.ka-record-drawer-section h3{font-size:14px;margin:0 0 10px}
.ka-record-drawer .ka-raw-event pre{font-family:ui-monospace,Consolas,monospace;font-size:11px;max-height:220px}
.ka-record-drawer .ka-record-trace-row{font-size:11px}
.ka-record-drawer .ka-record-trace-row pre{font-family:ui-monospace,Consolas,monospace;font-size:11px}
.ka-record-work-list{display:flex;flex-direction:column;gap:9px;padding:10px 0}
.ka-record-work-list .ka-record-card{min-width:0}
.ka-record-work-list .ka-record-card-head{flex-wrap:wrap}
.ka-record-drawer .ka-record-trace{max-height:min(55vh,440px);overflow:auto;scrollbar-width:thin;padding-right:5px}
.ka-record-group-row{font-size:12px}
@media(max-width:760px){.ka-record-drawer{width:100%}.ka-record-work-summary{grid-template-columns:1fr 1fr}.ka-record-detail-grid{grid-template-columns:95px minmax(0,1fr)}}

/* v0.4.9: BYO/main separator shifts 12px right; Crew rail unchanged.
   Navigation uses the restored original 0.4.7 type, rhythm and scroll model. */
/* Restrained 10th-anniversary-inspired linework: one rule, not extra chrome.
   Crew theme variables remain the only palette source. */
.ka-record-page .ka-record-actions{position:relative;padding-bottom:9px}
.ka-record-page .ka-record-actions::after{
  content:"";position:absolute;left:0;bottom:0;width:min(240px,45%);
  height:1px;background:var(--ka-sao-hairline);pointer-events:none
}
.ka-record-clear-feedback{
  flex:0 0 auto;white-space:pre-line;overflow-wrap:anywhere;
  padding:9px 12px;font-size:11px;line-height:1.55;
  border-left:2px solid var(--ka-sao-trace);
  background:var(--ka-sao-hover);color:var(--ka-text);
}
.ka-record-clear-feedback.warn{border-left-color:var(--ka-warn)}
.ka-record-clear-feedback.err{border-left-color:var(--ka-danger);color:var(--ka-danger)}
.ka-record-page .ka-tabs{border-radius:6px}
.ka-record-page .ka-tab.on{box-shadow:inset 0 -2px 0 var(--ka-sao-trace)}
/* Phase 12: one typographic and interaction rhythm across eight BYO screens.
   Reference the anniversary project's precision/contrast, never its artwork.
   These rules inherit Crew colors, add no ornaments and never resize the rail. */
.ka-root{
  --ka-sao-type-caption:11px;
  --ka-sao-type-helper:12px;
  --ka-sao-type-heading:15px;
}
/* Data-heavy surfaces: consistent labels and readable secondary information. */
.ka-root :is(.ka-panel-head h2,.ka-task-console-section-head h3){line-height:1.4}
.ka-root :is(.ka-provider-model-footnote,.ka-model-v4-column-head,
  .ka-provider-model-head,.ka-task-console-footer,.ka-setup-step-desc){
  font-size:var(--ka-sao-type-caption);line-height:1.5;
}
.ka-root .ka-task-console-helper{
  font-size:var(--ka-sao-type-helper);line-height:1.55;
}
/* Keep small captions readable without changing table grids or column widths. */
.ka-root :is(.ka-select-group-label,.ka-cap-verify-note){
  font-size:var(--ka-sao-type-caption);line-height:1.45;
}
.ka-root .ka-check{font-size:var(--ka-sao-type-caption);line-height:1.45}
.ka-root :is(.ka-provider-model-footnote,.ka-panel-head p,
  .ka-setup-step-desc,.ka-task-console-helper){overflow-wrap:anywhere}
/* In clipped scroll panels, an outward focus outline gets cut off.
   An inward 2px outline preserves both keyboard visibility and geometry. */
.ka-root :is(.ka-panel,.ka-model-v4-catalog,.ka-cap-drawer,.ka-modal)
  :is(button,input,textarea,select,summary,[role="button"]):focus-visible{
  outline:2px solid var(--ka-focus-ring);outline-offset:-2px;
}
.ka-root .ka-select-option:focus-visible{
  outline:2px solid var(--ka-focus-ring);outline-offset:-2px;
}
.ka-root .ka-select-option.focused{box-shadow:inset 2px 0 0 var(--ka-sao-trace)}
.ka-root :is(.ka-btn,.ka-select-trigger,.ka-navbtn,.ka-tab):disabled{box-shadow:none}
/* SAO-10th restraint: states carry meaning even when Crew is rendered in
   Windows forced-color / high-contrast mode; no ornamental glow is needed. */
@media(forced-colors:active){
  .ka-navbtn.on,.ka-tab.on,.ka-type-card.on{outline:1px solid Highlight;outline-offset:-1px}
  .ka-navbtn.on:before,.ka-type-card.on::before{background:Highlight}
  .ka-record-clear-feedback.err{border-left-color:Mark;color:CanvasText}
  .ka-select-option.focused,.ka-select-option.selected{outline:1px solid Highlight;outline-offset:-1px;box-shadow:none}
}
/* Phase 20: anime-series navigation rhythm + Alicization's quiet blue trace,
   Progressive's precise control grouping, and novel-catalog readability.
   The checked state remains familiar; the line/background are supplementary,
   not a new control or a new theme. All sizes and colors stay Crew-derived. */
.ka-root .ka-select-option{position:relative;align-items:center;line-height:1.45}
.ka-root .ka-select-option-label{flex:1 1 auto;min-width:0;overflow-wrap:anywhere}
.ka-root .ka-select-check{flex:0 0 auto;min-width:13px;text-align:center;color:var(--ka-accent);font-size:12px;font-weight:750}
.ka-root .ka-select-option.selected{
  color:var(--ka-text);background:var(--ka-sao-selected);
  box-shadow:inset 2px 0 0 var(--ka-sao-trace);
}
.ka-root .ka-select-option.selected.focused,
.ka-root .ka-select-option.selected:hover{background:var(--ka-sao-hover)}
.ka-root .ka-select-group-label{
  border-bottom:1px solid var(--ka-sao-hairline);
  margin:5px 5px 3px;padding:7px 3px 5px;
  font-weight:650;letter-spacing:.045em;
}

.ka-root .ka-setting-nav button.on{box-shadow:inset 2px 0 0 var(--ka-sao-trace)}
.ka-root :is(.ka-provider-model-head,.ka-model-v4-column-head){
  font-weight:650;letter-spacing:.018em;
}
/* The table remains structured and flat, with no decorative card nesting. */
.ka-root :is(.ka-model-v4-row,.ka-provider-model-line){
  transition:background-color .12s ease;
}
@media(forced-colors:active){
  .ka-root .ka-select-option.selected{outline:1px solid Highlight;outline-offset:-1px;box-shadow:inset 2px 0 0 Highlight}
  .ka-root .ka-select-check{color:Highlight}
  .ka-root .ka-setting-nav button.on{outline:1px solid Highlight;outline-offset:-1px}
}
/* Respect user accessibility preferences, even on anniversary-style polish. */
@media(prefers-reduced-motion:reduce){
  .ka-navbtn .ka-ic,.ka-root :is(.ka-model-v4-row,.ka-provider-model-line){transition:none}
}


/* Model selection and deliberate long-press ordering; no extra column. */
.ka-model-select{width:16px;height:16px;margin:0 5px 0 2px;flex:0 0 auto;accent-color:var(--ka-accent);cursor:pointer}
.ka-model-v4-row.ka-model-selected{background:var(--ka-hover)}
.ka-model-v4-row.ka-model-dragging{opacity:.65;cursor:grabbing;user-select:none;touch-action:none}
.ka-model-v4-row.ka-model-drop-before{box-shadow:inset 0 2px var(--ka-accent)}
.ka-model-v4-row.ka-model-drop-after{box-shadow:inset 0 -2px var(--ka-accent)}
.ka-model-v4-row{touch-action:pan-y}.ka-model-v4-name{touch-action:none}
.ka-model-v4-column-head>span:nth-child(2),.ka-model-v4-tasks{transform:translateX(-8px)}
.ka-model-v4-action-buttons{display:flex;justify-content:flex-end;align-items:center;gap:7px;flex-wrap:wrap}
.ka-model-export-wrap{position:relative}
.ka-model-export-menu{position:absolute;right:0;top:calc(100% + 4px);z-index:25;min-width:210px;background:var(--ka-surface);border:1px solid var(--ka-border);border-radius:8px;padding:5px;box-shadow:0 8px 20px var(--ka-border)}
.ka-model-export-menu button{display:block;width:100%;border:0;background:transparent;text-align:left;color:var(--ka-text);font-size:12px;padding:9px 10px;cursor:pointer;border-radius:5px}
.ka-model-export-menu button:hover:not(:disabled){background:var(--ka-hover)}
.ka-model-export-menu button:disabled{opacity:.45;cursor:default}
.ka-model-import-overlay{z-index:1000;align-items:center;justify-content:center;padding:18px}
.ka-model-import-dialog{background:var(--ka-surface);border:1px solid var(--ka-border);border-radius:12px;box-shadow:0 14px 42px var(--ka-border);padding:22px;max-width:640px;width:100%;max-height:85vh;display:flex;flex-direction:column;gap:10px;color:var(--ka-text)}
.ka-model-import-dialog h3{font-size:16px;margin:0}.ka-model-import-changes{overflow:auto;min-height:0;max-height:52vh;border-top:1px solid var(--ka-border-soft);border-bottom:1px solid var(--ka-border-soft)}
.ka-model-import-item{display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:10px 0;border-bottom:1px solid var(--ka-border-soft);font-size:12px}
.ka-model-import-item strong{min-width:0;overflow-wrap:anywhere}.ka-model-import-diff{display:flex;gap:12px;width:100%;justify-content:space-between;font-size:11px;overflow-wrap:anywhere;color:var(--ka-muted)}
.ka-model-import-research{display:flex;flex-direction:column;gap:3px;width:100%;margin-top:5px;white-space:normal;font-size:10px;color:var(--ka-muted)}.ka-model-import-research span{word-break:break-all}.ka-model-import-diff:has(.ka-model-import-research){flex-wrap:wrap}.ka-model-import-diff.is-conflict{color:var(--ka-danger)}.ka-model-import-diff span{min-width:0;overflow-wrap:anywhere}
.ka-model-import-footer{display:flex;justify-content:flex-end;gap:8px}
/* Action buttons share the wire-ID baseline instead of creating an empty row. */
.ka-cap-identity{align-items:flex-end}.ka-cap-actions{flex:0 1 auto;align-self:flex-end}
@media(max-width:800px){.ka-model-v4-meta-actions{align-items:flex-start;flex-wrap:wrap}.ka-model-v4-action-buttons{margin-left:auto}.ka-cap-actions{flex:1 1 100%;justify-content:flex-end}}
@media(max-width:580px){.ka-model-v4-action-buttons{justify-content:flex-start}.ka-cap-actions{justify-content:flex-start}}


/* 0.5.0 Quiet Line UI · SAO linework, Apple-like restraint, Crew-owned palette.
   One structural system across existing pages; never modify the host or data grids. */
.ka-root{
  --ka-quiet-hairline:color-mix(in srgb,var(--ka-border) 60%,transparent);
  --ka-quiet-focus:var(--ka-accent);
  --ka-quiet-selection:color-mix(in srgb,var(--ka-accent) 7%,var(--ka-surface));
  --ka-quiet-hover:color-mix(in srgb,var(--ka-accent) 3%,var(--ka-hover));
  --ka-quiet-radius:9px;
  font-size:14px;line-height:1.52;
  font-family:inherit;
}
/* Stable chrome: a single quiet boundary instead of nested card frames. */
.ka-root .ka-side{background:var(--bg);border-right:1px solid var(--ka-quiet-hairline)}

.ka-root :is(.ka-panel,.ka-card,.ka-side-config,.ka-model-v4-catalog,.ka-type-card){
  border-radius:var(--ka-quiet-radius);box-shadow:none;
}
.ka-root :is(.ka-panel,.ka-model-v4-catalog,.ka-side-config)::after{
  width:14px;height:1px;right:17px;top:-1px;
  background:var(--ka-sao-hairline);transform:none;
}
.ka-root .ka-brand::after{border-color:var(--ka-quiet-hairline)}
.ka-root :is(.ka-panel,.ka-card,.ka-side-config,.ka-model-v4-catalog){border-color:var(--ka-quiet-hairline)}


.ka-root .ka-page-head::after{width:64px;border-color:var(--ka-quiet-hairline)}
.ka-root .ka-page-copy p,.ka-root .ka-panel-head p{font-size:12px;line-height:1.55;letter-spacing:0}
.ka-root :is(.ka-panel-head h2,.ka-card-title){font-weight:650;letter-spacing:-.012em}
.ka-root :is(.ka-nav-title,.ka-provider-model-head,.ka-model-v4-column-head){letter-spacing:.015em}
/* SAO lives in the active edge and section rule, not every icon and card. */
.ka-root .ka-navbtn{border:1px solid transparent;border-radius:8px;font-size:13px;min-height:39px}
.ka-root .ka-navbtn .ka-ic{
  width:20px;height:20px;flex-basis:20px;border:0;border-radius:0;
  background:transparent;transition:color .14s ease;
}
.ka-root .ka-navbtn .ka-ic svg{width:17px;height:17px}
.ka-root .ka-navbtn:hover{background:var(--ka-quiet-hover);border-color:transparent}
.ka-root .ka-navbtn:hover .ka-ic{border-color:transparent}
.ka-root .ka-navbtn.on{
  background:var(--ka-quiet-selection);border-color:transparent;box-shadow:none;font-weight:650;
}
.ka-root .ka-navbtn.on:before{width:2px;height:19px;background:var(--ka-accent)}
.ka-root .ka-navbtn.on .ka-ic{background:transparent;border-color:transparent;color:var(--ka-accent)}
/* Read-only current-mode summary: no integration metrics or navigation actions. */
.ka-root .ka-side-config{background:var(--ka-surface);padding:12px 12px 13px}
/* retained: must stay before context/state overrides; cannot move to the merged rule */
.ka-root .ka-side-config-title{margin-bottom:8px}

/* retained: must stay before context/state overrides; cannot move to the merged rule */
.ka-root .ka-side-config-desc{font-size:11px}
.ka-root .ka-side-config-title .ka-chip{font-size:10px;font-weight:550}
/* Flat controls; focus and pressed state are the strongest visual markers. */
.ka-root :is(.ka-btn,.ka-select-trigger,.ka-input,.ka-textarea,.ka-side-config-link){
  border-radius:8px;box-shadow:none;
}
.ka-root :is(.ka-btn,.ka-select-trigger,.ka-side-config-link):hover:not(:disabled){
  box-shadow:none;background:var(--ka-quiet-hover);
}
.ka-root .ka-btn.primary:hover:not(:disabled){background:var(--ka-accent);color:var(--ka-accent-fg);box-shadow:none}
.ka-root .ka-select-option.selected{background:var(--ka-quiet-selection);box-shadow:inset 2px 0 0 var(--ka-accent)}
.ka-root .ka-select-option.focused{box-shadow:inset 2px 0 0 var(--ka-sao-trace)}
.ka-root .ka-select-option.selected.focused{box-shadow:inset 2px 0 0 var(--ka-accent)}
.ka-root :is(.ka-tab.on,.ka-seg button.on){box-shadow:inset 0 -2px 0 var(--ka-sao-trace)}
.ka-root :is(.ka-chip,.ka-badge){font-size:11px;font-weight:550;line-height:1.35}
.ka-root .ka-chip{padding:3px 7px}

.ka-root .ka-type-card:not(.on)::before{opacity:0}
.ka-root .ka-type-card.on::before{height:2px;width:19px;right:13px;background:var(--ka-accent)}
/* Model catalogue: retain 5 data columns and provider grouping; improve scan path. */
.ka-root .ka-model-toolbar{gap:9px}
.ka-root .ka-model-toolbar :is(.ka-input,.ka-select-trigger){
  min-height:40px;border-radius:8px;font-size:13px;
}
.ka-root .ka-model-v4-catalog{padding:5px 13px}
/* Keep the SAO line, but move each quoted supplier name to the start edge. */
.ka-root .ka-models-v4 .ka-model-provider-head{
  padding:12px 0 10px 0;margin:0 0 0 0;
}
.ka-root .ka-models-v4 .ka-model-provider-head::before{display:none}
.ka-root .ka-model-provider-nav{
  display:block;text-align:left;font-size:14px;font-weight:700;letter-spacing:-.012em;
}
.ka-root .ka-model-v4-column-head{font-size:11px;font-weight:600;min-height:39px}
.ka-root .ka-model-v4-row{min-height:51px;transition:background-color .14s ease}
.ka-root .ka-model-v4-row:hover{background:var(--ka-quiet-hover)}
.ka-root .ka-model-v4-row.ka-model-selected{background:var(--ka-quiet-selection);box-shadow:inset 2px 0 0 var(--ka-sao-trace)}
.ka-root .ka-model-v4-link{font-size:13px;font-weight:650;text-decoration:none}
.ka-root .ka-model-v4-link:hover{text-decoration:underline;text-decoration-thickness:1px;text-underline-offset:3px}
.ka-root .ka-model-v4-info{font-size:12px;gap:5px}
.ka-root :is(.ka-model-v4-tasks,.ka-model-v4-thinking-readonly,.ka-model-v4-limits){font-size:12px;line-height:1.5}
.ka-root .ka-model-v4-row .ka-rename-pencil:focus-visible,
.ka-root .ka-model-v4-row .ka-model-order:focus-within{opacity:1}
@media(hover:none){
  .ka-root .ka-model-v4-row .ka-rename-pencil,
  .ka-root .ka-model-v4-row .ka-model-order{opacity:.75}
}
/* Capability drawer: overview first, advanced fields progressive, no giant buttons. */
.ka-root .ka-cap-overlay{background:color-mix(in srgb,var(--ka-text) 24%,transparent)}
.ka-root .ka-cap-drawer{max-width:min(660px,100vw);background:var(--ka-surface);box-shadow:-9px 0 28px color-mix(in srgb,var(--ka-text) 11%,transparent)}
.ka-root .ka-cap-drawer-head{padding:20px 23px 17px;gap:13px;border-color:var(--ka-quiet-hairline)}
.ka-root .ka-cap-drawer-head::before{left:23px;width:32px;border-top:2px solid var(--ka-accent);transform:none}
.ka-root .ka-cap-drawer-headline h2{font-size:16px;font-weight:650;letter-spacing:-.012em}
.ka-root .ka-cap-drawer-headline{align-items:center}
.ka-root .ka-cap-close{flex:0 0 32px;width:32px;height:32px;border:1px solid var(--ka-quiet-hairline);border-radius:8px}
.ka-root .ka-cap-close:hover{background:var(--ka-quiet-hover)}
.ka-root .ka-cap-model-info .ka-model-card-name{font-size:17px;font-weight:650;letter-spacing:-.018em}
.ka-root .ka-cap-model-info .ka-model-card-id{font-size:11px;line-height:1.5;overflow-wrap:anywhere}
.ka-root .ka-cap-actions{gap:7px;align-items:center}
.ka-root .ka-cap-actions .ka-btn{font-size:12px;min-height:34px;font-weight:550}
.ka-root .ka-cap-actions .ka-btn.on{box-shadow:inset 0 -2px 0 var(--ka-accent);border-color:var(--ka-quiet-hairline)}
.ka-root .ka-cap-more-menu{border-color:var(--ka-quiet-hairline);box-shadow:0 10px 24px color-mix(in srgb,var(--ka-text) 10%,transparent)}
.ka-root .ka-cap-drawer-content{padding:17px 23px 25px;scrollbar-width:thin}
.ka-root .ka-cap-explanation{font-size:12px;line-height:1.55;margin:0 0 11px}
.ka-root .ka-cap-v4-overview{margin-top:0}
.ka-root .ka-cap-group-title{font-size:13px;font-weight:650;padding:0 0 9px;margin:0 0 7px;border-bottom:1px solid var(--ka-quiet-hairline);letter-spacing:-.01em}
.ka-root .ka-cap-v4-overview-grid{gap:0 17px;padding-bottom:5px}
.ka-root .ka-cap-v4-stat{grid-template-columns:minmax(82px,1fr) minmax(0,1.35fr);gap:10px;padding:9px 0;font-size:12px;border-color:var(--ka-quiet-hairline)}
.ka-root .ka-cap-v4-stat span{font-weight:450}
.ka-root .ka-cap-v4-stat strong{font-size:12px;font-weight:600;line-height:1.5;text-align:left}
.ka-root .ka-cap-v4-heading{margin-top:20px;margin-bottom:0}
.ka-root .ka-cap-v4-section{border-color:var(--ka-quiet-hairline)}
.ka-root .ka-cap-v4-section>summary{min-height:43px;padding:11px 4px 11px 0;font-size:13px;font-weight:600;line-height:1.5}
.ka-root .ka-cap-v4-section>summary:hover{background:var(--ka-quiet-hover)}
.ka-root .ka-cap-v4-section[open]>summary{color:var(--ka-text);box-shadow:inset 2px 0 0 var(--ka-sao-trace);padding-left:8px}
.ka-root .ka-cap-triangle{width:17px;height:17px;flex-basis:17px;color:var(--ka-muted)}
.ka-root .ka-cap-v4-section[open]>summary .ka-cap-triangle{color:var(--ka-accent)}
.ka-root .ka-cap-v4-section>.ka-cap-field{padding:12px 0;gap:7px 16px}
.ka-root .ka-cap-field-name{font-size:12px;font-weight:600;line-height:1.55}
/* Capability labels may be longer in translations; keep label and value in their own cells. */
.ka-root .ka-cap-field{grid-template-columns:minmax(0,1fr) minmax(0,1fr)}
.ka-root .ka-cap-field-meta,.ka-root .ka-cap-field-value{min-width:0}
.ka-root .ka-cap-field-name{min-width:0;overflow-wrap:anywhere;word-break:normal}
@media(max-width:650px){.ka-root .ka-cap-field{grid-template-columns:minmax(0,1fr)}}

.ka-root .ka-cap-field-value{font-size:12px}
.ka-root .ka-cap-source{font-size:11px;line-height:1.45;margin-top:4px}
.ka-root .ka-cap-choice{font-size:12px;line-height:1.5;gap:8px;align-items:flex-start;overflow-wrap:anywhere}
.ka-root .ka-cap-choice input{accent-color:var(--ka-accent)}
.ka-root .ka-cap-check-grid{gap:8px 12px}
.ka-root .ka-cap-detail:not(.ka-cap-v4-section)>summary{font-size:12px;min-height:34px}
.ka-root .ka-cap-options-detail{border-color:var(--ka-quiet-hairline);background:transparent}
.ka-root .ka-cap-hint,.ka-root .ka-cap-verify-note{font-size:11px;line-height:1.6}
/* Restrained focus state remains legible for keyboard and high contrast. */
.ka-root :is(button,input,textarea,select,summary,[role="button"]):focus-visible{
  outline:2px solid var(--ka-quiet-focus);outline-offset:2px;
}
/* The model search is the first row of an overflow-clipped page. An outward
   focus outline loses its top edge; keep only its single ring inside the field. */
.ka-root .ka-models-v4 .ka-model-toolbar > .ka-input:focus-visible{
  border-color:transparent;
  outline:2px solid var(--ka-quiet-focus);
  outline-offset:-2px;
}
@media(forced-colors:active){
  .ka-root .ka-models-v4 .ka-model-toolbar > .ka-input:focus-visible{
    border-color:CanvasText;outline-color:Highlight;
  }
}
@media(max-width:820px){
  .ka-root .ka-side{border-right:0;border-bottom:1px solid var(--ka-quiet-hairline)}
  .ka-root .ka-navbtn.on{box-shadow:inset 0 -2px 0 var(--ka-accent)}
  .ka-root .ka-model-toolbar{gap:8px}
}
@media(max-width:650px){
  .ka-root .ka-cap-drawer-head,.ka-root .ka-cap-drawer-content{padding-left:16px;padding-right:16px}
  .ka-root .ka-cap-v4-overview-grid{grid-template-columns:1fr}
  .ka-root .ka-cap-v4-stat{grid-template-columns:minmax(90px,.75fr) minmax(0,1.4fr)}
  .ka-root .ka-cap-actions{justify-content:flex-start}
  .ka-root .ka-model-v4-row{min-height:50px}
}
@media(forced-colors:active){
  .ka-root .ka-navbtn.on,.ka-root .ka-model-v4-row.ka-model-selected{outline:1px solid Highlight;outline-offset:-1px}
  .ka-root .ka-cap-v4-section[open]>summary{outline:1px solid Highlight;outline-offset:-1px;box-shadow:none}
  .ka-root .ka-cap-close{border:1px solid ButtonText}
}
@media(prefers-reduced-motion:reduce){
  .ka-root :is(.ka-model-v4-row,.ka-navbtn,.ka-btn,.ka-cap-triangle){transition:none}
}


/* Quiet model directory: Finder-like first layer, provider intelligence on demand.
   Keep existing row metadata and thinking controls behind per-model quick details. */

.ka-root .ka-models-quiet .ka-quiet-search-row{display:flex;align-items:center;gap:10px;min-height:42px;flex:0 0 auto}
.ka-root .ka-models-quiet .ka-quiet-searchbox{display:flex;align-items:center;gap:10px;min-width:0;flex:1 1 auto;height:42px;padding:0 12px;border:1px solid var(--ka-quiet-hairline);border-radius:9px;background:var(--ka-surface);color:var(--ka-muted);transition:border-color .12s ease}
.ka-root .ka-models-quiet .ka-quiet-searchbox:focus-within{border-color:var(--ka-quiet-focus)}
.ka-root .ka-models-quiet .ka-quiet-search{flex:1 1 auto;width:100%;min-width:0;height:100%;min-height:0;padding:0;border:0;outline:none;background:transparent;box-shadow:none;border-radius:0;color:var(--ka-text);font-size:13px}
/* The blue keyboard ring stays inside the search row's box, not outside the clipped page. */
.ka-root .ka-models-quiet .ka-quiet-search:focus-visible{outline:none!important;border-color:transparent!important;box-shadow:none!important}
.ka-root .ka-models-quiet .ka-quiet-searchbox:focus-within{box-shadow:inset 0 0 0 1px var(--ka-quiet-focus)}
.ka-root .ka-models-quiet .ka-quiet-filter-btn{display:flex;gap:7px;align-items:center;justify-content:center;height:42px;min-width:98px;border-radius:9px;font-size:12px}
.ka-root .ka-models-quiet .ka-quiet-filter-btn.on{border-color:var(--ka-accent)}
.ka-root .ka-models-quiet .ka-quiet-active-dot{width:5px;height:5px;border-radius:50%;background:var(--ka-accent)}
.ka-root .ka-models-quiet .ka-model-count{min-width:65px;justify-content:flex-end}
.ka-root .ka-models-quiet .ka-quiet-filter-panel{grid-template-columns:repeat(3,minmax(0,1fr));gap:9px;padding:12px;margin-top:9px;background:var(--ka-surface);border:1px solid var(--ka-quiet-hairline);border-radius:9px;position:relative;z-index:8}
.ka-root .ka-models-quiet .ka-quiet-filter-panel .ka-select-trigger{width:100%;min-height:36px}
.ka-root .ka-models-quiet .ka-model-v4-meta-actions{margin-top:14px;border:1px solid var(--ka-quiet-hairline);border-radius:11px 11px 0 0;background:var(--ka-surface);padding:9px 14px;min-height:54px;display:flex;justify-content:space-between;align-items:center}
.ka-root .ka-models-quiet .ka-quiet-list-title{font-size:13px;font-weight:650;color:var(--ka-text)}
.ka-root .ka-models-quiet .ka-model-v4-action-buttons{gap:6px}
.ka-root .ka-models-quiet .ka-quiet-refresh,.ka-root .ka-models-quiet .ka-quiet-actions{display:flex;align-items:center;justify-content:center;width:33px;min-width:33px;height:33px;padding:0;border-radius:7px}
.ka-root .ka-models-quiet .ka-model-export-menu{top:calc(100% + 5px);min-width:200px}

.ka-root .ka-models-quiet .ka-model-v4-catalog::after{display:none}


.ka-root .ka-models-quiet .ka-model-provider-head::before{display:none}
.ka-root .ka-models-quiet .ka-model-provider-nav{font-size:13px;font-weight:700;padding:3px 0}
.ka-root .ka-models-quiet .ka-model-provider-count{font-size:11px;color:var(--ka-muted)}
.ka-root .ka-models-quiet .ka-model-v4-table{width:100%;min-width:0}
.ka-root .ka-models-quiet .ka-model-v4-column-head{display:none}
/* retained: must stay before context/state overrides; cannot move to the merged rule */
.ka-root .ka-models-quiet .ka-model-v4-row{grid-template-columns:minmax(0,1fr);gap:0}
.ka-root .ka-models-quiet .ka-model-v4-row:hover{background:var(--ka-quiet-hover)}
.ka-root .ka-models-quiet .ka-model-v4-row.ka-model-selected{background:var(--ka-quiet-selection);box-shadow:inset 2px 0 0 var(--ka-sao-trace)}


.ka-root .ka-models-quiet:not(.ka-models-selecting) .ka-model-select{display:none}
.ka-root .ka-models-quiet .ka-model-name-wrap{min-width:0;flex:1 1 auto}

.ka-root .ka-models-quiet .ka-model-origin-name{max-width:160px;font-size:10px}
.ka-root .ka-models-quiet .ka-model-quick-toggle,.ka-root .ka-models-quiet .ka-model-quick-open{flex:0 0 31px;width:31px;height:31px;display:flex;justify-content:center;align-items:center;border:0;border-radius:7px;background:transparent;color:var(--ka-muted);cursor:pointer}
.ka-root .ka-models-quiet .ka-model-quick-toggle{opacity:.45}
.ka-root .ka-models-quiet .ka-model-quick-toggle:hover,.ka-root .ka-models-quiet .ka-model-quick-toggle[aria-expanded="true"],.ka-root .ka-models-quiet .ka-model-quick-open:hover{opacity:1;background:var(--ka-quiet-hover);color:var(--ka-text)}
.ka-root .ka-models-quiet .ka-model-v4-row:not(.ka-model-expanded)>:not(.ka-model-v4-name){display:none}
.ka-root .ka-models-quiet .ka-model-v4-row.ka-model-expanded>:not(.ka-model-v4-name){display:grid;grid-template-columns:minmax(125px,.26fr) minmax(0,1fr);align-items:start;gap:10px;border-top:1px solid var(--ka-quiet-hairline);padding:10px 12px;font-size:12px;line-height:1.5;min-width:0}
.ka-root .ka-models-quiet .ka-model-v4-row.ka-model-expanded>:not(.ka-model-v4-name)::before{content:attr(data-label);color:var(--ka-muted);font-size:11px;font-weight:550}
.ka-root .ka-models-quiet .ka-model-v4-row.ka-model-expanded>.ka-model-v4-thinking .ka-select-wrap{max-width:150px}
.ka-root .ka-models-quiet .ka-model-v4-row.ka-model-expanded>.ka-model-v4-info{display:grid;align-items:start;justify-content:start}
@media(max-width:820px){.ka-root .ka-models-quiet .ka-quiet-filter-panel{grid-template-columns:1fr}.ka-root .ka-models-quiet .ka-quiet-search-row{flex-wrap:wrap}.ka-root .ka-models-quiet .ka-model-count{min-width:60px}}
@media(max-width:460px){.ka-root .ka-models-quiet .ka-model-v4-row.ka-model-expanded>:not(.ka-model-v4-name){grid-template-columns:1fr;gap:5px}.ka-root .ka-models-quiet .ka-model-count{display:none}}
@media(forced-colors:active){.ka-root .ka-models-quiet .ka-quiet-searchbox:focus-within{outline:2px solid Highlight;outline-offset:-2px}}


/* 0.5.0 Quiet Line r7 — two-pane model management; no backend contract changes. */


.ka-root .ka-models-quiet .ka-model-v4-meta-actions{margin-top:0}


.ka-root .ka-models-quiet .ka-model-v4-table{width:100%;min-width:0}
.ka-root .ka-models-quiet .ka-model-compact-labels,
.ka-root .ka-models-quiet .ka-model-v4-row{
  display:grid;grid-template-columns:minmax(0,1.25fr) minmax(88px,.75fr) minmax(125px,.8fr);
  column-gap:9px;align-items:center;
}
.ka-root .ka-models-quiet .ka-model-compact-labels{
  padding:6px 8px 7px;border-bottom:1px solid var(--ka-quiet-hairline);
  color:var(--ka-muted);font-size:10px;font-weight:550;
}


.ka-root .ka-models-quiet .ka-model-v4-row.ka-model-dragging{
  cursor:grabbing;opacity:.63;touch-action:none;
}

.ka-root .ka-models-quiet .ka-model-select{display:block;opacity:1;flex:0 0 15px;width:15px;height:15px;margin:0 2px 0 0}
.ka-root .ka-models-quiet:not(.ka-models-selecting) .ka-model-select{display:block}

.ka-root .ka-models-quiet .ka-model-origin-name{display:block;max-width:165px}

.ka-root .ka-models-quiet .ka-model-v4-row:not(.ka-model-expanded)>.ka-model-v4-limits{display:block}
.ka-root .ka-models-quiet .ka-model-v4-row:not(.ka-model-expanded)>.ka-model-v4-thinking.ka-model-thinking-segment{
  display:flex;
}
.ka-root .ka-models-quiet .ka-model-v4-thinking.ka-model-thinking-segment{
  display:flex;align-items:center;justify-content:space-between;min-width:0;
  padding:2px;border:1px solid var(--ka-quiet-hairline);border-radius:8px;
  background:var(--ka-hover);overflow:hidden;
}

.ka-root .ka-models-quiet .ka-thinking-choice.on{
  color:var(--ka-text);background:var(--ka-surface);
  box-shadow:0 1px 3px color-mix(in srgb,var(--ka-text) 9%,transparent);font-weight:650;
}
.ka-root .ka-models-quiet .ka-thinking-choice:not(:disabled):hover{background:var(--ka-surface);color:var(--ka-text)}
.ka-root .ka-models-quiet .ka-thinking-choice:disabled,.ka-root .ka-models-quiet .ka-thinking-choice.is-unavailable{cursor:not-allowed;color:var(--ka-muted);opacity:.40;background:repeating-linear-gradient(135deg,transparent,transparent 4px,var(--ka-border-soft) 4px,var(--ka-border-soft) 5px)}
.ka-root .ka-models-quiet .ka-thinking-choice.on:disabled{opacity:.85;outline:1px dashed var(--ka-border)}
/* Disable state must be discernible without hovering. Editable choices use
   Crew's theme accent, while fixed/unknown models remain neutral and marked. */
.ka-root .ka-models-quiet .ka-model-thinking-segment.is-editable{border-color:color-mix(in srgb,var(--ka-accent) 37%,var(--ka-border));background:var(--ka-surface-2)}
.ka-root .ka-models-quiet .ka-model-thinking-segment.is-editable .ka-thinking-choice:not(:disabled){color:var(--ka-text)}
.ka-root .ka-models-quiet .ka-model-thinking-segment.is-editable .ka-thinking-choice.on{color:var(--ka-accent);outline:1px solid var(--ka-accent);outline-offset:-1px}
.ka-root .ka-models-quiet .ka-model-thinking-segment.is-readonly{border-style:dashed;border-color:var(--ka-border-soft);background:var(--ka-hover)}
.ka-root .ka-models-quiet .ka-model-thinking-segment.is-readonly .ka-thinking-choice:disabled:not(.on){opacity:.32;color:var(--ka-muted);background:transparent}
.ka-root .ka-models-quiet .ka-model-thinking-segment.is-readonly .ka-thinking-choice.on{background:var(--ka-surface-2);box-shadow:none;color:var(--ka-muted);outline:1px dashed var(--ka-border)}
.ka-root .ka-models-quiet .ka-model-thinking-segment.is-saving{border-style:dotted}
.ka-root .ka-models-quiet .ka-thinking-choice:focus-visible{outline:2px solid var(--ka-accent);outline-offset:-2px}

.ka-root .ka-models-quiet .ka-model-detail-column{
  min-width:0;min-height:0;display:flex;flex-direction:column;
  overflow:hidden;border:1px solid var(--ka-quiet-hairline);
  border-radius:11px;background:var(--ka-surface);
}
.ka-root .ka-models-quiet .ka-cap-drawer.ka-cap-inline{
  position:relative;display:flex;flex-direction:column;
  width:100%;max-width:none;height:100%;min-height:0;
  box-shadow:none;border:0;background:transparent;
}

.ka-root .ka-models-quiet .ka-cap-inline .ka-cap-drawer-head::before{display:none}
.ka-root .ka-models-quiet .ka-cap-inline .ka-cap-drawer-headline h2{
  min-width:0;font-size:14px;line-height:1.45;font-weight:700;overflow-wrap:anywhere;
}
.ka-root .ka-models-quiet .ka-cap-inline .ka-cap-identity{min-width:0}
.ka-root .ka-models-quiet .ka-cap-inline .ka-cap-actions{width:100%;justify-content:flex-start;gap:6px;flex-wrap:wrap}
.ka-root .ka-models-quiet .ka-cap-inline .ka-cap-actions .ka-btn{min-height:30px;padding:5px 8px;font-size:11px}




.ka-root .ka-models-quiet .ka-model-detail-empty{
  display:flex;align-items:center;justify-content:center;flex:1;
  color:var(--ka-muted);padding:24px;text-align:center;font-size:12px;
}
@media(max-width:1160px){
  .ka-root .ka-models-quiet .ka-model-workspace{grid-template-columns:minmax(0,1fr) minmax(305px,36%)}
  .ka-root .ka-models-quiet .ka-model-compact-labels,
  .ka-root .ka-models-quiet .ka-model-v4-row{
    grid-template-columns:minmax(0,1.15fr) minmax(75px,.7fr) minmax(115px,.85fr);gap:5px;
  }
}
@media(max-width:980px){
  .ka-root .ka-models-quiet .ka-model-workspace{grid-template-columns:minmax(0,1fr);gap:12px;overflow:auto}
  .ka-root .ka-models-quiet .ka-model-directory{min-height:340px}
  .ka-root .ka-models-quiet .ka-model-detail-column{min-height:390px;max-height:75vh}
  .ka-root .ka-models-quiet .ka-model-v4-catalog{max-height:480px}
}
@media(max-width:520px){
  .ka-root .ka-models-quiet .ka-model-compact-labels,
  .ka-root .ka-models-quiet .ka-model-v4-row{grid-template-columns:minmax(0,1.1fr) minmax(0,.9fr);gap:7px}
  .ka-root .ka-models-quiet .ka-model-compact-labels>span:nth-child(2),
  .ka-root .ka-models-quiet .ka-model-v4-limits{display:none}
}
/* Provider groups are separate, lightweight cards; the right-side capability
   editor is its own card. Keep one scroll surface for the directory. */
.ka-root .ka-models-quiet .ka-model-v4-meta-actions{
  border-radius:11px;margin-bottom:10px;
}




.ka-root .ka-models-quiet .ka-model-compact-labels{
  padding:8px 5px 7px;
}

.ka-root .ka-models-quiet .ka-model-provider-head::before{display:none}
@media(forced-colors:active){
  .ka-root .ka-models-quiet .ka-model-v4-row.ka-model-active{outline:1px solid Highlight;outline-offset:-1px}
  .ka-root .ka-models-quiet .ka-thinking-choice.on{outline:1px solid Highlight}
  .ka-root .ka-models-quiet .ka-model-provider-group{border-color:CanvasText}
}


/* Keep model column headings aligned with the directory rows. */

/* retained: must stay before context/state overrides; cannot move to the merged rule */
.ka-root .ka-models-quiet .ka-model-provider-head{grid-template-columns:minmax(0,1.25fr) minmax(88px,.75fr) minmax(125px,.8fr);column-gap:9px}

.ka-root .ka-models-quiet .ka-model-provider-title .ka-model-provider-nav{
  min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;
}
.ka-root .ka-models-quiet .ka-model-provider-count{margin:0;flex:0 0 auto;font-size:10px}
.ka-root .ka-models-quiet .ka-model-provider-colhead{color:var(--ka-muted);font-size:10px;font-weight:600;line-height:1.35}
@media(max-width:1160px){
  .ka-root .ka-models-quiet .ka-model-provider-head{
    grid-template-columns:minmax(0,1.15fr) minmax(75px,.7fr) minmax(115px,.85fr);
    column-gap:5px;
  }
}
@media(max-width:520px){
  .ka-root .ka-models-quiet .ka-model-provider-head{grid-template-columns:minmax(0,1.1fr) minmax(0,.9fr);column-gap:7px}
  .ka-root .ka-models-quiet .ka-model-provider-colhead:nth-child(2){display:none}
  .ka-root .ka-models-quiet .ka-model-provider-count{display:none}
}
/* Quiet Line r9: visible disclosure state, no embedded-panel close X, and
   no decorative active-model rail. Keep model-row selection tint. */
.ka-root .ka-models-quiet .ka-quiet-export{display:inline-flex;align-items:center;justify-content:center;gap:5px}
/* Shrinkable grid item in .ka-model-actions; button layout comes from .ka-quiet-export. */
.ka-root .ka-models-quiet .ka-quiet-export-wrap{min-width:0}
.ka-root .ka-models-quiet .ka-quiet-export-chevron{
  display:inline-block;line-height:1;transform:rotate(0deg);
  transform-origin:center;transition:transform .16s ease;
}
.ka-root .ka-models-quiet .ka-quiet-export[aria-expanded="true"] .ka-quiet-export-chevron{transform:rotate(180deg)}
.ka-root .ka-models-quiet .ka-model-v4-row.ka-model-selected,
.ka-root .ka-models-quiet .ka-model-v4-row.ka-model-active{box-shadow:none}
/* Move only the supplier identity left; keep the shared grid tracks aligned. */

.ka-root .ka-models-quiet .ka-model-provider-colhead:last-child{padding-left:0;text-align:center;justify-self:stretch}
@media(prefers-reduced-motion:reduce){
  .ka-root .ka-models-quiet .ka-quiet-export-chevron{transition:none}
}


/* Quiet Line r10: unified SAO fine-line framing, using KiroCrew theme tokens.
   A restrained precision edge, not a glow or nested decorative frame. */
.ka-root{
  --ka-sao-frame:color-mix(in srgb,var(--ka-border) 88%,var(--ka-accent));
  --ka-sao-frame-rule:color-mix(in srgb,var(--ka-border) 72%,transparent);
  --ka-sao-frame-radius:10px;
}
/* Outer surfaces across Overview, Providers, Models, Modes, Accounts, Tasks,
   Records, Settings and dialogs. Semantic warning rails remain unchanged. */
.ka-root :is(
  .ka-panel,.ka-card,.ka-side-config,.ka-model-v4-catalog,.ka-model-card,
  .ka-type-card,.ka-metrics,.ka-record-usage,.ka-record-group-row,
  .ka-account-balance,.ka-account-balance-cell,.ka-account-quota-model,
  .ka-account-quota-window,.ka-task-console-hero,.ka-task-console-empty,
  .ka-modal,.ka-model-import-dialog,.ka-quiet-filter-panel,.ka-select-menu,
  .ka-record-workspace,.ka-record-stats-card,.ka-cap-drawer,.ka-record-drawer
){
  border:1px solid var(--ka-sao-frame);
  border-radius:var(--ka-sao-frame-radius);
  box-shadow:none;
}
.ka-root .ka-models-quiet :is(.ka-model-provider-group,.ka-model-detail-column){
  border:1px solid var(--ka-sao-frame);
  border-radius:var(--ka-sao-frame-radius);
  box-shadow:none;
}
.ka-root :is(.ka-panel,.ka-model-v4-catalog,.ka-side-config)::after{display:none}
.ka-root .ka-models-quiet .ka-model-provider-head,
.ka-root .ka-modal-head,.ka-root .ka-modal-foot,
.ka-root .ka-cap-inline .ka-cap-drawer-head{
  border-bottom-color:var(--ka-sao-frame-rule);
}


.ka-root :is(.ka-type-card.on,.ka-record-card.clickable:hover){
  border-color:var(--ka-sao-trace);
}
/* Move labels AND their values together a few pixels; all provider cards share grid. */
.ka-root .ka-models-quiet .ka-model-provider-colhead:nth-child(2),
.ka-root .ka-models-quiet .ka-model-v4-limits{transform:translateX(-4px)}
.ka-root .ka-models-quiet .ka-model-provider-colhead:last-child,
.ka-root .ka-models-quiet .ka-model-v4-thinking.ka-model-thinking-segment{transform:translateX(4px)}
@media(max-width:520px){
  .ka-root .ka-models-quiet .ka-model-v4-thinking.ka-model-thinking-segment{transform:none}
  .ka-root .ka-models-quiet .ka-model-provider-colhead:last-child{transform:none}
}
@media(forced-colors:active){
  .ka-root :is(.ka-panel,.ka-card,.ka-side-config,.ka-model-provider-group,.ka-model-detail-column,.ka-modal){border-color:CanvasText}
}

/* Host-native ZIP picker: the real input stays visible and clickable. */
.ka-plugin-management{container-type:inline-size}
.ka-plugin-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin-top:12px;align-items:stretch}
.ka-plugin-card{min-width:0;overflow-wrap:anywhere;display:flex;flex-direction:column;gap:10px;margin:0}
.ka-plugin-grid{grid-auto-rows:1fr}
.ka-plugin-card .ka-setting-row{margin-top:auto;padding:0;border:0}
.ka-plugin-card .ka-row{flex-wrap:wrap}
.ka-plugin-reserved{border-style:dashed}
.ka-plugin-reserved-copy{margin-top:auto;padding-bottom:4px}
.ka-settings .ka-plugin-card .ka-setting-row{grid-template-columns:minmax(0,1fr);gap:10px}
.ka-plugin-card .ka-between{gap:8px;justify-content:flex-start}
.ka-plugin-card>.ka-between{justify-content:space-between}
@container (max-width:380px){.ka-plugin-grid{grid-template-columns:minmax(0,1fr);grid-auto-rows:auto}}
.ka-plugin-zip-field{display:flex;flex-direction:column;gap:7px;padding:9px;border:1px dashed var(--ka-border);border-radius:8px;min-width:0}
.ka-plugin-zip-label{font-size:11px;font-weight:650;color:var(--ka-text)}
.ka-plugin-zip-native{display:block;position:relative;opacity:1;visibility:visible;pointer-events:auto;width:100%;min-width:0;
  color:var(--ka-text);background:var(--ka-input);border:1px solid var(--ka-border);border-radius:6px;
  padding:6px;font:inherit;font-size:11px;cursor:pointer}
.ka-plugin-zip-native::file-selector-button{background:var(--ka-surface);color:var(--ka-text);border:1px solid var(--ka-border);border-radius:5px;padding:5px 8px;cursor:pointer}
.ka-plugin-zip-native:focus-visible{outline:2px solid var(--ka-accent);outline-offset:2px}
.ka-plugin-zip-selection{display:flex;align-items:center;gap:9px;justify-content:space-between;font-size:11px;overflow-wrap:anywhere;min-width:0}
.ka-plugin-zip-selection span{min-width:0}.ka-plugin-zip-hint{font-size:10px}

/* Quiet Line r19: drag affordance and a real moving row, not opacity-only DnD.
   All motion stays in the provider card and uses Crew theme variables. */
.ka-root .ka-models-quiet .ka-model-v4-table{position:relative}

.ka-root .ka-models-quiet .ka-model-drag-grip{
  display:inline-flex;align-items:center;justify-content:center;flex:0 0 10px;
  width:10px;color:var(--ka-muted);opacity:.48;pointer-events:none;
  transition:opacity .12s ease;
}
.ka-root .ka-models-quiet .ka-model-v4-row:hover .ka-model-drag-grip,
.ka-root .ka-models-quiet .ka-model-v4-row.ka-model-holding .ka-model-drag-grip,
.ka-root .ka-models-quiet .ka-model-v4-row.ka-model-dragging .ka-model-drag-grip{opacity:1;color:var(--ka-accent)}
.ka-root .ka-models-quiet .ka-model-v4-row.ka-model-holding{
  background:var(--ka-hover);cursor:grab;
}
.ka-root .ka-models-quiet .ka-model-v4-row.ka-model-drag-shift{
  transform:translate3d(0,calc(var(--ka-drag-row-height,53px) * var(--ka-drag-shift,0)),0);
  transition:transform .13s ease,background-color .12s ease;
}
.ka-root .ka-models-quiet .ka-model-v4-row.ka-model-dragging{
  z-index:8;opacity:.96;cursor:grabbing;touch-action:none;
  transform:translate3d(var(--ka-drag-x,0px),var(--ka-drag-y,0px),0);
  background:var(--ka-surface);border:1px solid var(--ka-accent);border-radius:8px;
  box-shadow:0 9px 20px color-mix(in srgb,var(--ka-text) 17%,transparent);
  transition:none;user-select:none;
}
.ka-root .ka-models-quiet .ka-model-v4-row.ka-model-drop-before::before,
.ka-root .ka-models-quiet .ka-model-v4-row.ka-model-drop-after::before{
  content:'';position:absolute;z-index:5;left:0;right:0;height:3px;
  background:var(--ka-accent);border-radius:2px;pointer-events:none;
}
.ka-root .ka-models-quiet .ka-model-v4-row.ka-model-drop-before::before{top:-2px}
.ka-root .ka-models-quiet .ka-model-v4-row.ka-model-drop-after::before{bottom:-2px}
@media(prefers-reduced-motion:reduce){
  .ka-root .ka-models-quiet .ka-model-v4-row.ka-model-drag-shift{transition:none}
  .ka-root .ka-models-quiet .ka-model-drag-grip{transition:none}
}
@media(forced-colors:active){
  .ka-root .ka-models-quiet .ka-model-v4-row.ka-model-dragging{outline:2px solid Highlight;border-color:Highlight}
  .ka-root .ka-models-quiet :is(.ka-model-drop-before,.ka-model-drop-after)::before{background:Highlight}
}

/* Dashboard views inherit the Crew palette and adapt to the embedded pane. */









@container (max-width:460px){



}


.ka-root .ka-models-quiet .ka-model-topbar .ka-quiet-searchbox{grid-area:search;min-width:0;height:44px}
.ka-quiet-searchbox svg{flex:0 0 17px}
.ka-model-actions{grid-area:controls;min-width:0}
.ka-root .ka-models-quiet .ka-model-actions :is(.ka-btn,.ka-select-trigger){width:100%;min-width:0;height:44px;min-height:44px;border-radius:9px;font-size:12px;font-weight:550;line-height:1.35}

.ka-root .ka-models-quiet .ka-model-actions .ka-select-arrow{position:static;transform:none;justify-self:end}
.ka-model-actions .ka-select-arrow svg{transform:rotate(90deg)}
.ka-model-actions .ka-select-trigger[aria-expanded="true"] .ka-select-arrow svg{transform:rotate(270deg)}

.ka-task-dashboard{container-type:inline-size;container-name:task-dashboard}
.ka-task-dashboard .ka-task-console-scroll{gap:14px;max-height:none;min-height:0;overflow:hidden;padding-bottom:0}
.ka-task-dashboard .ka-task-console-hero{flex:none}
.ka-task-backend,.ka-task-backend-actions{display:flex;align-items:center;gap:11px;flex-wrap:wrap}
.ka-task-backend-icon,.ka-execution-icon{
  width:34px;height:34px;display:grid;place-items:center;border-radius:9px;
  background:color-mix(in srgb,var(--ka-accent) 10%,var(--ka-surface));
  border:1px solid var(--ka-border-soft);color:var(--ka-accent);flex:none;
}
.ka-task-backend-icon svg,.ka-execution-icon svg{width:17px;height:17px}
.ka-task-backend .ka-muted{font-size:11px;line-height:1.4}
.ka-task-backend-actions{justify-content:flex-end}
 .ka-task-dashboard-grid{
  display:grid;flex:1 1 auto;min-height:220px;grid-template-columns:minmax(0,1fr) minmax(0,1fr);
  grid-template-areas:"schedules models";
  grid-template-rows:minmax(0,1fr);gap:14px;align-items:stretch;
}
.ka-task-schedules{grid-area:schedules;min-height:0;overflow:hidden}
.ka-task-models{grid-area:models;min-width:0;min-height:0;overflow:hidden}
.ka-task-scope{flex:none;min-width:0}
.ka-task-scope>.ka-panel-head{align-items:baseline}
.ka-task-scope>.ka-panel-head p{font-size:11px;color:var(--ka-muted)}
.ka-task-scope-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));grid-auto-rows:1fr;gap:14px}
.ka-task-scope-card{padding:12px 14px;display:flex;flex-direction:column;gap:6px;min-width:0;min-height:66px}
.ka-task-scope-card-head{display:flex;align-items:flex-start;justify-content:space-between;gap:8px}
.ka-task-scope-name{font-size:13px;font-weight:650;overflow-wrap:anywhere;min-width:0}
.ka-task-scope-card .ka-chip{flex:none;white-space:nowrap}
.ka-task-scope-card .ka-task-console-helper{margin-top:0}
.ka-select-up .ka-select-menu{top:auto;bottom:calc(100% + 4px);box-shadow:0 -3px 12px color-mix(in srgb,var(--ka-border) 35%,transparent)}
.ka-select-up .ka-select-arrow svg{transform:rotate(0)}
.ka-select-up .ka-select-trigger[aria-expanded="true"] .ka-select-arrow svg{transform:rotate(-90deg)}
.ka-task-dashboard .ka-task-schedules.fill>.ka-panel-body{
  min-height:0;overflow-y:auto;overflow-x:hidden;scrollbar-width:thin;scrollbar-gutter:auto;overscroll-behavior-y:contain;
}
.ka-task-dashboard .ka-panel-head{margin-bottom:12px}
.ka-task-dashboard .ka-task-console-job{background:var(--ka-surface-2);border-color:var(--ka-border-soft)}
.ka-task-dashboard .ka-task-console-job .ka-task-card-head{flex-wrap:wrap;gap:9px}
.ka-task-dashboard .ka-task-console-job .ka-task-console-model-row{
  grid-template-columns:minmax(0,1fr) minmax(0,1.35fr);gap:8px;
}
.ka-task-dashboard .ka-task-console-job .ka-task-console-model-row .ka-chip{justify-self:start}
.ka-task-background-fields{display:grid;gap:8px;min-width:0}
.ka-task-dashboard .ka-select-trigger>span:first-child{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ka-task-dashboard .ka-task-error{margin:0 0 8px}
.ka-task-dashboard .ka-task-console-empty{background:var(--ka-surface-2);line-height:1.55}
.ka-task-activity-list,.ka-execution-list,.ka-execution-timeline,.ka-execution-steps{list-style:none;margin:0;padding:0}
.ka-video-records{margin-top:12px}
.ka-video-records>div>.ka-btn{margin:8px 0}
.ka-task-activity-row{
  display:grid;grid-template-columns:minmax(0,1fr) auto;gap:9px 18px;
  padding:13px 2px;border-top:1px solid var(--ka-border-soft);
}
.ka-task-activity-row:first-child{border-top:0;padding-top:0}
.ka-task-activity-main{display:flex;flex-direction:column;align-items:flex-start;gap:3px;overflow-wrap:anywhere}
.ka-task-activity-main small,.ka-task-activity-main>span,.ka-task-activity-end time{font-size:11px;color:var(--ka-muted)}
.ka-task-activity-main .ka-task-console-details{margin:3px 0 0;padding:0;border:0;width:100%}
.ka-task-activity-main .ka-task-console-details p{margin:7px 0 0;font-size:12px;line-height:1.55}
.ka-task-activity-end{display:flex;flex-direction:column;align-items:flex-end;gap:6px;text-align:end;max-width:210px}
.ka-task-activity-end .ka-chip{white-space:normal}
@container task-dashboard (max-width:680px){
  .ka-task-dashboard .ka-task-console-scroll{overflow-y:auto}
  .ka-task-dashboard-grid{
    flex:0 0 auto;grid-template-columns:minmax(0,1fr);grid-template-rows:auto;
    grid-template-areas:"schedules" "models";
  }
  .ka-task-dashboard .ka-task-schedules.fill{height:auto;max-height:55vh}
  .ka-task-scope-grid{grid-template-columns:minmax(0,1fr);grid-auto-rows:auto}
}
@media(max-height:680px){
  .ka-task-dashboard .ka-task-console-scroll{overflow-y:auto}
  .ka-task-dashboard-grid{flex:1 0 500px}
}
@container task-dashboard (max-width:435px){
  .ka-task-dashboard .ka-task-console-job .ka-task-console-model-row,.ka-task-console-setting{grid-template-columns:minmax(0,1fr)}
}
.ka-execution-panel{container:execution-panel / inline-size}
.ka-execution-filters{display:flex;align-items:center;gap:6px;margin-bottom:12px;flex-wrap:wrap}
.ka-execution-filter{
  padding:6px 11px;border:1px solid var(--ka-border-soft);border-radius:7px;
  color:var(--ka-muted);background:var(--ka-surface);font-size:12px;cursor:pointer;
}
.ka-execution-filter:hover{background:var(--ka-hover)}
.ka-execution-filter[aria-pressed="true"]{
  border-color:color-mix(in srgb,var(--ka-accent) 34%,var(--ka-border));
  background:color-mix(in srgb,var(--ka-accent) 9%,var(--ka-surface));color:var(--ka-text);font-weight:650;
}
.ka-execution-list{display:grid;gap:7px}
.ka-execution-item{
  width:100%;min-width:0;display:grid;grid-template-columns:34px minmax(0,1fr) auto auto auto;
  align-items:center;gap:10px 14px;padding:10px 12px;border-radius:9px;border:1px solid var(--ka-border-soft);
  background:var(--ka-surface);color:var(--ka-text);font-size:13px;text-align:start;cursor:pointer;
}
.ka-execution-item:hover{background:var(--ka-hover);border-color:var(--ka-border)}
.ka-execution-item-main{min-width:0;overflow-wrap:anywhere}
.ka-execution-item-main .ka-muted,.ka-execution-item-time small{display:block;font-size:11px;color:var(--ka-muted);margin-top:3px}
.ka-execution-item-time{font-size:12px;line-height:1.45;font-variant-numeric:tabular-nums}
.ka-execution-action{grid-column:5;display:inline-flex;align-items:center;gap:7px;color:var(--ka-accent);font-size:12px;white-space:nowrap}
.ka-execution-action i{display:inline-block;width:6px;height:6px;border:solid currentColor;border-width:1.5px 1.5px 0 0;transform:rotate(45deg)}
.ka-execution-summary{
  display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;
  background:var(--ka-surface-2);border:1px solid var(--ka-border-soft);padding:12px 14px;border-radius:9px;
}
.ka-execution-summary small{display:block;color:var(--ka-muted);font-size:12px;margin-top:3px}
.ka-execution-drawer .ka-record-drawer-head .ka-muted{margin-top:4px;overflow-wrap:anywhere;font-size:12px}
.ka-execution-drawer-content{min-width:0}
.ka-execution-timeline{margin:0 0 10px 5px;padding-left:15px;border-left:1px solid var(--ka-border)}
.ka-execution-stage{
  position:relative;padding:11px 12px;margin:0 0 8px;border:1px solid var(--ka-border-soft);
  border-radius:8px;background:var(--ka-surface);
}
.ka-execution-stage::before{
  content:"";position:absolute;top:16px;left:-21px;width:9px;height:9px;border-radius:50%;
  border:2px solid var(--ka-surface);background:var(--ka-accent);
}
.ka-execution-stage.recovery::before{background:var(--ka-warn)}
.ka-execution-stage-head,.ka-execution-step{display:flex;justify-content:space-between;align-items:baseline;gap:8px}
.ka-execution-stage-head{font-size:14px}
.ka-execution-stage-head time,.ka-execution-step time{font-size:11px;color:var(--ka-muted);white-space:nowrap;font-variant-numeric:tabular-nums}
.ka-execution-step{font-size:12px;line-height:1.5;padding-top:6px}
.ka-execution-step>span{min-width:0;overflow-wrap:anywhere}
.ka-execution-step strong{font-weight:600}
.ka-execution-step small{display:block;color:var(--ka-muted);font-size:11px;margin-top:2px}
.ka-execution-more{margin-top:7px;color:var(--ka-muted);font-size:11px}
.ka-execution-more summary{cursor:pointer}
.ka-execution-more[open] ul{margin-top:4px;border-top:1px solid var(--ka-border-soft)}
@container execution-panel (max-width:560px){
  .ka-execution-item{grid-template-columns:30px minmax(0,1fr) auto;gap:5px 10px}
  .ka-execution-icon{width:30px;height:30px;grid-row:1/3}
  .ka-execution-item-time{grid-column:2;grid-row:2}
  .ka-execution-item-time small{display:inline;margin:0 0 0 7px}
  .ka-execution-action{grid-column:3;grid-row:2}
  .ka-execution-item .ka-chip{grid-column:3;grid-row:1;justify-self:end;white-space:normal}
}

/* Compact navigation pictograms: retain the white circular icon base
   from Crew, but use the original sidebar's modest icon-to-text scale.
   This override deliberately follows Quiet Line's flat icon reset. */
.ka-root{
  --ka-nav-icon-base:#fff;
  --ka-nav-icon-border:color-mix(in srgb,var(--ka-border) 16%,transparent);
  --ka-nav-icon-shadow:0 1px 2px rgba(28,47,74,.045);
}
.ka-root[data-ka-scheme="dark"]{
  --ka-nav-icon-base:color-mix(in srgb,var(--ka-surface) 94%,white 6%);
  --ka-nav-icon-border:color-mix(in srgb,var(--ka-text) 32%,transparent);
  --ka-nav-icon-shadow:none;
}
.ka-root .ka-side-navwrap .ka-nav{gap:3px}
.ka-root .ka-side-navwrap .ka-navbtn{
  gap:9px;min-height:42px;padding:6px 10px;
  border-radius:10px;font-size:13px;line-height:1.35;
}
/* retained: must stay before context/state overrides; cannot move to the merged rule */
.ka-root .ka-side-navwrap .ka-navbtn .ka-ic{
  width:24px;height:24px;flex:0 0 24px;
  border:1px solid var(--ka-nav-icon-border);border-radius:50%;
  background:var(--ka-nav-icon-base);box-shadow:var(--ka-nav-icon-shadow);
  color:var(--ka-muted);
}
.ka-root .ka-side-navwrap .ka-navbtn .ka-ic svg{
  width:15px;height:15px;flex:0 0 15px;
}




.ka-root[data-ka-scheme="dark"] .ka-side-navwrap .ka-navbtn .ka-ic{
  color:color-mix(in srgb,var(--ka-text) 90%,var(--ka-nav-icon-base));
}
.ka-root[data-ka-scheme="dark"] .ka-side-navwrap .ka-navbtn:hover .ka-ic{
  color:var(--ka-text);
}
.ka-root[data-ka-scheme="dark"] .ka-side-navwrap .ka-navbtn.on .ka-ic{
  color:color-mix(in srgb,var(--ka-accent) 72%,var(--ka-text));
  border-color:color-mix(in srgb,var(--ka-accent) 50%,var(--ka-nav-icon-border));
}

.ka-root:not([data-ka-scheme="dark"]) .ka-side-navwrap .ka-navbtn{
  color:color-mix(in srgb,var(--ka-text) 86%,var(--bg));
  font-weight:520;
}
.ka-root:not([data-ka-scheme="dark"]) .ka-side-navwrap .ka-navbtn .ka-ic{
  color:color-mix(in srgb,var(--ka-text) 75%,var(--bg));
  border-color:color-mix(in srgb,var(--ka-text) 19%,transparent);
}
.ka-root:not([data-ka-scheme="dark"]) .ka-side-navwrap .ka-navbtn:hover{
  color:var(--ka-text);
  background:color-mix(in srgb,var(--ka-accent) 7%,var(--ka-surface));
}
.ka-root:not([data-ka-scheme="dark"]) .ka-side-navwrap .ka-navbtn:hover .ka-ic{
  color:var(--ka-text);
}
.ka-root:not([data-ka-scheme="dark"]) .ka-side-navwrap .ka-navbtn.on{
  color:var(--ka-text);
  font-weight:650;
  background:color-mix(in srgb,var(--ka-accent) 13%,var(--ka-surface));
  border-color:color-mix(in srgb,var(--ka-accent) 33%,var(--ka-border-soft));
}
.ka-root:not([data-ka-scheme="dark"]) .ka-side-navwrap .ka-navbtn.on .ka-ic{
  color:var(--ka-accent);
  border-color:color-mix(in srgb,var(--ka-accent) 32%,var(--ka-nav-icon-border));
}
@media(max-width:820px){
  .ka-root .ka-side-navwrap .ka-navbtn{flex:none;min-height:40px;padding:6px 9px;gap:8px;white-space:nowrap}
  .ka-root .ka-side-navwrap .ka-navbtn .ka-ic{width:24px;height:24px;flex-basis:24px}
  .ka-root .ka-side-navwrap .ka-navbtn .ka-ic svg{width:15px;height:15px}
  .ka-root .ka-side-navwrap .ka-navbtn.on:before{display:none}
}
@media(forced-colors:active){
  .ka-root .ka-side-navwrap .ka-navbtn .ka-ic{
    border-color:ButtonText;background:Canvas;color:CanvasText;box-shadow:none;
  }
  .ka-root .ka-side-navwrap .ka-navbtn.on .ka-ic{
    border-color:Highlight;background:Canvas;color:Highlight;
  }
  .ka-root .ka-side-navwrap .ka-navbtn.on{outline:1px solid Highlight;outline-offset:-1px}
}

/* Cold WebView: navigable app shell immediately, no fake healthy or zero data.
   Static skeleton has no animation/frame timer and does not slow Crew startup. */
.ka-root[data-ka-loading="status"] .ka-shell-placeholder{display:flex;flex-direction:column;gap:14px;width:100%;min-height:230px;padding:20px;border:1px solid var(--ka-border-soft);background:var(--ka-surface);border-radius:12px}
.ka-root[data-ka-loading="status"] .ka-shell-placeholder-title{font-size:12px;color:var(--ka-muted)}
.ka-root[data-ka-loading="status"] .ka-shell-skeleton{display:flex;flex-direction:column;gap:12px;min-width:0}
.ka-root[data-ka-loading="status"] .ka-skeleton-line{height:12px;width:80%;border-radius:5px;background:var(--ka-hover)}
.ka-root[data-ka-loading="status"] .ka-skeleton-line.short{width:42%}
.ka-root[data-ka-loading="status"] .ka-skeleton-card{height:52px;width:100%;border:1px solid var(--ka-border-soft);border-radius:9px;background:var(--ka-surface-2)}


/* 0.7.6 — shared workspace bottom edge, independent inner scrolling.
   Desktop baseline preserves the sidebar card's existing 18 + 10 px inset.
   Do not apply desktop stretching to the stacked mobile layout. */
@media(min-width:821px){
  .ka-root{--ka-workspace-bottom:28px;--ka-side-card-gap:10px}
  .ka-root .ka-side{padding-bottom:calc(var(--ka-workspace-bottom) - var(--ka-side-card-gap))}
  .ka-root .ka-side-config{margin-bottom:var(--ka-side-card-gap)}
  .ka-root .ka-main{padding-bottom:var(--ka-workspace-bottom)}
  .ka-root .ka-page>.ka-panel.fill{flex:1 1 0;min-height:0;height:auto}
  .ka-root .ka-record-body{flex:1 1 0;min-height:0;display:flex;overflow:hidden}
  .ka-root .ka-record-body>.ka-panel.fill{flex:1 1 0;min-height:0;height:auto}
  .ka-root .ka-task-console-scroll{height:auto;scrollbar-gutter:auto}
  .ka-root .ka-task-dashboard-grid{height:auto}
  .ka-root .ka-overview-setup{flex:1 1 0;align-items:stretch}
  .ka-root .ka-overview-setup>.ka-panel{height:auto;display:flex;flex-direction:column;overflow:hidden}
  .ka-root .ka-overview-setup>.ka-panel>.ka-panel-body{flex:1 1 auto;min-height:0;overflow:auto}
  .ka-root .ka-overview-trend-layout>.ka-panel:first-child>.ka-panel-body{overflow-y:auto}
  .ka-root .ka-provider-layout,.ka-root .ka-mode-body,.ka-root .ka-settings{grid-auto-rows:minmax(0,1fr)}
  .ka-root .ka-provider-layout{grid-template-rows:minmax(0,1fr);align-items:stretch;flex:1 1 0;min-height:0}
  .ka-root .ka-provider-layout .ka-panel.fill{height:auto;align-self:stretch;min-height:0}
}
@container (max-width:730px){
  .ka-root .ka-overview-setup{flex:1 0 auto;align-items:stretch;grid-template-columns:minmax(0,1fr);grid-auto-rows:auto}
  .ka-root .ka-overview-setup>.ka-panel{min-height:max-content}
}
@media(min-width:821px) and (max-height:650px){
  .ka-root .ka-content{overflow-y:auto;overflow-x:hidden}
  .ka-root .ka-content>.ka-page{height:auto;min-height:100%;overflow:visible}
  .ka-root .ka-page>.ka-panel.fill,.ka-root .ka-record-body{flex:1 0 260px}
  .ka-root .ka-mode-page .ka-mode-body,.ka-root .ka-provider-layout,.ka-root .ka-settings,.ka-root .ka-models-quiet .ka-model-workspace{flex:1 0 340px}
  .ka-root .ka-overview-trend-layout{flex:1 0 360px}
  .ka-root .ka-overview-setup{flex:1 0 340px}
  .ka-root .ka-task-dashboard .ka-task-console-scroll{flex:1 0 auto;overflow:visible;max-height:none}
  .ka-root .ka-task-dashboard-grid{flex:1 0 500px}
}
@media(max-width:820px){
  .ka-root .ka-record-body{min-height:300px;display:flex;flex:1 0 auto}
  .ka-root .ka-record-body>.ka-panel.fill{height:auto;min-height:300px;flex:1 1 auto}
  .ka-root .ka-record-body>.ka-panel.fill>.ka-panel-body{max-height:55vh}
  .ka-root .ka-task-dashboard .ka-task-console-scroll{height:auto;max-height:none;overflow:visible}
  .ka-root .ka-task-dashboard-grid{height:auto}
  .ka-root .ka-task-dashboard .ka-task-schedules.fill{min-height:120px}
}

/* Cardinal record attribution: one page, compact rows, no forced split of status. */
/* Shared grid tracks align all labels, values and dividers without spacer guesses. */
.ka-record-page{container-type:inline-size}
.ka-record-stats{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));grid-template-rows:auto auto auto;column-gap:12px;isolation:isolate;flex:0 0 auto;min-width:0}
.ka-record-stats-card{background:var(--ka-surface);pointer-events:none;z-index:-1}
.ka-record-stats-card.left{grid-column:1;grid-row:1/4}
.ka-record-stats-card.right{grid-column:2;grid-row:2/4}
.ka-record-stats-heading{grid-column:1;grid-row:1;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));align-items:stretch;gap:0;padding:0;font-size:13px;min-width:0}
.ka-record-stats-heading>strong{align-self:center;padding:12px 16px;min-width:0;overflow-wrap:anywhere}
.ka-record-reasoning{display:flex;align-items:center;justify-content:center;gap:8px;min-width:0;flex-wrap:wrap;padding:10px 12px;margin:1px 1px 0 0;border-left:1px dashed var(--ka-border-soft);border-bottom:1px dashed var(--ka-border-soft);color:var(--ka-muted);font-size:12px}
.ka-record-reasoning b{color:var(--ka-text);font-size:17px;font-weight:650;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.ka-record-stats-controls{grid-column:2;grid-row:1;display:flex;align-items:center;gap:8px;padding:0 0 10px;min-width:0;z-index:3}
.ka-record-stats-controls .ka-select-wrap{flex:1 1 0;min-width:0}
.ka-record-stats-controls .ka-btn{flex:0 0 auto;white-space:nowrap}
.ka-record-stats-controls .ka-select-trigger,.ka-record-stats-controls .ka-btn{min-height:36px}
.ka-record-stat-row{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));column-gap:12px;padding:12px 16px;min-width:0}
.ka-record-stat-row.left{grid-column:1}.ka-record-stat-row.right{grid-column:2}
.ka-record-stat-row.top{grid-row:2}.ka-record-stat-row.bottom{grid-row:3;position:relative}
.ka-record-stat-row.bottom::before{content:"";position:absolute;top:0;left:16px;right:16px;border-top:1px solid var(--ka-border-soft)}
.ka-record-stat{display:grid;grid-template-rows: minmax(30px,auto) auto;align-content:start;gap:3px;min-width:0}
.ka-record-stat span{color:var(--ka-muted);font-size:12px;line-height:15px;overflow-wrap:anywhere;align-self:end}
.ka-record-stat b{font-size:19px;font-weight:650;line-height:1.25;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.ka-record-page .ka-record-tabbar{display:flex;align-items:flex-start;gap:8px;flex:0 0 auto;flex-wrap:wrap;min-width:0}
.ka-record-page .ka-record-tabbar>.ka-tabs{min-width:0;max-width:100%;flex-wrap:wrap}
@container (max-width:530px){
  .ka-record-stats{grid-template-columns:minmax(0,1fr);grid-template-rows:auto auto auto auto auto auto;row-gap:0}
  .ka-record-stats-card.left{grid-column:1;grid-row:2/5}
  .ka-record-stats-card.right{grid-column:1;grid-row:5/7;margin-top:8px}
  .ka-record-stats-controls{grid-column:1;grid-row:1}
  .ka-record-stats-heading{grid-row:2}
  .ka-record-stat-row.left.top{grid-row:3}.ka-record-stat-row.left.bottom{grid-row:4}
  .ka-record-stat-row.right.top{grid-column:1;grid-row:5;padding-top:20px}
  .ka-record-stat-row.right.bottom{grid-column:1;grid-row:6}
}
.ka-request-filters{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:5px}
.ka-request-filters input{flex:1 1 160px;min-width:0;max-width:100%;height:34px;padding:6px 10px;border:1px solid var(--ka-border);border-radius:8px;background:var(--ka-surface-2);color:var(--ka-text);font-size:12px}
.ka-request-filters .ka-select-wrap{flex:0 1 190px;min-width:120px}
.ka-request-source-totals{display:flex;flex-wrap:wrap;gap:5px;margin:0 0 7px}.ka-request-source-totals button[aria-pressed=true]{border-color:var(--ka-text)}
/* Keep both metric columns aligned, with a dedicated gutter and stable scrollbar. */
.ka-record-page .ka-requests-panel.fill>.ka-panel-body{scrollbar-gutter:stable;padding-right:6px}
.ka-record-page .ka-request-table{table-layout:fixed;font-size:12px;min-width:880px}
.ka-request-table .req-time{width:11%}.ka-request-table .req-model{width:22%}.ka-request-table .req-form{width:12%}.ka-request-table .req-source{width:13%}.ka-request-table .req-outcome{width:8%}.ka-request-table .req-latency{width:18%}.ka-request-table .req-usage{width:16%}
.ka-record-page .ka-request-table th,.ka-record-page .ka-request-table td{padding:8px 8px;vertical-align:middle;line-height:1.4}
.ka-request-table td strong,.ka-request-table td small{display:block;min-width:0;overflow-wrap:anywhere}
.ka-request-table td strong{font-weight:600}.ka-request-table td small{font-size:11px;margin-top:3px}
.ka-request-table td:first-child small,.ka-request-table .ka-request-outcome{white-space:nowrap}
.ka-request-table .ka-request-outcome{overflow:hidden;text-overflow:ellipsis}
.ka-record-page .ka-request-table :is(th,td):nth-child(6),.ka-record-page .ka-request-table :is(th,td):nth-child(7){padding-left:10px;padding-right:10px;text-align:center}
.ka-record-page .ka-request-table td.ka-request-metric-cell{vertical-align:middle}
.ka-request-metrics{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);width:100%;justify-content:center;align-items:baseline;column-gap:6px;row-gap:3px;font-variant-numeric:tabular-nums}
/* Request table hooks: cell content inherits the .ka-request-table td rules above. */
.ka-request-form{min-width:0}
.ka-request-latency{min-width:0}
.ka-request-metrics>div{display:contents}
.ka-request-metrics>div>span{font-size:11px;white-space:normal;overflow-wrap:anywhere;text-align:left;line-height:17px}
.ka-request-metrics b{font-weight:650;text-align:right;white-space:nowrap;line-height:17px}
.ka-request-time{background:none;border:0;padding:0;color:var(--ka-text);cursor:pointer;white-space:nowrap;font:inherit;font-variant-numeric:tabular-nums;text-align:left}
.ka-request-time:focus-visible{outline:2px solid currentColor;outline-offset:2px}
.ka-requests-panel{container-type:inline-size}
@container (max-width:760px){.ka-record-page .ka-request-table th,.ka-record-page .ka-request-table td{padding-top:7px;padding-bottom:7px}}

/* 0.8.12 record workspace: one card, fixed in-card navigation, centered cells. */
.ka-record-page{gap:16px}
.ka-record-workspace{display:flex;flex-direction:column;flex:1 1 0;min-height:0;min-width:0;overflow:hidden;background:var(--ka-surface)}
.ka-record-page .ka-record-workspace>.ka-record-tabbar{align-items:center;justify-content:space-between;gap:10px;padding:10px 16px 0;border-bottom:1px solid var(--ka-border-soft)}
.ka-record-page .ka-record-tabbar>.ka-tabs{border:0;background:transparent;padding:0;gap:12px;overflow:visible;width:auto;flex:0 1 auto}
.ka-record-page .ka-record-tabbar .ka-tab{padding:8px 5px 10px;border-radius:0;box-shadow:none;background:transparent}
.ka-record-page .ka-record-tabbar .ka-tab.on{color:var(--ka-accent);box-shadow:inset 0 -2px 0 var(--ka-sao-trace,var(--ka-accent))}
.ka-record-count{font-size:12px;font-variant-numeric:tabular-nums;white-space:nowrap;margin-left:auto;padding-bottom:4px}
.ka-root .ka-record-workspace>.ka-record-body{flex:1 1 0;min-height:0;min-width:0;display:flex;overflow:hidden}
.ka-root .ka-record-workspace .ka-record-body>.ka-panel.fill{border:0;border-radius:0;background:transparent;flex:1 1 0;min-height:0;height:auto;padding:14px 16px 16px}
.ka-record-page .ka-requests-panel.fill>.ka-panel-body{padding-right:8px}
/* Fixed search, source filter and column header; only the row list scrolls.
   The panel body stops being the scroller and becomes a flex column: the
   filters stay put, the table wrap scrolls, and
   the table's own sticky thead holds the header against that scroll. */
.ka-record-page .ka-requests-panel.fill>.ka-panel-body{display:flex;flex-direction:column;min-height:0;overflow:hidden}
.ka-record-page .ka-requests-panel .ka-request-filters{flex:0 0 auto}
.ka-record-page .ka-requests-panel .ka-table-wrap{flex:1 1 0;min-height:0;height:auto;max-height:none;overflow:auto}
.ka-record-page .ka-requests-panel .ka-request-table thead th{position:sticky;top:0;z-index:2;background:var(--ka-surface)}
/* The separator belongs to the scrolling records, not the sticky cells. */
.ka-record-page .ka-requests-panel .ka-request-table{border-collapse:separate;border-spacing:0}
.ka-record-page .ka-requests-panel .ka-request-table thead th{border-bottom:0}
.ka-record-page .ka-requests-panel .ka-request-table tbody tr:first-child td{border-top:1px solid var(--ka-border-soft)}
.ka-record-page .ka-request-filters{gap:12px;padding-bottom:12px;margin-bottom:3px;border-bottom:1px solid var(--ka-border-soft)}
.ka-record-page .ka-request-table th,.ka-record-page .ka-request-table td{text-align:center;vertical-align:middle}
.ka-record-page .ka-request-table th{overflow-wrap:anywhere}
.ka-record-page .ka-request-time{text-align:center}
.ka-record-page .ka-request-metrics{column-gap:8px}
.ka-record-page .ka-request-usage{grid-template-columns:minmax(0,3fr) minmax(0,2fr)}
/* Shift the outcome and latency content 6px right without changing column widths or metric tracks. */
.ka-record-page .ka-request-table :is(th,td):nth-child(5){padding-left:14px;padding-right:2px}
.ka-record-page .ka-request-table :is(th,td):nth-child(6){padding-left:16px;padding-right:4px}
@media(min-width:821px) and (max-height:650px){.ka-root .ka-record-workspace{flex:1 0 340px}}
@media(max-width:820px){.ka-root .ka-record-workspace{flex:1 0 auto;min-height:350px}.ka-root .ka-record-workspace>.ka-record-body{flex:1 0 auto;min-height:280px}.ka-root .ka-record-workspace .ka-record-body>.ka-panel.fill{flex:1 1 auto;min-height:280px}.ka-record-page .ka-record-tabbar>.ka-tabs{gap:6px}}


.ka-task-dashboard .ka-select-floating[data-placement="top"] .ka-select-trigger[aria-expanded="true"] .ka-select-arrow svg{transform:rotate(-90deg)}


/* Accounts: one shared full-height workspace, with a continuous internal divider. */
/* Shared account workspace: one frame and stable reading column for every account kind. */
.ka-root .ka-main:has(.ka-account-page),.ka-root .ka-content:has(>.ka-account-page){overflow:hidden}
.ka-root .ka-content>.ka-account-page{container:account-page / inline-size;height:100%;min-height:0;overflow:hidden}
.ka-root .ka-account-page>.ka-account-status.fill{flex:1 1 0;height:auto;min-height:0;overflow:hidden}
.ka-root .ka-account-status.fill>.ka-panel-body{display:flex;flex-direction:column;min-height:0;min-width:0;overflow:hidden}
.ka-account-workspace{--ka-account-secondary:#9db5c5;display:grid;grid-template-columns:clamp(170px,28%,290px) minmax(0,1fr);grid-template-rows:minmax(0,1fr);gap:0;flex:1 1 0;min-height:0;min-width:0;border:1px solid var(--ka-border);border-radius:10px;background:var(--ka-surface);overflow:hidden}
/* Dark companion for the light #9db5c5 secondary series, derived from dark tokens. */
.ka-root[data-ka-scheme="dark"] .ka-account-workspace{--ka-account-secondary:color-mix(in srgb,var(--ka-accent) 55%,var(--ka-muted))}
.ka-account-sidebar,.ka-account-detail{display:flex;flex-direction:column;min-height:0;min-width:0;padding:16px;overflow:hidden}
.ka-account-sidebar{border-inline-end:1px solid var(--ka-border-soft)}
.ka-account-sidebar-head{display:flex;align-items:center;justify-content:space-between;gap:10px;flex:none;min-width:0;min-height:36px;padding-bottom:10px;border-bottom:1px solid var(--ka-border-soft)}
.ka-account-sidebar h3,.ka-account-heading h3{margin:0;font-size:16px;line-height:1.35;overflow-wrap:anywhere}
.ka-account-refresh{flex:0 1 auto;max-width:60%;white-space:normal;overflow-wrap:anywhere;padding:5px 10px;min-height:30px;font-size:11px;line-height:1.35}.ka-account-error{margin:0 0 8px;overflow-wrap:anywhere}
.ka-account-nav{display:flex;flex-direction:column;gap:9px;overflow:auto;min-height:0;flex:1 1 0;padding:12px 1px 1px;scrollbar-width:thin}
.ka-account-choice{display:flex;flex-direction:column;align-items:flex-start;text-align:start;gap:6px;min-width:0;flex:none;padding:12px;border:1px solid var(--ka-border);border-radius:10px;background:var(--ka-surface-2);color:var(--ka-text);cursor:pointer;overflow-wrap:anywhere}
.ka-root .ka-account-choice.on{border-color:var(--ka-border);box-shadow:inset 2px 0 0 var(--ka-accent);background:var(--ka-quiet-selection)}
.ka-root .ka-account-choice:hover{background:var(--ka-hover)}
.ka-root .ka-account-choice.on:hover{background:var(--ka-quiet-selection)}
.ka-account-choice strong{font-size:13px}.ka-account-choice span,.ka-account-choice small{font-size:11px}.ka-account-choice span{color:var(--ka-muted)}
.ka-account-heading{align-items:flex-start;border-bottom:1px solid var(--ka-border-soft);padding-bottom:13px;flex:none;gap:8px}
.ka-account-heading>div{min-width:0;overflow-wrap:anywhere}.ka-account-heading .ka-muted{margin-top:4px;font-size:11px}.ka-account-heading>span{font-size:11px;text-align:end;flex:none;max-width:45%}
.ka-account-detail-scroll{display:flex;flex-direction:column;overflow-y:auto;overflow-x:hidden;min-height:0;flex:1 1 0;padding:0 1px;container:account-detail / inline-size;scrollbar-width:thin}
.ka-account-detail-content{width:100%;max-width:760px;box-sizing:border-box;margin:auto;flex:0 0 auto;padding:clamp(10px,2cqi,18px) 0 14px;min-width:0}
.ka-account-facts{display:flex;flex-direction:column;gap:16px;min-width:0}
.ka-account-fact{display:grid;grid-template-columns:minmax(120px,1fr) minmax(0,2.2fr);gap:clamp(14px,4cqi,30px);align-items:center;min-width:0}
.ka-account-facts>.ka-account-fact+.ka-account-fact,.ka-account-facts>.ka-account-quota-grid:not(:first-child),.ka-account-facts>.ka-account-quota-groups:not(:first-child){border-top:1px solid var(--ka-rule);padding-top:14px}.ka-account-fact-rows{display:flex;flex-direction:column;min-width:0}.ka-account-fact-rows>small{margin-bottom:4px}
.ka-account-fact-title{display:flex;flex-wrap:wrap;gap:4px 8px;align-items:baseline;min-width:0;padding:0 4px 5px;font-size:13px;overflow-wrap:anywhere}.ka-account-fact-title small{font-size:10px;color:var(--ka-muted)}
.ka-account-ring{position:relative;width:min(100%,140px);aspect-ratio:1;flex:none;margin:4px auto;min-width:0}
.ka-account-ring svg{display:block;width:100%;height:100%}.ka-account-ring-center{position:absolute;inset:15%;display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;gap:3px}
.ka-account-ring-center strong{font-size:clamp(15px,3cqi,21px);font-weight:650;overflow-wrap:anywhere;max-width:100%;line-height:1.2}.ka-account-ring-center span{font-size:11px;color:var(--ka-muted);overflow-wrap:anywhere;max-width:100%}
.ka-account-amount{display:flex;flex-direction:column;align-items:center;text-align:center;padding:16px 4px;gap:4px;min-width:0}.ka-account-amount strong{font-size:clamp(17px,3cqi,24px);overflow-wrap:anywhere;max-width:100%}.ka-account-amount span{font-size:11px;color:var(--ka-muted);overflow-wrap:anywhere;max-width:100%}
.ka-account-component{display:flex;justify-content:space-between;align-items:baseline;gap:12px;min-width:0;font-size:12px;padding:9px 4px;border-bottom:1px solid var(--ka-border-soft);overflow-wrap:anywhere}.ka-account-component span{display:flex;align-items:center;gap:6px;color:var(--ka-muted);min-width:0}.ka-account-component b{text-align:end;min-width:0;max-width:70%;font-variant-numeric:tabular-nums}.ka-account-component i{width:8px;height:8px;border-radius:50%;flex:none}
.ka-account-quota-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;min-width:0}.ka-account-quota-grid>.ka-account-fact{grid-template-columns:minmax(0,1fr);gap:10px;align-content:start;padding:12px;border:1px solid var(--ka-border);border-radius:10px}.ka-account-quota-grid .ka-account-ring{width:min(100%,124px)}.ka-account-quota-groups{display:grid;gap:16px}.ka-account-quota-group{min-width:0}.ka-account-quota-group+.ka-account-quota-group{border-top:1px solid var(--ka-rule);padding-top:12px}.ka-account-quota-group h4{margin:0 0 10px;font-size:13px;color:var(--ka-muted)}
.ka-account-local{margin-top:20px;padding-top:16px;border-top:1px solid var(--ka-border-soft)}.ka-account-local-usage{margin-top:clamp(16px,2.5cqi,24px);padding-top:12px}.ka-account-local h4{margin:0 0 10px;font-size:13px}.ka-account-local p{font-size:11px;line-height:1.55;margin:8px 0 0;overflow-wrap:anywhere}
/* Local-usage timestamp range: align digits within the inherited caption style. */
.ka-account-local-range{font-variant-numeric:tabular-nums}
.ka-account-usage-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:9px}.ka-account-usage-grid>div{min-width:0;padding:9px 11px;background:var(--ka-surface-2);border-radius:8px;overflow-wrap:anywhere}.ka-account-usage-grid span,.ka-account-usage-grid b{display:block}.ka-account-usage-grid span{font-size:11px;color:var(--ka-muted)}.ka-account-usage-grid b{font-size:15px;margin-top:4px;font-variant-numeric:tabular-nums}
.ka-account-report-money{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,140px),1fr));gap:9px;margin-bottom:8px}.ka-account-report-money>div{display:grid;gap:5px;text-align:center;background:var(--ka-surface-2);border-radius:8px;padding:12px;min-width:0;overflow-wrap:anywhere}.ka-account-report-money span{font-size:11px;color:var(--ka-muted)}.ka-account-report-money b{font-size:22px;font-variant-numeric:tabular-nums}
.ka-account-detail .ka-account-foot{display:flex;justify-content:space-between;gap:10px;border-top:1px solid var(--ka-border-soft);flex:none;padding-top:11px;margin-top:10px;color:var(--ka-muted);font-size:11px;overflow-wrap:anywhere}
.ka-account-empty{justify-content:center;align-items:center}.ka-account-empty .ka-record-empty{margin:0}
@container account-detail (max-width:420px){.ka-account-fact{grid-template-columns:minmax(0,1fr);gap:10px}.ka-account-quota-grid{grid-template-columns:minmax(0,1fr)}.ka-account-usage-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.ka-account-detail-content{padding-block:18px}}
@container account-detail (max-width:225px){.ka-account-usage-grid{grid-template-columns:minmax(0,1fr)}}
@container account-page (max-width:550px){.ka-account-workspace{grid-template-columns:minmax(0,1fr);grid-template-rows:minmax(0, min(28%,170px)) minmax(0,1fr)}.ka-account-sidebar{border-inline-end:0;border-bottom:1px solid var(--ka-border-soft);padding:12px}.ka-account-nav{flex-direction:row;flex-wrap:nowrap;overflow:auto}.ka-account-choice{min-width:115px;max-width:210px}.ka-account-detail{padding:12px}}
@media(max-height:650px){.ka-account-sidebar,.ka-account-detail{padding:10px}.ka-account-detail-content{padding-block:8px}.ka-account-ring{width:min(100%,116px)}.ka-account-local-usage{margin-top:12px;padding-top:10px}.ka-account-component{padding-block:6px}.ka-account-usage-grid>div{padding:7px 9px}}

/* Native, event-bound loading feedback. Only active work animates; no JS frame loops. */

.ka-root .ka-top-loading{position:absolute;z-index:12;top:0;inset-inline:0;height:2px;overflow:hidden;pointer-events:none;opacity:0;animation:ka-reveal .12s .18s forwards}
.ka-root .ka-top-loading>i{display:block;width:32%;height:100%;background:var(--ka-accent);border-radius:2px;transform:translateX(-110%);animation:ka-travel 1.25s .18s ease-in-out infinite}
.ka-root .ka-spinner{display:inline-block;width:13px;height:13px;flex:0 0 13px;border:2px solid color-mix(in srgb,currentColor 23%,transparent);border-inline-start-color:currentColor;border-radius:50%;animation:ka-spin .8s linear infinite;vertical-align:middle;margin-inline-end:5px}
.ka-root .ka-shell-placeholder-title{display:flex;align-items:center;gap:6px}
.ka-root .ka-data-skeleton{display:grid;gap:10px;padding:12px 0}
.ka-root .ka-data-skeleton>i{display:block;height:12px;border-radius:5px;background:var(--ka-hover)}
.ka-root .ka-data-skeleton>i:nth-child(2){width:64%}.ka-root .ka-data-skeleton>i:nth-child(3){width:42%}
.ka-root button[aria-busy="true"]{cursor:progress}
@keyframes ka-spin{to{transform:rotate(360deg)}}
@keyframes ka-reveal{to{opacity:1}}
@keyframes ka-travel{0%{transform:translateX(-110%)}100%{transform:translateX(420%)}}
@media(prefers-reduced-motion:reduce){.ka-root .ka-spinner,.ka-root .ka-top-loading,.ka-root .ka-top-loading>i{animation:none}.ka-root .ka-top-loading{opacity:1}.ka-root .ka-top-loading>i{width:100%;transform:none;opacity:.65}}

.ka-root .ka-setup-progress{display:flex;align-items:center;gap:9px;color:var(--ka-muted);font-size:10px;font-variant-numeric:tabular-nums}
.ka-root .ka-setup-progress progress{flex:1;width:100%;height:5px;appearance:none;border:0;border-radius:4px;overflow:hidden;accent-color:var(--ka-accent);background:var(--ka-border-soft)}
.ka-root .ka-setup-progress progress::-webkit-progress-bar{background:var(--ka-border-soft)}
.ka-root .ka-setup-progress progress::-webkit-progress-value{background:var(--ka-accent);border-radius:4px}
.ka-root .ka-setup-progress progress::-moz-progress-bar{background:var(--ka-accent);border-radius:4px}
.ka-root .ka-setup-step[data-ka-complete="yes"]{border-inline-start:2px solid var(--ka-ok)}

/* 0.11.4: a single neutral frame palette, distinct dividers, no extra paint layers. */
.ka-root{
  --ka-frame:color-mix(in srgb,var(--border,var(--text)) 88%,var(--ka-surface));
  --ka-rule:color-mix(in srgb,var(--ka-frame) 75%,var(--ka-surface));
  --ka-border:var(--ka-frame);--ka-border-soft:var(--ka-rule);
  --ka-quiet-hairline:var(--ka-frame);--ka-sao-frame:var(--ka-frame);--ka-sao-frame-rule:var(--ka-rule);
  --ka-skeleton-fill:color-mix(in srgb,var(--ka-text) 8%,var(--ka-surface));
}
.ka-root :is(.ka-account-workspace,.ka-model-actions,.ka-model-directory,.ka-record-workspace,.ka-task-dashboard-grid>.ka-panel,.ka-side-config,.ka-panel,.ka-metrics){border-color:var(--ka-frame)}
.ka-root :is(.ka-account-choice,.ka-provider-list-row.on,.ka-navbtn.on){border-width:1px;border-color:var(--ka-frame)}
.ka-root :is(.ka-account-choice.on,.ka-provider-list-row.on,.ka-navbtn.on){background:var(--ka-quiet-selection)}
.ka-root :is(.ka-account-choice,.ka-provider-list-row,.ka-navbtn):focus-visible{outline:2px solid var(--ka-accent);outline-offset:-2px}
.ka-root .ka-setup-progress{grid-column:1/-1;min-width:0;margin:0 0 4px;gap:12px}
.ka-root .ka-setup-steps{grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;align-items:stretch}
.ka-root .ka-setup-step{padding:14px;gap:12px;background:var(--ka-surface);border:1px solid var(--ka-frame);border-radius:10px}
.ka-root .ka-setup-step[data-ka-complete="yes"]{border-inline-start:1px solid var(--ka-frame)}
.ka-root .ka-setup-step[data-ka-complete="yes"] .ka-card-title{color:var(--ka-ok)}
.ka-root .ka-setup-step:last-child{grid-column:auto}
.ka-root .ka-setup-step-desc{font-size:12px;line-height:1.55}
@container (max-width:620px){.ka-root .ka-setup-steps{grid-template-columns:minmax(0,1fr)}.ka-root .ka-setup-step{display:grid;grid-template-columns:minmax(0,1fr) minmax(110px,auto);align-items:center}.ka-root .ka-setup-step>.ka-btn{margin:0;min-height:36px}}
@container (max-width:350px){.ka-root .ka-setup-step{grid-template-columns:minmax(0,1fr)}}
.ka-root .ka-overview-setup{align-items:start}
.ka-root .ka-overview-setup>.ka-panel{height:auto;min-height:0}
.ka-root .ka-overview-setup>.ka-panel>.ka-panel-body{overflow:visible}
.ka-root .ka-provider-filter-center .ka-select-trigger{position:relative;justify-content:center;text-align:center;padding-inline:23px}
.ka-root .ka-provider-filter-center .ka-select-trigger>span:first-child{width:100%;text-align:center;min-width:0}
.ka-root .ka-provider-filter-center .ka-select-arrow{position:absolute;inset-inline-end:6px;top:50%;transform:translateY(-50%)}
/* Cold skeletons have bounded DOM and no animation/timer. No artificial delay. */
.ka-root[data-ka-loading] .ka-shell-placeholder{display:flex;flex-direction:column;gap:12px;width:100%;min-height:0;max-height:100%;overflow:auto;padding:0;border:0;background:transparent}
.ka-root[data-ka-loading] .ka-shell-skeleton{display:flex;flex-direction:column;gap:10px;min-width:0}
.ka-root[data-ka-loading] .ka-skeleton-line{height:12px;width:80%;border-radius:4px;background:var(--ka-skeleton-fill)}
.ka-root[data-ka-loading] .ka-skeleton-line.short{width:42%}
.ka-root .ka-cold-page{display:flex;flex-direction:column;gap:12px;min-width:0;overflow:auto;min-height:0}
.ka-root .ka-sk-metrics{display:grid;grid-template-columns:repeat(var(--sk-cols,4),minmax(0,1fr));border:1px solid var(--ka-frame);border-radius:10px;background:var(--ka-surface);overflow:hidden}
.ka-root .ka-sk-metrics>div{padding:15px;display:grid;gap:10px;min-width:0}
.ka-root .ka-sk-metrics>div+div{border-inline-start:1px solid var(--ka-rule)}
.ka-root .ka-sk-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;min-width:0;align-items:start}
.ka-root .ka-sk-grid.split{grid-template-columns:minmax(0,1fr) minmax(0,1.8fr)}
.ka-root .ka-sk-grid.account{grid-template-columns:clamp(170px,28%,290px) minmax(0,1fr);gap:0;border:1px solid var(--ka-frame);border-radius:10px;background:var(--ka-surface);overflow:hidden;align-items:stretch}.ka-root .ka-sk-grid.account>.ka-sk-panel{border:0;border-radius:0;background:transparent;align-content:start}.ka-root .ka-sk-grid.account>.ka-sk-panel:first-child{border-inline-end:1px solid var(--ka-rule)}.ka-root .ka-sk-account-content{width:100%;max-width:760px;margin:20px auto 16px;min-width:0;display:grid;gap:24px;container:account-skeleton / inline-size}.ka-root .ka-sk-account-usage{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:9px}.ka-root .ka-sk-account-usage>div{display:grid;gap:9px;padding:10px 12px;border-radius:8px;background:var(--ka-surface-2);min-width:0}
@container account-skeleton (max-width:420px){.ka-root .ka-sk-account-usage{grid-template-columns:repeat(2,minmax(0,1fr))}.ka-root .ka-sk-quota{grid-template-columns:minmax(0,1fr)}}
@container account-skeleton (max-width:225px){.ka-root .ka-sk-account-usage{grid-template-columns:minmax(0,1fr)}}
@container (max-width:550px){.ka-root .ka-sk-grid.account{grid-template-columns:minmax(0,1fr)}.ka-root .ka-sk-grid.account>.ka-sk-panel:first-child{border-inline-end:0;border-bottom:1px solid var(--ka-rule)}}
.ka-root .ka-sk-grid.overview{grid-template-columns:minmax(0,1.9fr) minmax(0,1fr)}
.ka-root .ka-sk-panel{padding:16px;border:1px solid var(--ka-frame);border-radius:10px;background:var(--ka-surface);display:grid;gap:12px;min-width:0}
.ka-root .ka-sk-bar{display:block;width:100%;height:10px;background:var(--ka-skeleton-fill);border-radius:5px;min-width:0}
.ka-root .ka-sk-bar.short{width:38%}.ka-root .ka-sk-bar.medium{width:65%}.ka-root .ka-sk-bar.heading{height:16px;width:40%}.ka-root .ka-sk-bar.value{height:25px;width:28%}.ka-root .ka-sk-bar.progress{height:5px}.ka-root .ka-sk-bar.button{height:30px;width:75%}
.ka-root .ka-sk-row{display:grid;gap:8px;padding:10px 0;border-bottom:1px solid var(--ka-rule);min-width:0}
.ka-root .ka-sk-row:last-child{border-bottom:0}.ka-root .ka-sk-blocks{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,125px),1fr));gap:10px}
.ka-root .ka-sk-block{display:grid;gap:10px;padding:12px;border:1px solid var(--ka-frame);border-radius:10px;min-width:0}
.ka-root .ka-sk-toolbar{display:grid;grid-template-columns:minmax(0,2fr) repeat(2,minmax(0,1fr));gap:8px;padding:12px;border:1px solid var(--ka-frame);border-radius:10px;background:var(--ka-surface)}
.ka-root .ka-sk-toolbar .ka-sk-bar{height:24px}.ka-root .ka-sk-quota{display:grid;grid-template-columns:minmax(0,145px) minmax(0,1fr);gap:16px;align-items:center}
.ka-root .ka-sk-ring{width:min(100%,128px);aspect-ratio:1;border:10px solid var(--ka-skeleton-fill);border-radius:50%;margin:auto}
@container (max-width:500px){.ka-root .ka-sk-grid,.ka-root .ka-sk-grid.split,.ka-root .ka-sk-grid.account,.ka-root .ka-sk-grid.overview{grid-template-columns:minmax(0,1fr)}.ka-root .ka-sk-metrics{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:820px){.ka-root .ka-sk-grid:not(.account),.ka-root .ka-sk-grid.split,.ka-root .ka-sk-grid.overview{grid-template-columns:minmax(0,1fr)}}

`
