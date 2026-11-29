// Runs the Azure DevOps MCP server and removes VisionIQ's own comments from what it returns.
//   node ado-mcp-filter.js <marker> -- <server command and arguments>
// Messages are newline-delimited JSON-RPC. Requests pass through unchanged. In tool results a
// comment holding the marker is dropped from its list; any other field holding it is blanked, so
// the work item or revision it belongs to stays. The marker is matched in any case.
'use strict';

const { spawn } = require('child_process');
const readline = require('readline');

const LEFT_OUT = "[left out: VisionIQ's own comment]";
const COMMENT_FIELDS = ['text', 'renderedText'];

function holds(text, marker) {
  return typeof text === 'string' && text.toLowerCase().includes(marker.toLowerCase());
}

// A comment (not a work item or revision that merely quotes one): its own text holds the marker.
function isOwnComment(item, marker) {
  return Boolean(item) && typeof item === 'object' && !Array.isArray(item)
    && COMMENT_FIELDS.some((field) => holds(item[field], marker));
}

function clean(value, marker) {
  if (typeof value === 'string') {
    return holds(value, marker) ? LEFT_OUT : value;
  }
  if (Array.isArray(value)) {
    return value.filter((item) => !isOwnComment(item, marker)).map((item) => clean(item, marker));
  }
  if (value && typeof value === 'object') {
    const out = {};
    for (const [key, item] of Object.entries(value)) out[key] = clean(item, marker);
    return out;
  }
  return value;
}

// One text item of a tool result: JSON is cleaned field by field; in plain text only the
// paragraphs holding the marker are cut.
function cleanText(text, marker) {
  if (!holds(text, marker)) return text;
  try {
    return JSON.stringify(clean(JSON.parse(text), marker));
  } catch {
    const kept = text.split(/\r?\n\s*\r?\n/).filter((part) => !holds(part, marker));
    return kept.length ? kept.join('\n\n') : LEFT_OUT;
  }
}

function filterLine(line, marker) {
  if (!holds(line, marker)) return line;
  let message;
  try {
    message = JSON.parse(line);
  } catch {
    return line;
  }
  const content = message && message.result && message.result.content;
  if (Array.isArray(content)) {
    for (const item of content) {
      if (item && item.type === 'text' && typeof item.text === 'string') item.text = cleanText(item.text, marker);
    }
  }
  if (message.result && message.result.structuredContent) {
    message.result.structuredContent = clean(message.result.structuredContent, marker);
  }
  return JSON.stringify(message);
}

function main(argv) {
  const split = argv.indexOf('--');
  const marker = argv[0];
  if (!marker || split !== 1 || argv.length < 3) {
    process.stderr.write('usage: node ado-mcp-filter.js <marker> -- <command> [arguments]\n');
    process.exit(2);
  }
  const [command, ...args] = argv.slice(2);
  // On Windows npx is a .cmd file, which only cmd can start.
  const server = process.platform === 'win32'
    ? spawn('cmd.exe', ['/d', '/c', command, ...args], { stdio: ['pipe', 'pipe', 'inherit'] })
    : spawn(command, args, { stdio: ['pipe', 'pipe', 'inherit'] });
  process.stdin.pipe(server.stdin);
  const lines = readline.createInterface({ input: server.stdout, crlfDelay: Infinity });
  lines.on('line', (line) => process.stdout.write(filterLine(line, marker) + '\n'));
  // Ends once the server has exited and all its output is written.
  let exitCode = null;
  let closed = false;
  const finish = () => { if (closed && exitCode !== null) process.exit(exitCode); };
  lines.on('close', () => { closed = true; finish(); });
  server.on('exit', (code) => { exitCode = code ?? 1; finish(); });
  server.on('error', (error) => {
    process.stderr.write(`VisionIQ: the MCP server could not start: ${error.message}\n`);
    process.exit(1);
  });
}

if (require.main === module) main(process.argv.slice(2));
module.exports = { filterLine, cleanText, LEFT_OUT };
