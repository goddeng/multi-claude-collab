// ============ 状态 ============
const state = {
  data: { projects: [], members: [] },
  currentTab: "projects",
  expandedProjectId: null,
  editing: { projectId: null, memberId: null }, // null = 新建
  picker: { projectId: null, selected: new Set() },
};

const $ = (s) => document.querySelector(s);
const $$ = (s) => document.querySelectorAll(s);

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ error: res.statusText }));
    throw new Error(err.error || `HTTP ${res.status}`);
  }
  return res.json();
}

function toast(msg, type = "ok") {
  const el = $("#toast");
  el.textContent = msg;
  el.className = `toast ${type}`;
  el.classList.remove("hidden");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.add("hidden"), 2600);
}

function esc(s) {
  if (s === undefined || s === null) return "";
  return String(s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

function layoutIcon(layout) {
  if (!layout || layout === "auto") return "🤖 auto";
  const m = layout.match(/^(\d+)\s*[x×]\s*(\d+)$/);
  if (m) return `🔲 ${m[1]}×${m[2]}`;
  return layout;
}

const findProject = (pid) => state.data.projects.find((p) => p.id === pid);
const findMember = (mid) => state.data.members.find((m) => m.id === mid);

// ============ 拉数据 & 渲染 ============
async function loadAndRender() {
  try {
    const data = await api("/api/data");
    state.data = data;
    renderAll();
  } catch (e) {
    toast(`加载失败: ${e.message}`, "err");
  }
}

function renderAll() {
  const projects = state.data.projects || [];
  const members = state.data.members || [];
  $("#count-projects").textContent = projects.length;
  $("#count-members").textContent = members.length;
  renderProjects();
  renderMembers();
  updateCollabProjectSelect();
  if (state.currentTab === "collab") loadCollabLog();
}

// ============ 项目 Tab 渲染 ============
function renderProjects() {
  const list = $("#project-list");
  const empty = $("#projects-empty");
  const ps = state.data.projects || [];
  if (!ps.length) {
    list.innerHTML = "";
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");
  list.innerHTML = ps.map(renderProjectCard).join("");
  bindProjectEvents();
}

function renderProjectCard(p) {
  const expanded = state.expandedProjectId === p.id;
  const running = p.running_count || 0;
  const total = p.member_count || 0;
  const allOn = total > 0 && running === total;
  const someOn = running > 0;

  let dot = '<span class="dot"></span>';
  if (allOn) dot = '<span class="dot on"></span>';
  else if (someOn) dot = '<span class="dot partial"></span>';

  let statusBadge;
  if (total === 0) statusBadge = `<span class="badge badge-off">无成员</span>`;
  else if (allOn) statusBadge = `<span class="badge badge-ok">${running}/${total} 全部运行</span>`;
  else if (someOn) statusBadge = `<span class="badge badge-warn">${running}/${total} 部分运行</span>`;
  else statusBadge = `<span class="badge badge-off">${total} 成员 · 未启动</span>`;

  return `
    <div class="project-card ${expanded ? 'expanded' : ''}" data-pid="${p.id}">
      <div class="card-head">
        <div class="card-title" data-action="toggle">
          ${dot} ${esc(p.name)}
          <span style="font-size:11px;color:var(--text-faint);font-weight:400">
            ${expanded ? '▾' : '▸'}
          </span>
        </div>
        <div style="display:flex;gap:4px">
          <button class="btn btn-ghost btn-icon btn-sm" data-action="edit-project" title="编辑">✎</button>
          <button class="btn btn-ghost btn-icon btn-sm" data-action="delete-project" title="删除">🗑</button>
        </div>
      </div>
      ${p.description ? `<div class="card-desc">${esc(p.description)}</div>` : ''}
      <div class="card-stats">
        ${statusBadge}
        <span class="badge badge-off" title="启动布局">${layoutIcon(p.layout)}</span>
        <span style="color:var(--text-faint)">创建于 ${esc(p.created_at || '')}</span>
      </div>
      <div class="card-actions">
        <button class="btn btn-ok btn-sm" data-action="start-project" ${(allOn || total === 0) ? 'disabled' : ''}>
          ▶ 启动项目
        </button>
        <button class="btn btn-ghost btn-sm" data-action="stop-project" ${!someOn ? 'disabled' : ''}>
          ⏸ 关闭项目
        </button>
        <button class="btn btn-ghost btn-sm" data-action="relayout" ${!someOn ? 'disabled' : ''} title="优雅关闭后按当前布局重新启动">
          🔄 重排
        </button>
        <button class="btn btn-ghost btn-sm" data-action="start-poll" ${!someOn ? 'disabled' : ''} title="给所有成员发 /loop 定时检查收件箱">
          📨 开始轮询
        </button>
        <button class="btn btn-ghost btn-sm" data-action="stop-poll" ${!someOn ? 'disabled' : ''} title="停止所有成员的 /loop">
          🔇 停止轮询
        </button>
        <button class="btn btn-ghost btn-sm" data-action="pick-members">🔗 管理成员</button>
      </div>
      ${expanded ? renderProjectMembers(p) : ''}
    </div>
  `;
}

function renderProjectMembers(p) {
  const mids = p.member_ids || [];
  if (!mids.length) {
    return `<div class="member-list"><div class="member-list-empty">此项目还没有挂接成员，点上方 "🔗 管理成员"</div></div>`;
  }
  const rows = mids.map((mid) => {
    const m = findMember(mid);
    if (!m) return "";
    return renderProjectMemberRow(p, m);
  }).join("");
  return `<div class="member-list">${rows}</div>`;
}

function renderProjectMemberRow(project, m) {
  const pid = project.id;
  const running = !!m.running;
  const history = !!m.has_history;
  const leaderId = (project.leader_id || "").trim();
  const isLeader = leaderId === m.id;
  const hasLeader = !!leaderId;
  return `
    <div class="member-row ${running ? 'running' : ''} ${isLeader ? 'is-leader' : ''}" data-mid="${m.id}" data-pid="${pid}">
      <div class="member-info">
        <div class="member-name">
          ${isLeader ? '<span class="leader-crown" title="项目 Leader — 可配置团队分工和成员 system_prompt">👑</span>' : ''}
          ${esc(m.name)}
          ${running ? '<span class="badge badge-ok">● 运行中</span>' : ''}
          ${!running && history ? '<span class="badge badge-history">有历史</span>' : ''}
          ${m.role ? `<span class="member-role">${esc(m.role)}</span>` : ''}
        </div>
        <div class="member-path" title="${esc(m.project_path)}">${esc(m.project_path)}</div>
      </div>
      <div class="member-actions">
        ${!isLeader
          ? `<button class="btn btn-ghost btn-sm" data-action="set-leader" title="${hasLeader ? '转让 Leader 给该成员' : '指定为 Leader'}">${hasLeader ? '🔁 接任 Leader' : '👑 设为 Leader'}</button>`
          : ''
        }
        ${running
          ? `<button class="btn btn-ghost btn-sm" data-action="restart-member" title="优雅关闭后重新启动 (应用新 system_prompt)">🔄 重启</button>
             <button class="btn btn-ghost btn-sm" data-action="stop-member">⏸ 关闭</button>`
          : `<button class="btn btn-ok btn-sm" data-action="start-member">▶ 启动</button>`
        }
        <button class="btn btn-ghost btn-icon btn-sm" data-action="unlink-member" title="从此项目移除（不删除成员）">⊘</button>
      </div>
    </div>
  `;
}

function bindProjectEvents() {
  $$(".project-card").forEach((card) => {
    card.addEventListener("click", (e) => {
      const el = e.target.closest("[data-action]");
      if (!el) return;
      e.stopPropagation();
      const pid = card.dataset.pid;
      const act = el.dataset.action;
      const mid = e.target.closest(".member-row")?.dataset.mid;
      handleProjectAction(act, pid, mid);
    });
  });
}

async function handleProjectAction(action, pid, mid) {
  const p = findProject(pid);
  if (!p) return;
  const m = mid ? findMember(mid) : null;

  try {
    switch (action) {
      case "toggle":
        state.expandedProjectId = state.expandedProjectId === pid ? null : pid;
        renderProjects();
        break;
      case "edit-project":
        openProjectModal(p);
        break;
      case "delete-project":
        if (!confirm(`删除项目 "${p.name}"？\n\n成员本身不会被删除，只是从此项目解绑。`)) return;
        await api(`/api/projects/${pid}`, { method: "DELETE" });
        toast("已删除");
        await loadAndRender();
        break;
      case "start-project": {
        toast("启动中…");
        const r = await api(`/api/projects/${pid}/start`, { method: "POST" });
        const s = r.summary || {};
        const parts = [];
        if (s.started) parts.push(`启动 ${s.started}`);
        if (s.skipped) parts.push(`跳过 ${s.skipped}（已运行）`);
        if (s.failed) parts.push(`失败 ${s.failed}`);
        if (!parts.length) parts.push("无成员可启动");
        toast(`${p.name}：${parts.join("，")}`, s.failed ? "err" : "ok");
        setTimeout(loadAndRender, 1500);
        break;
      }
      case "stop-project":
        if (!confirm(`关闭 "${p.name}" 所有成员窗口？\n\n会话历史会保留在磁盘，下次启动自动续接。`)) return;
        await api(`/api/projects/${pid}/stop`, { method: "POST" });
        toast("已关闭");
        setTimeout(loadAndRender, 800);
        break;
      case "pick-members":
        openPicker(p);
        break;
      case "relayout": {
        toast("重排中… 正在优雅关闭 → 重新布局");
        const rr = await api(`/api/projects/${pid}/relayout`, { method: "POST" });
        const ss = rr.summary || {};
        toast(`重排完成：启动 ${ss.started || 0} 个成员`);
        setTimeout(loadAndRender, 1500);
        break;
      }
      case "start-poll": {
        const pr = await api(`/api/projects/${pid}/poll`, { method: "POST" });
        const n = (pr.results || []).length;
        toast(`📨 已向 ${n} 个成员发送轮询指令`);
        break;
      }
      case "stop-poll": {
        await api(`/api/projects/${pid}/poll/stop`, { method: "POST" });
        toast("🔇 已发送停止轮询指令");
        break;
      }
      case "start-member":
        toast("启动中…");
        await api(`/api/projects/${pid}/members/${mid}/start`, { method: "POST" });
        toast(`已启动 ${m.name}`);
        setTimeout(loadAndRender, 1200);
        break;
      case "stop-member":
        await api(`/api/members/${mid}/stop`, { method: "POST" });
        toast("已关闭");
        setTimeout(loadAndRender, 600);
        break;
      case "restart-member":
        toast(`🔄 重启 ${m.name}…`);
        await api(`/api/projects/${pid}/members/${mid}/restart`, { method: "POST" });
        toast(`✅ ${m.name} 已重启（新 system_prompt 已生效）`);
        setTimeout(loadAndRender, 1500);
        break;
      case "unlink-member":
        if (!confirm(`把 ${m.name} 从此项目移除？\n\n（成员本身保留在成员池，其他项目里不受影响）`)) return;
        await api(`/api/projects/${pid}/link/${mid}`, { method: "DELETE" });
        toast("已移除");
        await loadAndRender();
        break;
      case "set-leader": {
        const currentLeader = (p.leader_id || "").trim();
        const msg = currentLeader
          ? `把项目 "${p.name}" 的 Leader 从 @${currentLeader} 转让给 ${m.name} (@${m.id})？`
          : `指定 ${m.name} (@${m.id}) 为项目 "${p.name}" 的 Leader？\n\n他将可以修改团队/成员的 system_prompt 和 role。`;
        if (!confirm(msg)) return;
        await api(`/api/projects/${pid}`, { method: "PATCH", body: { leader_id: m.id } });
        toast(`👑 ${m.name} 已成为 Leader`);
        await loadAndRender();
        break;
      }
    }
  } catch (e) {
    toast(e.message, "err");
  }
}

// ============ 成员 Tab 渲染 ============
function renderMembers() {
  const empty = $("#members-empty");
  const wrap = $("#member-table-wrap");
  const tbody = $("#member-rows");
  const ms = state.data.members || [];
  if (!ms.length) {
    wrap.classList.add("hidden");
    empty.classList.remove("hidden");
    return;
  }
  wrap.classList.remove("hidden");
  empty.classList.add("hidden");
  tbody.innerHTML = ms.map(renderMemberTableRow).join("");
  bindMemberTableEvents();
}

function renderMemberTableRow(m) {
  const running = !!m.running;
  const history = !!m.has_history;
  const projTags = (m.in_projects || [])
    .map((p) => `<span class="proj-tag">${esc(p.name)}</span>`)
    .join("") || '<span style="color:var(--text-faint);font-size:11px">未加入项目</span>';
  return `
    <tr data-mid="${m.id}">
      <td><span class="dot ${running ? 'on' : ''}"></span></td>
      <td>
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
          <strong>${esc(m.name)}</strong>
          <span style="color:var(--text-faint);font-size:11px">#${esc(m.id)}</span>
          ${running ? '<span class="badge badge-ok">运行中</span>' : ''}
          ${!running && history ? '<span class="badge badge-history">有历史</span>' : ''}
        </div>
      </td>
      <td>${m.role ? esc(m.role) : '<span style="color:var(--text-faint)">—</span>'}</td>
      <td class="path-cell" title="${esc(m.project_path)}">${esc(m.project_path)}</td>
      <td><div class="proj-tags">${projTags}</div></td>
      <td class="actions-cell">
        ${running
          ? `<button class="btn btn-ghost btn-sm" data-action="stop">⏸ 关闭</button>`
          : `<button class="btn btn-ghost btn-sm" data-action="start" ${(m.in_projects||[]).length===0 ? 'disabled title="先加入至少一个项目"' : ''}>▶ 启动</button>`
        }
        <button class="btn btn-ghost btn-icon btn-sm" data-action="edit" title="编辑">✎</button>
        <button class="btn btn-ghost btn-icon btn-sm" data-action="delete" title="删除">🗑</button>
      </td>
    </tr>
  `;
}

function bindMemberTableEvents() {
  $$("#member-rows tr").forEach((tr) => {
    tr.addEventListener("click", (e) => {
      const el = e.target.closest("[data-action]");
      if (!el) return;
      const mid = tr.dataset.mid;
      const act = el.dataset.action;
      handleMemberAction(act, mid);
    });
  });
}

async function handleMemberAction(action, mid) {
  const m = findMember(mid);
  if (!m) return;
  try {
    switch (action) {
      case "edit": openMemberModal(m); break;
      case "delete":
        if (!confirm(`彻底删除成员 "${m.name}"？\n\n会从所有项目中移除并关闭其 Claude 窗口。会话历史保留在磁盘。`)) return;
        await api(`/api/members/${mid}`, { method: "DELETE" });
        toast("已删除"); await loadAndRender(); break;
      case "start":
        // 需要选一个项目来启动（注入对应项目的团队上下文）
        if (!m.in_projects || !m.in_projects.length) {
          toast("此成员未加入任何项目，先挂到某个项目", "err"); return;
        }
        let pid;
        if (m.in_projects.length === 1) pid = m.in_projects[0].id;
        else {
          const names = m.in_projects.map((p, i) => `${i+1}. ${p.name}`).join("\n");
          const ans = prompt(`这个成员属于多个项目，选一个以该团队上下文启动：\n\n${names}\n\n输入序号:`);
          const idx = parseInt(ans, 10) - 1;
          if (isNaN(idx) || idx < 0 || idx >= m.in_projects.length) return;
          pid = m.in_projects[idx].id;
        }
        toast("启动中…");
        await api(`/api/projects/${pid}/members/${mid}/start`, { method: "POST" });
        toast(`已启动 ${m.name}`);
        setTimeout(loadAndRender, 1200);
        break;
      case "stop":
        await api(`/api/members/${mid}/stop`, { method: "POST" });
        toast("已关闭"); setTimeout(loadAndRender, 600); break;
    }
  } catch (e) { toast(e.message, "err"); }
}

// ============ Project Modal ============
function setLayout(r, c) {
  $("#pm-rows").value = r;
  $("#pm-cols").value = c;
  updateLayoutPreview();
}

function updateLayoutPreview() {
  const r = parseInt($("#pm-rows").value) || 0;
  const c = parseInt($("#pm-cols").value) || 0;
  const el = $("#pm-layout-preview");
  if (r === 0 && c === 0) el.textContent = "🤖 自动推断";
  else if (r === 0) el.textContent = `📊 ${c} 列 × 自动行`;
  else if (c === 0) el.textContent = `📊 ${r} 行 × 自动列`;
  else el.textContent = `🔲 ${r}×${c} = ${r * c} 格`;
}

function getLayoutString() {
  const r = parseInt($("#pm-rows").value) || 0;
  const c = parseInt($("#pm-cols").value) || 0;
  if (r === 0 && c === 0) return "auto";
  return `${r}x${c}`;
}

function parseLayoutToRC(layout) {
  if (!layout || layout === "auto") return [0, 0];
  const m = layout.match(/^(\d+)\s*[x×]\s*(\d+)$/);
  if (m) return [parseInt(m[1]), parseInt(m[2])];
  if (layout === "tab" || layout === "window") return [0, 0];
  return [2, 2];
}

function openProjectModal(p = null) {
  state.editing.projectId = p ? p.id : null;
  $("#pm-title").textContent = p ? "编辑项目" : "新建项目";
  $("#pm-name").value = p ? p.name : "";
  $("#pm-desc").value = p ? (p.description || "") : "";
  const [r, c] = parseLayoutToRC(p ? p.layout : "2x2");
  $("#pm-rows").value = r;
  $("#pm-cols").value = c;
  updateLayoutPreview();
  $("#pm-autopoll").checked = p ? (p.auto_poll !== false) : true;
  $("#pm-pollinterval").value = (p && p.poll_interval) || "30s";
  $("#pm-startup").value = (p && p.startup_prompt) || "";
  $("#pm-system-prompt").value = (p && p.system_prompt) || "";
  // Leader 下拉（只能选该项目已挂接的成员）
  const memberIds = (p && p.member_ids) || [];
  const leaderSel = $("#pm-leader");
  leaderSel.innerHTML = '<option value="">— 未指定（任何成员可 claim）—</option>' +
    memberIds.map((mid) => {
      const m = findMember(mid);
      return m ? `<option value="${esc(m.id)}">${esc(m.name)} (@${esc(m.id)}) — ${esc(m.role || '未指定角色')}</option>` : "";
    }).join("");
  leaderSel.value = (p && p.leader_id) || "";

  // 🌐 远程协作面板
  renderRemotePanel(p);

  $("#project-modal").classList.remove("hidden");
  setTimeout(() => $("#pm-name").focus(), 50);
}

// ============ 远程协作面板 ============
function renderRemotePanel(p) {
  const enabled = !!(p && p.remote_enabled);
  const cfg = (p && p.relay_config) || {};
  const invites = (p && p.invites) || [];

  $("#pm-remote-enabled").checked = enabled;
  $("#pm-relay-url").value = cfg.url || "";
  $("#pm-team-id").value = cfg.team_id || "";
  $("#pm-team-secret").value = cfg.team_secret || "";
  $("#pm-team-secret").type = "password";

  // 状态徽章
  const statusEl = $("#pm-remote-status");
  if (enabled) {
    statusEl.className = "remote-status on";
    statusEl.textContent = "🟢 已启用";
  } else {
    statusEl.className = "remote-status off";
    statusEl.textContent = "⚫ 未启用";
  }

  // 邀请列表
  renderInviteList(invites);

  // 锁定 / 只读判断（这里 UI 端用宽松策略，真权限在后端）
  // 简单策略：编辑现有项目时显示，新建项目隐藏整个 invite section
  if (!p) {
    $("#pm-invite-section").style.display = "none";
  } else {
    $("#pm-invite-section").style.display = "";
  }
}

function renderInviteList(invites) {
  const list = $("#pm-invite-list");
  if (!invites || !invites.length) {
    list.innerHTML = '<div class="hint" style="padding:8px 0">暂无邀请。点上方"📤 生成新邀请"开始。</div>';
    return;
  }
  const now = new Date();
  list.innerHTML = invites.map((iv) => {
    const exp = new Date(iv.expires_at);
    const isExpired = exp < now;
    const isUsed = !!iv.used_at;
    const cls = isUsed ? "used" : (isExpired ? "expired" : "");
    const status = isUsed ? "✅ 已使用"
      : (isExpired ? "⏱ 已过期"
      : "⏳ 待使用");
    return `<div class="invite-row ${cls}">
      <span class="invite-mid">@${esc(iv.mid)}</span>
      <span class="invite-meta">${esc(iv.role || '-')} · 过期 ${esc((iv.expires_at||'').slice(11,16))}</span>
      <span>${status}</span>
      ${isUsed || isExpired ? '' : `<button type="button" class="btn btn-ghost btn-sm" data-iid="${esc(iv.id)}" data-action="revoke-invite">撤销</button>`}
    </div>`;
  }).join("");
  // 绑定撤销按钮
  list.querySelectorAll('[data-action="revoke-invite"]').forEach((btn) => {
    btn.addEventListener("click", () => revokeInvite(btn.dataset.iid));
  });
}

async function revokeInvite(iid) {
  const pid = state.editing.projectId;
  if (!pid) return;
  if (!confirm("撤销这个邀请？")) return;
  try {
    await api(`/api/projects/${pid}/invites/${iid}`, {
      method: "DELETE",
      body: { actor: getCurrentActor() },
    });
    toast("已撤销");
    // 重新加载项目数据
    await loadAndRender();
    const p = findProject(pid);
    renderInviteList((p && p.invites) || []);
  } catch (e) { toast(e.message, "err"); }
}

async function generateRelaySecret() {
  const pid = state.editing.projectId;
  if (!pid) {
    toast("请先保存项目再生成密钥", "err");
    return;
  }
  try {
    const r = await api(`/api/projects/${pid}/relay/generate-secret`, {
      method: "POST",
      body: { actor: getCurrentActor() },
    });
    $("#pm-team-id").value = r.team_id;
    $("#pm-team-secret").value = r.team_secret;
    toast("✅ 已生成新密钥（需点保存才生效）");
  } catch (e) { toast(e.message, "err"); }
}

async function generateInvite() {
  const pid = state.editing.projectId;
  if (!pid) { toast("请先保存项目", "err"); return; }
  const mid = prompt("被邀请的成员 ID（必须是该项目成员或新成员）：", "");
  if (!mid) return;
  const role = prompt(`@${mid} 的角色（可选）：`, "");
  const ttlStr = prompt("邀请有效时长（分钟，5-1440）：", "60");
  const ttl = parseInt(ttlStr) || 60;
  try {
    const r = await api(`/api/projects/${pid}/invites`, {
      method: "POST",
      body: { actor: getCurrentActor(), mid, role, ttl_minutes: ttl },
    });
    // 弹出邀请详情 modal
    showInviteDetail(r.invite, r.invite_string);
    // 刷新列表
    await loadAndRender();
    const p = findProject(pid);
    renderInviteList((p && p.invites) || []);
  } catch (e) { toast(e.message, "err"); }
}

function showInviteDetail(invite, inviteString) {
  $("#iv-mid").textContent = `@${invite.mid}`;
  $("#iv-role").textContent = invite.role || "(未指定)";
  $("#iv-exp").textContent = invite.expires_at;
  $("#iv-string").value = inviteString;
  $("#invite-modal").classList.remove("hidden");
}

function getCurrentActor() {
  // 简化：actor = leader_id（UI 默认 admin 模式，敏感操作填 Leader）
  // 实际生产应该接入登录态。此处暂时让 UI 调时不传 actor (admin 通过)
  return "";
}

async function saveProject() {
  const name = $("#pm-name").value.trim();
  const description = $("#pm-desc").value.trim();
  const layout = getLayoutString();
  const auto_poll = $("#pm-autopoll").checked;
  const poll_interval = $("#pm-pollinterval").value.trim() || "30s";
  if (!name) { toast("项目名必填", "err"); return; }
  try {
    const startup_prompt = $("#pm-startup").value.trim();
    const system_prompt = $("#pm-system-prompt").value.trim();
    const leader_id = $("#pm-leader").value;
    // 远程协作字段
    const remote_enabled = $("#pm-remote-enabled").checked;
    const relay_config = {
      url: $("#pm-relay-url").value.trim(),
      team_id: $("#pm-team-id").value.trim(),
      team_secret: $("#pm-team-secret").value.trim(),
    };
    const body = {
      name, description, layout, auto_poll, poll_interval,
      startup_prompt, system_prompt, leader_id,
      remote_enabled, relay_config,
    };
    if (state.editing.projectId) {
      await api(`/api/projects/${state.editing.projectId}`, { method: "PATCH", body });
    } else {
      await api("/api/projects", { method: "POST", body });
    }
    $("#project-modal").classList.add("hidden");
    toast("已保存");
    await loadAndRender();
  } catch (e) { toast(e.message, "err"); }
}

// ============ Member Modal ============
function openMemberModal(m = null, { afterSaveLinkTo = null } = {}) {
  state.editing.memberId = m ? m.id : null;
  state.editing.afterSaveLinkTo = afterSaveLinkTo;
  const isEdit = !!m;
  $("#mm-title").textContent = isEdit ? "编辑成员" : "新建成员";
  $("#mm-id").value = m ? m.id : "";
  $("#mm-id").readOnly = isEdit;
  $("#mm-id-readonly-hint").style.display = isEdit ? "inline" : "none";
  $("#mm-name").value = m ? m.name : "";
  $("#mm-path").value = m ? m.project_path : "";
  $("#mm-role").value = m ? (m.role || "") : "";
  $("#mm-cmd").value = m ? (m.launch_command || "") : "";
  $("#mm-profile").value = m ? (m.iterm_profile || "") : "";
  $("#mm-system-prompt").value = m ? (m.system_prompt || "") : "";
  $("#mm-transport").value = m ? (m.transport || "local") : "local";
  $("#mm-path-hint").textContent = "";
  $("#mm-path-hint").className = "hint";
  $("#member-modal").classList.remove("hidden");
  setTimeout(() => (isEdit ? $("#mm-name") : $("#mm-id")).focus(), 50);
}

async function checkMemberPath() {
  const p = $("#mm-path").value.trim();
  const hint = $("#mm-path-hint");
  if (!p) { hint.textContent = ""; hint.className = "hint"; return; }
  try {
    const r = await api(`/api/check-path?path=${encodeURIComponent(p)}`);
    if (!r.exists) {
      hint.textContent = `⚠ 路径不存在: ${r.path}`;
      hint.className = "hint error";
    } else if (r.has_history) {
      hint.textContent = `✓ 路径有效，且有 Claude 历史 → 启动时自动 --continue`;
      hint.className = "hint ok";
    } else {
      hint.textContent = `✓ 路径有效（无历史，将开新会话）`;
      hint.className = "hint ok";
    }
  } catch (e) {
    hint.textContent = e.message;
    hint.className = "hint error";
  }
}

async function saveMember() {
  const body = {
    id: $("#mm-id").value.trim(),
    name: $("#mm-name").value.trim(),
    project_path: $("#mm-path").value.trim(),
    role: $("#mm-role").value.trim(),
    launch_command: $("#mm-cmd").value.trim(),
    iterm_profile: $("#mm-profile").value.trim(),
    system_prompt: $("#mm-system-prompt").value.trim(),
    transport: $("#mm-transport").value || "local",
  };
  if (!body.name || !body.project_path) {
    toast("成员名和项目目录必填", "err"); return;
  }
  try {
    let saved;
    if (state.editing.memberId) {
      saved = await api(`/api/members/${state.editing.memberId}`, { method: "PATCH", body });
    } else {
      saved = await api("/api/members", { method: "POST", body });
    }
    // 新建后可自动挂到某项目（从 picker 的"+ 新建成员并加入"入口触发）
    const linkTo = state.editing.afterSaveLinkTo;
    state.editing.afterSaveLinkTo = null;
    if (linkTo && !state.editing.memberId) {
      await api(`/api/projects/${linkTo}/link/${saved.id}`, { method: "POST" });
    }
    $("#member-modal").classList.add("hidden");
    toast("已保存");
    await loadAndRender();
    // 如果是从 picker 发起的，重新打开 picker
    if (linkTo) {
      const p = findProject(linkTo);
      if (p) openPicker(p);
    }
  } catch (e) { toast(e.message, "err"); }
}

// ============ Picker (挂成员到项目) ============
function openPicker(project) {
  state.picker.projectId = project.id;
  state.picker.selected = new Set(project.member_ids || []);
  $("#pk-proj-name").textContent = project.name;
  renderPicker();
  $("#picker-modal").classList.remove("hidden");
}

function renderPicker() {
  const list = $("#pk-list");
  const members = state.data.members || [];
  if (!members.length) {
    list.innerHTML = `<div class="picker-empty">成员池还是空的。点下方 "+ 新建成员并加入"</div>`;
    return;
  }
  list.innerHTML = members.map((m) => {
    const selected = state.picker.selected.has(m.id);
    const running = !!m.running;
    return `
      <label class="picker-item ${selected ? 'selected' : ''}" data-mid="${m.id}">
        <input type="checkbox" ${selected ? 'checked' : ''} />
        <div class="picker-item-main">
          <div class="picker-item-name">
            ${esc(m.name)}
            ${running ? '<span class="badge badge-ok">运行中</span>' : ''}
            ${m.role ? `<span class="member-role">${esc(m.role)}</span>` : ''}
          </div>
          <div class="picker-item-meta">${esc(m.project_path)}</div>
        </div>
      </label>
    `;
  }).join("");
  $$(".picker-item").forEach((el) => {
    el.addEventListener("click", (e) => {
      if (e.target.tagName === "INPUT") return;
      const cb = el.querySelector("input");
      cb.checked = !cb.checked;
      togglePick(el.dataset.mid, cb.checked, el);
    });
    el.querySelector("input").addEventListener("change", (e) => {
      togglePick(el.dataset.mid, e.target.checked, el);
    });
  });
}

function togglePick(mid, checked, el) {
  if (checked) { state.picker.selected.add(mid); el.classList.add("selected"); }
  else { state.picker.selected.delete(mid); el.classList.remove("selected"); }
}

async function savePicker() {
  const pid = state.picker.projectId;
  try {
    await api(`/api/projects/${pid}/members`, {
      method: "PUT",
      body: { member_ids: Array.from(state.picker.selected) },
    });
    $("#picker-modal").classList.add("hidden");
    toast("挂接已保存");
    await loadAndRender();
  } catch (e) { toast(e.message, "err"); }
}

// ============ Tab 切换 ============
function switchTab(name) {
  state.currentTab = name;
  $$(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
  $("#tab-projects").classList.toggle("hidden", name !== "projects");
  $("#tab-members").classList.toggle("hidden", name !== "members");
  $("#tab-collab").classList.toggle("hidden", name !== "collab");
  $("#tab-tasks").classList.toggle("hidden", name !== "tasks");
  $("#tab-audit").classList.toggle("hidden", name !== "audit");
  if (name === "collab") loadCollabLog();
  if (name === "tasks") loadTaskBoard();
  if (name === "audit") loadAudit();
}

// ============ 协作日志 ============
function updateCollabProjectSelect() {
  const sel = $("#collab-project-select");
  const projects = state.data.projects || [];
  const prev = sel.value;
  sel.innerHTML = projects.map((p) =>
    `<option value="${p.id}">${esc(p.name)}</option>`
  ).join("");
  if (prev && projects.some((p) => p.id === prev)) sel.value = prev;
}

async function loadCollabLog() {
  const pid = $("#collab-project-select").value;
  if (!pid) {
    $("#collab-content").innerHTML = '<div class="collab-empty">选一个项目</div>';
    return;
  }
  try {
    const d = await api(`/api/projects/${pid}/collab`);
    renderCollabLog(d);
    const total = (d.active_tasks || []).length;
    $("#count-tasks").textContent = total;
  } catch (e) {
    $("#collab-content").innerHTML = `<div class="collab-empty">加载失败: ${esc(e.message)}</div>`;
  }
}

function renderCollabLog(d) {
  const active = d.active_tasks || [];
  const done = d.done_tasks || [];
  const inboxes = d.inboxes || {};
  const inboxList = Object.values(inboxes);

  let html = '<div class="collab-grid">';

  // 左栏：任务
  html += '<div>';
  // 活跃任务
  html += `<div class="collab-section">
    <div class="collab-section-head">
      <span>🔥 进行中的任务 (${active.length})</span>
    </div>
    <div class="collab-section-body">`;
  if (!active.length) {
    html += '<div class="collab-empty">暂无活跃任务</div>';
  }
  for (const t of active) {
    html += `
      <div class="task-item" onclick="this.querySelector('.task-detail')?.classList.toggle('hidden')">
        <div class="task-item-head">
          <span class="task-item-id">${esc(t.id)}</span>
          <span class="task-item-title">${esc(t.title)}</span>
          <span class="badge badge-warn">${esc(t.status)}</span>
        </div>
        <div class="task-item-meta">
          <span>创建: ${esc(t.creator)}</span>
          <span>负责: ${esc(t.owner)}</span>
          <span>更新: ${esc(t.updated)}</span>
          <span>${t.timeline_count} 条时间线</span>
        </div>
        <div class="task-detail hidden">${esc(t.content)}</div>
      </div>`;
  }
  html += '</div></div>';

  // 已完成任务
  if (done.length) {
    html += `<div class="collab-section" style="margin-top:12px">
      <div class="collab-section-head"><span>✅ 已完成 (${done.length})</span></div>
      <div class="collab-section-body">`;
    for (const t of done) {
      html += `<div class="task-item"><div class="task-item-head">
        <span class="task-item-id">${esc(t.id)}</span>
        <span class="task-item-title" style="color:var(--text-dim)">${esc(t.title)}</span>
      </div></div>`;
    }
    html += '</div></div>';
  }
  html += '</div>';

  // 右栏：收件箱
  html += '<div><div class="collab-section">';
  html += `<div class="collab-section-head">
    <span>📬 成员收件箱</span>
    <span style="font-size:11px;color:var(--text-dim)">${inboxList.filter(i=>!i.empty).length} 个有消息</span>
  </div>
  <div class="collab-section-body">`;
  if (!inboxList.length) {
    html += '<div class="collab-empty">暂无成员</div>';
  }
  for (const ib of inboxList) {
    const badge = ib.empty
      ? '<span class="badge badge-off">空</span>'
      : `<span class="badge badge-ok">${ib.message_count} 条</span>`;
    const preview = ib.empty ? '' : `<div class="inbox-preview">${esc(ib.content.slice(-200))}</div>`;
    html += `<div class="inbox-item">
      <div class="inbox-member-name">${esc(ib.member_id)} ${badge}</div>
      ${preview}
    </div>`;
  }
  html += '</div></div></div>';

  html += '</div>';
  $("#collab-content").innerHTML = html;
}

$("#collab-project-select").addEventListener("change", loadCollabLog);
$("#btn-refresh-collab").addEventListener("click", loadCollabLog);

// ============ 全局事件 ============
$$(".tab").forEach((t) => t.addEventListener("click", () => switchTab(t.dataset.tab)));
$("#btn-refresh").addEventListener("click", loadAndRender);
$("#btn-new-project").addEventListener("click", () => openProjectModal(null));
$("#btn-new-member").addEventListener("click", () => openMemberModal(null));
$("#pm-save").addEventListener("click", saveProject);
$("#mm-save").addEventListener("click", saveMember);
$("#pk-save").addEventListener("click", savePicker);
$("#pk-new").addEventListener("click", () => {
  $("#picker-modal").classList.add("hidden");
  openMemberModal(null, { afterSaveLinkTo: state.picker.projectId });
});
$("#mm-path").addEventListener("blur", checkMemberPath);

// modal 关闭
$$("[data-close-modal]").forEach((el) => {
  el.addEventListener("click", () => $(`#${el.dataset.closeModal}`).classList.add("hidden"));
});
$$(".modal").forEach((modal) => {
  modal.addEventListener("click", (e) => {
    if (e.target === modal) modal.classList.add("hidden");
  });
});

// 布局预览实时更新
$("#pm-rows").addEventListener("input", updateLayoutPreview);
$("#pm-cols").addEventListener("input", updateLayoutPreview);
// Enter 保存项目
$("#pm-name").addEventListener("keydown", (e) => { if (e.key === "Enter") saveProject(); });
// Esc 关闭
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    $$(".modal:not(.hidden)").forEach((m) => m.classList.add("hidden"));
  }
});

// ============ 任务看板 ============
state.tasks = {
  projectId: null,
  view: "status",     // "status" | "member"
  data: null,         // 最近一次 GET /api/projects/<pid>/tasks 的结果
};

const STATUS_META = {
  todo:        { label: "📥 待接受",  order: 0 },
  in_progress: { label: "🔧 进行中",  order: 1 },
  done:        { label: "✅ 已完成",  order: 2 },
  cancelled:   { label: "⛔ 已取消",  order: 3 },
};

function updateTaskProjectSelect() {
  const sel = $("#tk-project-select");
  const projects = state.data.projects || [];
  const prev = sel.value || state.tasks.projectId;
  sel.innerHTML = projects.map((p) =>
    `<option value="${p.id}">${esc(p.name)}</option>`
  ).join("");
  if (prev && projects.some((p) => p.id === prev)) sel.value = prev;
  else if (projects.length) sel.value = projects[0].id;
  state.tasks.projectId = sel.value;
}

async function loadTaskBoard() {
  updateTaskProjectSelect();
  const pid = state.tasks.projectId;
  if (!pid) {
    $("#tk-board").innerHTML = '<div class="collab-empty">请先创建一个项目</div>';
    $("#count-tasks-total").textContent = "0";
    return;
  }
  const proj = findProject(pid);
  $("#tk-proj-hint").textContent = proj ? `— ${proj.name}` : "";
  try {
    const d = await api(`/api/projects/${pid}/tasks`);
    state.tasks.data = d;
    const total = (d.all || []).length;
    $("#count-tasks-total").textContent = total;
    if (!total) {
      $("#tk-board").innerHTML = "";
      $("#tk-empty").classList.remove("hidden");
      return;
    }
    $("#tk-empty").classList.add("hidden");
    if (state.tasks.view === "status") renderKanbanByStatus(d);
    else renderByMember(d);
  } catch (e) {
    $("#tk-board").innerHTML = `<div class="collab-empty">加载失败: ${esc(e.message)}</div>`;
  }
}

function renderKanbanByStatus(d) {
  const buckets = d.buckets || {};
  const cols = ["todo", "in_progress", "done", "cancelled"];
  const html = cols.map((st) => {
    const items = buckets[st] || [];
    return `<div class="kb-col" data-status="${st}">
      <div class="kb-col-head">
        <span class="kb-col-title">${STATUS_META[st].label}</span>
        <span class="kb-col-count">${items.length}</span>
      </div>
      ${items.map(taskCard).join("")}
    </div>`;
  }).join("");
  $("#tk-board").innerHTML = html;
  $("#tk-board").classList.remove("by-member");
  $("#tk-board").classList.add("kanban");
  bindTaskCards();
}

function renderByMember(d) {
  // 按 assignee 聚合；再按状态分组
  const proj = findProject(state.tasks.projectId);
  const memberIds = (proj && proj.member_ids) || [];
  const byAssignee = {};
  for (const mid of memberIds) byAssignee[mid] = [];
  for (const t of d.all || []) {
    if (!byAssignee[t.assignee]) byAssignee[t.assignee] = [];
    byAssignee[t.assignee].push(t);
  }
  const leaderId = (proj && proj.leader_id) || "";
  const html = memberIds.map((mid) => {
    const m = findMember(mid);
    if (!m) return "";
    const isLeader = leaderId === mid;
    const items = byAssignee[mid] || [];
    const counts = items.reduce((acc, t) => {
      acc[t.status] = (acc[t.status] || 0) + 1; return acc;
    }, {});
    const countPills = ["todo", "in_progress", "done", "cancelled"]
      .filter((s) => counts[s])
      .map((s) => `<span class="mb-count ${s}">${STATUS_META[s].label.split(" ")[0]} ${counts[s]}</span>`)
      .join("");
    return `<div class="mb-section ${isLeader ? 'is-leader' : ''}">
      <div class="mb-head">
        <div>
          <div class="mb-name">
            ${isLeader ? '<span class="leader-crown" title="项目 Leader">👑</span>' : ''}
            ${esc(m.name)} <span class="tk-pill">@${esc(m.id)}</span>
          </div>
          <div class="mb-role">${esc(m.role || "未指定角色")}</div>
        </div>
        <div class="mb-counts">${countPills || '<span class="mb-count">无任务</span>'}</div>
      </div>
      <div>${items.length ? items.map(taskCard).join("") : '<div class="collab-empty" style="padding:12px;font-size:12px">这位成员暂无任务</div>'}</div>
    </div>`;
  }).join("");
  $("#tk-board").innerHTML = html;
  $("#tk-board").classList.remove("kanban");
  $("#tk-board").classList.add("by-member");
  bindTaskCards();
}

function taskCard(t) {
  const creator = findMember(t.creator);
  const assignee = findMember(t.assignee);
  const cName = creator ? creator.name : t.creator;
  const aName = assignee ? assignee.name : t.assignee;
  return `<div class="tk-card" data-tid="${esc(t.id)}">
    <div class="tk-card-title">${esc(t.title)}</div>
    <div class="tk-card-meta">
      <span class="tk-card-id">${esc(t.id)}</span>
      <span>
        <span class="tk-pill">@${esc(t.creator)}</span>
        → <span class="tk-pill tk-pill-me">@${esc(t.assignee)}</span>
      </span>
    </div>
  </div>`;
}

function bindTaskCards() {
  $$(".tk-card").forEach((el) => {
    el.addEventListener("click", () => openTaskDetail(el.dataset.tid));
  });
}

// ----- 新建任务 modal -----
function openNewTaskModal() {
  const pid = state.tasks.projectId;
  if (!pid) { toast("请先选择项目", "err"); return; }
  const proj = findProject(pid);
  const memberIds = (proj && proj.member_ids) || [];
  const opts = memberIds.map((mid) => {
    const m = findMember(mid);
    return m ? `<option value="${esc(m.id)}">${esc(m.name)} (@${esc(m.id)})</option>` : "";
  }).join("");
  $("#tkm-creator").innerHTML = opts;
  $("#tkm-assignee").innerHTML = opts;
  $("#tkm-title-input").value = "";
  $("#tkm-desc").value = "";
  updateTkmAssigneeName();
  $("#task-modal").classList.remove("hidden");
  setTimeout(() => $("#tkm-title-input").focus(), 50);
}

function updateTkmAssigneeName() {
  const mid = $("#tkm-assignee").value;
  const m = findMember(mid);
  $("#tkm-assignee-name").textContent = m ? `${m.name} (@${m.id})` : mid;
}

async function saveNewTask() {
  const pid = state.tasks.projectId;
  const title = $("#tkm-title-input").value.trim();
  const description = $("#tkm-desc").value.trim();
  const creator = $("#tkm-creator").value;
  const assignee = $("#tkm-assignee").value;
  if (!title) { toast("请填标题", "err"); return; }
  if (!creator || !assignee) { toast("请选创建人和分派对象", "err"); return; }
  try {
    const r = await api(`/api/projects/${pid}/tasks`, {
      method: "POST",
      body: { title, description, creator, assignee },
    });
    $("#task-modal").classList.add("hidden");
    const mode = r.push && r.push.mode;
    const pushText = mode === "realtime" ? "已实时推送到对方终端"
                   : mode === "inbox" ? "对方离线，已写入收件箱 + 桌面通知"
                   : "已创建";
    toast(`✅ ${r.task.id} 已创建 — ${pushText}`);
    loadTaskBoard();
  } catch (e) {
    toast(`创建失败: ${e.message}`, "err");
  }
}

// ----- 任务详情 modal -----
async function openTaskDetail(tid) {
  try {
    const t = await api(`/api/tasks/${tid}`);
    renderTaskDetail(t);
    $("#task-detail-modal").classList.remove("hidden");
  } catch (e) {
    toast(`加载失败: ${e.message}`, "err");
  }
}

function renderTaskDetail(t) {
  $("#tdm-title").textContent = `${t.id}: ${t.title}`;
  const ST = STATUS_META[t.status] || { label: t.status };
  const creator = findMember(t.creator); const cName = creator ? creator.name : t.creator;
  const assignee = findMember(t.assignee); const aName = assignee ? assignee.name : t.assignee;
  const descHtml = t.description
    ? `<div class="tdm-desc">${esc(t.description)}</div>`
    : "";
  const evts = (t.timeline || []).map((ev) => `
    <div class="tdm-evt" data-type="${esc(ev.type)}">
      <div class="tdm-evt-head">
        <span class="tdm-evt-type">${esc(ev.type)}</span>
        <span>@${esc(ev.who)}</span>
        <span>${esc((ev.at||"").slice(0,16))}</span>
      </div>
      ${ev.text ? `<div class="tdm-evt-text">${esc(ev.text)}</div>` : ""}
    </div>`).join("");
  $("#tdm-body").innerHTML = `
    <div class="tdm-meta">
      <span>状态 <b>${ST.label}</b></span>
      <span>创建人 <b>@${esc(t.creator)}</b> (${esc(cName)})</span>
      <span>负责人 <b>@${esc(t.assignee)}</b> (${esc(aName)})</span>
      <span>更新 <b>${esc((t.updated_at||"").slice(0,16))}</b></span>
    </div>
    ${descHtml}
    <h4 style="margin:0 0 8px;font-size:13px;color:var(--text-dim)">时间线</h4>
    <div class="tdm-timeline">${evts}</div>
    <div style="margin-top:14px">
      <label class="field">
        <span>💬 添加进度消息（将实时推送给另一方）</span>
        <textarea id="tdm-msg" rows="2" placeholder="输入消息后按 Cmd+Enter 发送"></textarea>
      </label>
    </div>
  `;
  // 按钮：根据状态和身份显示不同操作
  const foot = [];
  foot.push(`<button class="btn btn-ghost" data-close-modal="task-detail-modal">关闭</button>`);
  foot.push(`<button class="btn btn-primary" id="tdm-send-btn">💬 发送消息</button>`);
  if (t.status === "todo") {
    foot.push(`<button class="btn btn-ok" id="tdm-accept-btn">✅ 接受</button>`);
  }
  if (t.status === "in_progress") {
    foot.push(`<button class="btn btn-ok" id="tdm-complete-btn">🎉 完成</button>`);
  }
  if (t.status !== "done" && t.status !== "cancelled") {
    foot.push(`<button class="btn btn-danger" id="tdm-cancel-btn">⛔ 取消</button>`);
  }
  $("#tdm-foot").innerHTML = foot.join("");

  // 绑定按钮
  const reload = () => openTaskDetail(t.id).then(loadTaskBoard);
  $("#tdm-send-btn")?.addEventListener("click", async () => {
    const msg = $("#tdm-msg").value.trim();
    if (!msg) { toast("请输入消息", "err"); return; }
    // 需要先选 actor — 默认 assignee（"我"的身份在 UI 里不明确，让用户选）
    const actor = await pickActor(t);
    if (!actor) return;
    try {
      const r = await api(`/api/tasks/${t.id}/update`, { method: "POST", body: { actor, text: msg }});
      toast(`💬 已发送 — ${pushLabel(r.push)}`);
      reload();
    } catch (e) { toast(`失败: ${e.message}`, "err"); }
  });
  $("#tdm-accept-btn")?.addEventListener("click", async () => {
    try {
      const r = await api(`/api/tasks/${t.id}/accept`, { method: "POST", body: { actor: t.assignee, text: "开始执行" }});
      toast(`✅ 已接受 — ${pushLabel(r.push)}`);
      reload();
    } catch (e) { toast(`失败: ${e.message}`, "err"); }
  });
  $("#tdm-complete-btn")?.addEventListener("click", async () => {
    const note = prompt("完成说明（可选）：", "");
    try {
      const r = await api(`/api/tasks/${t.id}/complete`, { method: "POST", body: { actor: t.assignee, text: note || "" }});
      toast(`🎉 已完成 — ${pushLabel(r.push)}`);
      reload();
    } catch (e) { toast(`失败: ${e.message}`, "err"); }
  });
  $("#tdm-cancel-btn")?.addEventListener("click", async () => {
    const reason = prompt("取消原因：", "");
    if (reason === null) return;
    const actor = await pickActor(t);
    if (!actor) return;
    try {
      const r = await api(`/api/tasks/${t.id}/cancel`, { method: "POST", body: { actor, text: reason }});
      toast(`⛔ 已取消 — ${pushLabel(r.push)}`);
      reload();
    } catch (e) { toast(`失败: ${e.message}`, "err"); }
  });
  // Cmd+Enter 发送消息
  $("#tdm-msg")?.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter") $("#tdm-send-btn").click();
  });
}

async function pickActor(t) {
  // 简单起见：让用户在 creator / assignee 里选。默认 assignee（负责人最常互动）
  const options = [
    { id: t.assignee, label: `@${t.assignee} (负责人)` },
    { id: t.creator,  label: `@${t.creator} (创建人)` },
  ];
  if (t.creator === t.assignee) return t.creator;
  const ans = prompt(`你是谁在发这条消息？\n1. ${options[0].label}\n2. ${options[1].label}\n\n输入 1 或 2:`, "1");
  if (ans === "1") return options[0].id;
  if (ans === "2") return options[1].id;
  return null;
}

function pushLabel(p) {
  if (!p) return "";
  if (p.mode === "realtime") return "已实时推送到对方终端";
  if (p.mode === "inbox") return "对方离线，已写入收件箱";
  if (p.mode === "noop") return "状态未变";
  return "";
}

// ----- 任务看板的事件绑定 -----
$("#tk-project-select")?.addEventListener("change", (e) => {
  state.tasks.projectId = e.target.value;
  loadTaskBoard();
});
$("#btn-refresh-tasks")?.addEventListener("click", loadTaskBoard);
$("#btn-new-task")?.addEventListener("click", openNewTaskModal);
$("#tkm-save")?.addEventListener("click", saveNewTask);
$("#tkm-assignee")?.addEventListener("change", updateTkmAssigneeName);
$$(".seg-btn").forEach((b) => {
  b.addEventListener("click", () => {
    $$(".seg-btn").forEach((x) => x.classList.toggle("active", x === b));
    state.tasks.view = b.dataset.view;
    if (state.currentTab === "tasks") loadTaskBoard();
  });
});

// 扩展原有的 loadAndRender：顺便刷新任务看板的项目下拉框
const _origRenderAll = renderAll;
// 不改 renderAll（避免破坏），只在 switchTab 到 tasks 时 loadTaskBoard 即可

// ============ Prompt 模板选择器 ============
state.templates = { list: [], target: null, selected: null };

async function openTemplatePicker(targetTextareaId) {
  state.templates.target = targetTextareaId;
  state.templates.selected = null;
  if (!state.templates.list.length) {
    try {
      const r = await api("/api/prompt-templates");
      state.templates.list = r.templates || [];
    } catch (e) {
      toast("加载模板失败: " + e.message, "err");
      return;
    }
  }
  renderTemplateList();
  $("#tp-apply").disabled = true;
  $("#template-modal").classList.remove("hidden");
}

function renderTemplateList() {
  // 按 category 分组
  const groups = {};
  state.templates.list.forEach((t) => {
    (groups[t.category] = groups[t.category] || []).push(t);
  });
  const html = Object.entries(groups).map(([cat, items]) => {
    const cards = items.map((t) => `
      <div class="tp-card" data-tid="${esc(t.id)}">
        <div class="tp-card-head">
          <span class="tp-icon">${t.icon || "📝"}</span>
          <span class="tp-name">${esc(t.name)}</span>
        </div>
        <div class="tp-preview">${esc(t.content.slice(0, 140))}...</div>
      </div>
    `).join("");
    return `<div class="tp-group">
      <div class="tp-group-head">${esc(cat)}</div>
      <div class="tp-group-items">${cards}</div>
    </div>`;
  }).join("");
  $("#tp-list").innerHTML = html;
  $$(".tp-card").forEach((el) => {
    el.addEventListener("click", () => {
      $$(".tp-card").forEach((x) => x.classList.remove("selected"));
      el.classList.add("selected");
      state.templates.selected = el.dataset.tid;
      $("#tp-apply").disabled = false;
    });
  });
}

$("#tp-apply")?.addEventListener("click", () => {
  const tid = state.templates.selected;
  if (!tid) return;
  const tpl = state.templates.list.find((t) => t.id === tid);
  if (!tpl) return;
  const ta = document.getElementById(state.templates.target);
  if (!ta) return;
  // 如果已有内容，询问是否覆盖
  if (ta.value.trim() && !confirm("输入框已有内容，确定覆盖？")) return;
  ta.value = tpl.content;
  $("#template-modal").classList.add("hidden");
  toast(`已应用模板: ${tpl.name}`);
});

$("#mm-use-template")?.addEventListener("click", () => openTemplatePicker("mm-system-prompt"));

// ============ 远程协作面板事件绑定 ============
$("#pm-gen-secret")?.addEventListener("click", generateRelaySecret);
$("#pm-toggle-secret")?.addEventListener("click", () => {
  const inp = $("#pm-team-secret");
  inp.type = inp.type === "password" ? "text" : "password";
});
$("#pm-copy-secret")?.addEventListener("click", async () => {
  const v = $("#pm-team-secret").value;
  if (!v) return;
  try {
    await navigator.clipboard.writeText(v);
    toast("Team Secret 已复制");
  } catch { toast("复制失败 (浏览器权限)", "err"); }
});
$("#pm-new-invite")?.addEventListener("click", generateInvite);

// 邀请详情 modal 的复制按钮
$("#iv-copy")?.addEventListener("click", async () => {
  const v = $("#iv-string").value;
  try { await navigator.clipboard.writeText(v); toast("已复制邀请字符串"); }
  catch { toast("复制失败", "err"); }
});
$("#iv-copy-cmd")?.addEventListener("click", async () => {
  const v = $("#iv-string").value;
  const cmd = `collab-client join "${v}"`;
  try { await navigator.clipboard.writeText(cmd); toast("已复制完整命令"); }
  catch { toast("复制失败", "err"); }
});
$("#pm-use-template")?.addEventListener("click", () => openTemplatePicker("pm-system-prompt"));

// ============ 审计日志 ============
state.audit = { entries: [] };

const ACTION_META = {
  "project.system_prompt": { icon: "📌", label: "项目 system_prompt" },
  "project.leader":        { icon: "👑", label: "Leader 变更" },
  "member.role":           { icon: "📋", label: "成员角色" },
  "member.system_prompt":  { icon: "🎯", label: "成员 system_prompt" },
};

async function loadAudit() {
  const actor = $("#audit-filter-actor").value.trim();
  const target = $("#audit-filter-target").value.trim();
  const params = new URLSearchParams();
  if (actor) params.set("actor", actor);
  if (target) params.set("target", target);
  try {
    const r = await api(`/api/audit?${params.toString()}`);
    state.audit.entries = r.entries || [];
    $("#count-audit").textContent = r.total;
    renderAuditList();
  } catch (e) {
    toast(`加载失败: ${e.message}`, "err");
  }
}

function renderAuditList() {
  const list = state.audit.entries;
  if (!list.length) {
    $("#audit-list").innerHTML = "";
    $("#audit-empty").classList.remove("hidden");
    return;
  }
  $("#audit-empty").classList.add("hidden");
  $("#audit-list").innerHTML = list.map((e, i) => {
    const meta = ACTION_META[e.action] || { icon: "📝", label: e.action };
    const actor = e.actor || "admin";
    const ctx = e.context || {};
    const ctxText = ctx.project_name || ctx.member_name || "";
    const summary = auditShortDiff(e);
    return `<div class="audit-row" data-idx="${i}">
      <div class="audit-icon">${meta.icon}</div>
      <div class="audit-main">
        <div class="audit-line">
          <b>@${esc(actor)}</b> 修改了 <b>${meta.label}</b>
          → <span class="audit-target">${esc(e.target)}</span>
          ${ctxText ? `<span class="audit-ctx">(${esc(ctxText)})</span>` : ""}
        </div>
        ${summary ? `<div class="audit-summary">${summary}</div>` : ""}
      </div>
      <div class="audit-time">${esc((e.at||"").slice(0,16))}</div>
    </div>`;
  }).join("");
  $$(".audit-row").forEach((row) => {
    row.addEventListener("click", () => openAuditDetail(parseInt(row.dataset.idx)));
  });
}

function auditShortDiff(e) {
  const b = e.before;
  const a = e.after;
  if (typeof b === "string" && typeof a === "string") {
    if (b.length < 80 && a.length < 80) {
      // 短值：直接对比
      return `<span class="diff-before">${b ? esc(b) : "(空)"}</span> → <span class="diff-after">${a ? esc(a) : "(空)"}</span>`;
    }
    return `${b ? b.length : 0} → ${a.length} 字符（点击查看完整对比）`;
  }
  return "";
}

function openAuditDetail(idx) {
  const e = state.audit.entries[idx];
  if (!e) return;
  const meta = ACTION_META[e.action] || { icon: "📝", label: e.action };
  $("#ad-title").textContent = `${meta.icon} ${meta.label} — ${e.target}`;
  const before = typeof e.before === "string" ? e.before : JSON.stringify(e.before ?? "", null, 2);
  const after = typeof e.after === "string" ? e.after : JSON.stringify(e.after ?? "", null, 2);
  $("#ad-body").innerHTML = `
    <div class="tdm-meta">
      <span>时间 <b>${esc(e.at)}</b></span>
      <span>Actor <b>@${esc(e.actor || "admin")}</b></span>
      <span>Target <b>${esc(e.target)}</b></span>
    </div>
    <div class="audit-diff-wrap">
      <div class="audit-diff-col">
        <h4 style="margin:0 0 6px;color:var(--text-dim);font-size:12px">变更前</h4>
        <pre class="audit-diff before">${before ? esc(before) : "(空)"}</pre>
      </div>
      <div class="audit-diff-col">
        <h4 style="margin:0 0 6px;color:var(--text-dim);font-size:12px">变更后</h4>
        <pre class="audit-diff after">${after ? esc(after) : "(空)"}</pre>
      </div>
    </div>
  `;
  $("#audit-detail-modal").classList.remove("hidden");
}

$("#btn-audit-refresh")?.addEventListener("click", loadAudit);
$("#audit-filter-actor")?.addEventListener("input", () => { clearTimeout(loadAudit._t); loadAudit._t = setTimeout(loadAudit, 300); });
$("#audit-filter-target")?.addEventListener("input", () => { clearTimeout(loadAudit._t); loadAudit._t = setTimeout(loadAudit, 300); });

// 自动刷新（仅在可见且无弹窗时）
setInterval(() => {
  if (document.visibilityState === "visible" && !document.querySelector(".modal:not(.hidden)")) {
    loadAndRender();
    if (state.currentTab === "tasks") loadTaskBoard();
    if (state.currentTab === "audit") loadAudit();
  }
}, 10000);

loadAndRender();
