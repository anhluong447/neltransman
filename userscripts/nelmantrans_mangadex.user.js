// ==UserScript==
// @name         NelManTrans MangaDex Bridge
// @namespace    https://github.com/anhluong447/neltransman
// @version      0.1.0
// @description  Sync active MangaDex chapter & page focus to the local NelManTrans desktop reader
// @match        https://mangadex.org/*
// @grant        GM_xmlhttpRequest
// @connect      127.0.0.1
// @connect      api.mangadex.org
// ==/UserScript==

(function () {
  "use strict";

  const BRIDGE_URL = "http://127.0.0.1:18765";
  let lastChapterId = null;
  let lastPageIndex = -1;

  function parseLocation() {
    const match = window.location.pathname.match(/^\/chapter\/([0-9a-f-]+)(?:\/(\d+))?/i);
    if (!match) return null;
    const chapterId = match[1];
    const pageIndex = match[2] ? Math.max(0, parseInt(match[2], 10) - 1) : 0;
    return { chapterId, pageIndex };
  }

  function postBridge(path, body) {
    GM_xmlhttpRequest({
      method: "POST",
      url: `${BRIDGE_URL}${path}`,
      headers: { "Content-Type": "application/json" },
      data: JSON.stringify(body),
      onerror: (err) => console.debug("[NelManTrans] Bridge offline:", err),
    });
  }

  async function syncChapter(chapterId, pageIndex) {
    try {
      const [metaRes, atHomeRes] = await Promise.all([
        fetch(`https://api.mangadex.org/chapter/${chapterId}?includes[]=manga`),
        fetch(`https://api.mangadex.org/at-home/server/${chapterId}`),
      ]);
      if (!metaRes.ok || !atHomeRes.ok) return;

      const meta = await metaRes.json();
      const atHome = await atHomeRes.json();
      const chData = meta.data;
      const mangaRel = (chData.relationships || []).find((r) => r.type === "manga");
      const seriesId = mangaRel ? mangaRel.id : chapterId;
      const titles = mangaRel?.attributes?.title || {};
      const seriesTitle = titles.en || titles.ja || Object.values(titles)[0] || "MangaDex";
      const chNum = chData.attributes?.chapter || "?";
      const chapterLabel = `Ch. ${chNum}`;

      const baseUrl = atHome.baseUrl;
      const hash = atHome.chapter.hash;
      const files = atHome.chapter.data || [];
      const pageUrls = files.map((file) => `${baseUrl}/data/${hash}/${file}`);
      if (!pageUrls.length) return;

      lastChapterId = chapterId;
      lastPageIndex = pageIndex;
      postBridge("/v1/chapter/sync", {
        series_id: seriesId,
        series_title: seriesTitle,
        chapter_id: chapterId,
        chapter_label: chapterLabel,
        current_page: pageIndex,
        page_urls: pageUrls,
      });
    } catch (e) {
      console.debug("[NelManTrans] Sync failed:", e);
    }
  }

  function handleRouteChange() {
    const info = parseLocation();
    if (!info) return;
    if (info.chapterId !== lastChapterId) {
      syncChapter(info.chapterId, info.pageIndex);
    } else if (info.pageIndex !== lastPageIndex) {
      lastPageIndex = info.pageIndex;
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
