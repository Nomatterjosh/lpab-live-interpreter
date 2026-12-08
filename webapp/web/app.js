import {createCaptionStrip} from "./caption-strip.js";

const $ = (id) => document.getElementById(id);
const outputRate = 16000;
const captions = {
  en: {feed: $("feed-en"), lines: $("lines-en"), partial: $("partial-en"), empty: $("empty-en"), count: $("count-en")},
  zh: {feed: $("feed-zh"), lines: $("lines-zh"), partial: $("partial-zh"), empty: $("empty-zh"), count: $("count-zh")},
};
const choices = [...document.querySelectorAll('input[name="source"]')];
const outputChoices = [...document.querySelectorAll('input[name="output"]')];
const languageButtons = [...document.querySelectorAll("[data-caption-language]")];
const supportedLanguages = new Set(["both", "zh", "en"]);
const dockButton = $("caption-dock");
const preferenceKey = "lpab-caption-preferences";
const hints = {
  zoom: "只接收桌面版 Zoom 播放的原声。",
  tab: "选择正在播放课程的标签页，并勾选「共享标签页音频」。",
};
let service = null;
let serviceConnected = false;
let current = null;
let counts = {en: 0, zh: 0};
let dockState = {open: false, supported: true};
let dockChanging = false;
let ownsDock = false;
let dockUpdate;

function loadPreferences() {
  try {
    const saved = JSON.parse(localStorage.getItem(preferenceKey));
    if (supportedLanguages.has(saved?.language) && Number.isInteger(saved.scale) &&
        saved.scale >= 80 && saved.scale <= 150) return {language: saved.language, scale: saved.scale};
  } catch {}
  return {language: "both", scale: 100};
}

const preferences = loadPreferences();
const strip = createCaptionStrip($("caption-strip"), preferences, selectLanguage);

function selectedOutput() {
  return outputChoices.find((input) => input.checked).value;
}

function selectedMode() {
  if (selectedOutput() === "voice") return "voice";
  return preferences.language === "en" ? "english" : "bilingual";
}

function updateReadiness() {
  if (service === null) return;
  const mode = current?.mode ?? selectedMode();
  const available = mode === "english" ? service.englishReady : service.ready;
  const status = $("service-status");
  status.dataset.ready = String(Boolean(available));
  status.querySelector("span").textContent = !serviceConnected ? "本机服务未连接"
    : mode === "english" ? (available ? "本地英文识别就绪" : "本地英文模型未就绪")
    : available ? "同传服务就绪" : "缺少 API Key";
  $("start").disabled = !available;
  $("sample").disabled = !available;
}

function updatePresentation() {
  const captionMode = selectedOutput() === "captions";
  const englishOnly = current?.mode === "english";
  const language = captionMode ? preferences.language : "both";
  $("console-title").textContent = captionMode ? "课堂实时字幕" : "实时语音同传";
  $("start-label").textContent = captionMode ? "开始字幕" : "开始同传";
  $("stop-label").textContent = captionMode ? "停止字幕" : "停止同传";
  $("sample").textContent = captionMode ? "查看示例" : "试听示例";
  $("voice-volume").hidden = captionMode;
  $("original-control").hidden = captionMode;
  $("caption-original").hidden = !captionMode;
  $("caption-view").hidden = !captionMode;
  $("caption-mode-hint").hidden = !englishOnly;
  $("caption-grid").dataset.language = language;
  $("transcript-en").hidden = language === "zh";
  $("transcript-zh").hidden = language === "en";
  for (const button of languageButtons) {
    const buttonLanguage = button.dataset.captionLanguage;
    button.setAttribute("aria-pressed", String(buttonLanguage === language));
    button.disabled = englishOnly && buttonLanguage !== "en";
  }
  $("caption-scale").value = preferences.scale;
  $("caption-scale-value").textContent = preferences.scale + "%";
  strip.setPreferences({...preferences, englishOnly});
  updateReadiness();
}

function savePreferences() {
  try {
    localStorage.setItem(preferenceKey, JSON.stringify(preferences));
  } catch {}
  updatePresentation();
  if (!dockState.open) return;
  clearTimeout(dockUpdate);
  dockUpdate = setTimeout(() => changeDock("update"), 75);
}

function selectLanguage(language) {
  if (!supportedLanguages.has(language) || (current?.mode === "english" && language !== "en")) return;
  preferences.language = language;
  savePreferences();
}

function showCaptionError(message) {
  $("caption-view-error").textContent = message;
  $("caption-view-error").hidden = !message;
}

function updateDockButton() {
  dockButton.hidden = !dockState.supported;
  dockButton.disabled = dockChanging;
  dockButton.setAttribute("aria-pressed", String(dockState.open));
  dockButton.textContent = dockState.open ? "关闭底部字幕条" : "底部字幕条";
  if (!dockState.open) ownsDock = false;
}

async function refreshDock() {
  if (dockChanging) return;
  try {
    const response = await fetch("/api/caption-dock", {cache: "no-store"});
    if (!response.ok) return;
    const status = await response.json();
    if (!dockChanging) {
      dockState = status;
      updateDockButton();
    }
  } catch {}
}

async function changeDock(action) {
  if (action !== "update" && dockChanging) return;
  if (action !== "update") {
    dockChanging = true;
    updateDockButton();
    showCaptionError("");
  }
  try {
    const response = await fetch("/api/caption-dock", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({action, ...preferences}),
    });
    const result = await response.json();
    if (!response.ok) throw Error(result.error || "底部字幕条未能响应。");
    if (action !== "update") {
      dockState = result;
      ownsDock = action === "open" && result.open;
    }
  } catch (error) {
    showCaptionError(error.message || "无法操作底部字幕条，请使用弹出小窗。");
  } finally {
    if (action !== "update") {
      dockChanging = false;
      updateDockButton();
    }
  }
}

function setPhase(phase, text) {
  const state = $("session-state");
  state.dataset.phase = phase;
  state.querySelector("span").textContent = text;
  const busy = Boolean(current);
  $("start").hidden = busy;
  $("sample").hidden = busy;
  $("stop").hidden = !busy;
  $("stop").disabled = phase === "stopping";
  $("quiet-original").disabled = busy;
  for (const choice of [...choices, ...outputChoices]) choice.disabled = busy;
  strip.update({type: "status", value: text});
  updatePresentation();
}

function showMessage(text, isError = false) {
  const message = $("session-message");
  message.textContent = text;
  message.dataset.error = String(isError);
  message.hidden = !text;
}

function selectedSource() {
  return choices.find((input) => input.checked).value;
}

function updateSource() {
  const source = selectedSource();
  $("source-hint").textContent = source === "zoom" && service?.zoom === false
    ? "请先打开桌面版 Zoom 并加入课堂。" : hints[source];
  $("quiet-label").textContent = source === "zoom" ? "同传时调低 Zoom 原声" : "同传时静音标签页原声";
}

async function refreshService() {
  try {
    const response = await fetch("/api/status", {cache: "no-store"});
    if (!response.ok) throw Error();
    service = await response.json();
    serviceConnected = true;
  } catch {
    service = {ready: false, englishReady: false};
    serviceConnected = false;
  }
  updateReadiness();
  if (!current) updateSource();
}

function timeLabel(seconds) {
  const total = Math.max(0, Math.floor(seconds));
  return String(Math.floor(total / 60)).padStart(2, "0") + ":" + String(total % 60).padStart(2, "0");
}

function updateCount(language) {
  captions[language].count.textContent = counts[language] + " 条";
}

function resetCaptions() {
  counts = {en: 0, zh: 0};
  strip.update({type: "clear"});
  for (const [language, panel] of Object.entries(captions)) {
    panel.lines.replaceChildren();
    panel.partial.textContent = "";
    panel.partial.hidden = true;
    panel.empty.hidden = false;
    updateCount(language);
  }
  $("download").removeAttribute("href");
  $("download").setAttribute("aria-disabled", "true");
  $("input-level").value = 0;
  $("elapsed").textContent = "00:00";
}

function scrollCaption(panel) {
  if ($("autoscroll").checked) panel.feed.scrollTop = panel.feed.scrollHeight;
}

function showPartial(language, text) {
  const panel = captions[language];
  if (!panel) return;
  panel.partial.hidden = !text;
  panel.partial.textContent = text;
  panel.empty.hidden = Boolean(text || counts[language]);
  scrollCaption(panel);
}

function addSegment(segment) {
  const {language, text, start} = segment;
  const panel = captions[language];
  if (!panel) return;
  const item = document.createElement("li");
  item.className = "caption-line";
  const timestamp = document.createElement("span");
  timestamp.className = "caption-time";
  timestamp.textContent = timeLabel(start / 1000);
  const body = document.createElement("p");
  body.className = "caption-text";
  body.lang = language === "en" ? "en" : "zh-CN";
  body.textContent = text;
  item.append(timestamp, body);
  panel.lines.append(item);
  counts[language] += 1;
  updateCount(language);
  panel.empty.hidden = true;
  scrollCaption(panel);
}

function resetPlayback(session) {
  for (const node of session.playing) node.stop();
  session.playing.clear();
  session.nextStart = 0;
}

function play(session, pcm) {
  if (pcm.byteLength % 2 || !pcm.byteLength || session.audio.state !== "running") return;
  const view = new DataView(pcm);
  const buffer = session.audio.createBuffer(1, view.byteLength / 2, outputRate);
  const samples = buffer.getChannelData(0);
  for (let index = 0; index < samples.length; index += 1) samples[index] = view.getInt16(index * 2, true) / 32768;
  const now = session.audio.currentTime;
  if (session.nextStart - now > 5) resetPlayback(session);
  const start = Math.max(session.nextStart, now + 0.045);
  const source = session.audio.createBufferSource();
  source.buffer = buffer;
  source.connect(session.gain);
  session.playing.add(source);
  source.onended = () => {
    source.disconnect();
    session.playing.delete(source);
  };
  source.start(start);
  session.nextStart = start + buffer.duration;
}

function releaseCapture(session) {
  session.inputReady = false;
  session.tabSource?.disconnect();
  session.captureNode?.disconnect();
  session.captureNode?.port.close();
  session.silentPath?.disconnect();
  session.stream?.getTracks().forEach((track) => track.stop());
}

function endedLabel(session) {
  const activity = session.mode === "voice" ? "同传" : "字幕";
  if (session.error) return activity + "已中断";
  if (session.source === "sample") return session.mode === "voice" ? "试听结束" : "示例结束";
  return activity + "已停止";
}

function finish(session, event = {}) {
  if (current !== session || session.finished) return;
  session.finished = true;
  releaseCapture(session);
  if (event.download) {
    $("download").href = event.download;
    $("download").setAttribute("aria-disabled", "false");
    $("record-status").textContent = session.mode === "english" ? "本次英文字幕已保存" : "本次双语字幕已保存";
  } else if (session.source !== "sample") {
    $("record-status").textContent = "同传记录自动保存到本机";
  }
  const pending = session.gain ? Math.min(5000, Math.max(0, (session.nextStart - session.audio.currentTime) * 1000)) : 0;
  setPhase("stopping", pending > 100 ? "正在播放剩余译音" : "正在结束");
  window.setTimeout(() => {
    resetPlayback(session);
    session.audio?.close().catch(() => {});
    if (session.socket?.readyState < WebSocket.CLOSING) session.socket.close();
    if (current !== session) return;
    current = null;
    $("input-level").value = 0;
    setPhase(session.error ? "error" : "idle",
      endedLabel(session));
    refreshService();
  }, pending);
}

function fail(session, text) {
  session.error = true;
  showMessage(text, true);
}

function stop() {
  const session = current;
  if (!session || session.stopping || session.finished) return;
  session.stopping = true;
  releaseCapture(session);
  setPhase("stopping", session.mode === "voice" ? "正在结束同传" : "正在结束字幕");
  if (session.socket?.readyState === WebSocket.OPEN) {
    session.socket.send("stop");
    return;
  }
  finish(session);
}

async function attachTab(session) {
  if (!navigator.mediaDevices?.getDisplayMedia) {
    throw Error("此浏览器无法共享标签页音频，请在电脑上的 Chrome 或 Edge 中打开。");
  }
  const stream = await navigator.mediaDevices.getDisplayMedia({
    audio: {suppressLocalAudioPlayback: session.quietOriginal},
    video: true,
    preferCurrentTab: false,
    selfBrowserSurface: "exclude",
    systemAudio: "exclude",
    surfaceSwitching: "exclude",
  });
  session.stream = stream;
  if (current !== session || session.stopping || session.finished) {
    releaseCapture(session);
    return;
  }
  const surface = stream.getVideoTracks()[0]?.getSettings().displaySurface;
  if ((surface && surface !== "browser") || !stream.getAudioTracks().length) {
    throw Error("请重新开始，选择课程的浏览器标签页，并勾选共享标签页音频。");
  }
  for (const track of stream.getTracks()) {
    track.addEventListener("ended", () => {
      if (current === session && !session.finished && !session.stopping) {
        showMessage("浏览器音频共享已结束。");
        stop();
      }
    }, {once: true});
  }
  await session.audio.audioWorklet.addModule("/assets/capture.js");
  if (current !== session || session.stopping || session.finished) return;
  session.tabSource = session.audio.createMediaStreamSource(stream);
  session.captureNode = new AudioWorkletNode(session.audio, "lpab-tab-capture");
  session.silentPath = session.audio.createGain();
  session.silentPath.gain.value = 0;
  session.tabSource.connect(session.captureNode);
  session.captureNode.connect(session.silentPath);
  session.silentPath.connect(session.audio.destination);
  session.captureNode.port.onmessage = ({data}) => {
    const socket = session.socket;
    if (session.inputReady && socket?.readyState === WebSocket.OPEN && socket.bufferedAmount < 25600) {
      socket.send(data);
    }
  };
}

function openSocket(session) {
  const socket = new WebSocket("ws://" + location.host + "/live");
  session.socket = socket;
  socket.binaryType = "arraybuffer";
  socket.onopen = () => {
    if (current !== session || session.finished) { socket.close(); return; }
    socket.send(JSON.stringify({source: session.source, mode: session.mode, quietOriginal: session.quietOriginal}));
  };
  socket.onmessage = ({data}) => {
    if (current !== session || session.finished) return;
    if (data instanceof ArrayBuffer) {
      if (session.gain) play(session, data);
      return;
    }
    const event = JSON.parse(data);
    const value = event.value;
    switch (event.type) {
      case "ready":
        if (session.stopping) return;
        session.inputReady = true;
        session.started ??= performance.now();
        setPhase("live", session.mode === "voice" ? (session.source === "sample" ? "正在试听" : "同传进行中")
          : session.source === "sample" ? "正在展示示例字幕"
          : session.mode === "english" ? "正在转写英文" : "正在生成字幕");
        break;
      case "status":
        if (session.mode === "english" && value.startsWith("正在加载") && !session.stopping) {
          setPhase("connecting", value);
        }
        if (value.startsWith("正在重连") && !session.stopping) {
          session.inputReady = false;
          setPhase("connecting", value);
        }
        break;
      case "peak":
        $("input-level").value = Math.round(Math.sqrt(Math.min(1, value / 32768)) * 100);
        break;
      case "partial":
        showPartial(...value);
        strip.update(event);
        break;
      case "segment":
        addSegment(value);
        strip.update(event);
        break;
      case "audio-reset": resetPlayback(session); break;
      case "error": fail(session, value); break;
      case "finished": finish(session, event); break;
    }
  };
  socket.onclose = () => {
    if (current !== session || session.finished) return;
    if (!session.stopping && !session.error) fail(session, "同传连接已断开，请重新开始。");
    finish(session);
  };
}

async function begin(source) {
  if (current) return;
  if (source === "zoom" && service?.zoom === false) {
    showMessage("请先打开桌面版 Zoom 并加入课堂，然后重新开始。", true);
    return;
  }
  const mode = selectedMode();
  let audio = null;
  let gain = null;
  try {
    if (mode === "voice" || source === "tab") audio = new AudioContext({latencyHint: "interactive"});
    if (mode === "voice") {
      gain = audio.createGain();
      gain.gain.value = Number($("volume").value) / 100;
      gain.connect(audio.destination);
    }
  } catch {
    audio?.close().catch(() => {});
    showMessage("浏览器无法初始化音频，请在电脑上的 Chrome 或 Edge 中打开。", true);
    return;
  }
  const session = {source, mode, audio, gain, playing: new Set(), nextStart: 0,
    quietOriginal: mode === "voice" && $("quiet-original").checked};
  current = session;
  resetCaptions();
  showMessage("");
  $("record-status").textContent = source === "sample" ? "示例期间不写入课堂记录" : "课堂字幕自动保存到本机";
  setPhase("connecting", source === "tab" ? "等待共享音频" : "正在连接");
  try {
    // Call both permission-sensitive operations from the original click.
    const resume = audio?.resume();
    await Promise.all([resume, source === "tab" ? attachTab(session) : null]);
    if (current !== session || session.stopping || session.finished) return;
    setPhase("connecting", "正在连接");
    openSocket(session);
  } catch (error) {
    if (current !== session || session.finished) return;
    if (error.name === "NotAllowedError") {
      showMessage("已取消音频共享。");
    } else {
      fail(session, error.message || "无法读取所选音源。");
    }
    finish(session);
  }
}

const dateFormat = new Intl.DateTimeFormat("zh-AU", {dateStyle: "medium", timeStyle: "short"});

async function openHistory() {
  const dialog = $("history-dialog");
  if (!dialog.open) dialog.showModal();
  $("history-message").textContent = "正在读取记录…";
  const list = $("history-list");
  list.replaceChildren();
  try {
    const response = await fetch("/api/records", {cache: "no-store"});
    if (!response.ok) throw Error();
    const records = await response.json();
    $("history-message").textContent = records.length ? "" : "还没有课堂字幕记录。";
    for (const record of records) {
      const row = document.createElement("li");
      const detail = document.createElement("div");
      const title = document.createElement("strong");
      const date = document.createElement("p");
      title.textContent = "课堂同传";
      date.textContent = dateFormat.format(new Date(record.modified * 1000)) +
        " · " + Math.max(1, Math.ceil(record.size / 1024)) + " KB";
      detail.append(title, date);
      const download = document.createElement("a");
      download.href = record.download;
      download.download = record.name;
      download.className = "button button-neutral";
      download.textContent = "下载 CSV";
      row.append(detail, download);
      list.append(row);
    }
  } catch {
    $("history-message").textContent = "未能读取记录，请关闭后重新打开。";
  }
}

for (const choice of choices) choice.addEventListener("change", updateSource);
for (const choice of outputChoices) {
  choice.addEventListener("change", () => {
    updatePresentation();
    showCaptionError("");
    if (selectedOutput() === "captions") {
      refreshDock();
    } else {
      strip.closePicture();
      if (ownsDock) changeDock("close");
    }
  });
}
for (const button of languageButtons) {
  button.addEventListener("click", () => selectLanguage(button.dataset.captionLanguage));
}
$("caption-scale").addEventListener("input", (event) => {
  preferences.scale = Number(event.target.value);
  savePreferences();
});
dockButton.addEventListener("click", () => changeDock(dockState.open ? "close" : "open"));
$("caption-window").addEventListener("click", async () => {
  showCaptionError("");
  try {
    await strip.openPicture();
  } catch (error) {
    showCaptionError(error.message || "无法弹出字幕小窗。");
  }
});
$("volume").addEventListener("input", (event) => {
  $("volume-value").textContent = event.target.value + "%";
  if (current?.gain) current.gain.gain.value = Number(event.target.value) / 100;
});
$("start").addEventListener("click", () => begin(selectedSource()));
$("sample").addEventListener("click", () => begin("sample"));
$("stop").addEventListener("click", stop);
$("history-open").addEventListener("click", openHistory);
window.addEventListener("pagehide", () => {
  if (ownsDock) {
    navigator.sendBeacon("/api/caption-dock", new Blob([JSON.stringify({action: "close"})],
      {type: "application/json"}));
  }
  if (current) {
    releaseCapture(current);
    current.socket?.close();
  }
});
window.setInterval(() => {
  if (current?.started && !current.finished) $("elapsed").textContent = timeLabel((performance.now() - current.started) / 1000);
}, 250);
window.setInterval(() => { if (!current) refreshService(); }, 8000);
window.setInterval(() => { if (selectedOutput() === "captions") refreshDock(); }, 2500);
if (new URLSearchParams(location.search).get("mode") === "captions") {
  $("caption-view").hidden = false;
  outputChoices.find((choice) => choice.value === "captions").checked = true;
  refreshDock();
}
updatePresentation();
refreshService();
