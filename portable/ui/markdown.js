/* Local ES5 Markdown subset. Build DOM nodes; model text never becomes HTML. */
(function () {
  'use strict';
  var MAX_TEXT = 24000;
  function make(tag, value) {
    var result = document.createElement(tag);
    if (value !== undefined) { result.textContent = value; }
    return result;
  }
  function plain(target, value) { target.appendChild(document.createTextNode(value)); }
  function safeLink(value) {
    return /^(https?:\/\/|mailto:)/i.test(value) && !/[\u0000-\u0020\u007f\\]/.test(value);
  }
  function inline(target, value, depth) {
    if (depth > 8) { plain(target, value); return; }
    var pattern = /\\([\\`*_[\]{}()#+.!|>~-])|(`+)([^`]*?)\2|!\[([^\]\n]*)\]\(([^\s)]+)\)|\[([^\]\n]+)\]\(([^\s)]+)\)|(\*\*|__)(?=\S)([\s\S]*?\S)\8|~~(?=\S)([\s\S]*?\S)~~|\*(?=\S)([^*\n]*?\S)\*|\n/g;
    var match, offset = 0, child, href;
    while ((match = pattern.exec(value))) {
      plain(target, value.slice(offset, match.index));
      if (match[1]) { plain(target, match[1]); }
      else if (match[2]) { target.appendChild(make('code', match[3])); }
      else if (match[4] !== undefined) { plain(target, '[图片：' + match[4] + ']'); }
      else if (match[6]) {
        href = match[7];
        child = make(safeLink(href) ? 'a' : 'span');
        if (safeLink(href)) {
          child.setAttribute('href', href);
          child.setAttribute('rel', 'noopener noreferrer');
        }
        inline(child, match[6], depth + 1); target.appendChild(child);
      } else if (match[8] || match[10] || match[11]) {
        child = make(match[8] ? 'strong' : match[10] ? 'del' : 'em');
        inline(child, match[9] || match[10] || match[11], depth + 1); target.appendChild(child);
      } else { target.appendChild(make('br')); }
      offset = pattern.lastIndex;
    }
    plain(target, value.slice(offset));
  }
  function cells(line) {
    line = line.replace(/^\s*\|/, '').replace(/\|\s*$/, '');
    var result = [], current = '', escaped = false, code = false, i, char;
    for (i = 0; i < line.length; i += 1) {
      char = line.charAt(i);
      if (char === '|' && !escaped && !code) { result.push(current.replace(/^\s+|\s+$/g, '')); current = ''; }
      else { current += char; }
      if (char === '`' && !escaped) { code = !code; }
      escaped = char === '\\' && !escaped;
    }
    result.push(current.replace(/^\s+|\s+$/g, '')); return result;
  }
  function tableRule(line) {
    var row = cells(line), i;
    if (line.indexOf('|') < 0) { return false; }
    for (i = 0; i < row.length; i += 1) { if (!/^:?-{3,}:?$/.test(row[i])) { return false; } }
    return row.length > 0;
  }
  function listMarker(line) { return /^( {0,3})([-+*]|\d+[.)])\s+(.*)$/.exec(line); }
  function special(lines, i) {
    return /^\s*$/.test(lines[i]) || /^ {0,3}(`{3,}|~{3,}|#{1,6}\s|>|(?:[-*_]\s*){3,}$)/.test(lines[i]) ||
      listMarker(lines[i]) || (i + 1 < lines.length && (/^\s*(?:=+|-+)\s*$/.test(lines[i + 1]) || tableRule(lines[i + 1])));
  }
  function blocks(target, lines, depth) {
    if (depth > 8) { var fallback = make('p'); inline(fallback, lines.join('\n'), 0); target.appendChild(fallback); return; }
    var i = 0, match, child, collected, marker, ordered, list, item, indent, next, j, row, rule, table, head, body, tr, td, wrap;
    while (i < lines.length) {
      if (/^\s*$/.test(lines[i])) { i += 1; continue; }
      match = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(lines[i]);
      if (match) {
        collected = []; i += 1;
        while (i < lines.length && !new RegExp('^ {0,3}' + match[1].charAt(0) + '{' + match[1].length + ',}\\s*$').test(lines[i])) { collected.push(lines[i]); i += 1; }
        child = make('pre'); child.appendChild(make('code', collected.join('\n'))); target.appendChild(child);
        if (i < lines.length) { i += 1; } continue;
      }
      match = /^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$/.exec(lines[i]);
      if (match) { child = make('h' + match[1].length); inline(child, match[2], 0); target.appendChild(child); i += 1; continue; }
      if (i + 1 < lines.length && /^\s*(=+|-+)\s*$/.test(lines[i + 1])) {
        child = make(lines[i + 1].indexOf('=') >= 0 ? 'h1' : 'h2'); inline(child, lines[i], 0); target.appendChild(child); i += 2; continue;
      }
      if (/^ {0,3}(?:\*\s*){3,}$|^ {0,3}(?:-\s*){3,}$|^ {0,3}(?:_\s*){3,}$/.test(lines[i])) { target.appendChild(make('hr')); i += 1; continue; }
      if (/^ {0,3}>/.test(lines[i])) {
        collected = [];
        while (i < lines.length && /^ {0,3}>/.test(lines[i])) { collected.push(lines[i].replace(/^ {0,3}> ?/, '')); i += 1; }
        child = make('blockquote'); blocks(child, collected, depth + 1); target.appendChild(child); continue;
      }
      if (i + 1 < lines.length && lines[i].indexOf('|') >= 0 && tableRule(lines[i + 1])) {
        row = cells(lines[i]); rule = cells(lines[i + 1]); table = make('table'); head = make('thead'); tr = make('tr');
        for (j = 0; j < row.length; j += 1) { td = make('th'); inline(td, row[j], 0); tr.appendChild(td); }
        head.appendChild(tr); table.appendChild(head); body = make('tbody'); i += 2;
        while (i < lines.length && !/^\s*$/.test(lines[i]) && lines[i].indexOf('|') >= 0) {
          collected = cells(lines[i]); tr = make('tr');
          for (j = 0; j < row.length; j += 1) {
            td = make('td'); inline(td, collected[j] || '', 0);
            if (rule[j] && /:$/.test(rule[j])) { td.className = /^:/.test(rule[j]) ? 'align-center' : 'align-right'; }
            tr.appendChild(td);
          }
          body.appendChild(tr); i += 1;
        }
        table.appendChild(body); wrap = make('div'); wrap.className = 'markdown-table'; wrap.setAttribute('tabindex', '0'); wrap.appendChild(table); target.appendChild(wrap); continue;
      }
      marker = listMarker(lines[i]);
      if (marker) {
        ordered = /^\d/.test(marker[2]); list = make(ordered ? 'ol' : 'ul');
        if (ordered) { list.setAttribute('start', String(parseInt(marker[2], 10))); }
        indent = marker[1].length;
        while (i < lines.length && (marker = listMarker(lines[i])) && marker[1].length === indent && /^\d/.test(marker[2]) === ordered) {
          collected = [marker[3]]; next = indent + marker[2].length + 1; i += 1;
          while (i < lines.length) {
            if (/^\s*$/.test(lines[i])) {
              if (i + 1 < lines.length && new RegExp('^ {' + next + ',}\\S').test(lines[i + 1])) { collected.push(''); i += 1; continue; }
              break;
            }
            if (!new RegExp('^ {' + next + ',}').test(lines[i])) { break; }
            collected.push(lines[i].slice(next)); i += 1;
          }
          item = make('li');
          if (/^\[[ xX]\]\s/.test(collected[0])) { collected[0] = collected[0].replace(/^\[([ xX])\]\s/, function (all, done) { return done.toLowerCase() === 'x' ? '☑ ' : '☐ '; }); }
          blocks(item, collected, depth + 1); list.appendChild(item);
        }
        target.appendChild(list); continue;
      }
      collected = [lines[i]]; i += 1;
      while (i < lines.length && !special(lines, i)) { collected.push(lines[i]); i += 1; }
      child = make('p'); inline(child, collected.join('\n'), 0); target.appendChild(child);
    }
  }
  window.InnerHarnessMarkdown = {render: function (target, value) {
    while (target.firstChild) { target.removeChild(target.firstChild); }
    value = String(value || '');
    blocks(target, value.slice(0, MAX_TEXT).replace(/\r\n?/g, '\n').split('\n'), 0);
    if (value.length > MAX_TEXT) { target.appendChild(make('p', '[内容较长，已截断显示；完整记录保存在任务目录]')); }
  }};
}());
