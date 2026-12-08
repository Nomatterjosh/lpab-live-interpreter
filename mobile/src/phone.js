import {gcm} from "@noble/ciphers/aes.js";
import {hmac} from "@noble/hashes/hmac.js";
import {sha256} from "@noble/hashes/sha2.js";

const $ = (id) => document.getElementById(id);
const encoder = new TextEncoder();
const decoder = new TextDecoder();
const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
const sourceNames = {zoom: "桌面 Zoom", tab: "电脑浏览器标签页", sample: "法律课试听"};
const recent = [];
let current = null;
let language = "both";

function visibleLanguage() {
  return current?.mode === "english" ? "en" : language;
}

function updateLanguageButtons() {
  const visible = visibleLanguage();
  $("lines").dataset.language = visible;
  for (const button of document.querySelectorAll("[data-language][aria-pressed]")) {
    button.setAttribute("aria-pressed", String(button.dataset.language === visible));
    button.disabled = current?.mode === "english" && button.dataset.language !== "en";
  }
  if (current) renderPartials();
}

function setOutput(session, mode) {
  session.mode = mode ?? "voice";
  const voice = session.mode === "voice";
  $("listen").dataset.output = voice ? "voice" : "captions";
  $("player-title").textContent = voice ? "中文同传" : "实时字幕";
  $("volume-controls").hidden = !voice;
  $("resume").hidden = !voice || session.context.state === "running";
  updateLanguageButtons();
}

function addressOf(text) {
  const match = text.trim().match(/^(?:http:\/\/)?((?:\d{1,3}\.){3}\d{1,3})(?::(\d{1,5}))?\/?$/);
  if (!match) return "";
  const [a, b, c, d] = match[1].split(".").map(Number);
  const port = Number(match[2] || 8777);
  const privateIp = a === 10 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168);
  return privateIp && [b, c, d].every((octet) => octet <= 255) && port > 0 && port <= 65535
    ? [a, b, c, d].join(".") + ":" + port : "";
}

function decodeCode(value) {
  const code = value.toUpperCase().replace(/[\s-]/g, "");
  if (!/^[A-Z2-7]{20}$/.test(code)) return null;
  let bits = 0;
  let pending = 0;
  let offset = 0;
  const secret = new Uint8Array(12);
  for (const character of code) {
    pending = (pending << 5) | alphabet.indexOf(character);
    bits += 5;
    if (bits >= 8) {
      bits -= 8;
      secret[offset++] = pending >> bits;
      pending &= (1 << bits) - 1;
    }
  }
  return pending === 0 ? secret : null;
}

function derive(secret, purpose, serverNonce, clientNonce) {
  const prefix = encoder.encode("lpab-mobile-v1/" + purpose);
  const transcript = new Uint8Array(prefix.length + 48);
  transcript.set(prefix);
  transcript.set(serverNonce, prefix.length);
  transcript.set(clientNonce, prefix.length + 24);
  return hmac(sha256, secret, transcript);
}

function setState(mode, text) {
  $("state").dataset.mode = mode;
  $("state").textContent = text;
}

function pairError(text) {
  $("pair-error").hidden = !text;
  $("pair-error").textContent = text;
}

function stateOfPlayer(note) {
  $("listen-notice").textContent = note;
}

function timeLabel(ms) {
  const sec = Math.max(0, Math.floor(ms / 1000));
  return String(Math.floor(sec / 60)).padStart(2, "0") + ":" + String(sec % 60).padStart(2, "0");
}

function scrollToLatest() {
  if (document.documentElement.scrollHeight - window.innerHeight - window.scrollY < 175) {
    requestAnimationFrame(() => window.scrollTo(0, document.documentElement.scrollHeight));
  }
}

function addLine(segment, scroll = true) {
  if (!segment || !["en", "zh"].includes(segment.language)) return;
  if (scroll) scrollToLatest();
  const row = document.createElement("li");
  row.className = segment.language;
  const time = document.createElement("time");
  time.textContent = timeLabel(segment.start);
  const content = document.createElement("p");
  content.lang = segment.language === "en" ? "en" : "zh-CN";
  content.textContent = segment.text;
  row.append(time, content);
  recent.push(row);
  $("lines").append(row);
  if (recent.length > 250) recent.shift().remove();
  refreshEmpty();
}

function refreshEmpty() {
  const visible = visibleLanguage();
  const partialsVisible = !$("partial-en").hidden || !$("partial-zh").hidden;
  $("empty").hidden = partialsVisible || recent.some((entry) => visible === "both" || entry.className === visible);
}

function renderPartials() {
  const partials = current.partials;
  const visible = visibleLanguage();
  for (const lang of ["en", "zh"]) {
    const target = $("partial-" + lang);
    target.textContent = partials[lang];
    target.hidden = !partials[lang] || (visible !== "both" && visible !== lang);
  }
  refreshEmpty();
}

function clearLines() {
  recent.length = 0;
  $("lines").replaceChildren();
  current.partials = {en: "", zh: ""};
  renderPartials();
}

function clearAudio(session) {
  for (const source of session.nodes) source.stop();
  session.nodes.clear();
  session.next = 0;
}

function playBytes(session, pcm) {
  const context = session.context;
  if (pcm.byteLength === 0 || pcm.byteLength % 2 || context.state !== "running") return;
  const view = new DataView(pcm.buffer, pcm.byteOffset, pcm.byteLength);
  const audio = context.createBuffer(1, view.byteLength / 2, 16000);
  const samples = audio.getChannelData(0);
  for (let i = 0; i < samples.length; i += 1) samples[i] = view.getInt16(i * 2, true) / 32768;
  const now = context.currentTime;
  if (session.next - now > 3.5) clearAudio(session);
  const start = Math.max(session.next, now + 0.075);
  const node = context.createBufferSource();
  node.buffer = audio;
  node.connect(session.gain);
  session.nodes.add(node);
  node.onended = () => {
    node.disconnect();
    session.nodes.delete(node);
  };
  node.start(start);
  session.next = start + audio.duration;
}

function renderEvent(message, session) {
  switch (message.type) {
    case "snapshot":
      session.paired = true;
      session.retries = 0;
      $("pair").hidden = true;
      $("listen").hidden = false;
      setState("connected", "已连接");
      $("source").textContent = sourceNames[message.source] || "电脑端";
      setOutput(session, message.mode);
      session.sourceError = false;
      stateOfPlayer(message.ready ? (session.mode === "voice" ? "同传直播中" : "实时字幕进行中")
        : message.active ? "电脑正在连接课堂" : "等电脑端开始");
      clearLines();
      for (const item of message.lines) addLine(item, false);
      break;
    case "session":
      if (message.active) {
        clearLines();
        clearAudio(session);
        setOutput(session, message.mode);
        session.sourceError = false;
        $("source").textContent = sourceNames[message.source] || "电脑端";
        stateOfPlayer("电脑正在连接课堂");
      } else if (!session.sourceError) {
        stateOfPlayer(session.mode === "voice" ? "本次译音已结束" : "本次字幕已结束");
      }
      break;
    case "ready":
      stateOfPlayer(session.mode === "voice" ? "同传直播中" : "实时字幕进行中");
      break;
    case "status":
      if (message.value.startsWith("正在重连")) stateOfPlayer("电脑正在重新连接同传服务");
      break;
    case "segment":
      addLine(message.value);
      break;
    case "partial": {
      const [lang, text] = message.value;
      if (lang === "en" || lang === "zh") {
        session.partials[lang] = text;
        renderPartials();
      }
      break;
    }
    case "audio-reset":
      clearAudio(session);
      session.partials = {en: "", zh: ""};
      renderPartials();
      break;
    case "error":
      session.sourceError = true;
      stateOfPlayer(message.value);
      break;
  }
}

function closeSession(text = "") {
  const session = current;
  current = null;
  if (session) {
    clearTimeout(session.retryTimer);
    clearTimeout(session.handshakeTimer);
    session.socket?.close();
    clearAudio(session);
    session.context.close().catch(() => {});
    session.secret.fill(0);
  }
  setState("idle", "未连接");
  $("pair").hidden = false;
  $("listen").hidden = true;
  $("join").disabled = false;
  pairError(text);
}

function receive(event, session, handshake) {
  if (typeof event.data === "string" && !handshake.key) {
    const challenge = JSON.parse(event.data);
    if (challenge.version !== 1 || typeof challenge.challenge !== "string") throw Error("protocol");
    const serverNonce = Uint8Array.from(atob(challenge.challenge), (character) => character.charCodeAt(0));
    if (serverNonce.length !== 24) throw Error("nonce");
    const clientNonce = crypto.getRandomValues(new Uint8Array(24));
    const proof = derive(session.secret, "auth", serverNonce, clientNonce);
    handshake.key = derive(session.secret, "audio", serverNonce, clientNonce);
    const text = (data) => btoa(String.fromCharCode(...data));
    session.socket.send(JSON.stringify({nonce: text(clientNonce), proof: text(proof)}));
    return;
  }
  if (!(event.data instanceof ArrayBuffer) || !handshake.key || event.data.byteLength < 29) throw Error("frame");
  const bytes = new Uint8Array(event.data);
  const nonce = bytes.subarray(0, 12);
  if (nonce.subarray(0, 8).some(Boolean) || new DataView(event.data).getUint32(8) !== handshake.next++) {
    throw Error("sequence");
  }
  const plain = gcm(handshake.key, nonce).decrypt(bytes.subarray(12));
  if (plain[0] === 1) {
    const message = JSON.parse(decoder.decode(plain.subarray(1)));
    if (message.type === "snapshot") clearTimeout(session.handshakeTimer);
    renderEvent(message, session);
  } else if (plain[0] === 2 && session.mode === "voice") {
    playBytes(session, plain.subarray(1));
  }
}

function connect(session) {
  if (current !== session) return;
  const socket = new WebSocket("ws://" + session.address + "/phone-stream");
  socket.binaryType = "arraybuffer";
  session.socket = socket;
  const handshake = {key: null, next: 1};
  session.handshakeTimer = setTimeout(() => socket.close(), 6700);
  socket.onmessage = (event) => {
    if (current !== session || session.socket !== socket) return;
    try {
      receive(event, session, handshake);
    } catch {
      closeSession("无法验证电脑端响应，请重新配对。");
    }
  };
  socket.onclose = (event) => {
    if (current !== session || session.socket !== socket) return;
    clearTimeout(session.handshakeTimer);
    if (event.code === 4001) return closeSession("配对码不匹配，请查看电脑端显示的新配对码。");
    if (event.code === 4002) return closeSession("电脑端已连接 4 台手机，请先断开一台。");
    if (event.code === 1001) return closeSession("电脑已关闭手机连接。");
    if (session.paired && session.retries < 3) {
      clearAudio(session);
      setState("retrying", "重新连接中");
      stateOfPlayer("正在恢复电脑连接…");
      session.retryTimer = setTimeout(() => connect(session), 1200 * ++session.retries);
    } else {
      closeSession("连不上电脑。确认两台设备在同一个 Wi-Fi，且电脑端已开启手机连接。");
    }
  };
}

$("pair-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (current) return;
  const address = addressOf($("address").value);
  const secret = decodeCode($("code").value);
  if (!address || !secret) {
    pairError("请输入电脑网页显示的地址和完整配对码。");
    return;
  }
  pairError("");
  const Audio = window.AudioContext || window.webkitAudioContext;
  if (!Audio) {
    pairError("这台设备无法播放实时译音。");
    return;
  }
  const context = new Audio();
  const gain = context.createGain();
  gain.gain.value = Number($("volume").value) / 100;
  gain.connect(context.destination);
  const session = {address, secret, context, gain, next: 0, nodes: new Set(), retries: 0, partials: {en: "", zh: ""}};
  current = session;
  context.onstatechange = () => {
    $("resume").hidden = session.mode !== "voice" || context.state === "running";
  };
  context.resume().catch(() => {});
  $("join").disabled = true;
  setState("connecting", "正在连接");
  try {
    connect(session);
  } catch {
    closeSession("设备无法连接本地服务，请检查系统的本地网络权限。");
  }
});

$("leave").addEventListener("click", () => closeSession());
$("resume").addEventListener("click", () => current?.context.resume());
$("volume").addEventListener("input", () => {
  $("volume-text").textContent = $("volume").value + "%";
  if (current) current.gain.gain.value = Number($("volume").value) / 100;
});
for (const button of document.querySelectorAll("[data-language][aria-pressed]")) {
  button.addEventListener("click", () => {
    language = button.dataset.language;
    updateLanguageButtons();
  });
}
window.addEventListener("pagehide", () => {
  if (current) closeSession();
});

const localAddress = addressOf(location.host);
if (localAddress) {
  $("address").value = localAddress;
  const invite = new URLSearchParams(location.hash.slice(1)).get("code");
  if (invite) {
    if (decodeCode(invite)) $("code").value = invite;
    history.replaceState(null, "", location.pathname);
  }
}
