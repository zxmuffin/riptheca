// Riptheca v3 extension. Same file in firefox/ and chrome/. Do not diverge.
const browserApi = typeof browser !== "undefined" ? browser : chrome;

const SERVER_URL = "http://127.0.0.1:5000";

const NOTIFICATION_TTL_MS = 3000;

async function describeRejection(response) {
  let detail = "";
  try {
    const payload = await response.json();
    if (payload && typeof payload.error === "string") {
      detail = payload.error;
    }
  } catch (e) {
    detail = "";
  }
  return detail
    ? "Riptheca rejected: " + detail
    : "Riptheca rejected: HTTP " + response.status;
}

function announce(message) {
  const api = browserApi.notifications;
  if (!api || typeof api.create !== "function") {
    return;
  }
  const id = "riptheca-notice-" + Date.now();
  const options = {
    type: "basic",
    iconUrl: "icon.png",
    title: "Riptheca",
    message: message,
  };
  let created = null;
  try {
    created = api.create(id, options);
  } catch (e) {
    console.error("[!] Notification failed:", e);
    return;
  }
  if (created && typeof created.catch === "function") {
    created.catch(() => {});
  }
  setTimeout(() => {
    try {
      const cleared = api.clear(id);
      if (cleared && typeof cleared.catch === "function") {
        cleared.catch(() => {});
      }
    } catch (e) {
      // Notification may already be gone; nothing to do.
    }
  }, NOTIFICATION_TTL_MS);
}

const VIDEO_FORMATS = [
  "BESTp",
  "2160p",
  "1440p",
  "1080p",
  "720p",
  "480p",
  "360p",
  "240p",
  "144p",
];

const VIDEO_SORTS = [
  { title: "Video (Compression)", sort: null },
  { title: "Video (Bitrate)", sort: "res,br" },
  { title: "Video (FPS)", sort: "res,fps" },
];

const AUDIO_FORMATS = ["mp3", "opus"];

// Artist catalog pages on YouTube Music (ADR 0018): the extended
// audio submenus appear on the page background only.
const ARTIST_URL_PATTERNS = [
  "*://music.youtube.com/@*",
  "*://music.youtube.com/channel/*",
  "*://music.youtube.com/browse/MPADUC*",
];

const RELEASE_FILTERS = [
  { id: "album", title: "Albums only" },
  { id: "ep", title: "EPs only" },
  { id: "single", title: "Singles only" },
];

async function isServerAvailable() {
  try {
    const resp = await fetch(SERVER_URL + "/test", { method: "POST" });
    return resp.ok;
  } catch (e) {
    return false;
  }
}

async function getContextArtist(tabId, tabUrl) {
  if (!tabUrl) return null;
  const isArtistPage =
    tabUrl.includes("@") ||
    tabUrl.includes("/channel/") ||
    tabUrl.includes("/browse/MPADUC");
  if (!isArtistPage) return null;
  try {
    const results = await browserApi.scripting.executeScript({
      target: { tabId: tabId },
      func: () => {
        const h1 = document.querySelector("h1");
        return h1 ? h1.innerText.trim() : null;
      },
    });
    return results[0]?.result || null;
  } catch (e) {
    console.error("[!] Context extraction failed:", e);
    return null;
  }
}

async function sendDownload(
  url, mode, quality, videoSort, tabId, tabUrl, releaseFilter
) {
  if (!(await isServerAvailable())) {
    console.error("[!] Riptheca server is not running");
    announce("Riptheca server is not running. Start Riptheca and try again.");
    return;
  }

  const body = { url, mode, quality };
  if (videoSort) {
    body.video_sort = videoSort;
  }
  if (releaseFilter) {
    body.release_filter = releaseFilter;
  }

  if (tabId !== undefined && tabUrl) {
    const contextArtist = await getContextArtist(tabId, tabUrl);
    if (contextArtist) {
      body.context_artist = contextArtist;
    }
  }

  try {
    const response = await fetch(SERVER_URL + "/download", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (response.ok) {
      const payload = await response.json();
      const filter = RELEASE_FILTERS.find((f) => f.id === releaseFilter);
      const label = filter ? ", " + filter.title : "";
      console.log(
        "[+] Riptheca accepted: " +
          mode +
          "/" +
          quality +
          label +
          " " +
          url +
          " (task " +
          payload.task_id +
          ")"
      );
      announce("Added to queue (" + mode + "/" + quality + label + ")");
    } else {
      const detail = await describeRejection(response);
      console.error("[!] Riptheca error:", detail);
      announce(detail);
    }
  } catch (e) {
    console.error("[!] Connection failed. Is Riptheca running?", e);
    announce("Riptheca server is not running. Start Riptheca and try again.");
  }
}

async function createMenus() {
  await browserApi.contextMenus.removeAll();

  const parent = "riptheca";
  await browserApi.contextMenus.create({
    id: parent,
    title: "Riptheca",
    contexts: ["link", "page"],
  });

  for (const mode of VIDEO_SORTS) {
    const modeId = "riptheca-video-" + mode.title;
    await browserApi.contextMenus.create({
      id: modeId,
      title: mode.title,
      parentId: parent,
      contexts: ["link", "page"],
    });
    for (const format of VIDEO_FORMATS) {
      await browserApi.contextMenus.create({
        id: modeId + "-" + format,
        title: format,
        parentId: modeId,
        contexts: ["link", "page"],
      });
    }
  }

  await browserApi.contextMenus.create({
    id: "riptheca-separator",
    type: "separator",
    parentId: parent,
    contexts: ["link", "page"],
  });

  for (const format of AUDIO_FORMATS) {
    await browserApi.contextMenus.create({
      id: "riptheca-audio-" + format,
      title: "Audio (" + format + ")",
      parentId: parent,
      contexts: ["link", "page"],
    });
  }

  // Artist-catalog submenus: page background only, artist pages only.
  await browserApi.contextMenus.create({
    id: "riptheca-choice-separator",
    type: "separator",
    parentId: parent,
    contexts: ["page"],
    documentUrlPatterns: ARTIST_URL_PATTERNS,
  });
  for (const format of AUDIO_FORMATS) {
    const choiceId = "riptheca-choice-" + format;
    await browserApi.contextMenus.create({
      id: choiceId,
      title: "Audio of choice (" + format + ")",
      parentId: parent,
      contexts: ["page"],
      documentUrlPatterns: ARTIST_URL_PATTERNS,
    });
    for (const filter of RELEASE_FILTERS) {
      await browserApi.contextMenus.create({
        id: choiceId + "-" + filter.id,
        title: filter.title,
        parentId: choiceId,
        contexts: ["page"],
      });
    }
  }
}

browserApi.runtime.onInstalled.addListener(createMenus);

// Toolbar icon: manifest "action" keeps the icon visible with a
// "Riptheca" tooltip; the click is not wired to any UX yet. Re-add a
// listener here when a status popup or /test ping is decided.

browserApi.contextMenus.onClicked.addListener(async (info, tab) => {
  const url = info.linkUrl || info.pageUrl;
  if (!url || !tab || !tab.id) {
    return;
  }

  const tabId = tab.id;
  const tabUrl = tab.url || "";
  const itemId = info.menuItemId || "";

  if (itemId.startsWith("riptheca-video-")) {
    const sort = VIDEO_SORTS.find((m) =>
      itemId.startsWith("riptheca-video-" + m.title)
    );
    const format = VIDEO_FORMATS.find((f) => itemId.endsWith("-" + f));
    await sendDownload(
      url,
      "video",
      format || "BESTp",
      sort ? sort.sort : null,
      tabId,
      tabUrl
    );
    return;
  }

  if (itemId.startsWith("riptheca-choice-")) {
    const filter = RELEASE_FILTERS.find(
      (f) => itemId.endsWith("-" + f.id)
    );
    const format = AUDIO_FORMATS.find(
      (f) => itemId.startsWith("riptheca-choice-" + f)
    );
    await sendDownload(
      tabUrl || url,
      "audio",
      format || "mp3",
      null,
      tabId,
      tabUrl,
      filter ? filter.id : null
    );
    return;
  }

  if (itemId.startsWith("riptheca-audio-")) {
    const format = AUDIO_FORMATS.find((f) => itemId.endsWith("-" + f));
    const targetUrl = url;
    await sendDownload(
      targetUrl,
      "audio",
      format || "mp3",
      null,
      tabId,
      tabUrl
    );
  }
});
