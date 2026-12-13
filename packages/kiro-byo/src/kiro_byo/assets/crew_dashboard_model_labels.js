    (function () {
      var PREFIX = "__BYO_GUARD_PREFIX__";
      var CHAT_CLASS = "kiro-byo-chat-surface";
      var TASK_EDITOR_CLASS = "kiro-byo-task-editor-open";
      var STALE_ROW = "data-kiro-byo-stale-type-row";
      var _decorateFrame = 0;

      function normalizedPath() {
        var path = String(window.location.pathname || "");
        while (path.length > 1 && path.endsWith("/")) path = path.slice(0, -1);
        return path;
      }
      function isInteractiveChatPath(path) {
        /* KiroCrew's conversation route is /chat/<name>. Settings -> Chat also
           contains a literal "chat" path segment on Insider builds, so the old
           broad chat-segment test falsely classified Settings as the live
           conversation surface and injected Type rows into global defaults. */
        var parts = String(path || "").split("/").filter(Boolean);
        var chatIndex = parts.indexOf("chat");
        if (chatIndex < 0) return false;
        if (parts.indexOf("settings") >= 0) return false;
        return true;
      }
      function hasScheduledFormControls(root) {
        if (!root || !root.querySelectorAll) return false;
        /* Static control captions, not task titles/messages, identify a
           schedule form. KiroCrew Insider can portal its editor in a plain
           div without role=dialog or aria-modal. */
        var text = String(root.textContent || "");
        var frequency = /Cron\s*(?:表达式|expression)|任务的运行频率|此任务的运行频率|task\s+(?:run\s+)?frequency/i.test(text);
        var timezone = /时区|time\s*zone|タイムゾーン|시간대/i.test(text);
        var model = /模型|model|代理|agent|エージェント|모델/i.test(text);
        return frequency && timezone && model &&
          root.querySelectorAll('input,textarea,select,[role="combobox"]').length >= 2;
      }
      function isScheduleTaskEditorOpen() {
        if (!document.body || !document.querySelectorAll) return false;
        var dialogs = document.querySelectorAll('[role="dialog"], dialog, [aria-modal="true"]');
        for (var i = 0; i < dialogs.length; i++) {
          if (hasScheduledFormControls(dialogs[i])) return true;
        }
        /* Fallback for the KiroCrew scheduled-task editor without accessible
           dialog attributes. Start from its *short, static Cron label* and
           require the neighbouring timezone/model controls in the same local
           form subtree, never scan conversation or code text as a task form. */
        var leaves = document.querySelectorAll('label,span,small,div,button,p');
        for (var n = 0; n < leaves.length; n++) {
          var el = leaves[n];
          if (el.childElementCount ||
              (el.closest && el.closest('.prose,.msg,pre,code,textarea,[contenteditable]'))) continue;
          var caption = String(el.textContent || '').trim();
          if (!/^(?:Cron\s*(?:表达式|expression)|任务的运行频率|此任务的运行频率|task\s+(?:run\s+)?frequency)$/i.test(caption)) continue;
          var parent = el.parentElement;
          for (var depth = 0; parent && parent !== document.body && depth < 12; depth++, parent = parent.parentElement) {
            if (hasScheduledFormControls(parent)) return true;
          }
        }
        return false;
      }
      function syncTaskEditorSurface() {
        var root = document.documentElement;
        var active = isScheduleTaskEditorOpen();
        var changed = root.classList.contains(TASK_EDITOR_CLASS) !== active;
        if (changed) root.classList.toggle(TASK_EDITOR_CLASS, active);
        return changed;
      }
      function isChatSurface() {
        return document.documentElement.classList.contains(CHAT_CLASS) &&
          !document.documentElement.classList.contains(TASK_EDITOR_CLASS);
      }
      /* KiroCrew 0.10 intentionally shares one React-Query model catalogue
         across every picker.  Keep that invariant: route changes only toggle
         presentation state; they never change the fetch shape and never reload
         the dashboard. */
      var _surfaceIsChat = isInteractiveChatPath(normalizedPath());
      document.documentElement.classList.toggle(CHAT_CLASS, _surfaceIsChat);
      function syncSurface() {
        var overlayChanged = syncTaskEditorSurface();
        var after = isInteractiveChatPath(normalizedPath());
        if (after === _surfaceIsChat && !overlayChanged) return;
        _surfaceIsChat = after;
        document.documentElement.classList.toggle(CHAT_CLASS, after);
        if (document.body) {
          walk(document.body);
          scheduleDecorate(document);
        }
      }
      var _push = history.pushState, _replace = history.replaceState;
      history.pushState = function () { var r = _push.apply(this, arguments); syncSurface(); return r; };
      history.replaceState = function () { var r = _replace.apply(this, arguments); syncSurface(); return r; };
      window.addEventListener("popstate", syncSurface);

      var LABELS = __BYO_GUARD_LABELS__;
      var RE = /kiro-byo-type:([a-z0-9_-]+):([a-z0-9_-]+)/g;
      function pretty(value) {
        return String(value || "").split(/[-_]+/).filter(Boolean).map(function (part) {
          return part.charAt(0).toUpperCase() + part.slice(1);
        }).join(" ");
      }
      function meta(wire) {
        var known = LABELS[wire];
        if (known) return known;
        var raw = wire.slice(PREFIX.length).split(":");
        var mode = pretty(raw[0]);
        var type = pretty(raw[1]);
        return { full: mode + "__BYO_GUARD_SEPARATOR__" + type, type: type + " Type", group: "形态 · 可手动切换" };
      }
      function isPinAction(node) {
        var el = node.parentElement;
        if (!el) return false;
        var row = el.closest('button, [role="menuitem"], [role="option"], li') || el;
        var text = String(row.textContent || "");
        return /置顶|固定|pin(?:ned)?|ピン/i.test(text) ||
          (/default/i.test(text) && /代理|agent/i.test(text));
      }
      function replacementFor(node, wire) {
        var value = meta(wire);
        return isPinAction(node) ? value.type : value.full;
      }
      function skip(node) {
        var el = node.parentElement;
        return !el || !!el.closest("[data-model-id], .msg, .prose, pre, code, textarea, [contenteditable]");
      }
      function semanticRowFor(node) {
        var el = node && node.parentElement;
        if (!el || !el.closest) return null;
        var row = el.closest('button[role="option"], [role="option"], [role="menuitem"], li, label');
        if (row) return row;
        var cur = el;
        for (var depth = 0; cur && depth < 5; depth++, cur = cur.parentElement) {
          if (cur.querySelector && cur.querySelector('input[type="checkbox"], input[type="radio"]')) return cur;
        }
        return null;
      }
      function markStaleTypeRow(node) {
        var row = semanticRowFor(node);
        if (row && row.getAttribute(STALE_ROW) !== "1") row.setAttribute(STALE_ROW, "1");
        return row;
      }
      function clearStaleTypeRow(node) {
        var row = semanticRowFor(node);
        if (row && row.hasAttribute(STALE_ROW)) row.removeAttribute(STALE_ROW);
      }
      function fixText(node) {
        var v = node.nodeValue;
        if (!v || v.indexOf(PREFIX) < 0 || skip(node)) return;
        if (!isChatSurface()) {
          markStaleTypeRow(node);
          return;
        }
        clearStaleTypeRow(node);
        var nv = v.replace(RE, function (wire) { return replacementFor(node, wire); });
        if (nv !== v) node.nodeValue = nv;
      }
      function setAttr(el, name, value) {
        if (el && el.getAttribute(name) !== value) el.setAttribute(name, value);
      }
      function setFlag(el, name, enabled) {
        if (!el) return;
        if (enabled) setAttr(el, name, "1");
        else if (el.hasAttribute(name)) el.removeAttribute(name);
      }
      function findEffortBlock(dialog) {
        if (!dialog || !dialog.querySelector) return null;
        var range = dialog.querySelector('input[type="range"]');
        var node = range;
        while (node && node !== dialog) {
          var parent = node.parentElement;
          if (parent && parent.querySelector && parent.querySelector(':scope > [role="listbox"]')) return node;
          node = parent;
        }
        return null;
      }
      function syncTypeEffortBoundary(container) {
        if (!container || !container.closest) return;
        var dialog = container.closest('[role="dialog"]');
        if (!dialog) return;
        var selectedType = container.querySelector(
          ':scope > button[role="option"][aria-selected="true"] [data-model-id^="' + PREFIX + '"]'
        );
        setFlag(dialog, 'data-kiro-byo-type-active', !!selectedType);
        var effortBlock = findEffortBlock(dialog);
        if (effortBlock) setAttr(effortBlock, 'data-kiro-byo-effort-block', '1');
      }
      function markPlainTaskTypeRows() {
        /* Some KiroCrew editors render human-friendly Type labels without
           data-model-id. Restrict the presentation to the actual conversation
           picker. Restore tagged rows when navigation returns to Chat. */
        var active = !isChatSurface();
        var old = document.querySelectorAll('[data-kiro-byo-task-type-row="1"]');
        for (var i = 0; i < old.length; i++) {
          if (!active) {
            old[i].removeAttribute('data-kiro-byo-task-type-row');
            if (old[i].getAttribute('data-kiro-byo-task-type-inert') === '1') {
              old[i].removeAttribute('inert');
              old[i].removeAttribute('data-kiro-byo-task-type-inert');
            }
          }
        }
        if (!active) return;
        var options = document.querySelectorAll('button,[role="option"],[role="menuitem"],li');
        for (var j = 0; j < options.length; j++) {
          var row = options[j];
          if (row.querySelector('[data-model-id]')) continue;
          if (!isKnownTypeLabel(String(row.textContent || '').trim())) continue;
          setAttr(row, 'data-kiro-byo-task-type-row', '1');
          if (!row.hasAttribute('inert')) {
            row.setAttribute('inert', '');
            setAttr(row, 'data-kiro-byo-task-type-inert', '1');
          }
        }
      }
      function decoratePickers(root) {
        /* Make hidden, non-chat Type rows inert too.  This is scoped to rows
           BYO itself marked, so navigation back to a chat restores them. */
        var chatPicker = isChatSurface();
        markPlainTaskTypeRows();
        var allTypeNodes = document.querySelectorAll('[data-model-id^="' + PREFIX + '"]');
        for (var t = 0; t < allTypeNodes.length; t++) {
          var typeRow = allTypeNodes[t].closest('button[role="option"], [role="option"], button');
          if (!typeRow) continue;
          if (!chatPicker && typeRow.getAttribute('data-kiro-byo-type-blocked') !== '1') {
            if (!typeRow.hasAttribute('inert')) {
              typeRow.setAttribute('inert', '');
              setAttr(typeRow, 'data-kiro-byo-type-blocked', '1');
            }
          } else if (chatPicker && typeRow.getAttribute('data-kiro-byo-type-blocked') === '1') {
            typeRow.removeAttribute('inert');
            typeRow.removeAttribute('data-kiro-byo-type-blocked');
          }
        }
        if (!chatPicker) return;
        var scope = root && root.querySelectorAll ? root : document;
        var ids = scope.querySelectorAll('[data-model-id^="' + PREFIX + '"]');
        for (var i = 0; i < ids.length; i++) {
          var el = ids[i];
          var wire = el.getAttribute("data-model-id") || "";
          setAttr(el, "data-kiro-byo-type-label", meta(wire).type);
          var picker = el.closest('[role="listbox"], [role="dialog"]');
          if (picker) {
            var nativeAutos = picker.querySelectorAll('[data-model-id="auto"], [data-model-id="auto:jev"]');
            for (var a = 0; a < nativeAutos.length; a++) {
              var autoRow = nativeAutos[a].closest('button[role="option"], [role="option"], button');
              if (autoRow) setAttr(autoRow, "data-kiro-byo-native-auto", "1");
            }
          }
        }
        var containers = document.querySelectorAll('div:has(> button [data-model-id^="' + PREFIX + '"])');
        for (var c = 0; c < containers.length; c++) {
          var container = containers[c];
          var rows = container.querySelectorAll(':scope > button[role="option"]');
          var firstType = null;
          var firstModel = null;
          var sawType = false;
          for (var r = 0; r < rows.length; r++) {
            var isType = !!rows[r].querySelector('[data-model-id^="' + PREFIX + '"]');
            if (isType) {
              if (!firstType) firstType = rows[r];
              sawType = true;
            } else if (sawType && !firstModel && !rows[r].querySelector('[data-model-id="auto"], [data-model-id="auto:jev"]')) {
              firstModel = rows[r];
            }
          }
          var oldType = container.querySelector(':scope > button[role="option"][data-kiro-byo-type-first="1"]');
          var oldModel = container.querySelector(':scope > button[role="option"][data-kiro-byo-model-first="1"]');
          if (oldType !== firstType) {
            if (oldType) {
              oldType.removeAttribute("data-kiro-byo-type-first");
              oldType.removeAttribute("data-kiro-byo-group-label");
            }
            if (firstType) setAttr(firstType, "data-kiro-byo-type-first", "1");
          }
          if (firstType) {
            var firstWireNode = firstType.querySelector('[data-model-id^="' + PREFIX + '"]');
            var firstWire = firstWireNode ? (firstWireNode.getAttribute("data-model-id") || "") : "";
            setAttr(firstType, "data-kiro-byo-group-label", meta(firstWire).group || "形态 · 可手动切换");
          }
          if (oldModel !== firstModel) {
            if (oldModel) oldModel.removeAttribute("data-kiro-byo-model-first");
            if (firstModel) setAttr(firstModel, "data-kiro-byo-model-first", "1");
          }
          syncTypeEffortBoundary(container);
        }
      }
      function walk(root) {
        if (!root) return;
        if (root.nodeType === 3) { fixText(root); return; }
        if (root.nodeType !== 1 && root.nodeType !== 9) return;
        var it = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        var n;
        while ((n = it.nextNode())) fixText(n);
      }
      function touchesTypePicker(node) {
        var el = node && node.nodeType === 3 ? node.parentElement : node;
        if (!el || !el.querySelector) return false;
        if (el.matches && el.matches('[data-model-id^="' + PREFIX + '"], [data-model-id="auto"], [data-model-id="auto:jev"]')) return true;
        if (el.querySelector('[data-model-id^="' + PREFIX + '"]')) return true;
        var picker = el.closest && el.closest('[role="listbox"], [role="dialog"]');
        return !!(picker && picker.querySelector('[data-model-id^="' + PREFIX + '"]'));
      }
      function touchesLateTaskOptions(node) {
        /* The scheduling editor often mounts first; its portal/listbox is
           inserted only after the user opens Model. These late plain-text
           options have no data-model-id, so touchesTypePicker misses them. */
        if (!document.documentElement.classList.contains(TASK_EDITOR_CLASS)) return false;
        var el = node && node.nodeType === 3 ? node.parentElement : node;
        if (!el || el.nodeType !== 1) return false;
        if (el.matches('[role="listbox"],[role="option"],[role="menuitem"]')) return true;
        if (el.querySelector('[role="listbox"],[role="option"],[role="menuitem"]')) return true;
        /* Guard menu implementations that use ordinary buttons. Only static
           Type labels qualify; never classify message bodies as options. */
        var candidates = el.matches('button') ? [el] : el.querySelectorAll('button');
        for (var j = 0; j < candidates.length; j++) {
          var candidate = candidates[j];
          if (candidate.closest('.prose,.msg,pre,code,textarea,[contenteditable]')) continue;
          if (isKnownTypeLabel(String(candidate.textContent || '').trim())) return true;
        }
        return false;
      }
      function isKnownTypeLabel(value) {
        for (var wire in LABELS) {
          if (Object.prototype.hasOwnProperty.call(LABELS, wire) &&
              String(LABELS[wire].type || '').trim() === value) return true;
        }
        return false;
      }
      function scheduleDecorate(root) {
        if (_decorateFrame) return;
        var run = function () { _decorateFrame = 0; decoratePickers(root || document); };
        _decorateFrame = window.requestAnimationFrame ? window.requestAnimationFrame(run) : window.setTimeout(run, 0);
      }
      function refresh(root) {
        syncTaskEditorSurface();
        walk(root || document.body);
        decoratePickers(root || document);
      }
      function start() {
        refresh(document.body);
        new MutationObserver(function (records) {
          var needsDecorate = false;
          var dialogsMayHaveChanged = false;
          for (var i = 0; i < records.length; i++) {
            if (records[i].type === "childList") dialogsMayHaveChanged = true;
            var record = records[i];
            if (record.type === "characterData") {
              fixText(record.target);
              if (touchesTypePicker(record.target)) needsDecorate = true;
            }
            if (record.type === "attributes" && record.attributeName === "aria-selected" && touchesTypePicker(record.target)) {
              needsDecorate = true;
            }
            for (var j = 0; j < record.addedNodes.length; j++) {
              var added = record.addedNodes[j];
              walk(added);
              if (!needsDecorate && (touchesTypePicker(added) || touchesLateTaskOptions(added))) needsDecorate = true;
            }
          }
          if (dialogsMayHaveChanged && syncTaskEditorSurface()) {
            /* Closing a task editor restores the real chat Type picker. */
            walk(document.body);
            needsDecorate = true;
          }
          if (needsDecorate) scheduleDecorate(document);
        }).observe(document.body, {
          subtree: true, childList: true, characterData: true, attributes: true,
          attributeFilter: ["aria-selected"]
        });
      }
      if (document.body) start(); else document.addEventListener("DOMContentLoaded", start);
    })();
