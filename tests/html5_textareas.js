const fs = require('node:fs');
const parse5 = require('parse5');

const root = parse5.parseFragment(fs.readFileSync(0, 'utf8'));
const values = {};

function textContent(node) {
  if (node.nodeName === '#text') return node.value;
  return (node.childNodes || []).map(textContent).join('');
}

function visit(node) {
  if (node.tagName === 'textarea') {
    const name = node.attrs.find(({ name }) => name === 'name')?.value;
    values[name] = textContent(node);
  }
  for (const child of node.childNodes || []) visit(child);
}

visit(root);
process.stdout.write(JSON.stringify(values));
