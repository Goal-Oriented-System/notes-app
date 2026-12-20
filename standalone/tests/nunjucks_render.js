const fs = require('node:fs');
const nunjucks = require('nunjucks');

const templates = process.argv[2];
const name = process.argv[3] || 'notes/editor.html';
const context = JSON.parse(fs.readFileSync(0, 'utf8'));
const env = new nunjucks.Environment(new nunjucks.FileSystemLoader(templates), {
  autoescape: true,
  throwOnUndefined: true,
});
process.stdout.write(env.render(name, context));
