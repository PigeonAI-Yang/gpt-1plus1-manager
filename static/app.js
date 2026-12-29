(function () {
  'use strict';

  var $ = function (id) { return document.getElementById(id); };
  var state = { data: null, editSlotId: null, launchInFlight: {} };

  var STATUS_LABELS = {
    empty: '空槽位',
    nurturing: '养号中',
    standby: '备用就绪',
    active_pro: '当前 Pro 主力',
    retired: '已退役'
  };

  // ---------- 基础工具 ----------
  function esc(v) {
    return String(v === null || v === undefined ? '' : v).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function fmtDateTime(v) {
    if (!v) return '从未';
    return String(v).replace('T', ' ');
  }
  function fmtSize(n) {
    if (n === null || n === undefined) return '';
    if (n < 1024) return n + ' B';
    if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
    return (n / 1048576).toFixed(2) + ' MB';
  }
  function bumpJsErrors() {
    var cur = Number(document.documentElement.getAttribute('data-js-errors') || '0');
    document.documentElement.setAttribute('data-js-errors', String(cur + 1));
  }

  // ---------- 日志 ----------
  function log(msg, level) {
    level = level || 'info';
    var box = $('log');
    if (!box) return;
    var line = document.createElement('div');
    line.className = 'log-line lvl-' + level;
    var ts = document.createElement('span');
    ts.className = 'ts';
    ts.textContent = new Date().toTimeString().slice(0, 8);
    var body = document.createElement('span');
    body.textContent = String(msg);
    line.appendChild(ts);
    line.appendChild(body);
    box.appendChild(line);
    while (box.childElementCount > 300) box.removeChild(box.firstElementChild);
    box.scrollTop = box.scrollHeight;
  }
  function logSteps(steps) {
    (steps || []).forEach(function (s) {
      log('  · ' + s.step + '：' + (s.ok ? '成功' : '失败') + ' — ' + s.detail, s.ok ? 'ok' : 'err');
    });
  }

  // ---------- 全局错误采集（便于无头验证） ----------
  window.addEventListener('error', function (ev) {
    bumpJsErrors();
    try { log('JS 错误：' + (ev && (ev.message || ev.error) || 'unknown'), 'err'); } catch { /* ignore */ }
  });
  window.addEventListener('unhandledrejection', function (ev) {
    bumpJsErrors();
    var r = ev && ev.reason;
    try { log('Promise 异常：' + (r && r.message ? r.message : r), 'err'); } catch { /* ignore */ }
  });

  // ---------- API ----------
  function api(method, url, body) {
    var opts = { method: method, headers: { 'X-GPT-Manager-Request': '1' }, cache: 'no-store' };
    if (body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    return fetch(url, opts).then(function (res) {
      return res.text().then(function (txt) {
        var data = null;
        try { data = txt ? JSON.parse(txt) : null; } catch { data = { raw: txt }; }
        if (!res.ok) {
          var msg = 'HTTP ' + res.status;
          if (data) {
            if (typeof data.error === 'string') msg = data.error;
            else if (typeof data.detail === 'string') msg = data.detail;
            else if (Array.isArray(data.detail)) msg = data.detail.map(function (d) { return d.msg || JSON.stringify(d); }).join('; ');
          }
          var err = new Error(msg);
          err.status = res.status;
          err.data = data;
          throw err;
        }
        return data;
      });
    }, function (netErr) {
      throw new Error('无法连接本地服务 127.0.0.1:18990（' + (netErr && netErr.message ? netErr.message : netErr) + '）');
    });
  }

  // ---------- 弹窗 ----------
  function openModal(id) {
    var all = document.querySelectorAll('.modal');
    for (var i = 0; i < all.length; i++) all[i].classList.remove('open');
    $(id).classList.add('open');
    document.body.classList.add('modal-open');
  }
  function closeModal(id) {
    $(id).classList.remove('open');
    if (!document.querySelector('.modal.open')) document.body.classList.remove('modal-open');
  }

  // ---------- 渲染 ----------
  function setChip(el, cls) {
    el.classList.remove('ok', 'bad', 'warn');
    if (cls) el.classList.add(cls);
  }

  function render(data) {
    // 顶部状态栏
    $('proxyAddr').textContent = data.proxy_addr || (data.proxy_host + ':' + data.proxy_port);
    $('proxyDot').className = 'dot ' + (data.proxy_alive ? 'ok' : 'bad');
    $('proxyText').textContent = data.proxy_alive ? '在线' : '离线';
    setChip($('chipProxy'), data.proxy_alive ? 'ok' : 'bad');
    $('chipProxy').title = data.proxy_alive
      ? 'TCP 探测 ' + (data.proxy_addr || '') + ' 可连接'
      : 'TCP 探测失败：代理未运行，隔离启动会被阻止（防直连泄露 IP）';

    var residueItems = data.codex_residue_items || [];
    $('residueCount').textContent = data.codex_residue_count + ' 项';
    setChip($('chipResidue'), data.codex_residue_count > 0 ? 'warn' : 'ok');
    $('chipResidue').title = residueItems.length
      ? '当前存在的白名单残留：\n' + residueItems.map(function (i) { return i.path; }).join('\n')
      : '白名单路径均不存在（无残留）';

    if (data.chrome_path) {
      $('browserText').textContent = data.chrome_source === 'edge' ? 'Edge 已就绪' : 'Chrome 已就绪';
      $('chipBrowser').title = data.chrome_path;
      setChip($('chipBrowser'), 'ok');
    } else {
      $('browserText').textContent = '未找到';
      $('chipBrowser').title = '未检测到 Chrome / Edge';
      setChip($('chipBrowser'), 'bad');
    }
    $('lastUpdated').textContent = '更新于 ' + new Date().toLocaleTimeString('zh-CN', { hour12: false });

    renderSlot(data.slots.slot_a, 'a', data);
    renderSlot(data.slots.slot_b, 'b', data);
  }

  function renderBanner(el, kind, ico, title, sub) {
    el.className = 'banner ' + kind;
    el.innerHTML = '<span class="b-ico">' + ico + '</span><div class="b-text"><b>' + esc(title) + '</b><span>' + esc(sub) + '</span></div>';
  }

  function renderSlot(s, p) {
    var isA = p === 'a';
    $(p + 'Label').textContent = s.label || (isA ? '当前 Pro 主力号' : '下月接班备用号');
    var pill = $(p + 'Status');
    pill.textContent = STATUS_LABELS[s.status] || s.status || '未知状态';
    pill.className = 'pill st-' + (s.status || 'empty');

    $(p + 'Dir').textContent = s.profile_dir || '（未配置）';
    var dirTag = $(p + 'DirState');
    dirTag.textContent = s.profile_exists ? '目录存在' : '目录不存在';
    dirTag.className = 'tag ' + (s.profile_exists ? 'ok' : 'bad');

    $(p + 'LastOpened').textContent = fmtDateTime(s.last_opened_at);
    $(p + 'OpenCount').textContent = (s.open_count || 0) + ' 次';
    $(p + 'Notes').textContent = s.notes ? s.notes : '—';

    var wrap = $(p + 'BarWrap');
    var banner = $(p + 'Banner');

    if (isA) {
      var hasA = s.elapsed_days !== null && s.elapsed_days !== undefined;
      var numA = $(p + 'Elapsed');
      numA.textContent = hasA ? s.elapsed_days : '—';
      numA.classList.toggle('empty', !hasA);
      $(p + 'RemainDays').textContent = hasA ? s.days_left_to_4weeks : '—';
      var pctA = hasA ? Math.max(0, Math.min(100, Number(s.progress_pct_4weeks) || 0)) : 0;
      $(p + 'Bar').style.width = pctA + '%';
      $(p + 'BarPct').textContent = pctA.toFixed(0) + '% · 4 周进度';
      wrap.classList.toggle('ready', !!s.week4_cashout_ready);
      $(p + 'Created').textContent = s.created_at || '—';
      $(p + 'ProStarted').textContent = s.pro_started_at || '—';

      if (s.week4_cashout_ready) {
        renderBanner(banner, 'ready', '✓', s.cashout_badge || '第 4 周：可安全出 API 赠金',
          '已满 21 天（' + (s.week4_ready_date || '') + ' 起）· 4 周周期至 ' + (s.cycle_end_date || '') + '，剩余 ' + s.days_left_to_4weeks + ' 天');
      } else if (hasA) {
        var toWeek4 = Math.max(0, 21 - s.elapsed_days);
        renderBanner(banner, 'amber', '◔', '第 4 周尚未到达（还差 ' + toWeek4 + ' 天满 21 天）',
          (s.week4_ready_date || '') + ' 起可安全出 API 赠金 · 4 周周期至 ' + (s.cycle_end_date || ''));
      } else {
        renderBanner(banner, 'idle', '○', '未设置起算日期', '点击「编辑信息」填写 Pro 起算日 / 创建日期后开始计算 4 周周期');
      }
    } else {
      var hasB = s.nurture_days !== null && s.nurture_days !== undefined;
      var numB = $(p + 'Days');
      numB.textContent = hasB ? s.nurture_days : '—';
      numB.classList.toggle('empty', !hasB);
      $(p + 'RemainDays').textContent = hasB ? s.days_left_to_nurture : '—';
      var pctB = hasB ? Math.max(0, Math.min(100, Number(s.progress_pct_nurture) || 0)) : 0;
      $(p + 'Bar').style.width = pctB + '%';
      $(p + 'BarPct').textContent = pctB.toFixed(0) + '% · 养号进度';
      wrap.classList.toggle('ready', !!s.nurture_ready);
      $(p + 'Created').textContent = s.created_at || '—';

      if (s.nurture_ready) {
        renderBanner(banner, 'ready', '✓', s.nurture_badge || '已养满：可随时接班',
          '已养 ' + s.nurture_days + ' 天（' + (s.nurture_ready_date || '') + ' 起满 14 天）· 可通过「退役并扶正」接班');
      } else if (hasB) {
        var toFull = Math.max(0, 14 - s.nurture_days);
        renderBanner(banner, 'amber', '◔', '养号中：还差 ' + toFull + ' 天养满',
          (s.nurture_ready_date || '') + ' 满 14 天，届时可随时接班');
      } else {
        renderBanner(banner, 'idle', '○', '尚未启用', '点击「启用 / 编辑」填写养号起始日，开始 14 天养号计时');
      }
    }
  }

  // ---------- 刷新状态 ----------
  function refreshStatus(silent) {
    return api('GET', '/api/status').then(function (data) {
      state.data = data;
      render(data);
      if (!silent) {
        log('状态已刷新：代理' + (data.proxy_alive ? '在线' : '离线') +
          '，Codex 指纹残留 ' + data.codex_residue_count + ' 项，浏览器 ' +
          (data.chrome_path ? (data.chrome_source === 'edge' ? 'Edge' : 'Chrome') : '未找到'), data.proxy_alive ? 'ok' : 'warn');
      }
      return data;
    }).catch(function (e) {
      log('刷新状态失败：' + e.message, 'err');
      return null;
    });
  }

  // ---------- 启动隔离浏览器 ----------
  function launchSlot(slotId) {
    var name = slotId === 'slot_a' ? '槽位 A' : '槽位 B';
    if (state.launchInFlight[slotId]) {
      log(name + ' 正在启动中，已忽略重复点击', 'warn');
      return Promise.resolve(null);
    }
    var btn = $(slotId === 'slot_a' ? 'btnLaunchA' : 'btnLaunchB');
    state.launchInFlight[slotId] = true;
    if (btn) btn.disabled = true;
    log('正在对 ' + name + ' 执行「一键隔离启动浏览器」…', 'info');
    return api('POST', '/api/slot/' + slotId + '/launch').then(function (r) {
      log('已启动 ' + (r.browser_source === 'edge' ? 'Edge' : 'Chrome') + '（pid=' + r.pid + '）→ ' + r.slot.profile_dir, 'ok');
      log('启动命令：' + r.command_line, 'muted');
      return refreshStatus(true);
    }).catch(function (e) {
      log('启动未执行：' + e.message, 'err');
    }).then(function () {
      delete state.launchInFlight[slotId];
      if (btn) btn.disabled = false;
    });
  }

  // ---------- 编辑槽位 ----------
  function openEdit(slotId) {
    if (!state.data) { log('状态尚未加载，请先点击「刷新状态」', 'warn'); return; }
    var s = state.data.slots[slotId];
    var isB = slotId === 'slot_b';
    state.editSlotId = slotId;

    $('editTitle').textContent = isB ? '槽位 B · 启用 / 编辑备用号信息' : '槽位 A · 编辑主力号信息';
    $('fLabel').value = s.label || '';

    var sel = $('fStatus');
    sel.innerHTML = '';
    var opts = Object.keys(STATUS_LABELS).map(function (k) { return [k, STATUS_LABELS[k]]; });
    if (s.status && !STATUS_LABELS[s.status]) opts.push([s.status, s.status]);
    opts.forEach(function (pair) {
      var o = document.createElement('option');
      o.value = pair[0];
      o.textContent = pair[1] + '（' + pair[0] + '）';
      sel.appendChild(o);
    });

    var statusVal = s.status || 'empty';
    var createdVal = s.created_at || '';
    var proVal = s.pro_started_at || '';
    var hint = isB
      ? '「创建日期 / 养号起始日」用于计算 14 天养号期；满 14 天标记「已养满：可随时接班」。'
      : '「Pro 起算日」用于计算 4 周周期；满 21 天进入第 4 周，标记「第 4 周：可安全出 API 赠金」。';
    if (isB && statusVal === 'empty' && !createdVal) {
      statusVal = 'nurturing';
      createdVal = state.data.today;
      hint = '已预填今天（' + state.data.today + '）为养号起始日、状态设为「养号中」；确认无误后保存即可开始 14 天计时。';
    }
    sel.value = statusVal;
    $('fCreated').value = createdVal;
    $('fProStarted').value = proVal;
    $('fProStartedRow').style.display = isB ? 'none' : '';
    $('fNotes').value = s.notes || '';
    $('editHint').textContent = hint;
    openModal('modalEdit');
    setTimeout(function () { try { $('fLabel').focus(); } catch { /* ignore */ } }, 30);
  }

  function saveEdit(ev) {
    ev.preventDefault();
    var slotId = state.editSlotId;
    if (!slotId) return;
    var payload = {
      label: $('fLabel').value.trim(),
      status: $('fStatus').value,
      created_at: $('fCreated').value || null,
      notes: $('fNotes').value.trim()
    };
    if (slotId === 'slot_a') payload.pro_started_at = $('fProStarted').value || null;

    var btn = $('editSave');
    btn.disabled = true;
    api('POST', '/api/slot/' + slotId + '/update', payload).then(function (r) {
      var summary = (r.updated_fields || []).map(function (f) {
        return f + '=' + JSON.stringify(r.slot[f]);
      }).join('，');
      log('已保存 ' + slotId + ' 信息' + (summary ? '：' + summary : '（无字段变化）'), 'ok');
      closeModal('modalEdit');
      return refreshStatus(true);
    }).catch(function (e) {
      log('保存失败：' + e.message, 'err');
    }).then(function () {
      btn.disabled = false;
    });
  }

  // ---------- Codex 清理（预览 → 确认 → 执行） ----------
  function itemTag(it) {
    if (it.is_dir) return '目录';
    var size = fmtSize(it.size);
    return '文件' + (size ? ' · ' + size : '');
  }
  function delItemHtml(it) {
    return '<div class="del-item"><span class="del-path">' + esc(it.path) + '</span>' +
      '<span class="del-meta"><span class="tag ' + (it.is_dir ? 'warn' : '') + '">' + esc(itemTag(it)) + '</span></span></div>';
  }

  function startCleanPreview() {
    log('正在按白名单扫描 Codex 指纹残留（dry-run，不删除任何文件）…', 'info');
    api('POST', '/api/codex/clean', { dry_run: true }).then(function (r) {
      renderCleanModal(r);
      log('预览完成：发现 ' + r.count + ' 项白名单残留' +
        (r.count ? '：' + r.items.map(function (i) { return i.path; }).join('；') : '（当前无残留）'), r.count ? 'warn' : 'ok');
    }).catch(function (e) {
      log('预览失败：' + e.message, 'err');
    });
  }

  function renderCleanModal(r) {
    var items = r.items || [];
    var html = '<div class="warnbox">仅删除下方白名单路径（逐项硬编码、存在才删）。<b>绝不递归删除 .codex 根目录</b>，也不会触碰 config.toml、.env、worktrees、skills、agents、projects、memories、sessions、*.sqlite 以及主 Chrome 配置。</div>';
    if (!items.length) {
      html += '<div class="emptybox">当前 14 个白名单路径均不存在，没有需要清理的残留。</div>';
    } else {
      html += '<div class="del-count">将删除 <b>' + items.length + '</b> 项：</div><div class="del-list">';
      items.forEach(function (it) { html += delItemHtml(it); });
      html += '</div>';
    }
    $('cleanBody').innerHTML = html;
    var btn = $('cleanConfirm');
    btn.disabled = items.length === 0;
    btn.textContent = items.length ? '确认执行清理（' + items.length + ' 项）' : '无需清理';
    openModal('modalClean');
  }

  function executeClean() {
    var btn = $('cleanConfirm');
    if (btn.disabled) return;
    var old = btn.textContent;
    btn.disabled = true;
    btn.textContent = '正在清理…';
    log('正在执行 Codex 指纹清理（dry_run=false）…', 'warn');
    api('POST', '/api/codex/clean', { dry_run: false }).then(function (r) {
      log('Codex 清理执行完成：deleted=' + r.deleted + '，absent=' + r.absent + '，failed=' + r.failed, r.ok ? 'ok' : 'err');
      (r.results || []).forEach(function (it) {
        if (it.status === 'absent') return;
        var extra = it.reason ? ' — ' + it.reason : '';
        log('  [' + it.status + '] ' + it.path + extra, it.status === 'deleted' ? 'ok' : (it.status === 'failed' ? 'err' : 'muted'));
      });
      if (r.absent) log('  （另有 ' + r.absent + ' 项原本就不存在，逐项记录为 absent）', 'muted');
      closeModal('modalClean');
      return refreshStatus(true);
    }).catch(function (e) {
      log('清理失败：' + e.message, 'err');
    }).then(function () {
      btn.disabled = false;
      btn.textContent = old;
    });
  }

  // ---------- 退役并扶正（预览 → 确认 → 执行） ----------
  function startRetirePreview() {
    log('正在做退役预检：读取状态 + 白名单预览…', 'info');
    Promise.all([api('GET', '/api/status'), api('POST', '/api/codex/clean', { dry_run: true })]).then(function (arr) {
      var st = arr[0];
      var clean = arr[1];
      state.data = st;
      render(st);

      var a = st.slots.slot_a;
      var b = st.slots.slot_b;
      var bNonEmpty = (b.status !== 'empty') || (!!b.profile_dir && !!b.created_at);
      var html = '';
      html += '<div class="warnbox danger">此操作不可恢复：将删除槽位 A 的整个隔离目录、自动执行一次 Codex 精准清理，并把备用号扶正为主力号。若 Chrome 正占用槽位 A 目录，操作会被拒绝并提示「请先关闭该窗口」。</div>';

      html += '<div class="sec-title">① 删除槽位 A 隔离目录（整目录）</div>';
      html += '<div class="del-list"><div class="del-item"><span class="del-path">' + esc(a.profile_dir || '（未配置）') + '</span>' +
        '<span class="del-meta"><span class="tag ' + (a.profile_exists ? 'warn' : '') + '">' +
        (a.profile_exists ? '目录存在 · 将删除' : '目录不存在 · 跳过') + '</span></span></div></div>';

      html += '<div class="sec-title">② 自动执行 Codex 精准清理（白名单，存在才删）</div>';
      var items = clean.items || [];
      if (items.length) {
        html += '<div class="del-list">';
        items.forEach(function (it) { html += delItemHtml(it); });
        html += '</div>';
      } else {
        html += '<div class="emptybox">当前 14 个白名单路径均不存在（将逐项记为 absent）。</div>';
      }

      html += '<div class="sec-title">③ 扶正备用号</div>';
      if (bNonEmpty) {
        html += '<div class="infobox">slot_b 非空 → 其配置与目录 <code>' + esc(b.profile_dir || '') + '</code> 整体提升为 <b>slot_a</b>' +
          '（status=active_pro，pro_started_at=' + esc(st.today) + '，label=「' + esc(b.label || '') + '」）；' +
          'slot_b 重置为空槽，并分配新的干净目录（C:\\CleanBrowser\\OpenAI_Pro_Slot_' + esc(String(st.today).replace(/-/g, '')) + '）。</div>';
      } else {
        html += '<div class="infobox">slot_b 为空（status=empty 且未设置养号起始日）→ 不执行扶正；删除并清理后，slot_a 标记为「已退役」。</div>';
      }
      $('retireBody').innerHTML = html;
      openModal('modalRetire');
    }).catch(function (e) {
      log('退役预检失败：' + e.message, 'err');
    });
  }

  function executeRetire() {
    var btn = $('retireConfirm');
    if (btn.disabled) return;
    var old = btn.textContent;
    btn.disabled = true;
    btn.textContent = '正在执行…';
    log('开始执行：主力号退役并扶正备用号…', 'warn');
    api('POST', '/api/slot/retire-and-promote', { confirm: true }).then(function (r) {
      logSteps(r.steps);
      log('退役并扶正完成 ✓', 'ok');
      closeModal('modalRetire');
      return refreshStatus(true);
    }).catch(function (e) {
      log('退役操作被拒绝/失败：' + e.message, 'err');
      if (e.data && e.data.steps) logSteps(e.data.steps);
      return refreshStatus(true);
    }).then(function () {
      btn.disabled = false;
      btn.textContent = old;
    });
  }

  // ---------- 事件绑定 ----------
  $('btnRefresh').addEventListener('click', function () { refreshStatus(false); });
  $('btnLaunchA').addEventListener('click', function () { launchSlot('slot_a'); });
  $('btnLaunchB').addEventListener('click', function () { launchSlot('slot_b'); });
  $('btnEditA').addEventListener('click', function () { openEdit('slot_a'); });
  $('btnEditB').addEventListener('click', function () { openEdit('slot_b'); });
  $('editForm').addEventListener('submit', saveEdit);
  $('editCancel').addEventListener('click', function () { closeModal('modalEdit'); });
  $('editClose').addEventListener('click', function () { closeModal('modalEdit'); });
  $('btnClean').addEventListener('click', startCleanPreview);
  $('cleanConfirm').addEventListener('click', executeClean);
  $('cleanCancel').addEventListener('click', function () { closeModal('modalClean'); });
  $('cleanClose').addEventListener('click', function () { closeModal('modalClean'); });
  $('btnRetire').addEventListener('click', startRetirePreview);
  $('retireConfirm').addEventListener('click', executeRetire);
  $('retireCancel').addEventListener('click', function () { closeModal('modalRetire'); });
  $('retireClose').addEventListener('click', function () { closeModal('modalRetire'); });
  $('btnClearLog').addEventListener('click', function () { $('log').innerHTML = ''; });

  var modals = document.querySelectorAll('.modal');
  for (var i = 0; i < modals.length; i++) {
    (function (m) {
      m.addEventListener('mousedown', function (ev) { if (ev.target === m) closeModal(m.id); });
    })(modals[i]);
  }
  document.addEventListener('keydown', function (ev) {
    if (ev.key === 'Escape') {
      var open = document.querySelector('.modal.open');
      if (open) closeModal(open.id);
    }
  });

  // 每 30 秒静默刷新一次（弹窗打开时跳过）
  setInterval(function () {
    if (!document.querySelector('.modal.open')) refreshStatus(true);
  }, 30000);

  // ---------- 启动 ----------
  log('GPT-1Plus1-Manager 控制台已加载，正在连接本地服务…', 'info');
  refreshStatus(false).then(function (data) {
    if (!data) {
      document.documentElement.setAttribute('data-load-error', '1');
      return;
    }
    document.documentElement.setAttribute('data-loaded', '1');
  });
})();
