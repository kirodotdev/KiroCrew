  (function () {
    "use strict";
    var PREFIX = "kiro-byo-type:";
    var LABELS = __LABELS__;
    var GAIA_PICKER_DESCRIPTIONS = __GAIA_PICKER_DESCRIPTIONS__;
    function gaiaPickerLocale() {
      var lang = String((document.documentElement && document.documentElement.lang) ||
        (typeof navigator !== 'undefined' && navigator.language) || 'en').toLowerCase();
      if (lang.indexOf('zh') === 0) return /(?:hant|tw|hk|mo)/.test(lang) ? 'zh-TW' : 'zh-CN';
      var base = lang.split('-')[0];
      return Object.prototype.hasOwnProperty.call(GAIA_PICKER_DESCRIPTIONS, base) ? base : 'en';
    }
    function localizeGaiaPickerDescription(row, wire) {
      var match = /^kiro-byo-type:gaia:(v1|v2|sv|ssv)$/.exec(wire);
      if (!match) return;
      // Crew RC1 ModelDropdownList: description is a direct child span,
      // separate from the name/checkmark div. Do not create or replace nodes.
      var desc = row.querySelector(':scope > span.leading-tight.break-words');
      if (!desc || desc.childNodes.length !== 1 || desc.firstChild.nodeType !== 3) return;
      var text = GAIA_PICKER_DESCRIPTIONS[gaiaPickerLocale()][match[1]];
      if (desc.firstChild.nodeValue !== text) desc.firstChild.nodeValue = text;
    }
    var TYPE = /^(?:kiro-byo-type:|byo:)([a-z0-9_-]+):([a-z0-9_-]+)$/;
    var observer;
    var queued = false;
    // Read the host's authoritative active harness, not the presence of Type
    // options: Core deliberately has no Type sentinel in its model catalogue.
    var activeCatalogueKey = null;
__PROVIDER_GROUPS__
    function decorateConversationPickers() {
      var marked = document.querySelectorAll('[data-kiro-byo-crew11-auto], [data-kiro-byo-crew11-type-first], [data-kiro-byo-crew11-model-first]');
      for (var m = 0; m < marked.length; m++) {
        var row = marked[m];
        if (row.hasAttribute('data-kiro-byo-crew11-auto')) {
          row.removeAttribute('data-kiro-byo-crew11-auto');
          if (row.hasAttribute('data-kiro-byo-owned-inert')) { row.removeAttribute('inert'); row.removeAttribute('data-kiro-byo-owned-inert'); }
          if (row.hasAttribute('data-kiro-byo-owned-hidden')) { row.removeAttribute('aria-hidden'); row.removeAttribute('data-kiro-byo-owned-hidden'); }
        }
        row.removeAttribute('data-kiro-byo-crew11-type-first');
        row.removeAttribute('data-kiro-byo-crew11-model-first');
        row.removeAttribute('data-kiro-byo-crew11-group-label');
      }
      var captions = document.querySelectorAll('[data-kiro-byo-type-wire-caption]');
      for (var h = 0; h < captions.length; h++) {
        var owner = captions[h].closest('button[role="option"]');
        if (!document.querySelector('[data-testid="composer-model-chip"]') || !TYPE.test(modelWire(owner)))
          captions[h].removeAttribute('data-kiro-byo-type-wire-caption');
      }
      var modelCaptions = document.querySelectorAll('[data-kiro-byo-model-wire-caption]');
      for (var mc = 0; mc < modelCaptions.length; mc++) {
        var mOwner = modelCaptions[mc].closest('button[role="option"]');
        var mWire = modelWire(mOwner);
        if (!document.querySelector('[data-testid="composer-model-chip"]') ||
            !Object.prototype.hasOwnProperty.call(providerGroupsById, mWire))
          modelCaptions[mc].removeAttribute('data-kiro-byo-model-wire-caption');
      }
      if (!document.querySelector('[data-testid="composer-model-chip"]')) {
        restoreProviderRows();
        return;
      }
      // In this Crew version the model list is a flex column of sibling role=option
      // buttons; do not assume a generic dialog or hide Auto in other lists.
      var types = document.querySelectorAll('button[role="option"] [data-model-id^="' + PREFIX + '"]');
      var done = [];
      for (var t = 0; t < types.length; t++) {
        var typeRow = types[t].closest('button[role="option"]');
        var typeList = typeRow && typeRow.parentElement;
        if (typeList && done.indexOf(typeList) < 0) done.push(typeList);
      }
      // Core has no Mode Type rows. Locate only the open Chat composer list
      // using verified BYO provider IDs, not a guessed model-name prefix.
      // Settings, Bot, task editors and an official Kiro backend stay native.
      var chip = document.querySelector('[data-testid="composer-model-chip"]');
      if (!done.length && activeCatalogueKey === 'byo:core' &&
          chip) {
        var candidates = document.querySelectorAll('button[role="option"] [data-model-id]');
        for (var c = 0; c < candidates.length; c++) {
          var modelId = candidates[c].getAttribute('data-model-id') || '';
          if (!Object.prototype.hasOwnProperty.call(providerGroupsById, modelId)) continue;
          var option = candidates[c].closest('button[role="option"]');
          var coreList = option && option.parentElement;
          if (!coreList || done.indexOf(coreList) >= 0) continue;
          // A stale Settings/Agent popup must not be edited just because it
          // contains the same model: the composer's open popover has a local
          // filter input and native ModelDropdownList option rows.
          var listbox = coreList.parentElement;
          var popup = listbox && listbox.closest('[role="dialog"]');
          // RC3's ChatPaneModelMenu is a dialog with one native model
          // listbox and a text filter. An unrelated Settings/Agent list is
          // not a permitted target even if it uses the same model IDs.
          if (!listbox || listbox.getAttribute('role') !== 'listbox' ||
              !popup || !popup.querySelector('input[type="text"]')) continue;
          done.push(coreList);
        }
      }
      if (!done.length && activeCatalogueKey === 'official') {
        restoreProviderRows();
      }
      for (var t = 0; t < done.length; t++) {
        var list = done[t];
        var rows = list.querySelectorAll(':scope > button[role="option"]');
        var firstType = null, firstModel = null, hasType = false;
        for (var i = 0; i < rows.length; i++) {
          var span = rows[i].querySelector('[data-model-id]');
          if (!span) continue;
          var wire = span.getAttribute('data-model-id') || '';
          if (wire.indexOf(PREFIX) === 0) {
            hasType = true;
            if (!firstType) firstType = rows[i];
          } else if (wire === 'auto' || wire === 'auto:jev') {
            rows[i].setAttribute('data-kiro-byo-crew11-auto', '1');
            if (!rows[i].hasAttribute('inert')) { rows[i].setAttribute('inert', ''); rows[i].setAttribute('data-kiro-byo-owned-inert', '1'); }
            if (!rows[i].hasAttribute('aria-hidden')) { rows[i].setAttribute('aria-hidden', 'true'); rows[i].setAttribute('data-kiro-byo-owned-hidden', '1'); }
          } else if (!firstModel && (hasType || activeCatalogueKey === 'byo:core') &&
                     Object.prototype.hasOwnProperty.call(providerGroupsById, wire)) {
            firstModel = rows[i];
          }
        }
        if (firstType) {
          var firstId = firstType.querySelector('[data-model-id]').getAttribute('data-model-id');
          var names = label(firstId);
          var groupTitle = (names && names.group) || '形态 · 可手动切换';
          firstType.setAttribute('data-kiro-byo-crew11-type-first', '1');
          firstType.setAttribute('data-kiro-byo-crew11-group-label',
            groupTitle.replace(/\s*·\s*/, '·').replace(/^「|」$/g, ''));
        }
        // Only the conversation picker hides wire captions. Never change the
        // model ID attribute, Type description, checkmark or Settings pickers.
        for (var t2 = 0; t2 < rows.length; t2++) {
          var typeWire = modelWire(rows[t2]);
          if (typeWire.indexOf(PREFIX) === 0) {
            hideTypeWireCaption(rows[t2], typeWire);
            localizeGaiaPickerDescription(rows[t2], typeWire);
          } else if (Object.prototype.hasOwnProperty.call(providerGroupsById, typeWire)) {
            hideModelWireCaption(rows[t2], typeWire);
          }
        }
        if (firstModel) firstModel.setAttribute('data-kiro-byo-crew11-model-first', '1');
        syncProviderGroups(list, rows, document.querySelector('[data-testid="composer-model-chip"]'));
      }
      // During a text search Crew filters out Types as well as concrete
      // rows. Keep grouping filtered results in the original picker only.
      if (!done.length && activeCatalogueKey && activeCatalogueKey.indexOf('byo:') === 0 &&
          groupList && groupList.isConnected) {
        syncProviderGroups(groupList,
          groupList.querySelectorAll(':scope > button[role="option"]'),
          document.querySelector('[data-testid="composer-model-chip"]'));
      }
    }
    // Crew 0.11 Mate 2.0 uses one shared ModelField -> SimpleSelect for both
    // NewCrewmateDialog and CrewEditorModal. It has a stable uiLocation seam,
    // unlike SettingsSelect. Keep the underlying Radix option value untouched.
    // In Crew Mate model selectors show the concise Type label; the wire ID
    // and the meaningful "继承" (inherit) option remain unchanged.
    function mateLabelLeaves(root) {
      if (!root) return;
      var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      var n;
      while ((n = walker.nextNode())) {
        if (n.parentElement && n.parentElement.closest &&
            n.parentElement.closest('script,style,pre,code,textarea,input,[contenteditable]')) continue;
        exactMateLabel(n);
      }
    }
    function exactMateLabel(node) {
      if (!node || node.nodeType !== 3) return;
      var raw = node.nodeValue || '';
      var trimmed = raw.trim();
      var names = label(trimmed);
      if (names) node.nodeValue = raw.replace(trimmed, names.short);
    }
    // The native no-effort explanation is a sibling of the model trigger,
    // not a dropdown label. Restrict this adapter to that exact UI sentence
    // within the field; never rewrite arbitrary assistant/user prose.
    function mateEffortHintLabels(trigger) {
      var root = trigger.closest && trigger.closest('[data-testid="next-general-model"]') || trigger.parentElement;
      for (var depth = 0; root && root !== document.body && depth < 4; depth++, root = root.parentElement) {
        var controls = root.querySelectorAll('[data-ui-location="agents.model"]');
        if (controls.length !== 1) break;
        var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        var n;
        while ((n = walker.nextNode())) {
          if (!safeTextNode(n)) continue;
          var raw = n.nodeValue || '';
          var text = (n.parentElement.textContent || '').trim();
          if (!n.parentElement.closest('[data-testid="next-model-uses-line"],[data-testid="next-model-runs-instead"],[data-testid="next-model-pin-unserved"]') && !/^(?:kiro-byo-type:|byo:)[a-z0-9_-]+:[a-z0-9_-]+\s*(?:不接受推理强度|does not (?:accept|support) (?:reasoning )?effort|doesn't (?:accept|support) (?:reasoning )?effort)/i.test(text)) continue;
          var display = replaceWire(raw, true);
          if (display !== raw) n.nodeValue = display;
        }
      }
    }
    function mateLabels() {
      var triggers = document.querySelectorAll('[data-ui-location="agents.model"]');
      for (var i = 0; i < triggers.length; i++) {
        var trigger = triggers[i];
        var role = trigger.getAttribute('role');
        if (role !== 'combobox' && trigger.tagName !== 'SELECT') continue;
        // Closed selection label, plus touch-native <option> text.
        mateLabelLeaves(trigger);
        mateEffortHintLabels(trigger);
        if (trigger.tagName === 'SELECT') continue;
        // Radix renders choices in a body portal. Match only the listbox whose
        // ID belongs to THIS open Mate picker; never blanket-edit all portals.
        if (trigger.getAttribute('aria-expanded') !== 'true') continue;
        var listId = trigger.getAttribute('aria-controls');
        var listbox = listId && document.getElementById(listId);
        if (!listbox || listbox.getAttribute('role') !== 'listbox') continue;
        var choices = listbox.querySelectorAll('[role="option"]');
        for (var c = 0; c < choices.length; c++) mateLabelLeaves(choices[c]);
      }
    }
    // Settings -> Chat -> Model uses two separate components, not the shared
    // conversation ModelDropdownList. Keep Auto in Settings (Crew's global
    // fallback), preserve <option>.value and React's onChange model identity.
    // RC1's shipped translation keys (not arbitrary string substring matches).
    var defaultFieldNames = /^(默认模型|Default Model|Standardmodell|Modèle par défaut|Modelo predeterminado|デフォルトモデル|기본 모델|Modelo padrão|Модель по умолчанию|Modello predefinito|डिफ़ॉल्ट मॉडल|ডিফল্ট মডেল)$/i;
    var selectableFieldNames = /^(可选模型|Selectable Models|Auswählbare Modelle|Modèles sélectionnables|Modelos seleccionables|選択可能なモデル|선택 가능한 모델|Modelos selecionáveis|Модели в списке выбора|Modelli selezionabili|चुनने योग्य मॉडल|নির্বাচনযোগ্য মডেল)$/i;
    // Background model is another single-value SettingsSelect, not a
    // selectable-models checkbox list. Keep native Auto and underlying IDs.
    var backgroundFieldNames = /^(后台模型|後台模型|背景模型|Background Model|Background model|バックグラウンドモデル|백그라운드 모델)$/i;
    var settingsDefaultActive = false;
    // Some Crew RCs render the background-model field as a plain label +
    // SettingsSelect, without data-setting-label. Infer only a small field
    // with exactly one combobox; never broaden to the whole Settings page.
    function inferredBackgroundFields() {
      var labels = document.querySelectorAll('label,h3,h4,span,p');
      var fields = [];
      for (var i = 0; i < labels.length; i++) {
        if (!backgroundFieldNames.test((labels[i].textContent || '').trim())) continue;
        var parent = labels[i].parentElement;
        for (var depth = 0; depth < 4 && parent && parent !== document.body; depth++) {
          var controls = parent.querySelectorAll('[role="combobox"],select');
          if (controls.length === 1) {
            if (fields.indexOf(parent) < 0) fields.push(parent);
            break;
          }
          if (controls.length > 1) break;
          parent = parent.parentElement;
        }
      }
      return fields;
    }
    function settingField(node, re) {
      var field = node && node.closest && node.closest('[data-setting-label]');
      if (field && re.test(field.getAttribute('data-setting-label') || '')) return field;
      if (re !== backgroundFieldNames || !node) return null;
      var inferred = inferredBackgroundFields();
      for (var i = 0; i < inferred.length; i++) {
        if (inferred[i].contains(node)) return inferred[i];
      }
      return null;
    }
    function exactLabel(node, full) {
      if (!node || node.nodeType !== 3) return;
      var raw = node.nodeValue || '';
      var trimmed = raw.trim();
      var names = label(trimmed);
      if (names) node.nodeValue = raw.replace(trimmed, full ? names.full : names.short);
    }
    function settingsLabels() {
      // Collapsed default-model trigger (and native touch <select> options).
      var fields = Array.prototype.slice.call(document.querySelectorAll('[data-setting-label]'));
      var inferred = inferredBackgroundFields();
      for (var i = 0; i < inferred.length; i++) if (fields.indexOf(inferred[i]) < 0) fields.push(inferred[i]);
      for (var f = 0; f < fields.length; f++) {
        var fieldLabel = fields[f].getAttribute('data-setting-label') || '';
        if (!defaultFieldNames.test(fieldLabel) && !backgroundFieldNames.test(fieldLabel) &&
            inferred.indexOf(fields[f]) < 0) continue;
        var choices = fields[f].querySelectorAll('[role="combobox"], select, option');
        for (var c = 0; c < choices.length; c++) {
          var walker = document.createTreeWalker(choices[c], NodeFilter.SHOW_TEXT);
          var n;
          while ((n = walker.nextNode())) exactLabel(n, true);
        }
      }
      // Radix portalled default-model options: process only while its trigger
      // opened the list (not other popovers which happen to contain Type ids).
      if (settingsDefaultActive) {
        var optionRows = document.querySelectorAll('[role="listbox"] [role="option"]');
        for (var r = 0; r < optionRows.length; r++) {
          var it = document.createTreeWalker(optionRows[r], NodeFilter.SHOW_TEXT);
          var text;
          while ((text = it.nextNode())) exactLabel(text, true);
        }
      }
      // MultiSelect has native checkbox keys in an isolated role=group. Only
      // change its text/accessible name; toggling remains value-keyed in React.
      var groups = document.querySelectorAll('[role="group"][aria-label]');
      for (var g = 0; g < groups.length; g++) {
        if (!selectableFieldNames.test(groups[g].getAttribute('aria-label') || '')) continue;
        var rows = groups[g].querySelectorAll('[data-multi-select-option]');
        for (var o = 0; o < rows.length; o++) {
          var input = rows[o].querySelector('input[aria-label],button[aria-label]');
          if (input) {
            var raw = input.getAttribute('aria-label') || '';
            var names = label(raw);
            if (names) input.setAttribute('aria-label', names.full);
          }
          var spans = rows[o].querySelectorAll('span');
          for (var j = 0; j < spans.length; j++) {
            if (spans[j].childNodes.length === 1 && spans[j].firstChild.nodeType === 3)
              exactLabel(spans[j].firstChild, true);
          }
        }
      }
    }
    document.addEventListener('pointerdown', function(evt) {
      settingsDefaultActive = !!(settingField(evt.target, defaultFieldNames) ||
        settingField(evt.target, backgroundFieldNames));
      if (evt.target && evt.target.closest && evt.target.closest('[role="listbox"]'))
        cancelSelectedScroll();
      else composerTrigger(evt);
    }, true);
    document.addEventListener('focusin', function(evt) {
      if (settingField(evt.target, defaultFieldNames) ||
          settingField(evt.target, backgroundFieldNames)) settingsDefaultActive = true;
    }, true);
    function replaceWire(text, pickShort) {
      return text.replace(/(?:kiro-byo-type:|byo:)[a-z0-9_-]+:[a-z0-9_-]+/g, function(wire) {
        var names = label(wire);
        return names ? (pickShort ? names.short : names.full) : wire;
      });
    }
    // The conversation pin action is compact like the model rows, but the
    // selected chat chip uses the same short Type label.
    // Find the actual action (not a generic occurrence of a Type name). Do
    // not touch the model row, any option value or the action's click handler.
    var pinActionWords = /(置顶|置頂|pin|ピン留め|고정)/i;
    function pinActionLabels() {
      var chip = document.querySelector('[data-testid="composer-model-chip"]');
      if (!chip || chip.getAttribute('aria-expanded') === 'false') return;
      var typeSpan = document.querySelector('button[role="option"] [data-model-id^="' + PREFIX + '"]');
      if (!typeSpan) return;
      var typeRow = typeSpan.closest('button[role="option"]');
      var popup = typeRow && typeRow.closest('[data-radix-popper-content-wrapper],[data-side],[role="dialog"],[role="menu"]');
      // If the RC lacks an explicit portal seam, require a close common
      // ancestor with the Type list. Never scan actions across the page.
      function inSamePopup(action) {
        if (popup) return popup.contains(action);
        var parent = typeRow && typeRow.parentElement;
        for (var depth = 0; depth < 4 && parent && parent !== document.body; depth++) {
          if (parent.contains(action)) return true;
          parent = parent.parentElement;
        }
        return false;
      }
      var actions = document.querySelectorAll('button:not([role="option"]),[role="menuitem"],[role="button"]');
      for (var a = 0; a < actions.length; a++) {
        var action = actions[a];
        if (!inSamePopup(action) || !pinActionWords.test(action.textContent || '')) continue;
        if (action.closest('[data-setting-label],[data-ui-location="agents.model"]')) continue;
        var walker = document.createTreeWalker(action, NodeFilter.SHOW_TEXT);
        var node;
        while ((node = walker.nextNode())) {
          if (!node.nodeValue) continue;
          var text = node.nodeValue;
          Object.keys(LABELS).forEach(function (wire) {
            var names = label(wire);
            if (names && text.includes(names.full))
              text = text.split(names.full).join(names.short);
          });
          if (text !== node.nodeValue) node.nodeValue = text;
        }
      }
    }
    // Developer telemetry is a read-only view. Turn a *whole* wire-ID text
    // leaf into its full label only when the telemetry heading is present.
    // Never rewrite persisted metrics, JSON, logs, user messages or IDs.
    var telemetryTitles = /^(遥测|遙測|Telemetry|テレメトリー|텔레메트리)$/i;
    function telemetryLabels() {
      var headings = document.querySelectorAll('h1,h2,[role="heading"]');
      var heading = null;
      for (var i = 0; i < headings.length; i++) {
        if (telemetryTitles.test((headings[i].textContent || '').trim())) {
          heading = headings[i]; break;
        }
      }
      if (!heading) return;
      var root = heading.closest('main,[role="main"]') || document.body;
      var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      var node;
      while ((node = walker.nextNode())) {
        if (!safeTextNode(node)) continue;
        var raw = node.nodeValue || '';
        var trimmed = raw.trim();
        if (!TYPE.test(trimmed)) continue;
        var names = label(trimmed);
        if (names) node.nodeValue = raw.replace(trimmed, names.full);
      }
    }
    // Crew's Agent Harness picker may show the stable backend ID as a label.
    // Decorate ONLY the exact label attached to a radio with value kiro-byo.
    // Do not rename the ACP backend, app slug, model IDs, history or messages.
    function harnessBrandName() {
      var controls = document.querySelectorAll(
        'input[type="radio"][value="kiro-byo"], [role="radio"][value="kiro-byo"], [role="radio"][data-value="kiro-byo"]');
      for (var i = 0; i < controls.length; i++) {
        var control = controls[i];
        var candidates = [];
        if (control.labels) for (var k = 0; k < control.labels.length; k++)
          candidates.push(control.labels[k]);
        var nearest = control.closest && control.closest('label,[role="radio"]');
        if (nearest) candidates.push(nearest);
        if (control.parentElement) candidates.push(control.parentElement);
        if (control.parentElement && control.parentElement.parentElement)
          candidates.push(control.parentElement.parentElement);
        for (var j = 0; j < candidates.length; j++) {
          var root = candidates[j];
          if (!root || root.closest('pre,code,textarea,[contenteditable],.prose,.markdown,.msg,[data-testid*="message"]')) continue;
          // Do not reach a section containing multiple backend choices.
          var radios = root.querySelectorAll('input[type="radio"],[role="radio"]');
          var rootIsRadio = root.matches && root.matches('input[type="radio"],[role="radio"]');
          if (radios.length + (rootIsRadio ? 1 : 0) !== 1) continue;
          var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
          var node;
          var changed = false;
          while ((node = walker.nextNode())) {
            if (!safeTextNode(node) || (node.nodeValue || '').trim() !== 'kiro-byo') continue;
            node.nodeValue = node.nodeValue.replace('kiro-byo', 'Kiro BYO');
            changed = true;
          }
          if (changed) break;
        }
      }
    }
    // Settings > Agent Harness: BYO goes immediately after the two Kiro harnesses.
    // The actual Crew 0.13 settings panel can have a normal block list, not
    // just the flex/one-column grid used by our old simulated dashboard test.
    // Order ONLY a verified single-choice card list. Never reparent React nodes,
    // change ACP values, or touch other forms/chat and nested option lists.
    function harnessThirdPosition() {
      var controlSelector = 'input[type="radio"], [role="radio"]';
      function wireOfControl(control) {
        if (!control) return '';
        var wire = (control.getAttribute('value') || control.getAttribute('data-value') || '').trim().toLowerCase();
        return wire;
      }
      function optionInfo(row) {
        if (!row || !row.querySelectorAll) return null;
        var radios = Array.prototype.slice.call(row.querySelectorAll(controlSelector));
        if (row.matches && row.matches(controlSelector)) radios.unshift(row);
        // Accept verified Crew custom radio cards without an exposed wire value.
        // An option must still contain an interactive control.
        var labelText = (row.textContent || '').replace(/\s+/g, ' ').trim();
        var interactive = row.querySelector('button,label,[role="radio"],input[type="radio"]');
        if (radios.length > 1 || (!radios.length && !interactive)) return null;
        var control = radios[0] || interactive;
        var wire = radios.length ? wireOfControl(radios[0]) : '';
        // Some Crew releases expose the visible label but retain different
        // internal Kiro CLI values. Only exact, unique labels are accepted.
        var key = wire === 'kas' || wire === 'kiro' || wire === 'kiro-byo' ? wire : '';
        if (!key && /^Kiro Agent(?:\s|$)/i.test(labelText)) key = 'kas';
        if (!key && /^Kiro CLI(?:\s|$)/i.test(labelText)) key = 'kiro';
        if (!key && /^Kiro BYO(?:\s|$)/i.test(labelText)) key = 'kiro-byo';
        return {wire:wire, key:key, control:control, labelKey:labelText.slice(0,120), node:row};
      }
      var targets = Array.prototype.slice.call(document.querySelectorAll(
        'input[type="radio"][value="kiro-byo"], [role="radio"][value="kiro-byo"], [role="radio"][data-value="kiro-byo"]'));
      // Some Crew releases show a custom option with no value attribute.
      // Limit fallback to exact label beginnings in interactive rows.
      if (!targets.length) {
        var candidates = document.querySelectorAll('label,button,[role="radio"]');
        for (var ci = 0; ci < candidates.length && ci < 250; ci++) {
          var candidate = candidates[ci];
          if (candidate.closest('pre,code,textarea,.prose,.markdown,.msg,[data-testid*="message"]')) continue;
          if (/^Kiro BYO(?:\s|$)/i.test((candidate.textContent || '').replace(/\s+/g,' ').trim()))
            targets.push(candidate);
        }
      }
      for (var t = 0; t < targets.length; t++) {
        var row = targets[t];
        for (var depth = 0; row && row.parentElement && depth < 12; depth++, row = row.parentElement) {
          var parent = row.parentElement;
          if (!parent.children || parent.children.length < 3 || parent.children.length > 40) continue;
          var rows = Array.prototype.slice.call(parent.children);
          var found = {}, unique = {}, choiceCount = 0, invalid = false;
          for (var i = 0; i < rows.length; i++) {
            var info = optionInfo(rows[i]);
            if (!info) { invalid = true; break; }
            // At the common parent every child must be a single harness card;
            // reject unrelated blocks, headers or compound preference editors.
            var value = info.wire || info.key || ("label:" + info.labelKey);
            if (!value || unique[value]) { invalid = true; break; }
            unique[value] = true;
            choiceCount++;
            if (info.key) {
              if (found[info.key]) { invalid = true; break; }
              found[info.key] = info.node;
            }
          }
          if (invalid || choiceCount !== rows.length || !found.kas || !found.kiro || !found['kiro-byo']) continue;
          // Only accept a true vertical stack, never a genuine multi-column
          // form or a table whose layout/order would be unsafe to override.
          var style = window.getComputedStyle && window.getComputedStyle(parent);
          if (!style) continue;
          var display = style.display;
          var columnFlex = /^(flex|inline-flex)$/.test(display) && style.flexDirection === 'column';
          var grid = /^(grid|inline-grid)$/.test(display);
          var singleColumnGrid = grid && (style.gridTemplateColumns || '').trim().split(/\s+/).length === 1;
          var blockStack = /^(block|flow-root)$/.test(display);
          var rowFlexStack = false;
          if (/^(flex|inline-flex)$/.test(display) && !columnFlex) {
            rowFlexStack = rows.every(function(node, idx) {
              if (idx === 0) return true;
              var prev = rows[idx - 1].getBoundingClientRect();
              var current = node.getBoundingClientRect();
              return current.top > prev.top && Math.abs(current.left - prev.left) < 12;
            });
          }
          if (!columnFlex && !singleColumnGrid && !blockStack && !rowFlexStack) continue;
          // Do not defeat independent host/client order customizations.
          for (var j = 0; j < rows.length; j++) {
            var otherOrder = rows[j].style && rows[j].style.getPropertyValue('order') || '';
            if (otherOrder && rows[j].getAttribute('data-kiro-byo-harness-order') === null) return;
          }
          if (blockStack || rowFlexStack) {
            parent.style.setProperty('display', 'flex', 'important');
            parent.style.setProperty('flex-direction', 'column', 'important');
            parent.style.setProperty('align-items', 'stretch', 'important');
            parent.setAttribute('data-kiro-byo-harness-vertical-list', '1');
          }
          [['kas', -3], ['kiro', -2], ['kiro-byo', -1]].forEach(function(entry) {
            var node = found[entry[0]];
            node.style.setProperty('order', String(entry[1]), 'important');
            node.setAttribute('data-kiro-byo-harness-order', entry[0]);
          });
          parent.setAttribute('data-kiro-byo-harness-sorted', '1');
          return;
        }
      }
    }
    // Only host-owned message metadata, never a generic message container.
    function messageMetadataLabels() {
      var roots = document.querySelectorAll('[data-testid="turn-model"],[data-testid="message-model"],[data-testid="message-model-label"],[data-testid="message-metadata"],[data-testid="message-footer"],[data-testid="assistant-message-footer"],[data-testid="message-meta"],[data-testid="assistant-message-metadata"],.msg footer,[data-testid="assistant-message"] footer');
      for (var i = 0; i < roots.length; i++) {
        var root = roots[i];
        if (root.closest('script,style,pre,code,textarea,input,[contenteditable],.prose,.markdown,[role="textbox"]')) continue;
        if (root.closest('[data-testid="turn-model"]') !== root && root.closest('[role="log"]')) continue;
        var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        var node;
        while ((node = walker.nextNode())) {
          if (!node.parentElement || node.parentElement.closest('pre,code,textarea,input,[contenteditable],.prose,.markdown,[role="textbox"]')) continue;
          var raw = node.nodeValue || '';
          var wire = raw.trim();
          // RC1 AssistantMessage renders the model and middle dot in the
          // same span. Only the verified turn-model seam permits that suffix.
          var turnModel = node.parentElement.closest('[data-testid="turn-model"]');
          var candidate = turnModel ? wire.replace(/\s*·$/, '') : wire;
          var names = label(candidate);
          if (names) node.nodeValue = raw.replace(candidate, names.short);
        }
      }
    }
    function safeLabelElement(el) {
      return el && !el.closest('script,style,pre,code,textarea,input,[contenteditable],.prose,.markdown,.msg,[data-testid*="message"],[role="textbox"],[role="log"],.log,option:not([value])');
    }
    function safeTextNode(node) {
      if (!node || node.nodeType !== 3 || !node.parentElement) return false;
      var el = node.parentElement;
      return safeLabelElement(el);
    }
    // The composer alone uses the official Type name, without a brand prefix.
    // Accept raw IDs and already-shortened full captions from earlier bridges.
    function composerLabel(raw, wire) {
      var display = replaceWire(raw, true);
      var trimmed = display.trim();
      var current = label(wire || '');
      if (current && trimmed === current.full) return display.replace(trimmed, current.short);
      var keys = Object.keys(LABELS);
      for (var k = 0; k < keys.length; k++) {
        var names = label(keys[k]);
        if (names && trimmed === names.full) return display.replace(trimmed, names.short);
      }
      return display;
    }
    function visibleLabels() {
      // A live composer, status readout and model menu are only UI while the
      // BYO-selected chat is present. Never rewrite a user message or code.
      var chip = document.querySelector('[data-testid="composer-model-chip"]');
      if (chip) {
        var wire = chip.getAttribute('data-model-id') || '';
        var text = chip.querySelector('span.truncate') || chip;
        var chipWalker = document.createTreeWalker(text, NodeFilter.SHOW_TEXT);
        var chipNode;
        while ((chipNode = chipWalker.nextNode())) {
          if (!safeTextNode(chipNode)) continue;
          var raw = chipNode.nodeValue || '';
          var display = composerLabel(raw, wire);
          if (display !== raw) chipNode.nodeValue = display;
        }
        ['title', 'aria-label'].forEach(function (attr) {
          var raw = chip.getAttribute(attr) || '';
          var display = composerLabel(raw, wire);
          if (display !== raw) chip.setAttribute(attr, display);
        });
      }
      // Model names occur in Knowledge, Bot, task and Settings pages even
      // when no composer exists. Only exact wire labels or known UI controls.
      var controls = '[data-model-id], [role="option"], [role="combobox"], [role="status"], footer, [data-testid*="status"], button, option[value], [data-setting-label]';
      var walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      var node;
      while ((node = walker.nextNode())) {
        if (!safeTextNode(node)) continue;
        var raw = node.nodeValue || '';
        if (!TYPE.test(raw.trim()) && (raw.length > 160 || !node.parentElement.closest(controls))) continue;
        var full = replaceWire(raw, false);
        if (full !== raw) node.nodeValue = full;
      }
      var labels = document.querySelectorAll('[title], [aria-label]');
      for (var i = 0; i < labels.length; i++) {
        var el = labels[i];
        if (!safeLabelElement(el)) continue;
        ['title', 'aria-label'].forEach(function(attr) {
          var raw = el.getAttribute(attr) || '';
          if (!TYPE.test(raw.trim()) && (raw.length > 160 || !el.closest(controls))) return;
          var full = replaceWire(raw, false);
          if (full !== raw) el.setAttribute(attr, full);
        });
      }
    }
    // A model selected near the end of a long BYO catalogue must be visible
    // when the composer picker opens again. Radix/Crew can mount its portal
    // after pointerdown and can reuse a mounted portal between openings. Only
    // scroll that picker's own overflow viewport; never the page or Settings.
    var pendingSelectedScroll = false;
    var selectedScrollGeneration = 0;
    function cancelSelectedScroll() {
      pendingSelectedScroll = false;
      selectedScrollGeneration++;
    }
    function requestSelectedScroll() {
      // Crew can restore a previously cached scroll offset or render its model
      // rows *after* our initial RAF. Revalidate briefly during opening, but
      // never keep observing/repositioning once the user interacts with it.
      pendingSelectedScroll = true;
      var generation = ++selectedScrollGeneration;
      schedule();
      if (typeof window.setTimeout === 'function') {
        [60, 180, 320].forEach(function(delay, index) {
          window.setTimeout(function() {
            if (!pendingSelectedScroll || generation !== selectedScrollGeneration) return;
            alignSelectedInPicker();
            if (index === 2) cancelSelectedScroll();
          }, delay);
        });
      }
    }
    function scrollHost(row) {
      for (var el = row.parentElement, depth = 0;
           el && el !== document.body && depth < 10;
           el = el.parentElement, depth++) {
        if (el.clientHeight <= 0 || el.scrollHeight <= el.clientHeight + 2) continue;
        var style = window.getComputedStyle ? window.getComputedStyle(el) : null;
        var overflow = style && style.overflowY || '';
        if (/^(auto|scroll|overlay)$/.test(overflow) ||
            el.hasAttribute && el.hasAttribute('data-radix-scroll-area-viewport')) return el;
      }
      return null;
    }
    function selectedRow(rows, chip) {
      if (!chip) return null;
      var nameNode = chip.querySelector('span.truncate');
      var chipName = nameNode && (nameNode.textContent ||
        nameNode.firstChild && nameNode.firstChild.nodeValue || '').trim();
      var wire = chip.getAttribute('data-model-id') || '';
      // Exact wire identity takes precedence over any shared display label.
      for (var i = 0; i < rows.length; i++) {
        var id = modelWire(rows[i]);
        if (id && id === wire) return rows[i];
      }
      for (var i = 0; i < rows.length; i++) {
        var id = modelWire(rows[i]);
        if (id && id === chipName) return rows[i];
      }
      // RC1 native option buttons use aria-selected for the actual active ID.
      var checked = [];
      for (var j = 0; j < rows.length; j++) {
        if (rows[j].getAttribute('data-state') === 'checked' ||
            rows[j].getAttribute('data-selected') === 'true' ||
            rows[j].getAttribute('aria-selected') === 'true') checked.push(rows[j]);
      }
      if (checked.length === 1) return checked[0];
      var matched = null, count = 0;
      for (var k = 0; k < rows.length; k++) {
        var span = rows[k].querySelector('[data-model-id]');
        if (!span) continue;
        var names = label(modelWire(rows[k]));
        var rowName = String(span.textContent || '').trim();
        if (chipName && (chipName === rowName || names &&
            (chipName === names.full || chipName === names.short))) {
          matched = rows[k]; count++;
        }
      }
      return count === 1 ? matched : null;
    }
    function alignSelectedInPicker() {
      if (!pendingSelectedScroll) return;
      var chip = document.querySelector('[data-testid="composer-model-chip"]');
      if (!chip) return;
      // A Settings picker can coexist with an inactive composer on the page.
      if (chip.getAttribute('aria-expanded') === 'false') return;
      var types = document.querySelectorAll('button[role="option"] [data-model-id^="' + PREFIX + '"]');
      var visited = [];
      for (var t = 0; t < types.length; t++) {
        var typeRow = types[t].closest('button[role="option"]');
        var list = typeRow && typeRow.parentElement;
        if (!list || visited.indexOf(list) !== -1) continue;
        visited.push(list);
        var rows = list.querySelectorAll(':scope > button[role="option"]');
        var target = selectedRow(rows, chip);
        if (!target || !target.getBoundingClientRect) continue;
        // A cached but closed Radix portal can remain in the DOM.
        var bounds = target.getBoundingClientRect();
        if (!bounds.height) continue;
        var host = scrollHost(target);
        if (!host) continue;
        var frame = host.getBoundingClientRect();
        var maxScroll = Math.max(0, host.scrollHeight - host.clientHeight);
        // For a selected Mode Type, show the whole Type group from its top.
        // Centering Multi while it is already visible can preserve Crew's
        // previous scroll offset and cut off the group heading. Reset only
        // once on open (never during ordinary wheel/manual scrolling).
        if (target.querySelector('[data-model-id^="' + PREFIX + '"]')) {
          host.scrollTop = 0;
          // Small viewports may not fit all Types. Keep the selected Type
          // visible using the smallest necessary adjustment, not centering.
          var typeBounds = target.getBoundingClientRect();
          if (typeBounds.bottom > frame.bottom - 6)
            host.scrollTop = Math.min(maxScroll, typeBounds.bottom - frame.bottom + 6);
          return;
        }
        // Concrete models still open at their own selected row, including
        // the last entry of a long catalogue.
        // Crew's native ModelDropdownList mounts with block:center.
        // Repeat only during the brief opening window (never after a wheel
        // or touch event) because group headings change list geometry.
        var delta = (bounds.top + bounds.bottom - frame.top - frame.bottom) / 2;
        host.scrollTop = Math.max(0, Math.min(maxScroll, host.scrollTop + delta));
        return;
      }
    }
    // Opening via pointer or keyboard may reuse the same portal: a DOM mount
    // observer alone cannot notice that. A second animation frame ensures the
    // existing group captions and list geometry are calculated before scroll.
    function composerTrigger(evt) {
      var target = evt.target;
      var chip = target && target.closest && target.closest('[data-testid="composer-model-chip"]');
      if (!chip) return;
      if (chip.getAttribute('aria-expanded') === 'true') { cancelSelectedScroll(); return; }
      if (evt.type === 'keydown' && evt.key !== 'Enter' && evt.key !== ' ') return;
      searchActive = false;
      requestSelectedScroll();
      // Core has no Type rows to wake the old picker observer.
      if (activeCatalogueKey === 'byo:core') schedule();
      // BYO's dynamic connection metadata may arrive after Crew first paints
      // the dropdown. Refresh once through the existing catalogue path.
      if (!Object.keys(providerGroupsById).length) void checkModeCatalogue();
    }
    document.addEventListener('keydown', function(evt) {
      if (evt.target && evt.target.closest && evt.target.closest('[role="listbox"]'))
        cancelSelectedScroll();
      else composerTrigger(evt);
    }, true);
    // Give the user control after opening; never fight manual scroll.
    ['wheel', 'touchstart'].forEach(function(eventName) {
      document.addEventListener(eventName, function(evt) {
        if (evt.target && evt.target.closest && evt.target.closest('[role="listbox"]'))
          cancelSelectedScroll();
      }, true);
    });
    function apply() {
      queued = false;
      menuLabels(); decorateConversationPickers(); mateLabels(); settingsLabels();
      pinActionLabels(); telemetryLabels(); messageMetadataLabels(); visibleLabels(); harnessBrandName(); harnessThirdPosition();
      if (pendingSelectedScroll) (window.requestAnimationFrame || function(fn){ return window.setTimeout(fn, 0); })(alignSelectedInPicker);
    }
    function schedule() {
      if (queued) return;
      queued = true;
      (window.requestAnimationFrame || function(fn){ return window.setTimeout(fn, 0); })(apply);
    }
    function hasFullTypeName(text) {
      return Object.keys(LABELS).some(function(wire) {
        return !!(LABELS[wire] && text.includes(LABELS[wire].full));
      });
    }
    function relevant(record) {
      if (record.type === 'characterData') {
        var node = record.target;
        // If React reuses a previously hidden caption for new text, restore it.
        if (node.parentElement && node.parentElement.closest &&
            node.parentElement.closest('[data-kiro-byo-type-wire-caption]')) return true;
        return !!(node.nodeValue &&
          ((node.nodeValue.includes(PREFIX) || node.nodeValue.includes("byo:")) || hasFullTypeName(node.nodeValue) ||
           node.nodeValue.trim() === 'kiro-byo'));
      }
      if (record.type === 'attributes') {
        var el = record.target;
        var value = el.getAttribute(record.attributeName) || '';
        return value.includes(PREFIX) || value.includes("byo:") || value === 'kiro-byo' ||
          (record.attributeName === 'data-model-id' && el.closest &&
           el.closest('button[role="option"]') &&
           !!el.closest('button[role="option"]').querySelector('[data-kiro-byo-type-wire-caption]')); 
      }
      // textContent replacement produces childList, not characterData.
      if (record.target && record.target.closest &&
          record.target.closest('[data-kiro-byo-type-wire-caption]')) return true;
      for (var i = 0; i < record.addedNodes.length; i++) {
        var item = record.addedNodes[i];
        if (item.nodeType === 3 && (/(?:kiro-byo-type:|byo:)/.test(item.nodeValue || '') ||
            hasFullTypeName(item.nodeValue || ''))) return true;
        if (item.nodeType === 1) {
          if (groupList && groupList.contains && groupList.contains(item) &&
              item.querySelector && item.querySelector('[data-model-id]')) return true;
          if ((/(?:kiro-byo-type:|byo:)/.test(item.textContent || '')) || hasFullTypeName(item.textContent || '') ||
              (item.textContent || '').includes('kiro-byo')) return true;
          // The Settings row can already say "Kiro BYO" before this bridge loads.
          // Observe its stable radio value instead of requiring raw ID text.
          if (item.matches && item.matches('input[type="radio"][value="kiro-byo"], [role="radio"][value="kiro-byo"], [role="radio"][data-value="kiro-byo"]')) return true;
          if (item.querySelector && item.querySelector('input[type="radio"][value="kiro-byo"], [role="radio"][value="kiro-byo"], [role="radio"][data-value="kiro-byo"]')) return true;
          // Later Crew RCs may render "Sky Type" immediately, keeping the
          // namespaced wire key only in data-model-id. Observe that attribute
          // on newly mounted picker rows so their group captions are restored.
          if (item.matches && item.matches('[data-model-id^="' + PREFIX + '"]')) { if (!searchActive) requestSelectedScroll(); return true; }
          if (item.querySelector && item.querySelector('[data-model-id^="' + PREFIX + '"]')) { if (!searchActive) requestSelectedScroll(); return true; }
          if (activeCatalogueKey === 'byo:core' &&
              document.querySelector('[data-testid="composer-model-chip"]')) {
            var concreteNodes = item.matches && item.matches('[data-model-id]') ? [item] :
              item.querySelectorAll ? item.querySelectorAll('[data-model-id]') : [];
            for (var j = 0; j < concreteNodes.length; j++) {
              if (Object.prototype.hasOwnProperty.call(providerGroupsById,
                  concreteNodes[j].getAttribute('data-model-id') || '')) return true;
            }
          }
        }
      }
      return false;
    }
    // A mode change happens inside the BYO App, not Crew's React tree.
    // Notify Crew's normal focus/visibility refetch lifecycle instead of
    // mutating React-owned DOM rows, model IDs or the QueryClient internals.
    function onModeCatalogueChanged() {
      // Crew owns the React Query cache. This is only an advisory wake-up;
      // a standalone fetch cannot update React's stored models.
      document.dispatchEvent(new Event('visibilitychange'));
      window.dispatchEvent(new Event('focus'));
      schedule();
      void checkModeCatalogue();
    }

    // The BYO App may be sandboxed in an iframe, a separate WebView, or a
    // partitioned storage context. DOM events and BroadcastChannel are not a
    // reliable transport into Crew's React Query cache. Poll the HOST's own
    // authoritative /api/models endpoint instead. This is source-constrained
    // to the Crew 0.11 dashboard; do not modify model IDs or React internals.
    var lastCatalogueVersion = null;
    var lastCapabilityVersion = null;
    var pendingCatalogueKey = null;
    var pendingCatalogueVersion = null;
    var modeCheckBusy = false;
    var reloadCheckBusy = false;
    function activeModeFromModels(rows) {
      if (!Array.isArray(rows)) return null;
      var found = null;
      for (var i = 0; i < rows.length; i++) {
        var key = rows[i] && (rows[i].model_name || rows[i].name);
        var match = TYPE.exec(String(key || ''));
        if (!match) continue;
        if (found && found !== match[1]) return 'mixed';
        found = match[1];
      }
      return found;
    }
    async function catalogueBackendKey(rows) {
      if (!Array.isArray(rows) || !rows.length) return null;
      var mode = activeModeFromModels(rows);
      if (mode === 'mixed') return null;
      if (mode) return 'byo:' + mode;
      // An official backend deliberately has NO BYO Type rows. Verify the
      // host's effective backend before treating the missing Type as a switch;
      // a broken BYO catalogue or a 503 must not masquerade as Kiro.
      try {
        var r = await fetch('/api/config/kirocrew', {cache:'no-store',credentials:'same-origin'});
        if (!r.ok) return null;
        var cfg = await r.json();
        var backend = cfg && cfg.agent && cfg.agent.acp_backend;
        if (typeof backend !== 'string') return null;
        // BYO Core legitimately publishes only concrete models. It is still
        // BYO, not the official backend or a failed Type catalogue.
        return backend === 'kiro-byo' ? 'byo:core' : 'official';
      } catch (_) { return null; }
    }
    function concreteModelIds(rows) {
      // Canonical, order-independent catalogue identity; do not compare against the filtered chat menu.
      var ids = [];
      for (var i = 0; i < rows.length; i++) {
        var id = String(rows[i] && (rows[i].model_name || rows[i].name) || '');
        if (id && id.indexOf(PREFIX) !== 0 && id !== 'auto' && id !== 'auto:jev') ids.push(id);
      }
      return Array.from(new Set(ids)).sort();
    }
    function visibleTypeMode() {
      // The live option may be a button or another ARIA option element.
      // Locate real selectable rows, never the historical transcript labels.
      var nodes = document.querySelectorAll('[data-model-id^="' + PREFIX + '"]');
      var found = null;
      for (var i = 0; i < nodes.length; i++) {
        var node = nodes[i];
        if (typeof node.closest !== 'function' || !node.closest('[role="option"]')) continue;
        var match = TYPE.exec(node.getAttribute('data-model-id') || '');
        if (!match) continue;
        if (found && found !== match[1]) return 'mixed';
        found = match[1];
      }
      return found;
    }
    function composerSelectedKind() {
      // The closed composer chip persists even when the Radix model menu is
      // unmounted. A fresh page may already have the new server catalogue and
      // a stale restored Tiga/Dyna chip: checking the open picker alone misses
      // precisely that failure. This is READ ONLY; never replace React state.
      var chip = document.querySelector('[data-testid="composer-model-chip"]');
      if (!chip) return null;
      var wire = String(chip.getAttribute('data-model-id') || '');
      var direct = TYPE.exec(wire);
      if (direct) return 'byo:' + direct[1];
      if (wire === 'auto' || wire === 'auto:jev') return 'official';
      var content = [chip.getAttribute('title'), chip.getAttribute('aria-label'),
        chip.textContent].filter(Boolean).join(' ');
      var found = null;
      Object.keys(LABELS).forEach(function(id) {
        var entry = LABELS[id];
        if (!entry || !entry.full || content.indexOf(entry.full) < 0) return;
        var parsed = TYPE.exec(id);
        if (!parsed) return;
        if (found && found !== parsed[1]) found = 'mixed';
        else if (!found) found = parsed[1];
      });
      return found && found !== 'mixed' ? 'byo:' + found : found;
    }
    var RELOAD_ATTEMPT_KEY = 'kiro-byo:mode-refresh-attempt:v3';
    var RELOAD_RETRY_DELAY_MS = 15000;
    var RELOAD_MAX_ATTEMPTS = 2;
    function readReloadAttempt() {
      try {
        var raw = window.sessionStorage && window.sessionStorage.getItem(RELOAD_ATTEMPT_KEY);
        var value = raw && JSON.parse(raw);
        return value && typeof value === 'object' ? value : null;
      } catch (_) { return null; }
    }
    function reloadAttemptRecentlyMade(mode) {
      var saved = readReloadAttempt();
      if (!saved || saved.mode !== mode) return false;
      // Two bounded attempts allow a transiently stale React cache to settle;
      // never enter a background reload loop when the host cannot converge.
      if (Number(saved.attempts || 0) >= RELOAD_MAX_ATTEMPTS) return true;
      var age = Date.now() - Number(saved.when || 0);
      return !Number.isFinite(age) || age < RELOAD_RETRY_DELAY_MS;
    }
    function rememberReloadAttempt(mode) {
      try {
        if (!window.sessionStorage) return;
        var previous = readReloadAttempt();
        var count = previous && previous.mode === mode ? Number(previous.attempts || 0) + 1 : 1;
        window.sessionStorage.setItem(RELOAD_ATTEMPT_KEY,
          JSON.stringify({mode:mode,when:Date.now(),attempts:count}));
      } catch (_) {}
    }
    function forgetReloadAttemptWhenConverged(mode, pickerKind) {
      // A matching composer chip is NOT proof that the selectable model list
      // changed. This is the real screenshot failure: Dyna chip + Tiga picker.
      if (pickerKind !== mode) return;
      try {
        if (!window.sessionStorage) return;
        var saved = readReloadAttempt();
        if (saved && saved.mode === mode && window.sessionStorage.removeItem)
          window.sessionStorage.removeItem(RELOAD_ATTEMPT_KEY);
      } catch (_) {}
    }
    function clearObsoleteReloadAttempt(mode) {
      // Switching away from an earlier target must not poison later switches
      // back to it. The old mode's one-time guard belongs to that transition.
      try {
        var saved = readReloadAttempt();
        if (saved && saved.mode !== mode && window.sessionStorage && window.sessionStorage.removeItem)
          window.sessionStorage.removeItem(RELOAD_ATTEMPT_KEY);
      } catch (_) {}
    }
    // This banner is BYO-owned, outside React's root. It never rewrites React
    // model state; it only tells the user when a safe automatic refresh cannot
    // proceed. A one-click manual refresh is offered only as an explicit action.
    var syncBanner = null;
    var blockedReason = null;
    function setSyncBanner(key, reason) {
      blockedReason = reason;
      window.__kiroByoModeSync = {target:key || null, blocked:reason || null};
      if (!document.body) return;
      if (!key || !reason) {
        if (syncBanner && syncBanner.parentNode) syncBanner.parentNode.removeChild(syncBanner);
        syncBanner = null; return;
      }
      // No warning on an unrelated Settings/Apps page with no chat composer.
      if (!document.querySelector('[data-testid="composer-model-chip"]')) return;
      if (!syncBanner) {
        syncBanner = document.createElement('div');
        syncBanner.id = 'kiro-byo-model-sync-warning';
        syncBanner.setAttribute('role', 'status');
        syncBanner.style.cssText = 'position:fixed;top:50px;right:18px;z-index:2147483000;max-width:340px;padding:12px 14px;border-radius:10px;background:#fff8e9;color:#423519;border:1px solid #bb9b59;box-shadow:0 4px 22px #0002;font:13px/1.5 system-ui,sans-serif';
        var text = document.createElement('span');
        text.setAttribute('data-kiro-byo-sync-message', '');
        syncBanner.appendChild(text);
        var action = document.createElement('button');
        action.type = 'button';
        action.textContent = '我已确认没有运行任务，刷新聊天';
        action.style.cssText = 'display:block;margin-top:8px;cursor:pointer;border:1px solid #bb9b59;border-radius:5px;padding:4px 8px;background:#fff;color:#423519';
        action.addEventListener('click', function() { window.location.reload(); });
        syncBanner.appendChild(action);
        syncBanner.__action = action;
        document.body.appendChild(syncBanner);
      }
      var desc = reason === 'busy' ? '仍有会话执行中，结束后会自动同步。' :
        reason === 'draft' ? '检测到未发送的草稿，暂不自动刷新。' :
        reason === 'retry-limit' ? '刷新后仍有模型未显示；请到 设置 → 聊天 → 可选模型 检查显示范围，已停止自动刷新。' :
        '无法确认全部会话是否空闲，已停止自动刷新。';
      syncBanner.querySelector('[data-kiro-byo-sync-message]').textContent =
        'Kiro BYO 已切换模型目录（' + key + '），但聊天界面仍旧：' + desc;
      // Never invite a manual reload during a known live task.
      syncBanner.__action.style.display = (reason === 'busy' || reason === 'draft') ? 'none' : 'block';
    }
    async function safeToReloadCrew() {
      // The response is a verified safety contract, never inferred from a
      // model-catalogue request or a stale DOM chip. Fail closed on 403/404.
      try {
        var response = await fetch('/api/chat/slots', {cache:'no-store', credentials:'same-origin'});
        if (!response.ok) return {safe:false,reason:'slots-http-' + String(response.status || 'error')};
        var slots = await response.json();
        if (!Array.isArray(slots)) return {safe:false,reason:'slots-schema'};
        // An open native agent editor can have unsaved model/effort choices
        // even when it has no textual draft. Leave its entire state untouched.
        var agentEditors = document.querySelectorAll('[data-ui-location="agents.model"]');
        for (var a = 0; a < agentEditors.length; a++) {
          if (agentEditors[a].closest('[role="dialog"]')) return {safe:false,reason:'draft'};
        }
        // Only *visible, editable user input* can block an automatic reload.
        // Crew retains inactive/hidden editors in the DOM (including old
        // sessions), so scanning every contenteditable falsely reports a draft
        // even when the live composer is empty. An open dialog draft remains
        // protected. Never read/print the draft itself in diagnostics.
        var editors = document.querySelectorAll('textarea,[contenteditable="true"]');
        for (var i = 0; i < editors.length; i++) {
          var editor = editors[i];
          // A focused editor may intentionally be visually transparent in a
          // rich-text composer. Never drop its draft just because it has no
          // visible rectangle: focus is stronger evidence of live input.
          var focused = document.activeElement === editor ||
              (editor.contains && document.activeElement && editor.contains(document.activeElement));
          if (!focused && (editor.hidden || (editor.closest &&
              editor.closest('[hidden],[aria-hidden="true"],[inert]')))) continue;
          // checkVisibility also catches CSS display:none / visibility:hidden
          // and opacity:0 in the real browser, including ancestors.
          if (!focused && typeof editor.checkVisibility === 'function' &&
              !editor.checkVisibility({checkVisibilityCSS:true,checkOpacity:true})) continue;
          if (!focused && typeof editor.getClientRects === 'function' &&
              editor.getClientRects().length === 0) continue;
          var draft = editor.value == null ? editor.textContent : editor.value;
          if (String(draft || '').trim()) return {safe:false,reason:'draft'};
        }
        for (var j = 0; j < slots.length; j++) {
          var slot = slots[j];
          if (!slot || !(typeof slot.running === 'boolean'))
            return {safe:false,reason:'slots-schema'};
          if (slot.running || slot.compacting || slot.preparing || slot.stopping ||
              slot.pending_approval || slot.needs_input || slot.wake_starting ||
              !Number.isFinite(Number(slot.queue_depth || 0)) || Number(slot.queue_depth || 0) !== 0)
            return {safe:false,reason:'busy'};
        }
        return {safe:true,reason:null};
      } catch (_) { return {safe:false,reason:'slots-network'}; }
    }
    async function refreshCrewIfSafe() {
      if (!pendingCatalogueKey || reloadCheckBusy || document.visibilityState === 'hidden') return;
      // Do not interrupt the BYO settings page while editing a Mode; wait until
      // the host chat composer is mounted again.
      if (document.body && !document.querySelector('[data-testid="composer-model-chip"]')) return;
      var refreshToken = pendingCatalogueVersion;
      if (reloadAttemptRecentlyMade(refreshToken)) {
        var saved = readReloadAttempt();
        if (saved && saved.mode === refreshToken && Number(saved.attempts || 0) >= RELOAD_MAX_ATTEMPTS)
          setSyncBanner(pendingCatalogueKey, 'retry-limit');
        return;
      }
      reloadCheckBusy = true;
      try {
        var safety = await safeToReloadCrew();
        if (!safety.safe) { setSyncBanner(pendingCatalogueKey, safety.reason); return; }
        if (reloadAttemptRecentlyMade(refreshToken)) return;
        setSyncBanner(null, null);
        // A single guarded reload remounts React Query against the same-origin
        // authoritative catalogue; never mutate its internals or model IDs.
        rememberReloadAttempt(refreshToken);
        pendingCatalogueKey = null;
        pendingCatalogueVersion = null;
        window.location.reload();
      } finally { reloadCheckBusy = false; }
    }
    async function checkModeCatalogue() {
      // An open native Bot model editor also needs catalogue changes.
      if (modeCheckBusy || document.visibilityState === 'hidden' ||
          !document.querySelector('[data-testid="composer-model-chip"],[data-ui-location="agents.model"]')) return;
      modeCheckBusy = true;
      try {
        var response = await fetch('/api/models', {cache:'no-store', credentials:'same-origin'});
        if (!response.ok) return;
        var rows = await response.json();
        var key = await catalogueBackendKey(rows);
        // Refuse to guess while the API is degraded or the backend and model
        // catalogue disagree. A previous pending transition is never executed
        // on a different authoritative backend.
        if (!key) return;
        var catalogueChanged = activeCatalogueKey !== key;
        activeCatalogueKey = key;
        updateProviderGroupsFromCatalogue(key.indexOf('byo:') === 0 ? rows : []);
        if (catalogueChanged) schedule();
        var ids = key.indexOf('byo:') === 0 ? concreteModelIds(rows) : [];
        var version = key + ':' + JSON.stringify(ids);
        var capabilityVersion = JSON.stringify(rows.map(function(row) {
          return [row.model_name || row.name, row.kiro_byo_effort_levels || [], row.kiro_byo_reasoning_mode || '', row.kiro_byo_capability_source || ''];
        }).sort(function(a,b) { return String(a[0]).localeCompare(String(b[0])); }));
        if (lastCapabilityVersion !== null && lastCapabilityVersion !== capabilityVersion) onCatalogueWake();
        lastCapabilityVersion = capabilityVersion;
        if (!document.querySelector('[data-testid="composer-model-chip"]')) {
          lastCatalogueVersion = version;
          return;
        }
        var pickerMode = visibleTypeMode();
        var pickerKey = pickerMode ? (pickerMode === 'mixed' ? 'mixed' : 'byo:' + pickerMode) : null;
        var composerKey = composerSelectedKind();
        if (key === 'byo:core' && composerKey === 'official') composerKey = null;
        clearObsoleteReloadAttempt(version);
        // The chat picker may intentionally hide models in Crew Selectable Models.
        // Comparing visible rows against the full API catalogue would flag user
        // preferences as missing and repeatedly reload a healthy chat screen.
        forgetReloadAttemptWhenConverged(version, pickerKey);
        if (pendingCatalogueVersion && pendingCatalogueVersion !== version) {
          pendingCatalogueKey = null;
          pendingCatalogueVersion = null;
        }
        if ((lastCatalogueVersion !== null && lastCatalogueVersion !== version) ||
            (pickerKey && pickerKey !== key) ||
            (composerKey && composerKey !== 'mixed' && composerKey !== key)) {
          pendingCatalogueKey = key;
          pendingCatalogueVersion = version;
          onCatalogueWake();
        }
        lastCatalogueVersion = version;
        if (pendingCatalogueKey) await refreshCrewIfSafe();
        else setSyncBanner(null, null);
      } catch (_) { /* gateway may be restarting; leave the UI/session alone */ }
      finally { modeCheckBusy = false; }
    }
    function onCatalogueWake() {
      document.dispatchEvent(new Event('visibilitychange'));
      window.dispatchEvent(new Event('focus'));
      schedule();
    }
    // In Chat, probe every 10s as a fallback for isolated WebViews; focus,
    // visibility and catalogue events still trigger immediate checks.
    var modePoll = typeof window.setInterval === 'function' ? window.setInterval(checkModeCatalogue, 10000) : null;
    if (typeof window.addEventListener === 'function') window.addEventListener('pagehide', function() {
      if (modePoll !== null && typeof window.clearInterval === 'function') window.clearInterval(modePoll);
    });
    document.addEventListener('visibilitychange', function() {
      if (document.visibilityState !== 'hidden') void checkModeCatalogue();
    });
    if (typeof window.addEventListener === 'function') window.addEventListener('focus', function() { void checkModeCatalogue(); });
    void checkModeCatalogue();
    if (typeof window.addEventListener === 'function') window.addEventListener('kiro-byo:catalog-changed', onModeCatalogueChanged);
    try {
      var byoModeChannel = new BroadcastChannel('kiro-byo:mode-catalog');
      byoModeChannel.onmessage = function(ev) {
        if (ev.data && ev.data.kind === 'catalog-changed') onModeCatalogueChanged();
      };
    } catch (_) { /* BroadcastChannel not available in legacy WebViews */ }
    function start() {
      apply();
      observer = new MutationObserver(function(records) {
        for (var i = 0; i < records.length; i++) {
          if (!relevant(records[i])) continue;
          schedule();
          // A newly mounted picker should be checked promptly, not
          // wait for the next fallback poll. Observe only newly mounted option
          // rows here; our own text-label decorations must not fetch-loop.
          if (records[i].type === 'childList' &&
              (visibleTypeMode() || activeCatalogueKey === 'byo:core'))
            void checkModeCatalogue();
          break;
        }
      });
      observer.observe(document.body, {subtree:true, childList:true, characterData:true,
        attributes:true, attributeFilter:['title','aria-label','data-model-id']});
      if (document.documentElement) {
        var localeObserver = new MutationObserver(schedule);
        localeObserver.observe(document.documentElement, {attributes:true, attributeFilter:['lang']});
      }
    }
    if (document.body) start();
    else document.addEventListener('DOMContentLoaded', start, {once:true});
__CLIENT_LATENCY__
  })();
