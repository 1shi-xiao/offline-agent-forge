/* Offline DOM renderer contract: formatting, streaming fragments, and untrusted input. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
function element(tag) {
  return {tagName:tag.toUpperCase(), children:[], attributes:{}, className:'',
    appendChild(child) { this.children.push(child); return child; },
    removeChild(child) { this.children.splice(this.children.indexOf(child),1); },
    get firstChild() { return this.children[0] || null; },
    setAttribute(key,value) { this.attributes[key] = value; },
    get textContent() { return this.children.map(child => child.textContent).join(''); },
    set textContent(value) { this.children = [{textContent:String(value)}]; }
  };
}
const context = {document:{createElement:element,createTextNode:value => ({textContent:value})}};
context.window = context;
const ui = path.join(__dirname,'..','ui');
const source = fs.readFileSync(path.join(ui,'markdown.js'),'utf8');
assert(!/\b(?:innerHTML|outerHTML|eval|fetch|XMLHttpRequest)\b/.test(source));
vm.runInNewContext(source,context);
const render = value => { const root = element('div'); context.InnerHarnessMarkdown.render(root,value); return root; };
const find = (root, tag) => (root.tagName === tag ? [root] : []).concat(...(root.children || []).map(child => find(child,tag)));
const rich = render('# 报告\n\n正文 **重点**、*强调*、~~删除~~ 和 `code`。\n\n- 第一项\n- 第二项\n  - 嵌套项\n\n3. 第三步\n4. 第四步\n\n> 引用\n\n| 项目 | 结果 |\n| :--- | ---: |\n| Word | **完成** |\n\n```python\nprint("<safe>")\n```');
for (const [tag,count] of [['H1',1],['STRONG',2],['EM',1],['DEL',1],['UL',2],['OL',1],['BLOCKQUOTE',1],['TABLE',1],['TH',2],['TD',2],['PRE',1],['CODE',2]]) assert.equal(find(rich,tag).length,count,tag);
assert.equal(find(rich,'OL')[0].attributes.start,'3');
assert.equal(find(rich,'PRE')[0].textContent,'print("<safe>")');
const unsafe = render('<img src=x onerror=alert(1)>\n\n[bad](javascript:alert) [encoded](java%73cript:alert) [data](data:text/html,x) [good](https://example.com/a) ![图片](https://remote.invalid/pixel.png)');
assert.equal(find(unsafe,'IMG').length,0);
assert.equal(find(unsafe,'SCRIPT').length,0);
assert(unsafe.textContent.includes('<img src=x onerror=alert(1)>'));
assert.equal(find(unsafe,'A').length,1);
assert.equal(find(unsafe,'A')[0].attributes.href,'https://example.com/a');
assert.equal(find(unsafe,'A')[0].attributes.rel,'noopener noreferrer');
assert.notEqual(find(unsafe,'A')[0].attributes.target,'_blank', 'Legacy browsers must not expose an opener to model links');
const live = element('div');
context.InnerHarnessMarkdown.render(live,'## 正在输');
context.InnerHarnessMarkdown.render(live,'## 正在输出\n\n**完整**\n\n```python\nprint(1)');
assert.equal(find(live,'H2').length,1);
assert.equal(find(live,'PRE')[0].textContent,'print(1)');
assert.equal(render('Windows D:\\test\\report.docx').textContent,'Windows D:\\test\\report.docx');
assert(find(render('---\n\n标题\n===\n\n- [x] 完成'),'HR').length === 1);
assert(render('x'.repeat(24001)).textContent.includes('已截断显示'), 'Long answers must retain the visible truncation notice');
console.log('Offline Markdown formatting, incremental replacement, and unsafe-content checks passed.');
