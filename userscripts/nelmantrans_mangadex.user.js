// ==UserScript==
// @name         NelManTrans MangaDex Bridge
// @namespace    https://github.com/anhluong447/neltransman
// @version      0.2.0
// @description  Sync active MangaDex chapter & page focus to the local NelManTrans desktop reader
// @match        https://mangadex.org/*
// @grant        GM_xmlhttpRequest
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_registerMenuCommand
// @connect      127.0.0.1
// @connect      api.mangadex.org
// @connect      api.mangadex.network
// ==/UserScript==

(function () {
  "use strict";

  const BRIDGE_URL = "http://127.0.0.1:18765";
  const TOKEN_KEY = "bridge_token";
  const REQUEST_TIMEOUT_MS = 15000;
  const MAX_RETRIES = 3;

  let lastSyncedChapterId = null;
  let lastSyncedPageIndex = -1;
  let inFlightChapterId = null;
  let syncSeq = 0;
  let retryCount = 0;
  let retryTimer = null;

  if (typeof GM_registerMenuCommand === "function") {
    GM_registerMenuCommand("NelManTrans: Đặt Bridge Token", () => {
      const current = typeof GM_getValue === "function" ? GM_getValue(TOKEN_KEY, "") : "";
      const entered = prompt("Nhập X-NelManTrans-Token từ desktop app:", current);
      if (entered !== null && typeof GM_setValue === "function") {
        GM_setValue(TOKEN_KEY, String(entered).trim());
      }
    });
  }

  function getAuthToken() {
    if (typeof GM_getValue === "function") {
      return String(GM_getValue(TOKEN_KEY, "") || "").trim();
    }
    return "";
  }

  function parseLocation() {
    const match = window.location.pathname.match(/^\/chapter\/([0-9a-f-]+)(?:\/(\d+))?/i);
    if (!match) return null;
    const chapterId = match[1];
    const pageIndex = match[2] ? Math.max(0, parseInt(match[2], 10) - 1) : 0;
    return { chapterId, pageIndex };
  }

  function postBridge(path, body, onSuccess, onFailure) {
    const headers = { "Content-Type": "application/json" };
    const token = getAuthToken();
    if (token) {
      headers["X-NelManTrans-Token"] = token;
    }
    GM_xmlhttpRequest({
      method: "POST",
      url: `${BRIDGE_URL}${path}`,
      headers,
      data: JSON.stringify(body),
      timeout: REQUEST_TIMEOUT_MS,
      onload: (resp) => {
        if (resp && resp.status >= 200 && resp.status < 300) {
          if (onSuccess) onSuccess(resp);
        } else {
          if (onFailure) onFailure(new Error(`Bridge HTTP ${resp ? resp.status : "unknown"}`));
        }
      },
      onerror: (err) => {
        console.debug("[NelManTrans] bridge.request.offline");
        if (onFailure) onFailure(err);
      },
      ontimeout: () => {
        console.debug("[NelManTrans] bridge.request.timeout");
        if (onFailure) onFailure(new Error("Bridge request timeout"));
      },
    });
  }

  function scheduleRetry(chapterId) {
    if (retryTimer !== null || retryCount >= MAX_RETRIES) return;
    retryCount += 1;
    const delayMs = 800 * retryCount;
    console.debug("[NelManTrans] bridge.sync.retry", {
      attempt: retryCount, retry_delay_ms: delayMs, trace_id: "browser-" + syncSeq,
    });
    retryTimer = setTimeout(() => {
      retryTimer = null;
      const latest = parseLocation();
      if (latest && latest.chapterId === chapterId && lastSyncedChapterId !== chapterId) {
        syncChapter(chapterId, latest.pageIndex);
      }
    }, delayMs);
  }

  async function syncChapter(chapterId) {
    if (inFlightChapterId === chapterId) return;

    const mySeq = ++syncSeq;
    const traceId = "browser-" + mySeq;
    console.debug("[NelManTrans] bridge.sync.started", {trace_id: traceId});
    inFlightChapterId = chapterId;
    if (retryTimer !== null) {
      clearTimeout(retryTimer);
      retryTimer = null;
    }

    try {
      const [metaRes, atHomeRes] = await Promise.all([
        fetch(`https://api.mangadex.org/chapter/${chapterId}?includes[]=manga`),
        fetch(`https://api.mangadex.org/at-home/server/${chapterId}`),
      ]);
      if (mySeq !== syncSeq) return;
      const curRoute = parseLocation();
      if (!curRoute || curRoute.chapterId !== chapterId) return;
      if (!metaRes.ok || !atHomeRes.ok) {
        inFlightChapterId = null;
        scheduleRetry(chapterId);
        return;
      }

      const meta = await metaRes.json();
      const atHome = await atHomeRes.json();
      if (mySeq !== syncSeq) return;
      const latestRoute = parseLocation();
      if (!latestRoute || latestRoute.chapterId !== chapterId) return;

      const chData = meta.data;
      const mangaRel = (chData.relationships || []).find((r) => r.type === "manga");
      const seriesId = mangaRel ? mangaRel.id : chapterId;
      const titles = mangaRel?.attributes?.title || {};
      const seriesTitle = titles.en || titles.ja || Object.values(titles)[0] || "MangaDex";
      const chNum = chData.attributes?.chapter || "?";
      const chapterLabel = `Ch. ${chNum}`;
      const sourceLang = chData.attributes?.translatedLanguage || "auto";
      const origLang = mangaRel?.attributes?.originalLanguage || "";

      const baseUrl = atHome.baseUrl;
      const hash = atHome.chapter.hash;
      const files = atHome.chapter.data || [];
      const pageUrls = files.map((file) => `${baseUrl}/data/${hash}/${file}`);
      if (!pageUrls.length) {
        inFlightChapterId = null;
        return;
      }

      const sentPageIndex = latestRoute.pageIndex;
      postBridge(
        "/v1/chapter/sync",
        {
          series_id: seriesId,
          series_title: seriesTitle,
          chapter_id: chapterId,
          chapter_label: chapterLabel,
          current_page: sentPageIndex,
          page_urls: pageUrls,
          source_language: sourceLang,
          original_language: origLang,
        },
        (response) => {
          if (mySeq === syncSeq) {
            let requestId = "";
            try {
              const candidate = JSON.parse(response.responseText || "{}").request_id;
              if (typeof candidate === "string" && /^bridge-[a-f0-9]{32}$/.test(candidate)) {
                requestId = candidate;
              }
            } catch { /* Older bridge versions may omit a structured response. */ }
            console.debug("[NelManTrans] bridge.sync.completed", {
              trace_id: traceId, request_id: requestId,
            });
            inFlightChapterId = null;
            retryCount = 0;
            lastSyncedChapterId = chapterId;
            const nowRoute = parseLocation();
            lastSyncedPageIndex = sentPageIndex;
            if (nowRoute && nowRoute.chapterId === chapterId && nowRoute.pageIndex !== sentPageIndex) {
              lastSyncedPageIndex = nowRoute.pageIndex;
              postBridge("/v1/page/focus", {
                chapter_id: chapterId,
                current_page: nowRoute.pageIndex,
              });
            }
          }
        },
        () => {
          if (inFlightChapterId === chapterId) {
            inFlightChapterId = null;
          }
          scheduleRetry(chapterId);
        }
      );
    } catch {
      console.debug("[NelManTrans] bridge.sync.failed", {
        trace_id: traceId, reason: "upstream",
      });
      if (inFlightChapterId === chapterId) {
        inFlightChapterId = null;
      }
      scheduleRetry(chapterId);
    }
  }

  function handleRouteChange() {
    const info = parseLocation();
    if (!info) return;
    if (info.chapterId !== lastSyncedChapterId) {
      if (inFlightChapterId !== info.chapterId) {
        retryCount = 0;
        syncChapter(info.chapterId);
      }
    } else if (info.pageIndex !== lastSyncedPageIndex) {
      lastSyncedPageIndex = info.pageIndex;
      postBridge("/v1/page/focus", {
        chapter_id: info.chapterId,
        current_page: info.pageIndex,
      });
    }
  }

  const origPush = history.pushState;
  const origReplace = history.replaceState;
  history.pushState = function (...args) {
    origPush.apply(this, args);
    setTimeout(handleRouteChange, 50);
  };
  history.replaceState = function (...args) {
    origReplace.apply(this, args);
    setTimeout(handleRouteChange, 50);
  };
  window.addEventListener("popstate", () => setTimeout(handleRouteChange, 50));
  setInterval(handleRouteChange, 800);
  handleRouteChange();
})();
