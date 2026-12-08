const languageChoices = [
  ["both", "双语"],
  ["zh", "中文"],
  ["en", "英文"],
];
const captionLanguages = ["zh", "en"];
const stylesheet = new URL("./caption-strip.css", import.meta.url).href;

function make(doc, tag, className = "", text = "") {
  const node = doc.createElement(tag);
  node.className = className;
  node.textContent = text;
  return node;
}

function makeLines(doc) {
  return Object.fromEntries(captionLanguages.map((language) => {
    const line = make(doc, "p", "caption-strip-line");
    line.lang = language === "zh" ? "zh-CN" : "en";
    line.dataset.language = language;
    line.hidden = true;
    return [language, line];
  }));
}

function mount(root, onLanguageChange, detached = false) {
  const doc = root.ownerDocument;
  root.classList.add("caption-strip");
  root.dataset.detached = String(detached);
  root.setAttribute("aria-label", "实时字幕条");
  const header = make(doc, "header", "caption-strip-header");
  const title = make(doc, "h2", "caption-strip-heading", "实时字幕");
  const status = make(doc, "p", "caption-strip-status");
  status.setAttribute("role", "status");
  header.append(title, status);

  const buttons = new Map();
  if (detached) {
    const languages = make(doc, "div", "caption-strip-languages");
    languages.setAttribute("role", "group");
    languages.setAttribute("aria-label", "字幕语言");
    for (const [language, label] of languageChoices) {
      const button = make(doc, "button", "caption-strip-language", label);
      button.type = "button";
      button.addEventListener("click", () => onLanguageChange(language));
      buttons.set(language, button);
      languages.append(button);
    }
    header.append(languages);
  }

  const scroll = make(doc, "div", "caption-strip-scroll");
  const current = makeLines(doc);
  const previous = makeLines(doc);
  const currentCue = make(doc, "div", "caption-strip-current");
  currentCue.append(current.zh, current.en);
  const previousCue = make(doc, "div", "caption-strip-previous");
  previousCue.setAttribute("aria-label", "上一条字幕");
  previousCue.append(previous.zh, previous.en);
  const empty = make(doc, "p", "caption-strip-empty", "听到课程声音后，字幕会显示在这里。");
  scroll.append(currentCue, previousCue, empty);
  root.replaceChildren(header, scroll);
  return {root, status, buttons, current, previous, previousCue, empty};
}

function mountPicture(picture, onLanguageChange) {
  const doc = picture.document;
  doc.title = "法律课实时字幕";
  doc.documentElement.lang = "zh-CN";
  doc.documentElement.classList.add("caption-picture-page");
  const link = make(doc, "link");
  link.rel = "stylesheet";
  link.href = stylesheet;
  doc.head.append(link);
  const root = make(doc, "main");
  doc.body.replaceChildren(root);
  return mount(root, onLanguageChange, true);
}

function syncRow(node, text, visible, partial = false) {
  if (node.textContent !== text) node.textContent = text;
  node.hidden = !visible || !text;
  node.classList.toggle("is-partial", partial);
}

export function createCaptionStrip(root, preferences, onLanguageChange) {
  const inline = mount(root, onLanguageChange);
  const cues = {zh: {partial: "", finals: []}, en: {partial: "", finals: []}};
  let status = "等待开始";
  let selectedLanguage = "both";
  let scale = 100;
  let englishOnly = false;
  let picture = null;
  let pictureView = null;
  let opening = false;
  let paintPending = false;
  let destroyed = false;

  function paintView(view) {
    view.root.dataset.language = selectedLanguage;
    view.root.style.setProperty("--strip-scale", scale / 100);
    if (view.status.textContent !== status) view.status.textContent = status;
    for (const [language, button] of view.buttons) {
      button.setAttribute("aria-pressed", String(language === selectedLanguage));
      button.disabled = englishOnly && language !== "en";
    }

    for (const language of captionLanguages) {
      const {partial, finals} = cues[language];
      const visible = selectedLanguage === "both" || selectedLanguage === language;
      const current = partial || finals.at(-1) || "";
      const previous = finals.at(partial ? -1 : -2) || "";
      syncRow(view.current[language], current, visible, Boolean(partial));
      syncRow(view.previous[language], previous, visible);
    }

    view.previousCue.hidden = view.previous.zh.hidden && view.previous.en.hidden;
    view.empty.hidden = !view.current.zh.hidden || !view.current.en.hidden;
  }

  function paint() {
    paintView(inline);
    if (pictureView && !picture.closed) paintView(pictureView);
  }

  function schedulePaint() {
    if (paintPending || destroyed) return;
    paintPending = true;
    // Detached captions stay live even when the opener is a background tab.
    queueMicrotask(() => {
      paintPending = false;
      if (!destroyed) paint();
    });
  }

  function setPreferences(next) {
    englishOnly = next.englishOnly === true;
    selectedLanguage = "both";
    if (englishOnly) selectedLanguage = "en";
    else if (languageChoices.some(([value]) => value === next.language)) selectedLanguage = next.language;
    const rawScale = Number(next.scale);
    scale = Number.isFinite(rawScale) ? Math.max(80, Math.min(150, rawScale)) : 100;
    paint();
  }

  function update(event) {
    const {type, value} = event;
    if (type === "clear") {
      for (const cue of Object.values(cues)) {
        cue.partial = "";
        cue.finals.length = 0;
      }
    } else if (type === "segment" && value && Object.hasOwn(cues, value.language)) {
      const cue = cues[value.language];
      cue.partial = "";
      if (typeof value.text === "string" && value.text.trim()) {
        cue.finals.push(value.text.trim());
        if (cue.finals.length > 2) cue.finals.shift();
      }
    } else if (type === "partial" && Array.isArray(value) && Object.hasOwn(cues, value[0])) {
      cues[value[0]].partial = typeof value[1] === "string" ? value[1].trim() : "";
    } else if (type === "status" && typeof value === "string") {
      status = value;
    }
    schedulePaint();
  }

  async function openPicture() {
    if (destroyed || opening) return;
    if (picture && !picture.closed) {
      picture.focus();
      return;
    }
    opening = true;
    try {
      let nextPicture;
      const api = window.documentPictureInPicture;
      if (api) {
        try {
          nextPicture = await api.requestWindow({width: 900, height: 190});
        } catch {
          nextPicture = null;
        }
      }
      if (!nextPicture) nextPicture = window.open("about:blank", "_blank", "popup,width=900,height=190,resizable=yes");
      if (!nextPicture) throw new Error("浏览器拦截了字幕窗口。请允许本页面弹出窗口后重试。");
      if (destroyed) {
        nextPicture.close();
        return;
      }
      try {
        pictureView = mountPicture(nextPicture, onLanguageChange);
      } catch (error) {
        nextPicture.close();
        throw error;
      }
      picture = nextPicture;
      nextPicture.addEventListener("pagehide", () => {
        if (picture === nextPicture) {
          picture = null;
          pictureView = null;
        }
      }, {once: true});
      paintView(pictureView);
    } finally {
      opening = false;
    }
  }

  function closePicture() {
    const open = picture;
    picture = null;
    pictureView = null;
    if (open && !open.closed) open.close();
  }

  function destroy() {
    destroyed = true;
    window.removeEventListener("pagehide", closePicture);
    closePicture();
    root.replaceChildren();
  }

  window.addEventListener("pagehide", closePicture);
  setPreferences(preferences);
  return {update, setPreferences, openPicture, closePicture, destroy};
}
