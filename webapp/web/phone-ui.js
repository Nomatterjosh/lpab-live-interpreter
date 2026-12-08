const $ = (id) => document.getElementById(id);
const dialog = $("mobile-dialog");
const toggle = $("mobile-toggle");
let enabled = false;
let changing = false;

function update(status) {
  enabled = status.enabled;
  toggle.disabled = false;
  toggle.textContent = enabled ? "关闭手机连接" : "开启手机连接";
  $("mobile-details").hidden = !enabled;
  if (!enabled) {
    $("mobile-qr").removeAttribute("src");
    $("mobile-code").textContent = "";
    return;
  }
  $("mobile-address").textContent = status.address;
  $("mobile-count").textContent = status.devices + " 台";
  if ($("mobile-code").textContent !== status.code) {
    $("mobile-code").textContent = status.code;
    $("mobile-qr").src = "/api/mobile/qr?" + Date.now();
  }
}

function showError(text) {
  $("mobile-error").textContent = text;
  $("mobile-error").hidden = !text;
}

async function status() {
  if (changing) return;
  try {
    const response = await fetch("/api/mobile");
    if (!response.ok) throw Error();
    const details = await response.json();
    if (!changing) update(details);
  } catch {
    showError("无法读取手机连接状态。");
  }
}

$("mobile-open").addEventListener("click", () => {
  dialog.showModal();
  showError("");
  status();
});

toggle.addEventListener("click", async () => {
  if (changing) return;
  changing = true;
  toggle.disabled = true;
  showError("");
  try {
    const response = await fetch("/api/mobile", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({enabled: !enabled}),
    });
    const result = await response.json();
    if (!response.ok) throw Error(result.error);
    update(result);
  } catch (error) {
    showError(error.message || "无法更改手机连接，请重试。");
  } finally {
    changing = false;
    toggle.disabled = false;
  }
});

window.setInterval(() => { if (dialog.open) status(); }, 2500);
