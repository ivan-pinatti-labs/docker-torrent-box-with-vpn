// SPDX-License-Identifier: Apache-2.0
// Copyright 2022 Ivan Pinatti
//
// Tests for the JavaScript scripts/wire-connections.sh hands to
// Audiobookshelf's node (audiobookshelf_patch_js), which sends the PATCH that
// sets a library's nightly scan: the image's wget cannot send one (#549).
//
// The shell tests stub `podman exec`, so they never run this code. Here it is
// read out of the script as it ships and run with stand ins for `fetch` and
// `process`, so a wrong method, a missing header or an unhandled failure
// shows up without a container.

'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const wire = path.join(__dirname, '..', '..', 'scripts', 'wire-connections.sh');
const [, code] = fs
  .readFileSync(wire, 'utf8')
  .match(/audiobookshelf_patch_js\(\) \{\n {2}cat <<'JS'\n([\s\S]*?)\nJS\n/);

// Runs the code as `node -e <code> url key body` would, with `fetch` doing
// what `answer` says, and resolves with the exit status and the request.
function patch(answer) {
  return new Promise((resolve) => {
    const request = {};
    const context = {
      process: {
        argv: ['node', 'https://abs/api/libraries/l1', 'abs-key', '{"settings":{}}'],
        exit: (status) => resolve({ status, request }),
      },
      fetch: (url, options) => {
        Object.assign(request, { url, ...options });
        return answer();
      },
    };
    vm.runInNewContext(code, context);
  });
}

test('a library answering 2xx is a success', async () => {
  const { status, request } = await patch(() => Promise.resolve({ ok: true }));
  assert.equal(status, 0);
  assert.equal(request.url, 'https://abs/api/libraries/l1');
  assert.equal(request.method, 'PATCH');
  assert.deepEqual({ ...request.headers }, {
    Authorization: 'Bearer abs-key',
    'Content-Type': 'application/json',
  });
  assert.equal(request.body, '{"settings":{}}');
});

test('an HTTP error is a failure', async () => {
  const { status } = await patch(() => Promise.resolve({ ok: false }));
  assert.equal(status, 1);
});

test('a request that never gets an answer is a failure', async () => {
  const { status } = await patch(() => Promise.reject(new Error('refused')));
  assert.equal(status, 1);
});
