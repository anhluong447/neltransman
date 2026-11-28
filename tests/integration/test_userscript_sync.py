"""Contract test running userscripts/nelmantrans_mangadex.user.js inside Node.js stub."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

USERSCRIPT_PATH = (
    Path(__file__).resolve().parents[2] / "userscripts" / "nelmantrans_mangadex.user.js"
)


@pytest.mark.skipif(shutil.which("node") is None, reason="node runtime not found on PATH")
def test_userscript_dedup_out_of_order_and_offline_retry(tmp_path: Path) -> None:
    harness = r"""
const fs = require("fs");
const vm = require("vm");

const scriptSrc = fs.readFileSync(process.argv[2], "utf8");

const CH_A = "aaaaaaaa-0000-0000-0000-000000000001";
const CH_B = "bbbbbbbb-0000-0000-0000-000000000002";
const CH_C = "cccccccc-0000-0000-0000-000000000003";

let currentPath = `/chapter/${CH_A}/1`;
let pollFn = null;
const pendingFetches = [];
const bridgePosts = [];
let bridgeOnline = true;
const gmStore = { bridge_token: "test-tok" };

async function flushMicrotasks() {
  for (let i = 0; i < 6; i += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
}

const context = {
  console: { debug: (...a) => console.error("[DBG]", ...a), log: () => {}, warn: () => {} },
  window: {
    location: {
      get pathname() { return currentPath; },
    },
    addEventListener: () => {},
  },
  history: {
    pushState: () => {},
    replaceState: () => {},
  },
  setInterval: (fn) => { pollFn = fn; return 1; },
  clearInterval: () => {},
  setTimeout: (fn) => {
    // Do not auto-loop retry timers; let test drive ticks via saved timers
    context._timers.push(fn);
    return context._timers.length;
  },
  clearTimeout: () => {},
  _timers: [],
  GM_getValue: (k, defVal) => (k in gmStore ? gmStore[k] : defVal),
  GM_setValue: (k, v) => { gmStore[k] = v; },
  GM_registerMenuCommand: () => {},
  prompt: () => "test-tok",
  fetch: (url) => new Promise((resolve) => {
    pendingFetches.push({ url, resolve });
  }),
  GM_xmlhttpRequest: (opts) => {
    const body = JSON.parse(opts.data);
    const hdrs = opts.headers || {};
    bridgePosts.push({ url: opts.url, body, headers: hdrs });
    if (!bridgeOnline) {
      if (opts.onerror) opts.onerror(new Error("offline"));
      return;
    }
    if (opts.onload) opts.onload({
      status: 200,
      responseText: JSON.stringify({request_id: "bridge-0123456789abcdef0123456789abcdef"}),
    });
  },
};

function resolveFetchFor(chapterId) {
  const idx = pendingFetches.findIndex((f) => f.url.includes(`/chapter/${chapterId}`));
  if (idx !== -1) {
    const f = pendingFetches.splice(idx, 1)[0];
    f.resolve({
      ok: true,
      json: async () => ({
        data: {
          attributes: { chapter: chapterId === CH_A ? "1" : "2", translatedLanguage: "ko" },
          relationships: [{
            type: "manga",
            id: "series-1",
            attributes: { title: { en: "Manhwa Test" }, originalLanguage: "ko" },
          }],
        },
      }),
    });
  }
  const idxAt = pendingFetches.findIndex((f) => f.url.includes(`/at-home/server/${chapterId}`));
  if (idxAt !== -1) {
    const f = pendingFetches.splice(idxAt, 1)[0];
    f.resolve({
      ok: true,
      json: async () => ({
        baseUrl: "https://cdn1.mangadex.network",
        chapter: { hash: `h-${chapterId}`, data: ["1.jpg", "2.jpg"] },
      }),
    });
  }
}

(async () => {
  vm.runInNewContext(scriptSrc, context);
  await flushMicrotasks();

  // 1) Duplicate polls while CH_A is loading must NOT spawn extra fetches
  const fetchCountAfterAStart = pendingFetches.length;
  if (fetchCountAfterAStart !== 2) {
    throw new Error(`Expected 2 fetches started for CH_A, got ${fetchCountAfterAStart}`);
  }
  pollFn();
  pollFn();
  await flushMicrotasks();
  if (pendingFetches.length !== fetchCountAfterAStart) {
    throw new Error(
      `Expected no duplicate fetch during poll; got ${pendingFetches.length}`
    );
  }

  // 2) Navigate to CH_B, change page to 3/pageIndex=2 while fetching, return B then stale A
  currentPath = `/chapter/${CH_B}/1`;
  pollFn();
  await flushMicrotasks();
  currentPath = `/chapter/${CH_B}/3`;
  resolveFetchFor(CH_B);
  await flushMicrotasks();

  // Stale CH_A arrives late -> MUST BE DROPPED
  resolveFetchFor(CH_A);
  await flushMicrotasks();

  const syncPosts = bridgePosts.filter((p) => p.url.endsWith("/v1/chapter/sync"));
  if (syncPosts.length !== 1 || syncPosts[0].body.chapter_id !== CH_B) {
    throw new Error("Expected single sync for CH_B only, got: " + JSON.stringify(syncPosts));
  }
  if (syncPosts[0].body.current_page !== 2) {
    throw new Error("Expected latest current_page=2, got: " + syncPosts[0].body.current_page);
  }
  if (syncPosts[0].headers["X-NelManTrans-Token"] !== "test-tok") {
    throw new Error("Missing X-NelManTrans-Token header");
  }
  if (syncPosts[0].body.source_language !== "ko" || syncPosts[0].body.original_language !== "ko") {
    throw new Error("Missing language metadata: " + JSON.stringify(syncPosts[0].body));
  }

  // 3) Offline bridge error allows recovery when bridge returns online on later poll/retry
  bridgePosts.length = 0;
  bridgeOnline = false;
  currentPath = `/chapter/${CH_C}/1`;
  pollFn();
  await flushMicrotasks();
  resolveFetchFor(CH_C);
  await flushMicrotasks();

  // Turn bridge online and trigger poll -> must retry and succeed for CH_C
  bridgeOnline = true;
  pollFn();
  await flushMicrotasks();
  resolveFetchFor(CH_C);
  await flushMicrotasks();

  const cPosts = bridgePosts.filter(
    (p) => p.url.endsWith("/v1/chapter/sync") && p.body.chapter_id === CH_C
  );
  if (cPosts.length < 2) {
    throw new Error("Expected retry sync for CH_C after bridge online, got " + cPosts.length);
  }
  console.log(JSON.stringify({ ok: true }));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    harness_file = tmp_path / "run_userscript_test.js"
    harness_file.write_text(harness, encoding="utf-8")
    proc = subprocess.run(
        ["node", str(harness_file), str(USERSCRIPT_PATH)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert json.loads(proc.stdout.strip())["ok"] is True
    assert "bridge.sync.retry" in proc.stderr
    assert "bridge-0123456789abcdef0123456789abcdef" in proc.stderr
    assert "test-tok" not in proc.stderr
