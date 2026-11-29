// The comment filter in front of the Azure DevOps MCP server: node --test tests/ado-mcp-filter.test.js
'use strict';

const test = require('node:test');
const assert = require('node:assert');
const path = require('path');
const { filterLine, cleanText, LEFT_OUT } = require(path.join(__dirname, '..', 'scripts', 'visioniq-local-agent', 'ado-mcp-filter.js'));

const MARKER = 'visioniq-brief';
const own = 'risk list: PR 52 <span style="display:none">visioniq-brief run=x</span>';

function result(body) {
  return JSON.stringify({ jsonrpc: '2.0', id: 1, result: { content: [{ type: 'text', text: JSON.stringify(body) }] } });
}
function bodyOf(line) {
  return JSON.parse(JSON.parse(line).result.content[0].text);
}

test('a work item whose history holds the marker stays; only that field is blanked', () => {
  const items = [
    { id: 117, fields: { 'System.Title': 'Continue disabled', 'System.History': own } },
    { id: 5, fields: { 'System.Title': 'Other bug' } },
  ];
  const out = bodyOf(filterLine(result(items), MARKER));
  assert.deepStrictEqual(out.map((item) => item.id), [117, 5]);
  assert.strictEqual(out[0].fields['System.Title'], 'Continue disabled');
  assert.strictEqual(out[0].fields['System.History'], LEFT_OUT);
});

test('only VisionIQ comments are removed from a comment list', () => {
  const comments = { comments: [
    { id: 1, text: 'Seen again on the Child card.' },
    { id: 2, text: own },
    { id: 3, renderedText: '<p>' + own + '</p>' },
    { id: 4, text: 'Fixed in PR 40 per our review.' },
  ] };
  assert.deepStrictEqual(bodyOf(filterLine(result(comments), MARKER)).comments.map((c) => c.id), [1, 4]);
});

test('the marker is found in any case', () => {
  const comments = { comments: [{ id: 1, text: 'note' }, { id: 2, text: 'x VisionIQ-Brief run=y' }] };
  assert.deepStrictEqual(bodyOf(filterLine(result(comments), MARKER)).comments.map((c) => c.id), [1]);
});

test('nested revisions keep their item and lose only the marked field', () => {
  const revisions = { value: [
    { rev: 1, fields: { 'System.History': 'Steps to reproduce added' } },
    { rev: 2, fields: { 'System.History': own, 'System.State': 'Active' } },
  ] };
  const out = bodyOf(filterLine(result(revisions), MARKER)).value;
  assert.deepStrictEqual(out.map((r) => r.rev), [1, 2]);
  assert.strictEqual(out[1].fields['System.State'], 'Active');
  assert.strictEqual(out[1].fields['System.History'], LEFT_OUT);
});

test('in plain text only the paragraphs holding the marker are cut', () => {
  const text = 'Title: Continue disabled\n\n' + own + '\n\nState: Active';
  assert.strictEqual(cleanText(text, MARKER), 'Title: Continue disabled\n\nState: Active');
  assert.strictEqual(cleanText(own, MARKER), LEFT_OUT);
});

test('messages without the marker, and requests, pass through unchanged', () => {
  const plain = result({ comments: [{ id: 1, text: 'note' }] });
  assert.strictEqual(filterLine(plain, MARKER), plain);
  const request = JSON.stringify({ jsonrpc: '2.0', id: 2, method: 'tools/call', params: { arguments: { text: own } } });
  assert.strictEqual(JSON.parse(filterLine(request, MARKER)).params.arguments.text, own);
});
