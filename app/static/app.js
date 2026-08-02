const $ = (id) => document.getElementById(id);
let jobId = null;
let currentRecord = null;
let pollTimer = null;
const collapsed = new Set();

$("pdfFile").addEventListener("change", (event) => {
  $("fileName").textContent = event.target.files[0]?.name || "尚未选择文件";
});

$("uploadForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const file = $("pdfFile").files[0];
  if (!file) return;
  const data = new FormData();
  data.append("pdf", file);
  data.append("project_start_date", $("projectStart").value);
  data.append("total_duration_days", $("totalDuration").value);
  show("progressCard");
  hide("durationCard"); hide("resultCard");
  $("errorMessage").classList.add("hidden");
  try {
    const response = await fetch("/api/jobs", { method: "POST", body: data });
    const body = await response.json();
    if (!response.ok) throw new Error(body.detail || "上传失败");
    jobId = body.job_id;
    poll();
  } catch (error) {
    fail(error.message);
  }
});

async function poll() {
  clearTimeout(pollTimer);
  try {
    const response = await fetch(`/api/jobs/${jobId}`);
    const record = await response.json();
    if (!response.ok) throw new Error(record.detail || "读取任务失败");
    currentRecord = record;
    renderProgress(record);
    if (record.status === "needs_duration_input") {
      renderDurations(record);
      return;
    }
    if (record.status === "completed") {
      renderResult(record);
      return;
    }
    if (record.status === "failed") {
      fail(record.error || "处理失败");
      return;
    }
    pollTimer = setTimeout(poll, 1000);
  } catch (error) {
    fail(error.message);
  }
}

function renderProgress(record) {
  show("progressCard");
  const p = record.progress || {};
  $("progressBar").style.width = `${p.percent || 0}%`;
  $("progressPercent").textContent = `${p.percent || 0}%`;
  $("progressStage").textContent = stageName(p.stage || record.status);
  $("progressMessage").textContent = p.message || "";
}

function stageName(stage) {
  return ({
    queued:"等待处理", parsing:"解析 PDF / OCR", selecting:"筛选施工进度内容",
    extracting:"抽取施工任务", consolidating:"整理层级和前置关系",
    needs_duration_input:"等待确认工期", scheduling:"自动排程",
    completed:"已完成", failed:"失败"
  })[stage] || stage;
}

function renderDurations(record) {
  show("durationCard");
  const container = $("durationItems");
  container.innerHTML = "";
  record.tasks.filter(t => t.task_type === "task" && t.duration_days == null).forEach(task => {
    const values = [...new Set((task.duration_candidates || []).map(x => x.value))];
    const box = document.createElement("div");
    box.className = "duration-item";
    let inputHtml = "";
    if (values.length > 1) {
      inputHtml = values.map((value, index) => {
        const evidence = (task.duration_candidates || []).find(x => x.value === value);
        return `<label class="choice"><input type="radio" name="conflict_${task.id}" value="${value}" ${index===0?"checked":""}>
          ${value} 天 <small>${evidence?.page ? `来源第${evidence.page}页` : ""}</small></label>`;
      }).join("");
    } else {
      inputHtml = `<input type="number" min="1" data-duration="${task.id}" placeholder="请输入确定工期（自然日）" required>`;
    }
    box.innerHTML = `<h4>${escapeHtml(task.task_name)}</h4>${inputHtml}
      <small>${escapeHtml((task.warnings || []).join("；"))}</small>`;
    container.appendChild(box);
  });
  window.scrollTo({ top: $("durationCard").offsetTop - 20, behavior: "smooth" });
}

$("durationForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const durations = {};
  const conflict_choices = {};
  document.querySelectorAll("[data-duration]").forEach(input => {
    durations[input.dataset.duration] = Number(input.value);
  });
  document.querySelectorAll('input[type=radio][name^="conflict_"]:checked').forEach(input => {
    conflict_choices[input.name.replace("conflict_", "")] = Number(input.value);
  });
  try {
    const response = await fetch(`/api/jobs/${jobId}/durations`, {
      method: "POST",
      headers: {"Content-Type":"application/json"},
      body: JSON.stringify({durations, conflict_choices})
    });
    const body = await response.json();
    if (!response.ok) throw new Error(Array.isArray(body.detail) ? body.detail.join("；") : body.detail);
    currentRecord = body;
    hide("durationCard");
    renderProgress(body);
    renderResult(body);
  } catch (error) {
    alert(error.message);
  }
});

function renderResult(record) {
  show("resultCard");
  hide("durationCard");
  $("jsonLink").href = `/api/jobs/${jobId}/export.json`;
  $("csvLink").href = `/api/jobs/${jobId}/export.csv`;
  const p = record.project;
  $("projectSummary").textContent =
    `开工：${p.project_start_date}｜计算完成：${p.calculated_finish_date || "-"}｜` +
    `计算工期：${p.calculated_duration_days ?? 0}天｜合同工期：${p.total_duration_days}天`;
  $("globalWarnings").innerHTML = (record.warnings || []).map(w => `<div class="notice">${escapeHtml(w)}</div>`).join("");
  collapsed.clear();
  renderTable();
  window.scrollTo({ top: $("resultCard").offsetTop - 20, behavior: "smooth" });
}

function renderTable() {
  if (!currentRecord) return;
  const body = $("taskBody");
  body.innerHTML = "";
  const tasks = [...currentRecord.tasks].sort(compareWbs);
  const taskMap = Object.fromEntries(tasks.map(t => [t.id, t]));
  const search = $("searchInput").value.trim().toLowerCase();
  const onlyInferred = $("inferredFilter").checked;
  const onlyWarnings = $("warningFilter").checked;

  tasks.forEach(task => {
    const hiddenByCollapse = ancestorCollapsed(task, taskMap);
    const matchesSearch = !search || task.task_name.toLowerCase().includes(search);
    const hasInferred = (task.predecessors || []).some(p => p.source === "llm_inferred");
    const hasWarnings = (task.warnings || []).length > 0;
    if (hiddenByCollapse || !matchesSearch || (onlyInferred && !hasInferred) || (onlyWarnings && !hasWarnings)) return;

    const row = document.createElement("tr");
    row.dataset.id = task.id;
    row.dataset.parent = task.parent_id || "";
    if (task.task_type === "phase") row.className = "phase-row";
    const pred = (task.predecessors || []).map(p => {
      const lag = p.lag_days > 0 ? `+${p.lag_days}` : (p.lag_days < 0 ? p.lag_days : "");
      const name = taskMap[p.task_id]?.task_name || p.task_id;
      return `${name} ${p.relation}${lag}${p.source==="llm_inferred"?"*":""}`;
    }).join("；");
    const typeLabel = task.task_type === "phase" ? "阶段" : task.task_type === "milestone" ? "里程碑" : "任务";
    const toggle = task.task_type === "phase"
      ? `<button class="toggle" data-toggle="${task.id}">${collapsed.has(task.id)?"▶":"▼"}</button>` : `<span style="width:24px"></span>`;
    row.innerHTML = `
      <td>${escapeHtml(task.wbs)}</td>
      <td><div class="task-name" style="padding-left:${Math.min(task.level,5)*18}px">${toggle}
        <span>${escapeHtml(task.task_name)}</span>${hasWarnings?'<span class="warning-dot" title="有提示">●</span>':""}
      </div></td>
      <td><span class="type-pill type-${task.task_type}">${typeLabel}</span></td>
      <td>${task.duration_days == null ? "-" : task.duration_days}</td>
      <td>${escapeHtml(pred || "-")}</td>
      <td>${task.start_date || "-"}</td><td>${task.end_date || "-"}</td>`;
    row.addEventListener("click", (event) => {
      if (event.target.closest("[data-toggle]")) return;
      showEvidence(task);
    });
    body.appendChild(row);
  });

  document.querySelectorAll("[data-toggle]").forEach(button => {
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      const id = button.dataset.toggle;
      collapsed.has(id) ? collapsed.delete(id) : collapsed.add(id);
      renderTable();
    });
  });
}

function ancestorCollapsed(task, map) {
  let parent = task.parent_id;
  const seen = new Set();
  while (parent && !seen.has(parent)) {
    if (collapsed.has(parent)) return true;
    seen.add(parent);
    parent = map[parent]?.parent_id;
  }
  return false;
}

function showEvidence(task) {
  const evidence = task.evidence?.[0];
  if (!evidence) {
    $("evidenceHint").textContent = "该任务没有可显示的原文证据。";
    $("evidenceImage").classList.add("hidden");
    $("evidenceText").classList.add("hidden");
    return;
  }
  $("evidenceHint").textContent = `${task.task_name}｜第 ${evidence.page} 页`;
  $("evidenceImage").src = `/api/jobs/${jobId}/evidence/${task.id}.png?t=${Date.now()}`;
  $("evidenceImage").classList.remove("hidden");
  $("evidenceText").textContent = evidence.text;
  $("evidenceText").classList.remove("hidden");
}

$("searchInput").addEventListener("input", renderTable);
$("inferredFilter").addEventListener("change", renderTable);
$("warningFilter").addEventListener("change", renderTable);
$("expandAll").addEventListener("click", () => { collapsed.clear(); renderTable(); });
$("collapseAll").addEventListener("click", () => {
  currentRecord.tasks.filter(t => t.task_type === "phase").forEach(t => collapsed.add(t.id));
  renderTable();
});

function compareWbs(a,b) {
  const aa = (a.wbs || "9999").split(".").map(Number);
  const bb = (b.wbs || "9999").split(".").map(Number);
  for (let i=0; i<Math.max(aa.length,bb.length); i++) {
    const diff = (aa[i] ?? -1) - (bb[i] ?? -1);
    if (diff) return diff;
  }
  return 0;
}
function show(id){ $(id).classList.remove("hidden"); }
function hide(id){ $(id).classList.add("hidden"); }
function fail(message){
  show("progressCard");
  $("errorMessage").textContent = message;
  $("errorMessage").classList.remove("hidden");
}
function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#039;"}[c]));
}
