/* 前端逻辑。

   界面按「会话」组织，和微信一致：
     左栏 = 会话列表（一个联系人/一个群一条，带未读和待回复角标）
     中栏 = 聊天窗口（对方在左、我在右的气泡，底部输入框）
     右栏 = 选中那条消息的闭环流水线、统计和流转记录

   数据流：REST 拿会话与线程，SSE 收到事件就重画对应面板。 */

const STAGES = [
  { key: 'verify', name: '验签', note: '校验平台签名，拦掉伪造回调' },
  { key: 'parse', name: '格式转换', note: '平台消息体转内部标准格式' },
  { key: 'dedupe', name: '幂等去重', note: '按事件 ID 判断是不是重复投递' },
  { key: 'store', name: '入库', note: '落库，同时记一条流转追踪' },
  { key: 'push', name: '实时推送', note: 'SSE 推到浏览器，不用轮询' },
  { key: 'display', name: '展示', note: '消息出现在统一入口' },
  { key: 'process', name: '处理', note: '用户读完，标记已处理' },
  { key: 'send', name: '发送', note: '调平台 API，把回复真正发出去' },
  { key: 'receipt', name: '回执', note: '平台确认，闭环收口' },
];

const STATUS_ORDER = ['received', 'stored', 'displayed', 'processed', 'replying', 'replied', 'confirmed'];

// 还能继续回复的状态，和后端 core/service.py 里的 REPLYABLE_STATUS 保持一致
const REPLYABLE = ['received', 'stored', 'displayed', 'processed', 'send_failed'];

const CHANNEL_LABEL = {
  session: '原会话', single: '机器人单聊', app: '应用会话',
  webhook: '群机器人', work_notice: '工作通知', mock: '模拟通道',
};

const state = {
  conversations: [],
  activeKey: null,
  thread: null,
  selectedId: null,
  detail: null,
  platformFilter: '',
  statusFilter: '',
  search: '',
  logCount: 0,
  overview: null,
  todos: [],
  todoStats: null,
  todoState: '',
  todoPlatform: '',
};

const $ = (id) => document.getElementById(id);

/* ---------------------------------------------------------------- 网络 */

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    credentials: 'same-origin',
    ...options,
  });

  if (res.status === 401) {
    showLogin();
    throw new Error('未登录');
  }

  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `请求失败 ${res.status}`);
  return data;
}

/* ---------------------------------------------------------------- 登录 */

function showLogin() {
  $('app').classList.add('hidden');
  $('login-layer').classList.remove('hidden');
}

function showApp() {
  $('login-layer').classList.add('hidden');
  $('app').classList.remove('hidden');
}

$('login-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  $('login-error').textContent = '';
  try {
    await api('/api/login', {
      method: 'POST',
      body: JSON.stringify({ username: $('username').value, password: $('password').value }),
    });
    showApp();
    await boot();
  } catch (err) {
    $('login-error').textContent = err.message;
  }
});

/* ---------------------------------------------------------------- 启动 */

async function boot() {
  await loadOverview();
  await loadConversations();
  await loadTodos().catch(() => {});
  if (!state.activeKey && state.conversations.length) {
    await openConversation(state.conversations[0].key);
  }
  connectStream();
}

async function loadOverview() {
  try {
    state.overview = await api('/api/overview');
    renderPlatforms();
    renderStats();
  } catch (e) { /* 未登录时会在 api 里跳登录 */ }
}

/* ---------------------------------------------------------------- 会话 */

const keyOf = (platform, conversationId) => `${platform}:${conversationId}`;

function activeConv() {
  return state.conversations.find((c) => c.key === state.activeKey) || null;
}

async function loadConversations() {
  const params = new URLSearchParams();
  if (state.platformFilter) params.set('platform', state.platformFilter);
  const query = params.toString();
  const data = await api(query ? `/api/conversations?${query}` : '/api/conversations');
  state.conversations = data.items;
  renderConversations();
}

async function loadThread(options = {}) {
  const conv = activeConv();
  if (!conv) {
    state.thread = null;
    renderThread();
    return;
  }

  const params = new URLSearchParams({
    platform: conv.platform,
    conversation_id: conv.conversation_id,
  });
  const data = await api(`/api/conversations/thread?${params}`);
  state.thread = data;

  // 同步一下会话头（成员、总数可能刚变过）
  const fresh = data.conversation;
  if (fresh) {
    const idx = state.conversations.findIndex((c) => c.key === state.activeKey);
    if (idx >= 0) state.conversations[idx] = { ...state.conversations[idx], ...fresh };
  }

  renderChatHead();
  renderThread({ keepScroll: options.keepScroll });

  // 默认选中最后一条还没回的入站消息，没有就选最后一条入站
  if (!state.selectedId || !threadHasMessage(state.selectedId)) {
    const fallback = defaultSelectedId();
    if (fallback) await selectMessage(fallback);
    else { state.detail = null; renderDetail(); renderPipeline(); renderTimeline(); }
  }
  renderComposer();
}

function threadHasMessage(id) {
  if (!state.thread) return false;
  return state.thread.events.some((e) => e.kind === 'in' && e.message.id === id);
}

function defaultSelectedId() {
  if (!state.thread) return null;
  const inbound = state.thread.events.filter((e) => e.kind === 'in');
  const replyable = [...inbound].reverse().find((e) => REPLYABLE.includes(e.message.status));
  const pick = replyable || inbound[inbound.length - 1];
  return pick ? pick.message.id : null;
}

async function openConversation(key, options = {}) {
  if (!key) return;
  const changed = state.activeKey !== key;
  state.activeKey = key;

  const conv = activeConv();
  renderConversations();
  renderChatHead();
  renderComposer();

  if (changed) {
    state.selectedId = null;
    state.detail = null;
    renderDetail();
    renderPipeline();
    renderTimeline();

    // 点开会话就等于点开聊天窗口：未读推进到已展示，红点消失
    if (conv && conv.unread > 0 && !options.skipRead) {
      api('/api/conversations/read', {
        method: 'POST',
        body: JSON.stringify({ platform: conv.platform, conversation_id: conv.conversation_id }),
      }).then(() => loadConversations()).catch(() => {});
    }
  }

  await loadThread();
}

/* ---------------------------------------------------------------- 渲染：会话列表 */

function renderConversations() {
  const box = $('conversation-list');
  const list = filteredConversations();

  const unread = state.conversations.reduce((sum, c) => sum + (c.unread || 0), 0);
  const badge = $('unread-total');
  badge.textContent = unread;
  badge.classList.toggle('hidden', unread === 0);

  if (!list.length) {
    const filtered = state.platformFilter || state.statusFilter || state.search;
    box.innerHTML = filtered
      ? '<div class="empty">当前筛选下没有会话，换个条件试试</div>'
      : '<div class="empty">还没有消息，点右上角「模拟新消息」</div>';
    return;
  }

  box.innerHTML = list.map((c) => {
    const active = c.key === state.activeKey ? 'active' : '';
    const initial = (c.name || '?').slice(0, 1);
    const badges = [];
    if (c.unread) badges.push(`<span class="conv-badge unread">${c.unread > 99 ? '99+' : c.unread}</span>`);
    if (c.pending) badges.push(`<span class="conv-badge pending" title="还在等你回复">待回 ${c.pending}</span>`);

    return `
      <div class="conv-item ${active}" data-key="${escapeHtml(c.key)}">
        <div class="conv-avatar" style="background:${c.platform_color}">
          ${escapeHtml(initial)}
          <span class="conv-dot" style="background:${c.platform_color}" title="${escapeHtml(c.platform_label)}"></span>
        </div>
        <div class="conv-main">
          <div class="conv-line">
            <span class="conv-name">${escapeHtml(c.name)}${c.is_group ? '<span class="conv-group-tag">群</span>' : ''}</span>
            <span class="conv-time">${friendlyTime(c.last_at)}</span>
          </div>
          <div class="conv-line">
            <span class="conv-preview">${c.preview_kind === 'out' ? '<i>我：</i>' : (c.is_group && c.preview_from ? `<i>${escapeHtml(c.preview_from)}：</i>` : '')}${escapeHtml(c.preview)}</span>
            <span class="conv-badges">${badges.join('')}</span>
          </div>
        </div>
      </div>
    `;
  }).join('');

  box.querySelectorAll('.conv-item').forEach((item) => {
    item.addEventListener('click', () => openConversation(item.dataset.key));
  });
}

function filteredConversations() {
  let list = state.conversations;
  if (state.platformFilter) list = list.filter((c) => c.platform === state.platformFilter);
  if (state.statusFilter === 'unread') list = list.filter((c) => c.unread > 0);
  else if (state.statusFilter === 'pending') list = list.filter((c) => c.pending > 0);
  else if (state.statusFilter) list = list.filter((c) => c.pending > 0 || c.unread > 0);
  if (state.search) {
    const q = state.search.toLowerCase();
    list = list.filter((c) => (c.name || '').toLowerCase().includes(q)
      || (c.preview || '').toLowerCase().includes(q));
  }
  return list;
}

/* ---------------------------------------------------------------- 渲染：会话头 */

function renderChatHead() {
  const conv = activeConv();
  const avatar = $('chat-avatar');
  const platformTag = $('chat-platform');

  if (!conv) {
    avatar.textContent = '?';
    avatar.style.background = '#c7cedb';
    $('chat-title').textContent = '选择一个会话';
    $('chat-sub').textContent = '左边是按联系人收拢的会话，点开就能接着聊';
    platformTag.classList.add('hidden');
    $('chat-status').textContent = '';
    return;
  }

  avatar.textContent = (conv.name || '?').slice(0, 1);
  avatar.style.background = conv.platform_color;
  $('chat-title').textContent = conv.name;
  const kind = conv.is_group
    ? (conv.member_count > 1 ? `群聊 · ${conv.member_count} 人` : '群聊')
    : '单聊';
  $('chat-sub').textContent = `${conv.platform_label} · ${kind} · 共 ${conv.total} 条消息`;
  platformTag.textContent = conv.platform_label;
  platformTag.style.background = conv.platform_color;
  platformTag.classList.remove('hidden');
}

/* ---------------------------------------------------------------- 渲染：聊天线程 */

function renderThread(options = {}) {
  const box = $('thread');
  const conv = activeConv();

  if (!conv || !state.thread || !state.thread.events.length) {
    box.innerHTML = '<div class="empty tall">选一个会话，这里会按时间显示和他的全部往来</div>';
    return;
  }

  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  let lastDay = '';
  const parts = [];

  state.thread.events.forEach((evt) => {
    const day = (evt.at || '').slice(0, 10);
    if (day && day !== lastDay) {
      parts.push(`<div class="thread-day"><span>${dayLabel(day)}</span></div>`);
      lastDay = day;
    }

    if (evt.kind === 'in') {
      const m = evt.message;
      const active = m.id === state.selectedId ? 'active' : '';
      const body = m.msg_type === 'text'
        ? escapeHtml(m.content.text || '')
        : `<span class="bubble-file">[文件] ${escapeHtml(m.content.file_name || '未命名文件')}</span>`;
      parts.push(`
        <div class="bubble-row in" data-id="${m.id}">
          <div class="bubble-avatar" style="background:${m.platform_color}">${escapeHtml(m.sender.name.slice(0, 1))}</div>
          <div class="bubble-col">
            ${conv.is_group ? `<div class="bubble-name">${escapeHtml(m.sender.name)}</div>` : ''}
            <div class="bubble in ${active}">${body}</div>
            <div class="bubble-meta">
              <span class="status-tag s-${m.status}">${m.status_label}</span>
              ${evt.reply_count ? `<span class="bubble-replied">已回复 ${evt.reply_count}</span>` : ''}
              <span class="bubble-time">${shortTime(m.created_at)}</span>
            </div>
          </div>
        </div>
      `);
    } else {
      const r = evt.reply;
      parts.push(`
        <div class="bubble-row out" ${r.message_id ? `data-id="${r.message_id}"` : ''}>
          <div class="bubble-col">
            <div class="bubble out">${escapeHtml(r.text)}</div>
            <div class="bubble-meta right">
              <span class="bubble-time">${shortTime(r.created_at)}${r.channel ? ' · ' + (CHANNEL_LABEL[r.channel] || r.channel) : ''}</span>
            </div>
          </div>
          <div class="bubble-avatar me">我</div>
        </div>
      `);
    }
  });

  box.innerHTML = parts.join('');
  box.querySelectorAll('.bubble-row').forEach((row) => {
    if (!row.dataset.id) return;
    row.addEventListener('click', () => selectMessage(row.dataset.id));
  });

  if (!options.keepScroll || atBottom) box.scrollTop = box.scrollHeight;
}

/* ---------------------------------------------------------------- 选中与详情 */

async function selectMessage(id) {
  if (!id) return;
  state.selectedId = id;
  renderThread({ keepScroll: true });
  renderComposer();

  try {
    const data = await api(`/api/messages/${id}`);
    state.detail = data;
    renderDetail();
    renderPipeline();
    renderTimeline();
  } catch (err) {
    console.warn(err);
  }
}

async function refreshDetail() {
  if (!state.selectedId) return;
  const data = await api(`/api/messages/${state.selectedId}`);
  state.detail = data;
  renderDetail();
  renderPipeline();
  renderTimeline();
}

function renderDetail() {
  const box = $('detail-body');
  const statusBox = $('detail-status');

  if (!state.detail) {
    box.innerHTML = '<div class="empty">在中间点一条消息，这里显示它的来源和处理状态</div>';
    statusBox.textContent = '';
    return;
  }

  const m = state.detail.message;
  statusBox.innerHTML = `<span class="status-tag s-${m.status}">${state.detail.status_label}</span>`;

  box.innerHTML = `
    <div class="detail-facts">
      <div class="fact"><div class="fact-key">发信人</div><div class="fact-val">${escapeHtml(m.sender.name)}</div></div>
      <div class="fact"><div class="fact-key">来源平台</div><div class="fact-val">${escapeHtml(m.platform_label || m.platform)}</div></div>
      <div class="fact"><div class="fact-key">消息类型</div><div class="fact-val">${m.msg_type === 'file' ? '文件' : m.msg_type === 'todo' ? '待办' : '文本'}</div></div>
      <div class="fact"><div class="fact-key">当前状态</div><div class="fact-val">${state.detail.status_label}</div></div>
      <div class="fact wide"><div class="fact-key">会话</div><div class="fact-val">${escapeHtml(m.conversation.name || '')} · ${escapeHtml(m.conversation.id)}</div></div>
      <div class="fact wide"><div class="fact-key">到达时间</div><div class="fact-val">${escapeHtml(m.created_at)}</div></div>
    </div>
    <div class="detail-hint">${replyHint(m)}</div>
  `;
}

function replyHint(m) {
  if (REPLYABLE.includes(m.status)) return '这条消息还能回：在下面输入框写内容，发送会走完整闭环并原路回到发信人。';
  if (m.status === 'replied' || m.status === 'confirmed') return '这条已经回过了。想接着说可以直接在下面发，会作为一条新消息发回同一个会话。';
  if (m.status === 'send_failed' || m.status === 'dead') return '这条发送失败转人工了，可以在原平台补发，或点「模拟新消息」再造一条。';
  return '当前状态不支持回复。';
}

/* ---------------------------------------------------------------- 输入框 */

function renderComposer() {
  const conv = activeConv();
  const input = $('reply-input');
  const btn = $('btn-reply');
  const target = $('composer-target');
  const processBtn = $('btn-process');
  const confirmBtn = $('btn-confirm');

  if (!conv) {
    target.textContent = '未选择会话';
    input.disabled = true;
    btn.disabled = true;
    processBtn.disabled = true;
    confirmBtn.disabled = true;
    return;
  }

  const m = state.detail ? state.detail.message : null;
  const replyable = m && REPLYABLE.includes(m.status);

  if (replyable) {
    target.textContent = `回复 ${m.sender.name} · ${shortTime(m.created_at)} 那条（闭环：已展示 → 已处理 → 已发送）`;
  } else if (m) {
    target.textContent = `继续给 ${conv.name} 发消息（新出站消息，不再挂在那条已处理的消息上）`;
  } else {
    target.textContent = `给 ${conv.name} 发消息`;
  }

  input.disabled = false;
  btn.disabled = false;
  processBtn.disabled = !(m && REPLYABLE.includes(m.status));
  confirmBtn.disabled = !(m && m.status === 'replied');
}

async function doSend() {
  const conv = activeConv();
  if (!conv) return;
  const text = $('reply-input').value.trim();
  if (!text) { $('reply-input').focus(); return; }

  const m = state.detail ? state.detail.message : null;
  const payload = {
    platform: conv.platform,
    conversation_id: conv.conversation_id,
    text,
    simulate_failure: $('simulate-failure').checked,
    simulate_dead: $('simulate-dead').checked,
  };
  // 选中的这条还能回就挂上去走状态机；不能回就不带 message_id，后端按「继续对话」处理
  if (m && REPLYABLE.includes(m.status)) payload.message_id = m.id;

  $('btn-reply').disabled = true;
  try {
    const res = await api('/api/conversations/reply', {
      method: 'POST',
      body: JSON.stringify(payload),
    });

    $('reply-input').value = '';
    $('simulate-failure').checked = false;
    $('simulate-dead').checked = false;

    await loadConversations();
    await loadThread({ keepScroll: false });
    await loadOverview();

    if (res.mode === 'followup') pushLog('send', `继续对话已发出（${CHANNEL_LABEL[res.channel] || res.channel || '默认通道'}）`, 'ok');
    if (!res.ok) alert(`发送失败：${res.error || '未知原因'}`);
  } catch (err) {
    alert(err.message);
    await loadThread({ keepScroll: true }).catch(() => {});
  } finally {
    renderComposer();
  }
}

/* ---------------------------------------------------------------- 流水线 */

function stageStates(m) {
  const status = m.status;
  const idx = STATUS_ORDER.indexOf(status);
  const states = {};

  states.verify = status === 'parse_failed' ? 'fail' : 'ok';
  states.parse = status === 'parse_failed' ? 'fail' : 'ok';
  states.dedupe = 'ok';
  states.store = 'ok';
  states.push = 'ok';
  states.display = idx >= 2 ? 'ok' : (m.id === state.selectedId ? 'active' : 'pending');
  states.process = idx >= 3 ? 'ok' : 'pending';
  states.send = (status === 'replying') ? 'active'
    : (['replied', 'confirmed'].includes(status)) ? 'ok'
    : (['send_failed', 'dead'].includes(status)) ? 'fail' : 'pending';
  states.receipt = status === 'confirmed' ? 'ok' : 'pending';

  return states;
}

function renderPipeline() {
  const box = $('pipeline');

  if (!state.detail) {
    box.innerHTML = '<div class="empty">选一条消息，这里会显示它走到哪一步</div>';
    return;
  }

  const m = state.detail.message;
  const states = stageStates(m);

  box.innerHTML = STAGES.map((s, i) => {
    const st = states[s.key] || 'pending';
    const lineOk = st === 'ok' ? 'ok' : '';
    const dim = st === 'pending' ? 'dim' : '';
    const last = i === STAGES.length - 1;
    return `
      <div class="stage">
        <div class="stage-rail">
          <div class="stage-dot ${st}"></div>
          ${last ? '' : `<div class="stage-line ${lineOk}"></div>`}
        </div>
        <div class="stage-body">
          <div class="stage-name ${dim}">${s.name}</div>
          <div class="stage-note">${s.note}</div>
        </div>
      </div>
    `;
  }).join('');
}

function renderTimeline() {
  const box = $('timeline');
  if (!state.detail || !state.detail.traces.length) {
    box.innerHTML = '<div class="empty small">暂无记录</div>';
    return;
  }

  const labelMap = {
    received: '已接收', parse_failed: '解析失败', stored: '已入库', displayed: '已展示',
    processed: '已处理', replying: '回复中', replied: '已发送', send_failed: '发送失败',
    confirmed: '已确认', ignored: '已忽略', dead: '已归档', duplicate: '重复丢弃',
    send_retry: '重试中', todo_done: '待办完成',
  };

  box.innerHTML = state.detail.traces.map((t) => {
    const kind = ['finished'].includes(t.status) ? 'ok'
      : ['parse_failed', 'send_failed', 'dead', 'duplicate', 'send_retry'].includes(t.status) ? 'fail' : '';
    return `
      <div class="tl-item">
        <div class="tl-dot ${kind}"></div>
        <div>
          <div class="tl-text">${labelMap[t.status] || t.status}${t.note ? ' · ' + escapeHtml(t.note) : ''}</div>
          <div class="tl-time">${t.at}</div>
        </div>
      </div>
    `;
  }).join('');
}

/* ---------------------------------------------------------------- 统计 */

function renderPlatforms() {
  const box = $('platform-chips');
  if (!state.overview) return;

  box.innerHTML = state.overview.platforms.map((p) => `
    <div class="platform-chip">
      <span class="platform-dot" style="background:${p.color}"></span>
      ${p.label}
    </div>
  `).join('');

  $('mode-badge').textContent = state.overview.mode === 'real' ? '真实模式' : '模拟模式';
}

function renderStats() {
  if (!state.overview) return;
  const s = state.overview.stats;
  const todoStats = state.overview.todos || { open: 0 };
  const cards = [
    { num: s.total, label: '累计消息' },
    // 平台卡片跟着适配器注册表走：哪天再加一个平台，这里不用改
    ...(state.overview.platforms || []).map((p) => ({
      num: (s.by_platform[p.name] || 0),
      label: `来自${p.label}`,
    })),
    { num: (s.by_status.replied || 0) + (s.by_status.confirmed || 0), label: '已回复' },
    { num: todoStats.open, label: '未完成待办' },
  ];

  $('stats').innerHTML = cards.map((c) => `
    <div class="stat">
      <div class="stat-num">${c.num}</div>
      <div class="stat-label">${c.label}</div>
    </div>
  `).join('');
}

/* ---------------------------------------------------------------- SSE */

let stream = null;

function connectStream() {
  if (stream) stream.close();
  stream = new EventSource('/api/stream');

  stream.onmessage = (e) => {
    const evt = JSON.parse(e.data);
    handleEvent(evt);
  };

  stream.onerror = () => {
    // 浏览器会自动重连，这里不动，避免重复建连
  };
}

async function handleEvent(evt) {
  if (evt.type === 'pipeline' && evt.status !== 'start') {
    // 只记有结果的那一步，开始信号不入日志，否则每条消息会多出四五行
    pushLog(evt.stage, evt.detail || '', evt.status);
  }

  if (evt.type === 'message') {
    const key = keyOf(evt.payload.platform, evt.payload.conversation.id);
    await loadConversations();
    await loadOverview();

    if (!state.activeKey) {
      await openConversation(key);
    } else if (key === state.activeKey) {
      // 正在看这个人的聊天窗口：新消息直接落到气泡里
      await loadThread({ keepScroll: true });
    }
    return;
  }

  if (evt.type === 'sent' || evt.type === 'reply' || evt.type === 'confirmed') {
    await loadConversations();
    await loadOverview();
    if (state.activeKey) await loadThread({ keepScroll: true });
    if (evt.message_id && evt.message_id === state.selectedId) await refreshDetail();
    return;
  }

  if (evt.type === 'read') {
    await loadConversations();
    return;
  }

  if (evt.type === 'todo') {
    await loadOverview();
    if ($('todo-drawer').classList.contains('hidden')) {
      // 抽屉没开的时候也要更新徽标，不然用户不知道有新待办
      await loadTodos().catch(() => {});
    } else {
      await loadTodos();
    }
  }
}

/* ---------------------------------------------------------------- 待办 */

async function loadTodos() {
  const params = new URLSearchParams();
  if (state.todoState) params.set('state', state.todoState);
  if (state.todoPlatform) params.set('platform', state.todoPlatform);

  const data = await api(`/api/todos?${params.toString()}`);
  state.todos = data.items;
  state.todoStats = data.stats;
  renderTodos();
  renderTodoBadge();
}

function renderTodoBadge() {
  const stats = state.todoStats;
  const open = stats ? stats.open : state.todos.filter((t) => t.state === 'open').length;
  const badge = $('todo-badge');
  badge.textContent = open;
  badge.classList.toggle('zero', open === 0);

  if (stats) {
    $('todo-summary').textContent = `未完成 ${stats.open} 条 · 已完成 ${stats.done} 条`;
  }
}

function renderTodos() {
  const box = $('todo-list');

  if (!state.todos.length) {
    box.innerHTML = '<div class="empty">当前筛选下没有待办</div>';
    return;
  }

  box.innerHTML = state.todos.map((t) => {
    const due = t.due_at
      ? `<span class="todo-due ${t.overdue ? 'overdue' : ''}">截止 ${escapeHtml(t.due_at)}${t.overdue ? '（已逾期）' : ''}</span>`
      : '<span class="todo-due">无截止时间</span>';
    const owner = t.owner ? `<span>负责人 ${escapeHtml(t.owner)}</span>` : '';

    return `
      <div class="todo-item ${t.state === 'done' ? 'done' : ''}">
        <div class="todo-top">
          <span class="todo-dot" style="background:${t.platform_color}"></span>
          <span class="todo-title">${escapeHtml(t.title)}</span>
          <span class="platform-tag" style="background:${t.platform_color}">${escapeHtml(t.platform_label)}</span>
        </div>
        <div class="todo-meta">${due}${owner}</div>
        <div class="todo-actions">
          ${t.state === 'done'
            ? '<span class="hint">已完成</span>'
            : `<button class="btn-mini solid" data-done="${t.id}">标记完成</button>`}
        </div>
      </div>
    `;
  }).join('');

  box.querySelectorAll('[data-done]').forEach((btn) => {
    btn.addEventListener('click', () => completeTodo(btn.dataset.done));
  });
}

async function completeTodo(id) {
  try {
    await api(`/api/todos/${id}/done`, { method: 'POST' });
    await loadTodos();
  } catch (err) {
    alert(err.message);
  }
}

function openTodoDrawer() {
  $('todo-drawer').classList.remove('hidden');
  $('todo-overlay').classList.remove('hidden');
  loadTodos().catch((e) => console.warn(e));
}

function closeTodoDrawer() {
  $('todo-drawer').classList.add('hidden');
  $('todo-overlay').classList.add('hidden');
}

/* ---------------------------------------------------------------- 日志 */

const STAGE_NAME = {
  verify: '验签', parse: '转换', dedupe: '去重', store: '入库',
  push: '推送', display: '展示', process: '处理', send: '发送', receipt: '回执',
};

function pushLog(stage, detail, status) {
  const box = $('log-list');
  const placeholder = box.querySelector('.log-empty');
  if (placeholder) placeholder.remove();

  const row = document.createElement('div');
  row.className = `log-row ${status === 'fail' ? 'fail' : status === 'ok' ? 'ok' : ''}`;

  const time = new Date().toTimeString().slice(0, 8);
  row.innerHTML = `
    <span class="log-time">${time}</span>
    <span class="log-stage">${STAGE_NAME[stage] || stage}</span>
    <span class="log-detail">${escapeHtml(detail || '')}</span>
  `;

  box.appendChild(row);
  while (box.children.length > 60) box.removeChild(box.firstChild);
  box.scrollTop = box.scrollHeight;

  state.logCount += 1;
  $('log-count').textContent = `${state.logCount} 条`;
}

/* ---------------------------------------------------------------- 工具 */

function escapeHtml(str) {
  return String(str).replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

function pad(n) { return String(n).padStart(2, '0'); }

function shortTime(ts) {
  return ts ? ts.slice(11, 16) : '';
}

function friendlyTime(ts) {
  if (!ts) return '';
  const day = ts.slice(0, 10);
  const now = new Date();
  const today = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
  return day === today ? shortTime(ts) : day.slice(5).replace('-', '/');
}

function dayLabel(day) {
  const now = new Date();
  const today = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
  const yest = new Date(now.getTime() - 86400000);
  const yesterday = `${yest.getFullYear()}-${pad(yest.getMonth() + 1)}-${pad(yest.getDate())}`;
  if (day === today) return '今天';
  if (day === yesterday) return '昨天';
  return day.replace(/-/g, '/');
}

/* ---------------------------------------------------------------- 事件绑定 */

$('filters').addEventListener('click', (e) => {
  const btn = e.target.closest('.chip');
  if (!btn) return;
  $('filters').querySelectorAll('.chip').forEach((c) => c.classList.remove('active'));
  btn.classList.add('active');
  state.platformFilter = btn.dataset.platform;
  if (state.activeKey && state.platformFilter
      && !state.activeKey.startsWith(`${state.platformFilter}:`)) {
    state.activeKey = null;
    state.thread = null;
    renderThread();
    renderChatHead();
  }
  loadConversations()
    .then(() => {
      if (!state.activeKey && state.conversations.length) openConversation(state.conversations[0].key);
    })
    .catch((err) => alert(err.message));
});

$('status-filter').addEventListener('change', (e) => {
  state.statusFilter = e.target.value;
  renderConversations();
});

$('conv-search').addEventListener('input', (e) => {
  state.search = e.target.value.trim();
  renderConversations();
});

$('btn-push').addEventListener('click', async () => {
  try {
    const plats = (state.overview && state.overview.platforms) || [];
    const plat = plats.length ? plats[Math.floor(Math.random() * plats.length)].name : 'feishu';
    await api('/api/mock/push', { method: 'POST', body: JSON.stringify({ platform: plat }) });
  } catch (err) { alert(err.message); }
});

$('btn-seed').addEventListener('click', async () => {
  try {
    await api('/api/mock/seed', { method: 'POST', body: JSON.stringify({ count: 12 }) });
    await loadConversations();
    await loadOverview();
  } catch (err) { alert(err.message); }
});

$('btn-duplicate').addEventListener('click', async () => {
  try {
    const conv = activeConv();
    await api('/api/mock/duplicate', {
      method: 'POST',
      body: JSON.stringify({ platform: (conv && conv.platform) || state.platformFilter || 'feishu' }),
    });
  } catch (err) { alert(err.message); }
});

$('btn-reset').addEventListener('click', async () => {
  if (!confirm('清空所有数据？会先自动备份一份数据库。')) return;
  await api('/api/reset', { method: 'POST' });
  state.activeKey = null;
  state.thread = null;
  state.selectedId = null;
  state.detail = null;
  state.logCount = 0;
  state.todos = [];
  state.todoStats = { open: 0, done: 0 };
  $('log-list').innerHTML = '';
  $('log-count').textContent = '0 条';
  $('pipeline').innerHTML = '<div class="empty">选一条消息，这里会显示它走到哪一步</div>';
  $('timeline').innerHTML = '<div class="empty small">暂无记录</div>';
  $('detail-body').innerHTML = '<div class="empty">在中间点一条消息，这里显示它的来源和处理状态</div>';
  $('detail-status').textContent = '';
  closeTodoDrawer();
  await loadConversations();
  await loadOverview();
  await loadTodos();
});

$('btn-process').addEventListener('click', async () => {
  if (!state.selectedId) return;
  try {
    await api(`/api/messages/${state.selectedId}/process`, { method: 'POST' });
    await refreshDetail();
    await loadConversations();
    await loadThread({ keepScroll: true });
    await loadOverview();
  } catch (err) { alert(err.message); }
});

$('btn-confirm').addEventListener('click', async () => {
  if (!state.selectedId) return;
  try {
    await api(`/api/messages/${state.selectedId}/confirm`, { method: 'POST' });
    await refreshDetail();
    await loadConversations();
    await loadThread({ keepScroll: true });
    await loadOverview();
  } catch (err) { alert(err.message); }
});

$('btn-reply').addEventListener('click', doSend);

$('reply-input').addEventListener('keydown', (e) => {
  // Enter 发送、Shift+Enter 换行，和微信电脑版一致
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    if (!$('btn-reply').disabled) doSend();
  }
});

$('btn-todos').addEventListener('click', openTodoDrawer);
$('btn-todo-close').addEventListener('click', closeTodoDrawer);
$('todo-overlay').addEventListener('click', closeTodoDrawer);
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') { closeTodoDrawer(); closeSim(); closeDirect(); }
});

$('todo-state-filters').addEventListener('click', (e) => {
  const btn = e.target.closest('.chip');
  if (!btn) return;
  $('todo-state-filters').querySelectorAll('.chip').forEach((c) => c.classList.remove('active'));
  btn.classList.add('active');
  state.todoState = btn.dataset.state;
  loadTodos().catch((err) => alert(err.message));
});

$('todo-platform-filters').addEventListener('click', (e) => {
  const btn = e.target.closest('.chip');
  if (!btn) return;
  $('todo-platform-filters').querySelectorAll('.chip').forEach((c) => c.classList.remove('active'));
  btn.classList.add('active');
  state.todoPlatform = btn.dataset.platform;
  loadTodos().catch((err) => alert(err.message));
});

$('btn-todo-mock').addEventListener('click', async () => {
  try {
    const plats = (state.overview && state.overview.platforms) || [];
    const plat = plats.length ? plats[Math.floor(Math.random() * plats.length)].name : 'feishu';
    await api('/api/mock/todo', { method: 'POST', body: JSON.stringify({ platform: plat }) });
    await loadTodos();
  } catch (err) { alert(err.message); }
});

/* ---------------------------------------------------------------- 模拟同事来信
   真实环境里一个收件人会收到很多人的消息，但手边只有一两个真号。
   这个弹窗按「指定的人」投一条消息进来，左侧会话列表就一条条长出来。 */

const SIM_PEOPLE = ['张颖', '李工', '王磊', '陈晨', '刘洋', '赵敏', '孙悦', '郑凯'];

function openSim() {
  const box = $('sim-presets');
  if (!box.dataset.ready) {
    box.innerHTML = SIM_PEOPLE
      .map((n) => `<button type="button" data-name="${escapeHtml(n)}">${escapeHtml(n)}</button>`)
      .join('');
    box.dataset.ready = '1';
  }
  $('sim-overlay').classList.remove('hidden');
  $('sim-modal').classList.remove('hidden');
  $('sim-sender').focus();
}

function closeSim() {
  $('sim-overlay').classList.add('hidden');
  $('sim-modal').classList.add('hidden');
}

async function sendSimulated() {
  const sender = $('sim-sender').value.trim();
  const text = $('sim-text').value.trim();
  const platform = $('sim-platform').value;
  const hint = $('sim-hint');

  if (!sender) { hint.textContent = '先填一个发信人，不然不知道是谁发来的'; $('sim-sender').focus(); return; }
  if (!text) { hint.textContent = '写一句他说的话再发'; $('sim-text').focus(); return; }

  const btn = $('btn-sim-send');
  btn.disabled = true;
  hint.textContent = '正在投递…';
  try {
    const res = await api('/api/mock/push', {
      method: 'POST',
      body: JSON.stringify({ platform, sender, text }),
    });
    $('sim-text').value = '';
    hint.textContent = '';
    closeSim();

    await loadConversations();
    await loadOverview();
    // 直接跳到他这个会话，能立刻看到气泡和右侧闭环
    if (res.conversation) await openConversation(keyOf(platform, res.conversation.id));
  } catch (err) {
    hint.textContent = err.message;
  } finally {
    btn.disabled = false;
  }
}

$('btn-sim').addEventListener('click', openSim);
$('btn-sim-close').addEventListener('click', closeSim);
$('sim-overlay').addEventListener('click', closeSim);
$('btn-sim-send').addEventListener('click', sendSimulated);

$('sim-presets').addEventListener('click', (e) => {
  const btn = e.target.closest('button');
  if (!btn) return;
  $('sim-sender').value = btn.dataset.name;
  $('sim-text').focus();
});

$('sim-sender').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') { e.preventDefault(); $('sim-text').focus(); }
});

/* ---------------------------------------------------------------- 主动发起私聊
   不依赖对方发来过消息，直接按平台标识给某位通讯录成员发一条。 */

function openDirect() {
  $('direct-overlay').classList.remove('hidden');
  $('direct-modal').classList.remove('hidden');
  $('direct-receiver-id').focus();
}

function closeDirect() {
  $('direct-overlay').classList.add('hidden');
  $('direct-modal').classList.add('hidden');
}

async function sendDirect() {
  const platform = $('direct-platform').value;
  const receiverId = $('direct-receiver-id').value.trim();
  const receiverName = $('direct-receiver-name').value.trim();
  const text = $('direct-text').value.trim();
  const hint = $('direct-hint');

  if (!receiverId) { hint.textContent = '先填收件人标识（open_id / staffId / userid）'; $('direct-receiver-id').focus(); return; }
  if (!text) { hint.textContent = '写一句要说的话再发'; $('direct-text').focus(); return; }

  const btn = $('btn-direct-send');
  btn.disabled = true;
  hint.textContent = '正在发送…';
  try {
    const res = await api('/api/conversations/direct', {
      method: 'POST',
      body: JSON.stringify({ platform, receiver_id: receiverId, receiver_name: receiverName, text }),
    });
    $('direct-text').value = '';
    hint.textContent = '';
    closeDirect();

    await loadConversations();
    await loadOverview();
    if (res.conversation) await openConversation(keyOf(platform, res.conversation.id));
    if (!res.ok) alert(`发送失败：${res.error || '未知原因'}`);
  } catch (err) {
    hint.textContent = err.message;
  } finally {
    btn.disabled = false;
  }
}

$('btn-direct').addEventListener('click', openDirect);
$('btn-direct-close').addEventListener('click', closeDirect);
$('direct-overlay').addEventListener('click', closeDirect);
$('btn-direct-send').addEventListener('click', sendDirect);

/* 启动：
   如果服务端已经把首屏数据渲染进来，直接用它画，不再等接口；
   否则走一次接口探测，判断当前是不是已登录。 */
(async () => {
  const seed = window.__BOOT__;

  if (seed && seed.conversations) {
    showApp();
    state.conversations = seed.conversations;
    state.overview = seed.overview;
    state.todos = seed.todos || [];
    state.todoStats = seed.overview ? seed.overview.todos : null;

    renderPlatforms();
    renderStats();
    renderTodoBadge();
    renderConversations();

    if (seed.thread && seed.thread.conversation) {
      state.activeKey = seed.thread.conversation.key;
      state.thread = seed.thread;
      renderConversations();
      renderChatHead();
      renderThread();

      const first = defaultSelectedId();
      if (first) {
        state.selectedId = first;
        renderThread({ keepScroll: true });
        renderComposer();
        try {
          state.detail = await api(`/api/messages/${first}`);
          renderDetail();
          renderPipeline();
          renderTimeline();
        } catch (e) { /* 详情拉不到不影响聊天 */ }
      }
    } else {
      renderThread();
    }

    renderComposer();
    connectStream();
    loadOverview().catch(() => {});
    return;
  }

  try {
    await api('/api/overview');
    showApp();
    await boot();
  } catch (e) {
    showLogin();
  }
})();