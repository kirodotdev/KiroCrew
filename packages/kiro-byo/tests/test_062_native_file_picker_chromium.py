"""Chromium-hosted UI smoke test, explicitly NOT Windows KiroCrew E2E."""
from __future__ import annotations

from pathlib import Path
from tests._ui_sources import read_all_ui
import shutil

import pytest


@pytest.mark.browser
def test_real_dom_filechooser_and_invalid_zip_selection():
    sync_api = pytest.importorskip('playwright.sync_api')
    exe = shutil.which('chromium') or shutil.which('chromium-browser')
    if not exe:
        pytest.skip('Chromium not installed')
    root = Path(__file__).resolve().parents[1]
    source = read_all_ui()
    picker = source[source.index('function PluginZipField('):source.index('function SettingsPage(')]
    css = (root / 'ui/styles.mjs').read_text(encoding='utf-8').split('export const CSS=`', 1)[1].rsplit('`', 1)[0]
    validator = (root / 'ui/plugin_zip_picker.mjs').read_text(encoding='utf-8').replace('export async function', 'async function')
    js = '''
      const h=(tag, props, ...children)=>({tag,props:props||{},children:children.flat(Infinity)});
      const tr=(key,vars={})=>key+' '+(vars.v1||'');
      const state={file:null,validation:null};
      function append(parent, tree){
        if(tree===null||tree===undefined||tree===false)return;
        if(typeof tree!=='object'){parent.appendChild(document.createTextNode(String(tree)));return}
        const node=document.createElement(tree.tag);
        for(const [key,value] of Object.entries(tree.props)){
          if(key==='className')node.className=value;
          else if(key==='htmlFor')node.htmlFor=value;
          else if(key==='disabled')node.disabled=!!value;
          else if(key.startsWith('on'))node.addEventListener(key.slice(2).toLowerCase(),value);
          else if(key==='type'||key==='id'||key==='accept'||key==='role'||key==='title'||key==='aria-label')node.setAttribute(key,value);
        }
        for(const child of tree.children)append(node,child);
        parent.appendChild(node);
      }
      function render(){document.querySelector('#app').replaceChildren();append(document.querySelector('#app'),
        PluginZipField({id:'tiga',file:state.file,validation:state.validation,disabled:false,onSelect}));}
      async function onSelect(id,file){
        state.file=file;state.validation=file?'checking':null;render();
        if(!file)return;
        const issue=await inspectPluginZip(file,'Tiga.zip',1048576);
        state.validation=issue;render();
      }
      window.pickerState=state;
      render();
    '''
    try:
        with sync_api.sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, executable_path=exe, args=['--no-sandbox', '--disable-dev-shm-usage'])
            try:
                page = browser.new_page(accept_downloads=False)
                page.set_content('<!doctype html><html><body><div class="ka-root" id="app"></div></body></html>')
                page.add_style_tag(content=css)
                page.add_script_tag(content=validator + '\n' + picker + '\n' + js)
                assert page.locator('input[type=file][accept=".zip"]').count() == 1
                assert page.locator('input[type=file]').evaluate('(el)=>getComputedStyle(el).pointerEvents') == 'auto'
                with page.expect_file_chooser() as choose:
                    page.locator('label.ka-plugin-zip-label').click()
                choose.value.set_files({'name': 'Tiga.zip', 'mimeType': 'application/zip',
                                        'buffer': b'PK\x03\x04' + b'hello'})
                page.wait_for_function('window.pickerState.validation===null && window.pickerState.file?.name==="Tiga.zip"')
                assert 'Tiga.zip' in page.locator('.ka-plugin-zip-selection').inner_text()
                # Same physical input may be chosen again; previous value resets.
                page.locator('input[type=file]').set_input_files({'name': 'bad.zip', 'mimeType': 'application/zip',
                                                                 'buffer': b'PK\x03\x04bad'})
                page.wait_for_function('window.pickerState.validation==="name"')
                assert page.locator('[role=alert]').count() == 1
                page.locator('input[type=file]').set_input_files({'name': 'Tiga.zip', 'mimeType': 'application/zip',
                                                                 'buffer': b'not zip'})
                page.wait_for_function('window.pickerState.validation==="format"')
                page.locator('.ka-plugin-zip-selection button').click()
                page.wait_for_function('window.pickerState.file===null')
                assert page.locator('.ka-plugin-zip-selection').count() == 0
            finally:
                browser.close()
    except (OSError, FileNotFoundError) as exc:
        pytest.skip(f'Chromium unavailable: {exc}')
