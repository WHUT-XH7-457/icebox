(() => {
  const STATE_LABELS = {
    off: '待机关闭 (PWM 0%)',
    cooling: '制冷运行中',
    holding: '恒温保持中',
    door_open: '门已打开 · 暂停制冷',
    door_resume_wait: '已关门 · 延时恢复中',
    defrosting: '自动除霜中',
    hot_derating: '热端偏高 · 自动降功率',
    freeze_guard: '防冻保护暂停中',
    fault_overheat: '热端过热切断保护！',
    fault_sensor: '关键探头离线保护',
    manual: '手动调试模式',
  };

  let token = localStorage.getItem('tec11_token') || 'icebox2026';
  document.getElementById('token-input').value = token;

  let latestStatus = null;
  let sliderDragging = false;
  let mapInitialized = false;
  let ws = null;

  function toast(msg) {
    const el = document.getElementById('toast');
    el.textContent = msg;
    el.style.display = 'block';
    clearTimeout(toast._t);
    toast._t = setTimeout(() => { el.style.display = 'none'; }, 2400);
  }

  async function apiPost(path, body) {
    const res = await fetch(path, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-Access-Token': token,
      },
      body: JSON.stringify(body || {}),
    });
    if (!res.ok) {
      let msg = `请求失败 (${res.status})`;
      try {
        const j = await res.json();
        if (j.detail) msg = j.detail;
      } catch (_) {}
      toast(msg);
      throw new Error(msg);
    }
    const data = await res.json();
    renderStatus(data);
    return data;
  }

  function fmtTemp(v) {
    return (v === null || v === undefined) ? '--.-' : Number(v).toFixed(2);
  }

  function renderStatus(s) {
    if (!s || !s.temps) return;
    latestStatus = s;

    document.getElementById('state-badge').textContent = STATE_LABELS[s.state] || s.state;
    document.getElementById('t-box-big').textContent =
      (s.temps.t_box === null || s.temps.t_box === undefined) ? '--.-' : Number(s.temps.t_box).toFixed(1);
    document.getElementById('sp-readout').textContent = `${Number(s.setpoint_c).toFixed(1)} ℃`;
    document.getElementById('eff-sp-tip').textContent = `当前目标 ${Number(s.effective_setpoint_c).toFixed(1)} ℃`;

    const doorEl = document.getElementById('door-readout');
    const doorCard = document.getElementById('door-card');
    const doorTitle = document.getElementById('door-title');
    const doorDetail = document.getElementById('door-detail');
    const doorBadge = document.getElementById('door-badge');
    const dDoor = document.getElementById('d-door');

    if (s.door && s.door.open) {
      const secTxt = Number(s.door.open_sec || 0).toFixed(1);
      doorEl.textContent = `已打开 (${Math.round(s.door.open_sec)}s)`;
      doorEl.style.color = '#f59e0b';
      if (doorCard) {
        doorCard.classList.add('is-open');
        doorTitle.textContent = `箱门已打开（门磁分开）`;
        doorDetail.textContent = `已持续开启 ${secTxt} 秒 · ${s.mode === 'off' ? '当前待机中' : '已联动切断 TEC 制冷'}`;
        doorBadge.textContent = 'HIGH · 断开';
      }
      if (dDoor) {
        dDoor.textContent = `断开 / 门开 (${secTxt}s) · GPIO HIGH (1)`;
        dDoor.style.color = '#f59e0b';
      }
    } else {
      doorEl.textContent = '已关闭';
      doorEl.style.color = '#22c55e';
      if (doorCard) {
        doorCard.classList.remove('is-open');
        doorTitle.textContent = '箱门已关闭（门磁吸合）';
        doorDetail.textContent = `MC-38 在线 · Pin 11 (PC6) 闭合导通`;
        doorBadge.textContent = 'LOW · 闭合';
      }
      if (dDoor) {
        dDoor.textContent = '吸合 / 门关 · GPIO LOW (0)';
        dDoor.style.color = '#22c55e';
      }
    }

    const act = s.actuators || {};
    document.getElementById('pwr-readout').textContent = `${act.est_power_w || 0} W`;

    const tecPct = Math.round((act.tec_duty || 0) * 100);
    const fanPct = Math.round((act.fan_duty || 0) * 100);
    document.getElementById('tec-pct').textContent = `${tecPct}%`;
    document.getElementById('tec-bar').style.width = `${tecPct}%`;
    document.getElementById('fan-pct').textContent = `${fanPct}%` + (act.fan_kickstarting ? ' (启动满速)' : act.fan_cooling_down ? ' (排余热)' : '');
    document.getElementById('fan-bar').style.width = `${fanPct}%`;

    if (!sliderDragging) {
      document.getElementById('sp-slider').value = s.setpoint_c;
      document.getElementById('sp-slider-val').textContent = Number(s.setpoint_c).toFixed(1);
    }

    document.querySelectorAll('[data-mode]').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.mode === s.mode);
    });
    document.querySelectorAll('[data-ctrl]').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.ctrl === s.controller_type);
    });
    document.getElementById('ctrl-used-tag').textContent =
      s.ml_model_loaded ? `生效: ${s.controller_used} (已载入ML模型)` : `生效: ${s.controller_used}`;

    // 告警横幅
    const banner = document.getElementById('alarm-banner');
    if (s.alarms && s.alarms.length > 0) {
      banner.innerHTML = s.alarms.map((a) => `⚠ ${a}`).join('<br/>');
      banner.classList.add('show');
    } else {
      banner.classList.remove('show');
    }

    // 热平衡理论极限预测卡片实时刷新
    const th = s.theory || {};
    const thMinEl = document.getElementById('th-t1min');
    const thEtaEl = document.getElementById('th-eta');
    const thNetEl = document.getElementById('th-netw');
    const thTauEl = document.getElementById('th-tau');
    if (thMinEl) {
      thMinEl.textContent = (th.t1_min_c === null || th.t1_min_c === undefined) ? '--.- ℃' : `${Number(th.t1_min_c).toFixed(2)} ℃`;
      if (th.eta_min === null || th.eta_min === undefined) {
        thEtaEl.textContent = '-- 分钟';
      } else if (Number(th.eta_min) <= 0.1) {
        thEtaEl.textContent = '已达热平衡';
      } else {
        thEtaEl.textContent = `约 ${Number(th.eta_min).toFixed(0)} 分钟`;
      }
      thNetEl.textContent = (th.net_cooling_w === null || th.net_cooling_w === undefined)
        ? '满载净制冷余量 -- W'
        : `当前净制冷驱动力 ${Number(th.net_cooling_w).toFixed(1)} W`;
      thTauEl.textContent = (th.tau_min === null || th.tau_min === undefined)
        ? '热时间常数 τ ≈ -- min'
        : `τ ≈ ${Number(th.tau_min).toFixed(1)} min${s.mode === 'off' ? ' (待机按满载预估)' : ''}`;
    }

    // 详情页
    document.getElementById('d-tbox').textContent = `${fmtTemp(s.temps.t_box)} ℃`;
    document.getElementById('d-tcold').textContent = `${fmtTemp(s.temps.t_cold)} ℃`;
    document.getElementById('d-thot').textContent = `${fmtTemp(s.temps.t_hot)} ℃`;
    document.getElementById('d-tenv').textContent = `${fmtTemp(s.temps.t_env)} ℃`;
    document.getElementById('d-ff').textContent = `${Math.round((act.feedforward_duty || 0) * 100)}%`;
    document.getElementById('d-pi').textContent = `${Math.round((act.pi_baseline_duty || 0) * 100)}%`;

    // 探头实时列表与映射下拉框
    const disc = s.discovered_sensors || {};
    const ids = Object.keys(disc);
    document.getElementById('discovered-list').innerHTML = ids.length
      ? ids.map((id) => `${id}: <b>${Number(disc[id].temp_c).toFixed(2)}℃</b> ${disc[id].online ? '' : '(离线)'}`).join(' ｜ ')
      : '暂未检测到 1-Wire 探头';

    if (!mapInitialized && ids.length > 0 && s.sensor_mapping) {
      ['t_box', 't_cold', 't_hot', 't_env'].forEach((role) => {
        const sel = document.getElementById(`map-${role}`);
        const allIds = Array.from(new Set([...ids, s.sensor_mapping[role]].filter(Boolean)));
        sel.innerHTML = allIds.map((id) => `<option value="${id}">${id}</option>`).join('');
        sel.value = s.sensor_mapping[role] || allIds[0];
      });
      mapInitialized = true;
    }
  }

  async function submitSetpoint(val) {
    val = Math.max(-1.0, Math.min(8.0, Math.round(val * 2) / 2));
    if (val < 1.0 && (!latestStatus || latestStatus.setpoint_c >= 1.0)) {
      const ok = window.confirm(`设定温度 ${val.toFixed(1)}℃ 低于 1℃，水类饮品可能结冰且冷端易结霜（系统会自动周期除霜）。确认设定吗？`);
      if (!ok) {
        if (latestStatus) renderStatus(latestStatus);
        return;
      }
    }
    document.getElementById('sp-slider').value = val;
    document.getElementById('sp-slider-val').textContent = val.toFixed(1);
    await apiPost('/api/setpoint', { setpoint_c: val });
    toast(`目标温度已设为 ${val.toFixed(1)} ℃`);
  }

  document.getElementById('sp-minus').addEventListener('click', () => {
    const cur = parseFloat(document.getElementById('sp-slider').value);
    submitSetpoint(cur - 0.5);
  });
  document.getElementById('sp-plus').addEventListener('click', () => {
    const cur = parseFloat(document.getElementById('sp-slider').value);
    submitSetpoint(cur + 0.5);
  });

  const slider = document.getElementById('sp-slider');
  slider.addEventListener('input', () => {
    sliderDragging = true;
    document.getElementById('sp-slider-val').textContent = parseFloat(slider.value).toFixed(1);
  });
  slider.addEventListener('change', () => {
    sliderDragging = false;
    submitSetpoint(parseFloat(slider.value));
  });

  document.querySelectorAll('[data-mode]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const m = btn.dataset.mode;
      await apiPost('/api/mode', { mode: m });
      toast(m === 'off' ? '已切回待机关闭' : `已切换至 ${btn.textContent}`);
    });
  });

  document.querySelectorAll('[data-ctrl]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      await apiPost('/api/controller', { controller_type: btn.dataset.ctrl });
      toast(`算法已切换为 ${btn.textContent}`);
    });
  });

  document.getElementById('btn-defrost').addEventListener('click', async () => {
    await apiPost('/api/defrost', {});
    toast('已触发除霜流程');
  });

  document.getElementById('btn-save-map').addEventListener('click', async () => {
    const mapping = {};
    ['t_box', 't_cold', 't_hot', 't_env'].forEach((r) => {
      mapping[r] = document.getElementById(`map-${r}`).value;
    });
    await apiPost('/api/sensors/map', { mapping });
    toast('探头位置绑定已保存');
  });

  document.getElementById('btn-save-token').addEventListener('click', () => {
    token = document.getElementById('token-input').value.trim();
    localStorage.setItem('tec11_token', token);
    toast('访问口令已保存在本机');
  });

  // 页面导航切换
  document.querySelectorAll('.nav-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.nav-btn').forEach((b) => b.classList.remove('active'));
      document.querySelectorAll('.page').forEach((p) => p.classList.remove('active'));
      btn.classList.add('active');
      document.getElementById(btn.dataset.page).classList.add('active');
      if (btn.dataset.page === 'page-chart') loadChart();
      if (btn.dataset.page === 'page-settings') loadEvents();
    });
  });

  // 历史曲线绘制与鼠标/触屏十字准星交互
  let chartPts = [];
  let chartHoverIdx = -1;
  let chartLayout = null;

  function fmtHM(ts) {
    const d = new Date(ts * 1000);
    return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
  }

  function fmtHMS(ts) {
    const d = new Date(ts * 1000);
    return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}:${String(d.getSeconds()).padStart(2, '0')}`;
  }

  function updateChartReadout(pt) {
    const el = document.getElementById('chart-readout');
    if (!el) return;
    if (!pt) {
      el.innerHTML = '移动鼠标或手指在曲线上左右滑动，查看该时刻各探头与理论最低温度';
      return;
    }
    const f = (v) => (v === null || v === undefined) ? '--' : `${Number(v).toFixed(2)}℃`;
    const pwm = Math.round((pt.tec_duty || 0) * 100);
    const etaTxt = (pt.eta_min === null || pt.eta_min === undefined)
      ? ''
      : (Number(pt.eta_min) <= 0.1 ? ' (已平衡)' : ` (平衡需~${Math.round(pt.eta_min)}min)`);
    el.innerHTML =
      `<b style="color:#f1f5f9">${fmtHMS(pt.ts)}</b> ｜ ` +
      `<span style="color:#38bdf8">T1箱内 ${f(pt.t_box)}</span> ｜ ` +
      `<span style="color:#2dd4bf">理论最低 ${f(pt.t1_theory_min)}${etaTxt}</span> ｜ ` +
      `<span style="color:#a78bfa">T2冷端 ${f(pt.t_cold)}</span> ｜ ` +
      `<span style="color:#ef4444">T3热端 ${f(pt.t_hot)}</span> ｜ ` +
      `<span style="color:#22c55e">T4环境 ${f(pt.t_env)}</span> ｜ ` +
      `<span style="color:#f59e0b">目标 ${f(pt.setpoint)}</span> ｜ PWM ${pwm}%`;
  }

  async function loadChart() {
    const [hours, step] = document.getElementById('chart-range').value.split(',');
    const res = await fetch(`/api/history?hours=${hours}&step=${step}`);
    const data = await res.json();
    chartPts = data.points || [];
    if (chartHoverIdx >= chartPts.length) chartHoverIdx = -1;
    drawChart(chartPts);
    updateChartReadout(chartHoverIdx >= 0 ? chartPts[chartHoverIdx] : null);
  }
  document.getElementById('chart-range').addEventListener('change', () => {
    chartHoverIdx = -1;
    loadChart();
  });

  function drawChart(pts) {
    const canvas = document.getElementById('temp-canvas');
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    const W = Math.max(300, rect.width);
    const H = 280;
    canvas.width = W * dpr;
    canvas.height = H * dpr;
    const ctx = canvas.getContext('2d');
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, W, H);

    if (!pts.length) {
      chartLayout = null;
      ctx.fillStyle = '#94a3b8';
      ctx.font = '13px sans-serif';
      ctx.fillText('正在积累采样数据...', W / 2 - 55, H / 2);
      return;
    }

    const padL = 40, padR = 14, padT = 16, padB = 64;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    let vals = [];
    pts.forEach((p) => {
      ['t_box', 't1_theory_min', 't_cold', 't_hot', 't_env', 'setpoint'].forEach((k) => {
        if (p[k] !== null && p[k] !== undefined) vals.push(Number(p[k]));
      });
    });
    let minY = Math.floor(Math.min(...vals, -2) - 1);
    let maxY = Math.ceil(Math.max(...vals, 30) + 1);
    if (maxY - minY < 5) maxY = minY + 5;

    const minT = pts[0].ts;
    const maxT = Math.max(minT + 10, pts[pts.length - 1].ts);
    const xOf = (t) => padL + ((t - minT) / (maxT - minT)) * plotW;
    const yOf = (v) => padT + (1 - (v - minY) / (maxY - minY)) * plotH;
    chartLayout = { padL, padR, padT, plotW, plotH, minT, maxT };

    // 网格与纵轴刻度
    ctx.strokeStyle = '#1e293b';
    ctx.fillStyle = '#94a3b8';
    ctx.font = '11px sans-serif';
    for (let i = 0; i <= 4; i++) {
      const v = minY + ((maxY - minY) * i) / 4;
      const y = yOf(v);
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
      ctx.fillText(`${v.toFixed(0)}°`, 4, y + 4);
    }

    // 横轴时间刻度（起点、中点、终点）
    ctx.fillStyle = '#64748b';
    ctx.font = '10px sans-serif';
    const timeY = padT + plotH + 14;
    ctx.fillText(fmtHM(minT), padL, timeY);
    ctx.fillText(fmtHM((minT + maxT) / 2), padL + plotW / 2 - 14, timeY);
    ctx.fillText(fmtHM(maxT), W - padR - 28, timeY);

    function strokeSeries(key, color, dashPattern, width = 2) {
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = width;
      if (dashPattern && dashPattern.length) ctx.setLineDash(dashPattern);
      ctx.beginPath();
      let started = false;
      pts.forEach((p) => {
        if (p[key] === null || p[key] === undefined) return;
        const x = xOf(p.ts), y = yOf(Number(p[key]));
        if (!started) { ctx.moveTo(x, y); started = true; } else { ctx.lineTo(x, y); }
      });
      ctx.stroke();
      ctx.restore();
    }

    strokeSeries('setpoint', '#f59e0b', [5, 4], 1.6);
    strokeSeries('t1_theory_min', '#2dd4bf', [8, 3, 2, 3], 2.1);
    strokeSeries('t_env', '#22c55e', null, 1.8);
    strokeSeries('t_hot', '#ef4444', null, 1.8);
    strokeSeries('t_cold', '#a78bfa', null, 1.8);
    strokeSeries('t_box', '#38bdf8', null, 2.4);

    // 底部 TEC 占空比迷你条
    const dutyTop = H - 30, dutyH = 18;
    ctx.fillStyle = 'rgba(56, 189, 248, 0.25)';
    pts.forEach((p, idx) => {
      const x = xOf(p.ts);
      const nextX = idx + 1 < pts.length ? xOf(pts[idx + 1].ts) : x + 3;
      const bh = Math.max(1, (p.tec_duty || 0) * dutyH);
      ctx.fillRect(x, dutyTop + dutyH - bh, Math.max(1.5, nextX - x), bh);
    });
    ctx.fillStyle = '#64748b';
    ctx.font = '10px sans-serif';
    ctx.fillText('PWM', 4, dutyTop + 13);

    // 绘制十字准星竖线、交点圆点与悬浮温度卡片
    if (chartHoverIdx >= 0 && chartHoverIdx < pts.length) {
      const pt = pts[chartHoverIdx];
      const cx = xOf(pt.ts);

      ctx.save();
      ctx.strokeStyle = 'rgba(241, 245, 249, 0.55)';
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(cx, padT);
      ctx.lineTo(cx, padT + plotH);
      ctx.stroke();
      ctx.restore();

      const seriesMeta = [
        ['t_box', 'T1箱内', '#38bdf8'],
        ['t1_theory_min', '理论最低', '#2dd4bf'],
        ['t_cold', 'T2冷端', '#a78bfa'],
        ['t_hot', 'T3热端', '#ef4444'],
        ['t_env', 'T4环境', '#22c55e'],
        ['setpoint', '目标值', '#f59e0b'],
      ];
      seriesMeta.forEach(([k, , color]) => {
        if (pt[k] === null || pt[k] === undefined) return;
        const cy = yOf(Number(pt[k]));
        ctx.beginPath();
        ctx.arc(cx, cy, 4.5, 0, Math.PI * 2);
        ctx.fillStyle = color;
        ctx.fill();
        ctx.lineWidth = 1.5;
        ctx.strokeStyle = '#ffffff';
        ctx.stroke();
      });

      // 自适应左右避让的画布内悬浮气泡
      const boxW = 142, boxH = 128;
      const bx = (cx + 12 + boxW > W - padR) ? Math.max(padL + 4, cx - boxW - 12) : (cx + 12);
      const by = padT + 4;
      ctx.save();
      ctx.fillStyle = 'rgba(15, 23, 42, 0.92)';
      ctx.strokeStyle = '#38bdf8';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.roundRect(bx, by, boxW, boxH, 8);
      ctx.fill();
      ctx.stroke();

      ctx.fillStyle = '#f1f5f9';
      ctx.font = 'bold 11px sans-serif';
      const etaChip = (pt.eta_min !== null && pt.eta_min !== undefined) ? ` ~${Math.round(pt.eta_min)}m` : '';
      ctx.fillText(`${fmtHMS(pt.ts)} PWM ${Math.round((pt.tec_duty || 0) * 100)}%${etaChip}`, bx + 8, by + 17);
      ctx.font = '11px sans-serif';
      seriesMeta.forEach(([k, label, color], i) => {
        const val = (pt[k] === null || pt[k] === undefined) ? '--' : `${Number(pt[k]).toFixed(1)}℃`;
        const ly = by + 35 + i * 15;
        ctx.fillStyle = color;
        ctx.fillRect(bx + 8, ly - 7, 6, 6);
        ctx.fillStyle = '#cbd5e1';
        ctx.fillText(label, bx + 18, ly);
        ctx.fillStyle = '#f8fafc';
        ctx.fillText(val, bx + 84, ly);
      });
      ctx.restore();
    }
  }

  function handleChartPointer(clientX) {
    if (!chartPts.length || !chartLayout) return;
    const canvas = document.getElementById('temp-canvas');
    const rect = canvas.getBoundingClientRect();
    const x = clientX - rect.left;
    const ratio = Math.max(0, Math.min(1, (x - chartLayout.padL) / chartLayout.plotW));
    const targetTs = chartLayout.minT + ratio * (chartLayout.maxT - chartLayout.minT);

    let bestIdx = 0;
    let bestDiff = Infinity;
    for (let i = 0; i < chartPts.length; i++) {
      const diff = Math.abs(chartPts[i].ts - targetTs);
      if (diff < bestDiff) {
        bestDiff = diff;
        bestIdx = i;
      }
    }
    if (bestIdx !== chartHoverIdx) {
      chartHoverIdx = bestIdx;
      drawChart(chartPts);
      updateChartReadout(chartPts[bestIdx]);
    }
  }

  const tempCanvas = document.getElementById('temp-canvas');
  tempCanvas.addEventListener('mousemove', (e) => handleChartPointer(e.clientX));
  tempCanvas.addEventListener('click', (e) => handleChartPointer(e.clientX));
  tempCanvas.addEventListener('mouseleave', () => {
    chartHoverIdx = -1;
    drawChart(chartPts);
    updateChartReadout(null);
  });
  tempCanvas.addEventListener('touchstart', (e) => {
    if (e.touches.length) handleChartPointer(e.touches[0].clientX);
  }, { passive: true });
  tempCanvas.addEventListener('touchmove', (e) => {
    if (e.touches.length) handleChartPointer(e.touches[0].clientX);
  }, { passive: true });

  async function loadEvents() {
    const res = await fetch('/api/alarms?limit=60');
    const data = await res.json();
    const list = document.getElementById('events-list');
    const evs = data.events || [];
    if (!evs.length) {
      list.textContent = '暂无告警或事件';
      return;
    }
    list.innerHTML = evs.map((e) => {
      const dt = new Date(e.ts * 1000).toLocaleString();
      return `<div class="event-item">
        <div><span class="lvl-${e.level}">[${e.level}]</span> ${e.message}</div>
        <div class="event-ts">${dt} · ${e.type}</div>
      </div>`;
    }).join('');
  }
  document.getElementById('btn-refresh-events').addEventListener('click', loadEvents);

  // WebSocket 实时连接 + 断线自动重连
  function connectWS() {
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    ws = new WebSocket(`${proto}//${location.host}/ws/live`);
    const dot = document.getElementById('conn-dot');
    const txt = document.getElementById('conn-text');

    ws.onopen = () => {
      dot.className = 'dot ok';
      txt.textContent = '实时在线';
    };
    ws.onmessage = (ev) => {
      try { renderStatus(JSON.parse(ev.data)); } catch (_) {}
    };
    ws.onclose = () => {
      dot.className = 'dot err';
      txt.textContent = '重连中...';
      setTimeout(connectWS, 2000);
    };
    ws.onerror = () => { ws.close(); };
  }

  fetch('/api/status').then((r) => r.json()).then(renderStatus).catch(() => {});
  connectWS();

  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js').catch(() => {});
  }
})();
