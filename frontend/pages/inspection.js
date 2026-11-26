import {can, esc} from "../ui.js";
import * as data from "../press-api.js";
import {activeNumber, activeRoll} from "../press-state.js";
import {features, machines, markStates, readings} from "../press-codes.js";
import {action, formValues, percent} from "../press-utils.js";
import {heading, feedback, wireRoll} from "../components/press-header.js";
import {pressLane} from "../components/lot-controls.js";

function scanForm() {
  return `<details class="clerk-widget"><summary>登记扫样</summary><form data-scan class="scan-form">
    <label>样签编号<input name="mark_code" placeholder="MP-305" minlength="3" maxlength="24" required></label>
    <label>管件号码<input name="ordinal_num" type="number" min="1" max="99999" value="${activeNumber() ?? ""}" required></label>
    <label>打印工位${pressLane()}</label>
    <label>管件别名<input name="pipe_alias" maxlength="30" minlength="2" required></label>
    ${readingInputs()}
    <button type="submit">锁定印记待审</button></form>${feedback}</details>`;
}

function readingInputs() {
  return Object.entries(features).map(([key, label]) => {
    const bounds = key === "glare_pct" ? 'min="0" max="100" step=".01"'
      : key === "confidence" || key === "contrast" ? 'min="0" max="1" step=".001"'
      : key === "offset_mm" ? 'min="0" max="10" step=".01"' : 'min="0" max="12"';
    return `<label>${label}<input name="${key}" type="number" ${bounds} required></label>`;
  }).join("");
}

function riskNote(risk, stale) {
  if (stale) return '<span class="sample-risk stale">旧分失效 · 待重新拟合</span>';
  if (risk === undefined) return '<span class="sample-risk">模型风险 待计算</span>';
  return `<span class="sample-risk ${risk >= .7 ? "urgent" : ""}">模型风险 ${percent(risk)}
    ${risk >= .7 ? " · 主值核准" : ""}</span>`;
}

function readingRows(mark, reading, risk, stale) {
  const values = reading === "rescan" ? mark.rescan : mark;
  return `<div class="reading-block ${reading}"><h3>${readings[reading]}${riskNote(risk, stale)}</h3>
    <dl>${Object.entries(features).map(([key, label]) => `<div><dt>${label}</dt><dd>${esc(values[key])}</dd></div>`).join("")}</dl>
    </div>`;
}

function rescanForm() {
  return `<details class="rescan-widget"><summary>翻面补扫（同一刻印仅一次）</summary>
    <form data-rescan class="scan-form">${readingInputs()}
    <button type="submit">登记补扫读数</button></form>${feedback}</details>`;
}

function sample(mark, risks, writable) {
  const pending = mark.mark_state === "pending";
  // 补扫已登记但尚未纳入最新拟合：原扫旧分与缺失的补扫分都视为失效。
  const stale = Boolean(mark.rescan) && risks.size > 0 && !risks.has("rescan");
  const chosen = mark.chosen_reading ? `<p class="chosen-reading">入档读数：${readings[mark.chosen_reading]}</p>` : "";
  const detail = mark.review_note ? `<p>${esc(mark.review_note)} · ${esc(mark.reviewed_by)}</p>` : "";
  const rescan = mark.rescan ? readingRows(mark, "rescan", risks.get("rescan"), stale) : "";
  const review = writable && pending ? `<form data-verdict class="verdict-form">
      ${mark.rescan ? `<label>入档读数<select name="reading"><option value="original">${readings.original}</option>
        <option value="rescan">${readings.rescan}</option></select></label>` : ""}
      <label>现场判读<select name="decision"><option value="accepted">合格留号</option><option value="scrapped">作废隔离</option></select></label>
      <label>人工依据<input name="note" minlength="8" maxlength="240" required></label>
      <button type="submit">写入判读</button></form>${feedback}` : "";
  return `<article class="ink-sample" data-mark="${esc(mark.mark_code)}"><div class="mark-imprint"><strong>${mark.ordinal_num}</strong>
    <small>${esc(mark.mark_code)}</small><span>${markStates[mark.mark_state]}</span></div>
    <div class="sample-detail"><h2>${esc(mark.pipe_alias)} / ${machines[mark.machine]}</h2>
    ${readingRows(mark, "original", risks.get("original"), stale)}${rescan}
    ${detail}${chosen}
    ${writable && pending && !mark.rescan ? rescanForm() : ""}
    ${review}</div></article>`;
}

function risksByMark(model) {
  const marks = new Map();
  for (const entry of model?.pending ?? []) {
    if (!marks.has(entry.mark_code)) marks.set(entry.mark_code, new Map());
    marks.get(entry.mark_code).set(entry.reading ?? "original", entry.risk);
  }
  return marks;
}

export async function inspection(root) {
  const rolls = await data.rolls();
  const roll = activeRoll(rolls);
  if (!roll) {
    root.innerHTML = "<h1>印记核验</h1><p>请先准备号卷。</p>";
    return;
  }
  const [marks, model] = await Promise.all([data.marks(roll.code), data.latestModel(roll.code)]);
  const risks = risksByMark(model);
  const writable = can("operator", "admin");
  root.innerHTML = `${heading("印记核验", "比较扫样读数，人工留号或隔离作废。", roll, rolls)}
  <div class="inspection-work"><div>${writable ? scanForm() : ""}<p class="sample-index">
    ${marks.length} 张样签 · ${marks.filter(mark => mark.mark_state === "pending").length} 张待复核</p></div>
    <div class="ink-register">${marks.map(mark => sample(mark, risks.get(mark.mark_code) ?? new Map(), writable)).join("") ||
    '<p class="empty">本卷暂无扫样。发放编号后可补录第一张。</p>'}</div></div>`;
  const scan = root.querySelector("[data-scan]");
  if (scan) action(scan, () => data.submitMark(roll.code, formValues(scan, ["ordinal_num", ...Object.keys(features)])),
    scan.parentElement.querySelector("[data-feedback]"), () => inspection(root));
  root.querySelectorAll("[data-rescan]").forEach(form => {
    const mark = form.closest("[data-mark]").dataset.mark;
    action(form, () => data.rescanMark(mark, formValues(form, Object.keys(features))),
      form.parentElement.querySelector("[data-feedback]"), () => inspection(root));
  });
  root.querySelectorAll("[data-verdict]").forEach(form => action(
    form, () => data.reviewMark(form.closest("[data-mark]").dataset.mark, formValues(form)),
    form.parentElement.querySelector("[data-feedback]"), () => inspection(root)
  ));
  wireRoll(root, inspection);
}
