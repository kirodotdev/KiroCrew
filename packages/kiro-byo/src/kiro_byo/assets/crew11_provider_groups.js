// Kiro BYO provider picker group helpers; inlined into the Crew DOM bridge.
    // Only this chat picker gets connection groups. Keep state in memory so
    // reopening a popover preserves the user's collapsed/expanded choices.
    var collapsedProviders = Object.create(null);
    var manuallyToggledProviders = Object.create(null);
    var providerGroupPrefix = 'data-kiro-byo-provider-group';
    var groupList = null;
    var searchActive = false;
    // The host's /api/models catalogue has the actual connection mapping.
    // A React row may have no description at all (Crew 0.12), so using only
    // subtitle text causes every provider heading to disappear.
    var providerGroupsById = Object.create(null);
    function updateProviderGroupsFromCatalogue(rows) {
      var next = Object.create(null);
      if (Array.isArray(rows)) {
        for (var i = 0; i < rows.length; i++) {
          var entry = rows[i] || {};
          var wire = String(entry.model_name || '');
          var group = String(entry.kiro_byo_provider_group || '').trim();
          if (wire && wire.indexOf(PREFIX) !== 0 && group) next[wire] = group;
        }
      }
      var changed = JSON.stringify(next) !== JSON.stringify(providerGroupsById);
      providerGroupsById = next;
      if (changed) schedule();
    }

    function title(word) { return String(word).split(/[-_]+/).map(function(s){
      return s ? s.charAt(0).toUpperCase() + s.slice(1) : "";
    }).filter(Boolean).join(" "); }
    function label(wire) {
      var found = TYPE.exec(wire);
      if (!found) return null;
      var canonical = PREFIX + found[1] + ":" + found[2];
      // Gaia acronyms are product names, not title-cased machine IDs.
      if (found[1] === 'gaia' && /^(v1|v2|sv|ssv)$/.test(found[2])) {
        var gaiaName = found[2].toUpperCase();
        return {short:gaiaName + ' Type', full:'Gaia · ' + gaiaName,
          group:(LABELS[canonical] || {}).group || '形态 · 默认 V1 Type，可手动切换'};
      }
      if (LABELS[canonical]) return LABELS[canonical];
      if (found[2] === "auto") { var fallback = found[1] === "dyna" ? "Flash" : found[1] === "gaia" ? "V1" : "Multi"; return {short: fallback, full: title(found[1]) + " · " + fallback}; }
      var type = title(found[2]) + " Type";
      return {short: type, full: title(found[1]) + " · " + title(found[2])};
    }
    // The React row's data-model-id remains the raw selection key. Only its
    // human-readable text is changed, so onSelect(m.name) stays unchanged.
    function menuLabels() {
      var spans = document.querySelectorAll('[data-model-id^="' + PREFIX + '"]');
      for (var i = 0; i < spans.length; i++) {
        var span = spans[i];
        if (!span.closest('button[role="option"], [role="option"]')) continue;
        var wire = span.getAttribute('data-model-id') || '';
        var names = label(wire);
        if (!names) continue;
        if (span.childNodes.length === 1 && span.firstChild.nodeType === 3 &&
            span.firstChild.nodeValue !== names.short) {
          // No React element replacement; the click target and selection ID
          // remain exactly as authored by Crew.
          span.firstChild.nodeValue = names.short;
        }
      }
    }
    // Presentation-only grouping for the conversational picker. React keeps its
    // original model IDs and onSelect closures. Never touch a Settings, task or
    // agent picker: the live composer + a Type row in this exact list define
    // our scope.
    function modelNode(row) { return row && row.querySelector('[data-model-id]'); }
    function modelWire(row) {
      var span = modelNode(row);
      return span && (span.getAttribute('data-model-id') || '') || '';
    }
    function descriptionNode(row) {
      // Crew ModelDropdownList renders the model ID and its optional
      // description as two sibling spans. Never change the ID span.
      var spans = row && row.querySelectorAll('span') || [];
      var id = modelNode(row);
      for (var i = spans.length - 1; i >= 0; i--) {
        if (spans[i] !== id && (!spans[i].contains || !spans[i].contains(id)) &&
            spans[i].textContent && spans[i].textContent.indexOf(' • ') >= 0)
          return spans[i];
      }
      return null;
    }
    function restoreProviderRows() {
      var rows = document.querySelectorAll('[data-kiro-byo-provider-key]');
      for (var i = 0; i < rows.length; i++) {
        var row = rows[i];
        row.removeAttribute('data-kiro-byo-provider-key');
        row.removeAttribute('data-kiro-byo-provider-collapsed');
        var desc = row.querySelector('[data-kiro-byo-provider-description]');
        if (desc) {
          desc.textContent = desc.getAttribute('data-kiro-byo-provider-description') || '';
          desc.removeAttribute('data-kiro-byo-provider-description');
        }
      }
      var headers = document.querySelectorAll('[data-kiro-byo-provider-group]');
      for (var j = 0; j < headers.length; j++) headers[j].remove();
      groupList = null;
    }
    function providerData(row) {
      var wire = modelWire(row);
      // The authoritative same-origin catalogue wins. The older ACP subtitle
      // convention is retained solely for upgraded hosts without this field.
      var fromCatalogue = providerGroupsById[wire] || '';
      var desc = descriptionNode(row) ||
        row.querySelector('[data-kiro-byo-provider-description]');
      if (!desc) return fromCatalogue ? {key:fromCatalogue, summary:null, desc:null} : null;
      var visible = desc.textContent || '';
      var cached = desc.getAttribute('data-kiro-byo-provider-description') || '';
      var source = visible.indexOf(' • ') >= 0 ? visible :
        (cached.indexOf(' • ') >= 0 && visible === cached.slice(cached.indexOf(' • ') + 3)
          ? cached : '');
      var separator = source.indexOf(' • ');
      // If Crew exposes only an ID/name, keep the row untouched and group it
      // through model_name; never infer connection identity from its spelling.
      if (separator < 1) return fromCatalogue ?
        {key:fromCatalogue, summary:null, desc:null} : null;
      return {key:fromCatalogue || source.slice(0, separator),
        summary:source.slice(separator + 3), desc:desc};
    }
    // Suppress the *visible* machine ID caption of a Type row. We mark the
    // exact matching caption for CSS hiding, and leave the underlying
    // data-model-id attribute and all adjacent description text untouched.
    function hideTypeWireCaption(row, wire) {
      if (!row || !row.querySelectorAll) return;
      var name = modelNode(row);
      var names = label(wire);
      var spans = row.querySelectorAll('span,code,small');
      for (var i = 0; i < spans.length; i++) {
        var part = spans[i];
        if (part === name || (part.contains && part.contains(name)) ||
            (name && name.contains && name.contains(part))) continue;
        var text = (part.textContent || '').trim();
        // Another display bridge may already have shortened the wire ID.
        // Only hide an exact redundant leaf; never hide a wrapper containing
        // the selected checkmark or the description.
        var alias = TYPE.exec(text), current = TYPE.exec(wire);
        var sameWire = alias && current && alias[1] === current[1] && alias[2] === current[2];
        var isWire = !part.childElementCount && (sameWire || (names && text === names.full));
        if (isWire) {
          if (!part.hasAttribute('data-kiro-byo-type-wire-caption'))
            part.setAttribute('data-kiro-byo-type-wire-caption', '1');
        }
        else if (part.hasAttribute('data-kiro-byo-type-wire-caption'))
          part.removeAttribute('data-kiro-byo-type-wire-caption');
      }
    }
    // Concrete model rows: the picker name is the invocation ID itself, so
    // Crew's redundant machine-ID caption is hidden. Presentation only; the
    // data-model-id attribute, checkmark and onSelect flow stay untouched.
    function hideModelWireCaption(row, wire) {
      if (!row || !row.querySelectorAll) return;
      var name = modelNode(row);
      var spans = row.querySelectorAll('span,code,small');
      for (var i = 0; i < spans.length; i++) {
        var part = spans[i];
        if (part === name || (part.contains && part.contains(name)) ||
            (name && name.contains && name.contains(part))) continue;
        var text = (part.textContent || '').trim();
        var redundant = !part.childElementCount && text === wire;
        if (redundant) {
          if (!part.hasAttribute('data-kiro-byo-model-wire-caption'))
            part.setAttribute('data-kiro-byo-model-wire-caption', '1');
        }
        else if (part.hasAttribute('data-kiro-byo-model-wire-caption'))
          part.removeAttribute('data-kiro-byo-model-wire-caption');
      }
    }
    function groupHeading(key, count) {
      if (!document.createElement) return null;
      var button = document.createElement('button');
      button.type = 'button';
      button.setAttribute('data-kiro-byo-provider-group', key);
      button.setAttribute('aria-label', key + '，' + count + ' 个模型');
      button.className = 'kiro-byo-provider-group';
      var text = document.createElement('span');
      text.textContent = key;
      button.append(text);
      var line = document.createElement('span');
      line.className = 'kiro-byo-provider-line';
      line.setAttribute('aria-hidden', 'true');
      button.append(line);
      // A fixed square icon slot keeps the chevron in the same place in both
      // states. Rotate only the SVG around its own geometric centre; do not
      // swap font glyphs or change margins when collapsing/expanding.
      var arrowSlot = document.createElement('span');
      arrowSlot.className = 'kiro-byo-provider-chevron';
      arrowSlot.setAttribute('aria-hidden', 'true');
      var svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
      svg.setAttribute('viewBox', '0 0 16 16');
      svg.setAttribute('focusable', 'false');
      var path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
      path.setAttribute('d', 'M4.5 6.25 L8 9.75 L11.5 6.25');
      path.setAttribute('fill', 'none');
      path.setAttribute('stroke', 'currentColor');
      path.setAttribute('stroke-width', '1.8');
      path.setAttribute('stroke-linecap', 'round');
      path.setAttribute('stroke-linejoin', 'round');
      svg.append(path);
      arrowSlot.append(svg);
      button.append(arrowSlot);
      return button;
    }
    // All section and provider headings share the Type section title's x origin.
    // In Crew the Type heading is a ::before on the first Type option, with
    // left:0; the model text may have different option padding. Do not align
    // against model text or hardcode a pixel offset. If Types were filtered
    // out by search, keep the last measured inset (or use the model fallback).
    function alignProviderHeading(header, row, rows) {
      if (!header.getBoundingClientRect || !header.style) return;
      var anchor = null;
      for (var i = 0; i < rows.length; i++) {
        if (rows[i].getAttribute &&
            rows[i].getAttribute('data-kiro-byo-crew11-type-first') === '1') {
          anchor = rows[i]; break;
        }
      }
      // Filtering can temporarily remove all Type rows. Keep the last
      // measured Type baseline rather than nudging a visible provider title
      // rightward to the concrete-model text during search.
      if (!anchor && header.style.getPropertyValue &&
          header.style.getPropertyValue('--kiro-byo-heading-inset')) return;
      var ref = anchor || modelNode(row);
      if (!ref || !ref.getBoundingClientRect) return;
      var box = ref.getBoundingClientRect();
      if (!box.width) return;
      var offset = box.left - header.getBoundingClientRect().left;
      if (offset >= 0 && offset <= 96) {
        var inset = offset.toFixed(2) + 'px';
        if (header.style.paddingLeft !== inset) header.style.paddingLeft = inset;
        // The concrete-model section title uses this exact same inset.
        if (header.style.setProperty) {
          header.style.setProperty('--kiro-byo-heading-inset', inset);
          // Host buttons can have their own font (e.g. Arial vs body serif).
          // Read the Type pseudo-heading's computed font, not the provider's.
          if (anchor && window.getComputedStyle) {
            var typeHeadingStyle = window.getComputedStyle(anchor, '::before');
            header.style.setProperty('--kiro-byo-section-font-family', typeHeadingStyle.fontFamily);
          }
        }
      }
    }
    function groupIsCollapsed(key, selected) {
      return !searchActive && key !== selected && collapsedProviders[key] === true;
    }
    function syncProviderGroups(list, rows, chip) {
      if (!document.createElement || !list.insertBefore || !list.querySelectorAll) return;
      var groups = [], seen = Object.create(null), selectedKey = '';
      var selected = selectedRow(rows, chip);
      for (var i = 0; i < rows.length; i++) {
        var wire = modelWire(rows[i]);
        if (!wire || wire.indexOf(PREFIX) === 0 || wire === 'auto' || wire === 'auto:jev') continue;
        var info = providerData(rows[i]);
        if (!info) continue;
        var item = seen[info.key];
        if (!item) {
          item = {key:info.key, rows:[], first:rows[i]};
          seen[info.key] = item;
          groups.push(item);
        }
        item.rows.push({row:rows[i], desc:info.desc, summary:info.summary});
        if (selected === rows[i]) selectedKey = info.key;
      }
      if (!groups.length) {
        var stale = list.querySelectorAll(':scope > [data-kiro-byo-provider-group]');
        for (var st = 0; st < stale.length; st++) stale[st].remove();
        groupList = list;
        return;
      }
      // Keep the first three connections open by default, matching the simple
      // one-level list. Never auto-collapse an explicitly selected connection.
      for (var g = 0; g < groups.length; g++) {
        var key = groups[g].key;
        if (!Object.prototype.hasOwnProperty.call(collapsedProviders, key))
          collapsedProviders[key] = g >= 3 && key !== selectedKey;
      }
      if (selectedKey && !manuallyToggledProviders[selectedKey])
        collapsedProviders[selectedKey] = false;
      var old = list.querySelectorAll(':scope > [data-kiro-byo-provider-group]');
      for (var k = 0; k < old.length; k++) {
        if (!seen[old[k].getAttribute('data-kiro-byo-provider-group')]) old[k].remove();
      }
      for (var n = 0; n < groups.length; n++) {
        var group = groups[n];
        var selector = ':scope > [data-kiro-byo-provider-group]';
        var headers = list.querySelectorAll(selector), header = null;
        for (var h = 0; h < headers.length; h++) {
          if (headers[h].getAttribute('data-kiro-byo-provider-group') === group.key) {
            header = headers[h]; break;
          }
        }
        if (!header) header = groupHeading(group.key, group.rows.length);
        if (!header) continue;
        if (n === 0) header.setAttribute('data-kiro-byo-provider-first', '1');
        else header.removeAttribute('data-kiro-byo-provider-first');
        if (header.nextElementSibling !== group.first) list.insertBefore(header, group.first);
        alignProviderHeading(header, group.first, rows);
        var collapsed = groupIsCollapsed(group.key, selectedKey);
        header.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
        header.setAttribute('aria-label', group.key + '，' + group.rows.length +
          ' 个模型，' + (collapsed ? '点击展开' : '点击收起'));
        for (var r = 0; r < group.rows.length; r++) {
          var entry = group.rows[r];
          entry.row.setAttribute('data-kiro-byo-provider-key', group.key);
          if (collapsed) {
            entry.row.setAttribute('data-kiro-byo-provider-collapsed', '1');
          } else {
            entry.row.removeAttribute('data-kiro-byo-provider-collapsed');
          }
          if (entry.desc && entry.summary !== null) {
            entry.desc.setAttribute('data-kiro-byo-provider-description',
              group.key + ' • ' + entry.summary);
            if (entry.desc.textContent !== entry.summary) entry.desc.textContent = entry.summary;
          }
        }
      }
      groupList = list;
    }
    // Headers live beside React option rows, never inside or instead of them.
    // Prevent a group click from activating Crew's model onSelect handler.
    document.addEventListener('input', function(evt) {
      var input = evt.target;
      if (!groupList || !input || input.tagName !== 'INPUT' || !input.closest) return;
      var popup = groupList.closest && groupList.closest(
        '[role="listbox"],[role="dialog"],[data-radix-popper-content-wrapper]');
      // Some Crew menus put search in the listbox's immediate wrapper.
      if (!popup || !popup.contains(input)) popup = groupList.parentElement;
      if (!popup || !popup.contains(input)) return;
      searchActive = !!String(input.value || '').trim();
      schedule();
    }, true);
    document.addEventListener('click', function(evt) {
      var header = evt.target && evt.target.closest && evt.target.closest('[data-kiro-byo-provider-group]');
      if (!header || !document.querySelector('[data-testid="composer-model-chip"]')) return;
      evt.preventDefault(); evt.stopPropagation();
      var key = header.getAttribute('data-kiro-byo-provider-group');
      collapsedProviders[key] = header.getAttribute('aria-expanded') === 'true';
      manuallyToggledProviders[key] = true;
      schedule();
    }, true);
