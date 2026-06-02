const state = {
  overview: null,
  registers: [],
  sensors: [],
  history: null,
  activeRange: "1h",
  selectedSeries: [5, 0, 4, 3], // Default: indoor humidity (5), indoor temp (0), outdoor temp (4), rack temp (3)
  drafts: new Map(),
  controlEnabled: true,
  userRole: "viewer",
  userName: "viewer",
  csrfToken: "",
  activeAlarms: [],
  maintenance: null,
  alarmAcked: false,
  cameras: {},
};

function getCameraInfo(camId) {
  const cam = state.cameras && state.cameras[camId];
  if (cam && cam.name) {
    return {
      title: cam.name,
      caption: `Góc nhìn: ${cam.name.replace(/\s*\(CAM\d+\)/i, "")}`
    };
  }
  const fallbacks = {
    cam01: { title: "Cửa ra vào chính (CAM01)", caption: "Góc nhìn: Cửa ra vào" },
    cam02: { title: "Tủ máy chủ & Rack (CAM02)", caption: "Góc nhìn: Tủ thiết bị" },
    cam03: { title: "Tủ nguồn & Ắc-quy (CAM03)", caption: "Góc nhìn: Phòng máy Rectifier" },
    cam04: { title: "Dàn nóng ngoài trời (CAM04)", caption: "Góc nhìn: Dàn nóng AC" },
    cam05: { title: "Hàng rào phía Đông (CAM05)", caption: "Góc nhìn: Hàng rào Đông" },
    cam06: { title: "Hàng rào phía Tây (CAM06)", caption: "Góc nhìn: Hàng rào Tây" }
  };
  return fallbacks[camId] || { title: `Camera ${camId.toUpperCase()}`, caption: `Góc nhìn: Camera ${camId.toUpperCase()}` };
}

const pageTitles = {
  overview: "Giám Sát Tổng Quan",
  cctv: "Hệ Thống CCTV Giám Sát",
  control: "Phòng Điều Khiển",
  analytics: "Xu Hướng Lịch Sử",
  registers: "Bản Đồ Thanh Ghi",
  alerts: "Cài Đặt Cảnh Báo",
};

const chartColors = ["#0ea5e9", "#ef4444", "#f59e0b", "#10b981", "#3b82f6", "#7b1fa2", "#00796b", "#c2185b"];

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => Array.from(document.querySelectorAll(selector));

function fmt(value, digits = 1) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "--";
  return Number(value).toFixed(digits).replace(/\.0$/, "");
}

function clamp(value, min, max) {
  return Math.max(min, Math.min(max, value));
}

function timeAgo(isoText) {
  if (!isoText) return "--";
  const diff = Math.max(0, Date.now() - new Date(isoText).getTime());
  const seconds = Math.round(diff / 1000);
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes}m`;
  const hours = Math.round(minutes / 60);
  return `${hours}h`;
}

async function getJson(url) {
  const response = await fetch(url, { cache: "no-store", credentials: "same-origin" });
  const data = await response.json();
  if (!response.ok) {
    throw new Error(data.detail || data.message || data.error || response.statusText);
  }
  return data;
}

async function postJson(url, payload) {
  const headers = { "Content-Type": "application/json" };
  if (state.csrfToken) headers["X-CSRF-Token"] = state.csrfToken;
  const response = await fetch(url, {
    method: "POST",
    credentials: "same-origin",
    headers,
    body: JSON.stringify(payload),
  });
  const data = await response.json();
  if (!response.ok) {
    return { ok: false, ...data };
  }
  return { ok: true, ...data };
}

function registerByAddr(addr) {
  return state.registers.find((item) => item.addr === addr);
}

function registerByTag(tagId) {
  return state.registers.find((item) => item.tag === tagId);
}

function setText(selector, text) {
  const node = $(selector);
  if (node) node.textContent = text;
}

function responseMessage(res, fallback = "Không thể hoàn tất thao tác.") {
  return res?.detail || res?.message || res?.error || fallback;
}

function showToast(message, type = "info", timeout = 4600) {
  let stack = $("#toast-stack");
  if (!stack) {
    stack = document.createElement("div");
    stack.id = "toast-stack";
    stack.className = "toast-stack";
    document.body.appendChild(stack);
  }

  const toast = document.createElement("div");
  toast.className = `toast ${type}`;
  toast.setAttribute("role", type === "error" ? "alert" : "status");

  const marker = document.createElement("span");
  marker.className = "toast-marker";

  const text = document.createElement("span");
  text.textContent = message;

  toast.append(marker, text);
  stack.appendChild(toast);

  const remove = () => {
    toast.classList.add("leaving");
    window.setTimeout(() => toast.remove(), 180);
  };
  window.setTimeout(remove, timeout);
  toast.addEventListener("click", remove);
}

// ── Role Authorization Engine ──────────────────────────────────────
function updateRoleEnforcement() {
  const role = state.userRole;
  
  const avatar = $("#profile-avatar");
  const name = $("#profile-name");
  const badge = $("#role-badge");
  const lockState = $("#control-lock-state");
  const applyBtn = $("#apply-control-btn");
  const authBtnText = $("#auth-btn-text");
  const authBtnIcon = $("#auth-btn-icon");
  const loginModal = $("#login-modal");
  
  if (role === "viewer") {
    if (avatar) { avatar.textContent = "V"; avatar.style.background = "#64748b"; }
    if (name) name.textContent = "Tài khoản Khách";
    if (badge) { badge.textContent = "Chưa xác thực"; badge.style.color = "var(--muted)"; }
    if (lockState) lockState.textContent = "Hệ thống đang khóa, vui lòng đăng nhập";
    if (applyBtn) applyBtn.disabled = true;
    if (authBtnText) authBtnText.textContent = "Đăng nhập hệ thống";
    if (authBtnIcon) authBtnIcon.setAttribute("data-lucide", "log-in");
    state.controlEnabled = false;
    
    // Enforce login immediately if unauthenticated
    if (loginModal) loginModal.classList.remove("hidden");
  } else if (role === "technician") {
    if (avatar) { avatar.textContent = "T"; avatar.style.background = "#f59e0b"; }
    if (name) name.textContent = state.userName || "Kỹ thuật viên Trực ban";
    if (badge) { badge.textContent = "Kỹ thuật viên"; badge.style.color = "var(--amber)"; }
    if (lockState) lockState.textContent = "Được phép điều khiển thiết bị phụ trợ (Chặn điều hòa & cài đặt ngưỡng)";
    if (applyBtn) applyBtn.disabled = false;
    if (authBtnText) authBtnText.textContent = "Đăng xuất";
    if (authBtnIcon) authBtnIcon.setAttribute("data-lucide", "log-out");
    state.controlEnabled = true;
  } else {
    if (avatar) { avatar.textContent = "A"; avatar.style.background = "var(--primary)"; }
    if (name) name.textContent = state.userName || "Admin Hệ thống";
    if (badge) { badge.textContent = "Quản trị hệ thống"; badge.style.color = "var(--green)"; }
    if (lockState) lockState.textContent = "Toàn quyền điều khiển thiết bị và cấu hình ngưỡng tự động";
    if (applyBtn) applyBtn.disabled = false;
    if (authBtnText) authBtnText.textContent = "Đăng xuất";
    if (authBtnIcon) authBtnIcon.setAttribute("data-lucide", "log-out");
    state.controlEnabled = true;
  }
  
  if (typeof lucide !== 'undefined') lucide.createIcons();

  // Re-render controls to reflect disabled inputs
  renderControlRoom();
}

// ── Offline Warning and Live Card Gray-Out Helper ────────────────
function applyOfflineHandling(online) {
  // Update Offline Warning Banner
  const offlineBanner = $("#plc-offline-banner");
  if (offlineBanner) {
    offlineBanner.style.display = online ? "none" : "flex";
  }

  // Visually gray out HMI panels showing live readings if offline (stale data indication)
  const livePanels = document.querySelectorAll(".workspace article.plc-card, .workspace .tool-panel, .workspace .kpi-item-card");
  livePanels.forEach(panel => {
    panel.style.opacity = online ? "1" : "0.55";
    panel.style.transition = "opacity 0.3s ease";
    panel.style.pointerEvents = online ? "auto" : "none";
  });

  // Lock out control writes on apply bar if offline
  const applyBtn = $("#apply-control-btn");
  if (applyBtn) {
    if (!online) {
      applyBtn.disabled = true;
      applyBtn.title = "Không thể gửi thay đổi khi mất kết nối PLC!";
      applyBtn.style.opacity = "0.5";
    } else {
      applyBtn.disabled = state.userRole === "viewer";
      applyBtn.title = "";
      applyBtn.style.opacity = state.userRole === "viewer" ? "0.5" : "1";
    }
  }
}


// ── Render Dashboard Overview Tab ─────────────────────────────────
function renderOverview() {
  const overview = state.overview;
  if (!overview) return;

  // Connection State
  const online = Boolean(overview.plc?.online);
  $("#side-online-dot").classList.toggle("online", online);
  setText("#side-status-text", online ? "Đang kết nối" : "Mất kết nối");
  setText("#side-status-sub", overview.plc?.latest_cycle?.timestamp ? `Cập nhật ${timeAgo(overview.plc.latest_cycle.timestamp)} trước` : "Chưa có chu kỳ");
  setText("#last-sync", `Cập nhật: ${new Date().toLocaleTimeString("vi-VN")}`);

  // Apply centralized offline handling visual states
  applyOfflineHandling(online);

  // Fetch actual S7-1200 values from registers block according to new CSV specifications
  const regRoomTemp = registerByTag("ROOM_TEMP");       // TT01 - Nhiệt độ phòng
  const regAc1VentTemp = registerByTag("AC1_VENT_TEMP");   // TT02 - Nhiệt độ cửa gió AC#1
  const regAc2VentTemp = registerByTag("AC2_VENT_TEMP");   // TT03 - Nhiệt độ cửa gió AC#2
  const regRackTemp = registerByTag("RACK_TEMP");      // TT04 - Nhiệt độ tủ Rack/Rectifier
  const regOutdoorTemp = registerByTag("OUTDOOR_TEMP");   // TT05 - Nhiệt độ ngoài trời
  const regRoomHumidity = registerByTag("ROOM_HUM");   // TT01 - Độ ẩm phòng
  const regOutdoorHumidity = registerByTag("OUTDOOR_HUM"); // TT05 - Độ ẩm ngoài trời

  // Security Sensors
  const regDoor = registerByTag("DOOR_STATUS");          // DR01 - Trạng thái cửa chính (0=Đóng, 1=Mở)
  const regLeak = registerByTag("LEAK_STATUS");          // WL01 - Rò rỉ nước dàn lạnh (0=Ko, 1=Rò)
  const regSmoke = registerByTag("SMOKE_ALARM");         // SM01 - Cảm biến báo khói (0=Normal, 1=Alarm)

  // Power & Grid
  const regGridStatus = registerByTag("GRID_STATUS");    // PW01 - Trạng thái điện lưới (0=Mất, 1=Có)
  const regRect1Fault = registerByTag("RECT1_FAULT");    // PW04 - Lỗi Rectifier #1 (0=OK, 1=Lỗi)
  const regRect2Fault = registerByTag("RECT2_FAULT");    // PW06 - Lỗi Rectifier #2 (0=OK, 1=Lỗi)
  const regGridVolt = registerByTag("GRID_VOLT");      // Điện áp lưới AC
  const regGridCurr = registerByTag("GRID_CURR");      // Dòng điện lưới AC
  const regBatVolt1 = registerByTag("BAT_VOLT1");      // Điện áp Ắc-quy String 1
  const regBatVolt2 = registerByTag("BAT_VOLT2");      // Điện áp Ắc-quy String 2
  const regBatCurr = registerByTag("BAT_CURR");       // Dòng nạp/xả Ắc-quy
  const regBatTemp = registerByTag("BAT_TEMP");       // Nhiệt độ Ắc-quy
  const regBatSOC = registerByTag("BAT_SOC");        // Dung lượng SOC %
  const regBatRuntime = registerByTag("BAT_RUNTIME");    // Thời gian lưu điện còn lại (phút)

  // Live Ping Watchdogs
  const regPingRouter = registerByTag("PING_ROUTER");    // Trạng thái Ping Router (0=Online, 1=Offline)
  const regPingSwitch = registerByTag("PING_SWITCH");    // Trạng thái Ping Switch PoE (0=Online, 1=Offline)
  const regPingNav = registerByTag("PING_NAV");       // Trạng thái Ping Thiết bị dẫn đường (0=Online, 1=Offline)

  // Map to Room Conditions Card — show '--' when no real PLC data
  setText("#indoor-temp", fmt(regRoomTemp?.scaled));
  setText("#indoor-humidity", fmt(regRoomHumidity?.scaled));
  
  // Render Smart Environment Container
  const envContainer = $("#env-container");
  if (envContainer) {
    const envHtml = [];
    
    // Add outdoor temp/hum
    const outdoorStr = (regOutdoorTemp?.scaled != null && regOutdoorHumidity?.scaled != null)
      ? `${fmt(regOutdoorTemp.scaled)} °C / ${fmt(regOutdoorHumidity.scaled)}%`
      : "-- °C / --%";
    envHtml.push(`
      <div style="display: flex; justify-content: space-between;">
        <span style="color: var(--muted);">Ngoài trời (TT05):</span>
        <strong id="outdoor-temp-val">${outdoorStr}</strong>
      </div>
    `);

    // Add Rack temp
    envHtml.push(`
      <div style="display: flex; justify-content: space-between;">
        <span style="color: var(--muted);">Tủ Rack (TT04):</span>
        <strong id="rack-temp-val" style="color: var(--amber);">${regRackTemp?.scaled != null ? fmt(regRackTemp.scaled) + ' °C' : '-- °C'}</strong>
      </div>
    `);

    // Find all dynamic ENV and AC Vent temps
    const envSensors = state.registers?.filter(r => r.tag?.match(/^(ENV\d+_TEMP|AC\d+_VENT_TEMP)$/)) || [];
    envSensors.forEach(r => {
      envHtml.push(`
        <div style="display: flex; justify-content: space-between;">
          <span style="color: var(--muted);">${r.name}:</span>
          <strong>${r.scaled != null ? fmt(r.scaled) + ' °C' : '-- °C'}</strong>
        </div>
      `);
    });
    
    envContainer.innerHTML = envHtml.join("");
  }

  // ── Safety & Security Indicators ──────────────────────────────────
  const doorOn = Number(regDoor?.raw || 0) === 1;
  const doorBadge = $("#door-badge");
  if (doorBadge) {
    doorBadge.textContent = doorOn ? "ĐỘT NHẬP (MỞ)" : "AN TOÀN (ĐÓNG)";
    doorBadge.style.background = doorOn ? "rgba(239, 68, 68, 0.1)" : "rgba(16, 185, 129, 0.08)";
    doorBadge.style.color = doorOn ? "var(--red)" : "var(--green)";
    const det = $("#door-details");
    if (det) det.textContent = doorOn ? "CẢNH BÁO: Cửa mở trái phép!" : "Cửa chính đóng bình thường";
  }

  const smokeOn = Number(regSmoke?.raw || 0) === 1;
  const smokeBadge = $("#smoke-badge");
  if (smokeBadge) {
    smokeBadge.textContent = smokeOn ? "CÓ KHÓI (HOẢ HOẠN)" : "AN TOÀN";
    smokeBadge.style.background = smokeOn ? "rgba(239, 68, 68, 0.1)" : "rgba(16, 185, 129, 0.08)";
    smokeBadge.style.color = smokeOn ? "var(--red)" : "var(--green)";
    const smokeDet = $("#smoke-details");
    if (smokeDet) smokeDet.textContent = smokeOn ? "CỰC KỲ NGUY HIỂM: Khói trong trạm!" : "Không phát hiện khói";
  }

  const leakOn = Number(regLeak?.raw || 0) === 1;
  const leakBadge = $("#leak-badge");
  if (leakBadge) {
    leakBadge.textContent = leakOn ? "RÒ NƯỚC!" : "BÌNH THƯỜNG";
    leakBadge.style.background = leakOn ? "rgba(239, 68, 68, 0.1)" : "rgba(16, 185, 129, 0.08)";
    leakBadge.style.color = leakOn ? "var(--red)" : "var(--green)";
    const leakDet = $("#leak-details");
    if (leakDet) leakDet.textContent = leakOn ? "CẢNH BÁO: Rò rỉ nước ngưng máy lạnh!" : "Hệ thống nước thải sạch sẽ";
  }

  // ── Power System telemetry ────────────────────────────────────────
  const gridOn = regGridStatus?.raw === undefined ? true : Number(regGridStatus.raw) === 1;
  const acGridStatus = $("#ac-grid-status");
  if (acGridStatus) {
    acGridStatus.textContent = gridOn ? "Điện lưới OK" : "MẤT ĐIỆN LƯỚI!";
    acGridStatus.style.background = gridOn ? "rgba(16, 185, 129, 0.08)" : "rgba(239, 68, 68, 0.1)";
    acGridStatus.style.color = gridOn ? "var(--green)" : "var(--red)";
  }

  // Rectifier Statuses
  const rect1Fault = Number(regRect1Fault?.raw || 0) === 1;
  const rect2Fault = Number(regRect2Fault?.raw || 0) === 1;
  setText("#rectifier1-val", rect1Fault ? "LỖI RECTIFIER #1" : `Lưới: ${fmt(regGridVolt?.scaled || 220)}V / ${fmt(regGridCurr?.scaled || 0)}A`);
  setText("#rectifier2-val", rect2Fault ? "LỖI RECTIFIER #2" : "Rectifier #2: Standby");
  if ($("#rectifier1-val")) $("#rectifier1-val").style.color = rect1Fault ? "var(--red)" : "var(--text)";
  if ($("#rectifier2-val")) $("#rectifier2-val").style.color = rect2Fault ? "var(--red)" : "var(--muted)";

  // Battery SOC & Runtime details
  const batterySoc = regBatSOC?.scaled != null ? Math.round(regBatSOC.scaled) : (gridOn ? 100 : 75);
  const batteryVoltStr = regBatVolt1?.scaled != null ? `${fmt(regBatVolt1.scaled)} V` : "-- V";
  setText("#battery-soc-label", `${batterySoc}% / ${batteryVoltStr}`);
  
  if ($("#battery-soc-bar")) {
    $("#battery-soc-bar").style.width = `${Math.min(100, batterySoc)}%`;
    $("#battery-soc-bar").style.background = batterySoc < 35 ? "var(--red)" : (batterySoc < 70 ? "var(--amber)" : "var(--green)");
  }

  // Runtime string
  const runtimeMin = regBatRuntime?.raw != null ? Math.round(regBatRuntime.raw) : (gridOn ? 0 : 220);
  if (gridOn) {
    setText("#battery-runtime", "Đầy (Đang nạp)");
    if ($("#battery-runtime")) $("#battery-runtime").style.color = "var(--green)";
  } else {
    const hours = Math.floor(runtimeMin / 60);
    const mins = runtimeMin % 60;
    setText("#battery-runtime", hours > 0 ? `${hours}h ${mins}m` : `${mins} phút`);
    if ($("#battery-runtime")) $("#battery-runtime").style.color = batterySoc < 35 ? "var(--red)" : "var(--amber)";
  }

  // Battery health details string
  const amp = regBatCurr?.scaled != null ? fmt(regBatCurr.scaled) : "0";
  const batTempStr = regBatTemp?.scaled != null ? `${fmt(regBatTemp.scaled)}°C` : "--°C";
  setText("#battery-discharge", `Vôn String 2: ${regBatVolt2?.scaled != null ? fmt(regBatVolt2.scaled)+'V' : '--'} · Dòng nạp/xả: ${amp}A · Nhiệt độ bình: ${batTempStr}`);

  // ── Live IP Ping Indicators ──────────────────────────────────────
  const routerOff = Number(regPingRouter?.raw || 0) === 1;
  const switchOff = Number(regPingSwitch?.raw || 0) === 1;
  const navOff = Number(regPingNav?.raw || 0) === 1;

  const pingRouterDot = $("#ping-router-status .dot");
  if (pingRouterDot) {
    pingRouterDot.style.background = routerOff ? "var(--red)" : "var(--green)";
    pingRouterDot.style.boxShadow = routerOff ? "0 0 8px var(--red)" : "0 0 8px var(--green)";
  }
  const pingSwitchDot = $("#ping-switch-status .dot");
  if (pingSwitchDot) {
    pingSwitchDot.style.background = switchOff ? "var(--red)" : "var(--green)";
    pingSwitchDot.style.boxShadow = switchOff ? "0 0 8px var(--red)" : "0 0 8px var(--green)";
  }
  const pingNavDot = $("#ping-nav-status .dot");
  if (pingNavDot) {
    pingNavDot.style.background = navOff ? "var(--red)" : "var(--green)";
    pingNavDot.style.boxShadow = navOff ? "0 0 8px var(--red)" : "0 0 8px var(--green)";
  }

  // ── Maintenance Mode Banner handling ──────────────────────────────
  const maintenanceBanner = $("#maintenance-banner");
  if (maintenanceBanner) {
    const isMaint = Boolean(state.maintenance?.enabled);
    maintenanceBanner.style.display = isMaint ? "flex" : "none";
    if (isMaint && state.maintenance.expires_at) {
      // Calculate remaining countdown
      const diffMs = new Date(state.maintenance.expires_at).getTime() - Date.now();
      if (diffMs > 0) {
        const secs = Math.floor(diffMs / 1000) % 60;
        const mins = Math.floor(diffMs / 60000) % 60;
        const hours = Math.floor(diffMs / 3600000);
        const timerStr = [hours, mins, secs].map(v => String(v).padStart(2, "0")).join(":");
        setText("#maintenance-banner-details", `Bypass toàn bộ cảnh báo đột nhập cửa ra vào ngoài giờ · Tự động phục hồi về AUTO sau: ${timerStr}`);
      } else {
        setText("#maintenance-banner-details", "Bảo trì hết hạn · Đang tự động chuyển sang chế độ an toàn!");
      }
    }
  }

  // ── Smart Container: Active Equipment Grid ─────────────────────────────────────────
  const activeDevices = [];

  // Dynamically find ACs, Fans, and Pumps
  const controlTags = state.registers?.filter(r => r.tag?.match(/^(AC\d+|FAN\d+|PUMP\d+)_CTRL$/)) || [];
  controlTags.forEach(ctrl => {
    const isRunning = Boolean(ctrl.raw);
    let label = ctrl.name;
    let desc = isRunning ? "Đang chạy" : "Standby (Tắt)";
    
    if (ctrl.tag.startsWith("AC")) {
      const num = ctrl.tag.match(/\d+/)[0];
      const ventReg = registerByTag(`AC${num}_VENT_TEMP`);
      const ventStr = ventReg?.scaled != null ? `${fmt(ventReg.scaled)} °C` : "--";
      desc = isRunning ? `Đang chạy · Gió ${ventStr}` : "Standby (Tắt)";
      label = `Điều hòa AC#${num}`;
    } else if (ctrl.tag.startsWith("FAN")) {
      const num = ctrl.tag.match(/\d+/)[0];
      label = `Quạt hút FAN#${num}`;
    }

    activeDevices.push({
      label: label,
      running: isRunning,
      desc: desc,
      type: ctrl.tag.startsWith("AC") || ctrl.tag.startsWith("FAN") ? "fan" : "led"
    });
  });

  const humidifierCtrl = Boolean(registerByAddr(87)?.raw);
  const lampCtrl = Boolean(registerByAddr(88)?.raw);
  activeDevices.push({ label: "Máy hút ẩm", running: humidifierCtrl, desc: humidifierCtrl ? "Đang hút ẩm" : "Tắt", type: "led" });
  activeDevices.push({ label: "Đèn trạm", running: lampCtrl, desc: lampCtrl ? "Đang sáng" : "Tắt", type: "led" });
  
  const runningCount = activeDevices.filter(d => d.running).length;
  setText("#active-devices-summary", `${runningCount}/${activeDevices.length} thiết bị hoạt động`);
  
  const deviceGrid = $("#shelter-device-grid");
  if (deviceGrid) deviceGrid.innerHTML = activeDevices.map(d => `
    <article class="device-tile ${d.running ? "running" : ""}">
      <div class="device-top">
        <span class="device-name">${d.label}</span>
        ${d.type === "fan"
          ? `<span class="fan-icon ${d.running ? "spin" : ""}"><i data-lucide="fan" style="width:16px;height:16px;"></i></span>`
          : `<span class="led ${d.running ? "running" : ""}"></span>`}
      </div>
      <div class="device-value">${d.desc}</div>
    </article>
  `).join("");
  if (typeof lucide !== 'undefined') lucide.createIcons();

  // ── Update Dynamic SCADA KPI Ribbon ──────────────────────────────
  const kpiPlc = $("#kpi-plc-status");
  if (kpiPlc) {
    kpiPlc.textContent = online ? "Kết nối OK (502)" : "Mất kết nối";
    kpiPlc.style.color = online ? "var(--green)" : "var(--red)";
  }
  
  const kpiTemp = $("#kpi-avg-temp");
  if (kpiTemp) {
    kpiTemp.textContent = regRoomTemp?.scaled ? `${fmt(regRoomTemp.scaled)} °C` : "-- °C";
  }
  
  const kpiBattery = $("#kpi-battery-soc");
  if (kpiBattery) {
    if (!gridOn) {
      kpiBattery.textContent = `${batterySoc}% (Mất điện lưới)`;
      kpiBattery.style.color = batterySoc < 35 ? "var(--red)" : "var(--amber)";
    } else {
      kpiBattery.textContent = `${batterySoc}% (Đang sạc)`;
      kpiBattery.style.color = "var(--green)";
    }
  }
  
  const kpiAlarm = $("#kpi-alarm-count");
  if (kpiAlarm) {
    const faultCount = (smokeOn ? 1 : 0) + (leakOn ? 1 : 0) + (doorOn ? 1 : 0) + (rect1Fault ? 1 : 0) + (rect2Fault ? 1 : 0);
    if (faultCount > 0) {
      kpiAlarm.textContent = `${faultCount} Sự Cố!`;
      kpiAlarm.style.color = "var(--red)";
    } else {
      kpiAlarm.textContent = "An toàn (0)";
      kpiAlarm.style.color = "var(--green)";
    }
  }
}

// ── Render Control Room Tab ───────────────────────────────────────
// ── Render Control Room Tab ───────────────────────────────────────
function renderControlRoom() {
  if (!state.registers.length) return;
  
  const role = state.userRole;
  
  // Render AC switches in Control Room
  const acControls = state.registers?.filter(r => r.tag?.match(/^AC\d+_CTRL$/)) || [];
  $("#ac-switches-stack").innerHTML = acControls.map(reg => {
    const on = Number(reg.raw || 0) === 1;
    const disabled = role !== "admin";
    
    return `
      <div style="border: 1px solid var(--line); border-radius: var(--radius-md); padding: 14px; background: rgba(255,255,255,0.4); display: flex; align-items: center; justify-content: space-between; opacity: ${disabled ? 0.6 : 1};">
        <div>
          <strong style="display:block; font-size:14px;">${reg.name}</strong>
          <small style="color:var(--muted); font-size:11.5px;">Register ${reg.addr}${reg.note ? ' · ' + reg.note.trim() : ''}</small>
        </div>
        <button class="switch-row draft-control" data-addr="${reg.addr}" data-kind="bool" type="button" aria-pressed="${on}" ${disabled ? "disabled" : ""} style="border:none; padding:0; background:none; min-height:auto; cursor: ${disabled ? "not-allowed" : "pointer"};">
          <span class="switch ${on ? "checked" : ""}"></span>
        </button>
      </div>
    `;
  }).join("");

  // Render Auxiliary Switches stack
  const auxControls = state.registers?.filter(r => r.tag?.match(/^(FAN\d+|PUMP\d+)_CTRL$/)) || [];
  
  // Also add any other legacy addresses if they exist but weren't tagged yet (for fallback safety)
  if (auxControls.length === 0) {
     [87, 88].forEach(addr => {
       const r = registerByAddr(addr);
       if (r && !r.tag) auxControls.push(r);
     });
  }

  $("#aux-switches-stack").innerHTML = auxControls.map(reg => {
    const on = Number(reg.raw || 0) === 1;
    const disabled = role === "viewer"; // Technicians and admins can control auxiliary
    
    return `
      <div style="border: 1px solid var(--line); border-radius: var(--radius-md); padding: 14px; background: rgba(255,255,255,0.4); display: flex; align-items: center; justify-content: space-between; opacity: ${disabled ? 0.6 : 1};">
        <div>
          <strong style="display:block; font-size:14px;">${reg.name}</strong>
          <small style="color:var(--muted); font-size:11.5px;">Register ${reg.addr}${reg.note ? ' · ' + reg.note.trim() : ''}</small>
        </div>
        <button class="switch-row draft-control" data-addr="${reg.addr}" data-kind="bool" type="button" aria-pressed="${on}" ${disabled ? "disabled" : ""} style="border:none; padding:0; background:none; min-height:auto; cursor: ${disabled ? "not-allowed" : "pointer"};">
          <span class="switch ${on ? "checked" : ""}"></span>
        </button>
      </div>
    `;
  }).join("");

  // Render Threshold parameters (Ngưỡng 120-126)
  const disabledThreshold = role !== "admin"; // Only ADMIN can change thresholds!
  
  $("#shelter-threshold-controls").innerHTML = `
    <div style="display:grid; grid-template-columns: 1fr 1fr; gap:10px; opacity: ${disabledThreshold ? 0.65 : 1}; margin-bottom: 10px;">
      <label class="field-label">
        Ngưỡng BẬT AC#1 (°C) [R120]
        <input class="draft-control" data-addr="120" data-kind="scaled" type="number" min="0" max="100" step="0.1" value="${fmt(registerByAddr(120)?.scaled ?? 25.0)}" ${disabledThreshold ? "disabled" : ""}>
      </label>
      <label class="field-label">
        Ngưỡng TẮT AC#1 (°C) [R123]
        <input class="draft-control" data-addr="123" data-kind="scaled" type="number" min="0" max="100" step="0.1" value="${fmt(registerByAddr(123)?.scaled ?? 22.0)}" ${disabledThreshold ? "disabled" : ""}>
      </label>
    </div>
    <div style="display:grid; grid-template-columns: 1fr 1fr; gap:10px; opacity: ${disabledThreshold ? 0.65 : 1}; margin-bottom: 10px;">
      <label class="field-label">
        Ngưỡng BẬT AC#2 (°C) [R121]
        <input class="draft-control" data-addr="121" data-kind="scaled" type="number" min="0" max="100" step="0.1" value="${fmt(registerByAddr(121)?.scaled ?? 28.0)}" ${disabledThreshold ? "disabled" : ""}>
      </label>
      <label class="field-label">
        Ngưỡng TẮT AC#2 (°C) [R122]
        <input class="draft-control" data-addr="122" data-kind="scaled" type="number" min="0" max="100" step="0.1" value="${fmt(registerByAddr(122)?.scaled ?? 24.0)}" ${disabledThreshold ? "disabled" : ""}>
      </label>
    </div>
    <div style="display:grid; grid-template-columns: 1fr 1fr; gap:10px; opacity: ${disabledThreshold ? 0.65 : 1}; margin-bottom: 10px;">
      <label class="field-label">
        Bật Hút Ẩm (%RH) [R124]
        <input class="draft-control" data-addr="124" data-kind="scaled" type="number" min="0" max="100" step="0.1" value="${fmt(registerByAddr(124)?.scaled ?? 65.0)}" ${disabledThreshold ? "disabled" : ""}>
      </label>
      <label class="field-label">
        Tắt Hút Ẩm (%RH) [R125]
        <input class="draft-control" data-addr="125" data-kind="scaled" type="number" min="0" max="100" step="0.1" value="${fmt(registerByAddr(125)?.scaled ?? 55.0)}" ${disabledThreshold ? "disabled" : ""}>
      </label>
    </div>
    <div style="display:grid; grid-template-columns: 1fr; gap:10px; opacity: ${disabledThreshold ? 0.65 : 1};">
      <label class="field-label">
        Ngưỡng Điện Áp Thấp Bình (V) [R126]
        <input class="draft-control" data-addr="126" data-kind="scaled" type="number" min="0" max="100" step="0.1" value="${fmt(registerByAddr(126)?.scaled ?? 46.0)}" ${disabledThreshold ? "disabled" : ""}>
      </label>
    </div>
  `;

  // Bind change listeners to draft control nodes
  $$(".draft-control").forEach((node) => {
    if (node.tagName === "BUTTON") {
      node.addEventListener("click", onDraftChange);
    } else {
      node.addEventListener("input", onDraftChange);
      node.addEventListener("change", onDraftChange);
    }
  });

  // Re-apply offline visual states if PLC connection is lost
  applyOfflineHandling(Boolean(state.overview?.plc?.online));
  const maintenanceBtn = $("#maintenance-mode-btn");
  if (maintenanceBtn) {
    const active = Boolean(state.maintenance?.enabled);
    maintenanceBtn.textContent = active ? "TẮT BẢO TRÌ" : "BẬT BẢO TRÌ";
    maintenanceBtn.style.borderColor = active ? "var(--red)" : "var(--primary)";
    maintenanceBtn.style.color = active ? "var(--red)" : "var(--primary)";
  }
}

function onDraftChange(event) {
  const target = event.currentTarget;
  const addr = Number(target.dataset.addr);
  const kind = target.dataset.kind;
  const register = registerByAddr(addr);
  if (!register) return;

  // Lock checks based on role
  if (state.userRole === "viewer") {
    showToast("Quyền vận hành Khách chỉ được phép xem. Vui lòng đăng nhập bằng tài khoản Technician hoặc Admin.", "warning");
    return;
  }
  
  // Technician cannot toggle AC relays (85, 86), Router/Switch resets (89, 90) or edit thresholds (120-126)
  if (state.userRole === "technician" && (addr === 85 || addr === 86 || addr === 89 || addr === 90 || addr >= 120)) {
    showToast("Technician không được phép điều khiển điều hòa chính, reset Router/Switch hoặc chỉnh ngưỡng. Cần quyền Admin.", "warning");
    return;
  }

  let scaled;
  let raw;

  if (kind === "bool") {
    const current = target.getAttribute("aria-pressed") === "true";
    const next = !current;
    target.setAttribute("aria-pressed", String(next));
    target.querySelector(".switch").classList.toggle("checked", next);
    raw = next ? 1 : 0;
    scaled = raw;
  } else {
    scaled = Number(target.value);
    raw = scaledToRaw(register, scaled);
  }

  const oldRaw = register.raw;
  if (Number(oldRaw) === Number(raw)) {
    state.drafts.delete(addr);
  } else {
    state.drafts.set(addr, {
      addr,
      name: register.name,
      old_raw: oldRaw,
      old_scaled: register.scaled,
      raw,
      scaled,
      unit: register.unit,
    });
  }

  $("#apply-control-btn").textContent = state.drafts.size
    ? `Ghi ${state.drafts.size} thay đổi`
    : "Ghi thay đổi";
}

function scaledToRaw(register, value) {
  const scale = Number(register.scale || 1);
  return Math.round(Number(value) * scale);
}

function openModal() {
  const changes = Array.from(state.drafts.values());
  $("#modal-changes").innerHTML = changes.length
    ? changes.map((item) => `
        <div class="modal-change" style="border-bottom:1px solid var(--line); padding:8px 0; font-family:'Inter'; text-align:left;">
          <strong>Register ${item.addr} · ${item.name}</strong><br>
          <span style="color:var(--primary); font-weight:700;">${fmt(item.old_scaled)} ${item.unit || ""} → ${fmt(item.scaled)} ${item.unit || ""}</span>
        </div>
      `).join("")
    : '<div class="modal-change">Không có thay đổi nào được tạo.</div>';

  $("#modal-copy").textContent = "Xác nhận ghi các giá trị điều khiển thiết bị xuống trạm PLC S7-1200?";

  const confirmBtn = $("#modal-confirm");
  const cancelBtn = $("#modal-cancel");
  confirmBtn.style.display = "block";
  confirmBtn.disabled = false;
  confirmBtn.textContent = "Xác nhận ghi";
  cancelBtn.textContent = "Hủy";

  $("#confirm-modal").classList.remove("hidden");
}

function closeModal() {
  $("#confirm-modal").classList.add("hidden");
}

async function confirmControlWrite() {
  const changes = Array.from(state.drafts.values());
  if (!changes.length) return;

  const confirmBtn = $("#modal-confirm");
  const cancelBtn = $("#modal-cancel");

  confirmBtn.disabled = true;
  confirmBtn.textContent = "Đang ghi...";

  try {
    const result = await postJson("/api/control/write", { confirm: true, changes });
    if (result.ok) {
      const ids = (result.results || []).map((item) => item.command_id).filter(Boolean);
      $("#modal-copy").textContent = "Đã xếp hàng lệnh điều khiển qua MQTT. Trạng thái thực thi sẽ cập nhật khi PLC phản hồi.";
      $("#modal-changes").innerHTML = ids.length
        ? `<div class="modal-change">Command ID: ${ids.join(", ")}</div>`
        : "";
      state.drafts.clear();
      $("#apply-control-btn").textContent = "Ghi thay đổi";
      confirmBtn.style.display = "none";
      cancelBtn.textContent = "Đóng";
      await refreshAll();
    } else {
      $("#modal-copy").textContent = `Lỗi: ${result.message || result.error || "Ghi thất bại"}`;
      confirmBtn.disabled = false;
      confirmBtn.textContent = "Xác nhận ghi";
    }
  } catch (error) {
    $("#modal-copy").textContent = `Lỗi kết nối: ${error.message}`;
    confirmBtn.disabled = false;
    confirmBtn.textContent = "Xác nhận ghi";
  }
}

// ── Searchable Registers Table ─────────────────────────────────────
function renderRegistersTable() {
  const search = $("#register-search").value.trim().toLowerCase();
  const group = $("#register-group-filter").value;
  const rows = state.registers.filter((r) => {
    const matchesText = !search || String(r.addr).includes(search) || r.name.toLowerCase().includes(search);
    
    // Group filter adaptation
    let matchesGroup = true;
    if (group === "sensor") matchesGroup = r.addr >= 0 && r.addr <= 84;
    else if (group === "control") matchesGroup = r.addr >= 85 && r.addr <= 119;
    else if (group === "threshold") matchesGroup = r.addr >= 120 && r.addr <= 135;
    
    return matchesText && matchesGroup;
  });

  $("#register-count").textContent = `${rows.length} / ${state.registers.length}`;
  $("#register-table-body").innerHTML = rows.map((r) => `
    <tr>
      <td style="font-weight:700;">${r.addr}</td>
      <td style="text-align:left;">${r.name}</td>
      <td>${r.raw ?? "--"}</td>
      <td style="font-weight:700; color:var(--primary);">${r.scaled === null || r.scaled === undefined ? "--" : fmt(r.scaled)}</td>
      <td>${r.unit || ""}</td>
      <td><span class="access-pill ${r.access}">${r.access}</span></td>
      <td>${timeAgo(r.updated_at)}</td>
    </tr>
  `).join("");
}

function renderSensorHealth() {
  const counts = state.sensors.reduce((acc, item) => {
    acc[item.status] = (acc[item.status] || 0) + 1;
    return acc;
  }, {});
  setText("#sensor-health-summary", `OK ${counts.ok || 0} · Warn ${counts.warning || 0} · Off ${counts.offline || 0}`);
  $("#sensor-health-list").innerHTML = state.sensors.map((item) => `
    <div class="health-row" style="display:flex; align-items:center; justify-content:space-between; border-bottom:1px solid var(--line); padding:6px 0; font-size:13px;">
      <strong style="width:40px;">${item.addr}</strong>
      <span style="flex:1; text-align:left; text-overflow:ellipsis; overflow:hidden; white-space:nowrap;" title="${item.name}">${item.name}</span>
      <span class="status-pill ${item.status}" style="font-size:10.5px; font-weight:700; text-transform:uppercase;">${item.status}</span>
    </div>
  `).join("");
}

function renderAlarmList() {
  const list = $("#active-alarm-list");
  if (!list) return;
  const alarms = state.activeAlarms || [];
  setText("#active-alarm-summary", `${alarms.length} active`);
  list.innerHTML = alarms.length ? alarms.map((alarm) => `
    <div class="health-row" style="border-bottom:1px solid var(--line); padding:8px 0; font-size:13px;">
      <strong style="display:block;">${alarm.severity} · ${alarm.title}</strong>
      <span style="display:block; color:var(--muted); margin-top:3px;">${alarm.message || ""}</span>
      <small style="display:block; color:var(--muted); margin-top:3px;">${timeAgo(alarm.last_seen)} · ${alarm.acked_at ? "acked" : "unacked"}</small>
    </div>
  `).join("") : `<div style="color:var(--muted); font-size:13px;">Khong co alarm dang hoat dong.</div>`;
}

function renderSeriesPicker() {
  const candidates = [5, 0, 4, 3, 1, 2] // Indoor Humid (5), Indoor Temp (0), Outdoor Temp (4), Rack Temp (3), AC1 Vent (1), AC2 Vent (2)
    .map((addr) => registerByAddr(addr))
    .filter(Boolean);
    
  $("#series-picker").innerHTML = candidates.map((r, index) => `
    <button class="series-pill ${state.selectedSeries.includes(r.addr) ? "active" : ""}" data-addr="${r.addr}" type="button" style="--color:${chartColors[index % chartColors.length]};">
      <span class="indicator-dot"></span>
      ${r.addr} · ${r.name}
    </button>
  `).join("");
  
  $$(".series-pill").forEach((button) => {
    button.addEventListener("click", async () => {
      const addr = Number(button.dataset.addr);
      if (state.selectedSeries.includes(addr)) {
        state.selectedSeries = state.selectedSeries.filter((value) => value !== addr);
      } else {
        state.selectedSeries.push(addr);
      }
      renderSeriesPicker();
      await loadhistory();
    });
  });
}

async function loadhistory() {
  const addrs = state.selectedSeries.length ? state.selectedSeries.join(",") : "0";
  state.history = await getJson(`/api/history?range=${encodeURIComponent(state.activeRange)}&addrs=${encodeURIComponent(addrs)}`);
  drawChart();
}

// ── Draw Professional Dark-themed Historical SCADA Line Chart ────
function drawChart() {
  const canvas = $("#history-chart");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");
  
  // Bộ phân tách thời gian naive ISO tương thích cao với tất cả trình duyệt và hệ điều hành
  function parseTimestamp(ts) {
    if (!ts) return NaN;
    // Bỏ phần microsecond để tránh lỗi phân tích ở các phiên bản Safari/IE/Edge cũ
    let clean = ts;
    if (ts.includes("T")) {
      const parts = ts.split(".");
      clean = parts[0]; // chỉ lấy phần giây trở về trước
    }
    let t = new Date(clean).getTime();
    if (!Number.isFinite(t)) {
      // Dự phòng thay thế chữ T thành dấu cách
      t = new Date(ts.replace("T", " ")).getTime();
    }
    return t;
  }

  const rect = canvas.getBoundingClientRect();
  // Khắc phục lỗi tab ẩn (display: none) làm width/height bằng 0
  const width = rect.width || Number(canvas.getAttribute("width")) || 1200;
  const height = rect.height || Number(canvas.getAttribute("height")) || 420;
  const ratio = window.devicePixelRatio || 1;

  // Điều chỉnh tỷ lệ Canvas thực tế so với CSS layout để biểu đồ sắc nét High-Definition (Retina DPI)
  canvas.width = Math.floor(width * ratio);
  canvas.height = Math.floor(height * ratio);
  canvas.style.width = width + "px";
  canvas.style.height = height + "px";
  
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);

  const pad = { left: 54, right: 18, top: 24, bottom: 42 };
  ctx.clearRect(0, 0, width, height);

  // Background Fill - Premium Charcoal/Slate Blue matching SCADA HMI
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, width, height);

  const series = state.history?.series || [];
  const points = series.flatMap((s) => s.points.map((p) => ({
    ...p,
    time: parseTimestamp(p.timestamp),
    value: Number(p.scaled),
  }))).filter((p) => Number.isFinite(p.time) && Number.isFinite(p.value));

  // Grid Lines
  ctx.strokeStyle = "rgba(15, 23, 42, 0.06)";
  ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i += 1) {
    const y = pad.top + ((height - pad.top - pad.bottom) / 4) * i;
    ctx.beginPath();
    ctx.moveTo(pad.left, y);
    ctx.lineTo(width - pad.right, y);
    ctx.stroke();
  }

  if (!points.length) {
    ctx.fillStyle = "#8ea0b2";
    ctx.font = "14px 'Inter'";
    ctx.fillText("Chưa có dữ liệu lịch sử trong dải lọc này", pad.left + 20, height / 2);
    return;
  }

  const minTime = Math.min(...points.map((p) => p.time));
  const maxTime = Math.max(...points.map((p) => p.time));
  const minValue = Math.min(...points.map((p) => p.value));
  const maxValue = Math.max(...points.map((p) => p.value));
  const valueSpan = Math.max(1, maxValue - minValue);
  const timeSpan = Math.max(1, maxTime - minTime);
  const plotWidth = width - pad.left - pad.right;
  const plotHeight = height - pad.top - pad.bottom;

  function x(time) {
    return pad.left + ((time - minTime) / timeSpan) * plotWidth;
  }

  function y(value) {
    return pad.top + (1 - ((value - minValue) / valueSpan)) * plotHeight;
  }

  ctx.fillStyle = "#475569";
  ctx.font = "11px 'JetBrains Mono'";
  ctx.fillText(fmt(maxValue), 10, pad.top + 4);
  ctx.fillText(fmt(minValue), 10, height - pad.bottom);
  ctx.fillText(new Date(minTime).toLocaleTimeString("vi-VN"), pad.left, height - 14);
  ctx.fillText(new Date(maxTime).toLocaleTimeString("vi-VN"), width - 96, height - 14);

  series.forEach((s, index) => {
    const color = chartColors[index % chartColors.length];
    const valid = s.points
      .map((p) => ({ time: parseTimestamp(p.timestamp), value: Number(p.scaled) }))
      .filter((p) => Number.isFinite(p.time) && Number.isFinite(p.value));
    if (!valid.length) return;

    ctx.strokeStyle = color;
    ctx.lineWidth = 2.5;
    ctx.beginPath();
    valid.forEach((p, pointIndex) => {
      const px = x(p.time);
      const py = y(p.value);
      if (pointIndex === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    });
    ctx.stroke();

    ctx.fillStyle = color;
    valid.forEach((p) => {
      ctx.beginPath();
      ctx.arc(x(p.time), y(p.value), 3, 0, Math.PI * 2);
      ctx.fill();
    });
  });
}

function exporthistoryCsv() {
  const rows = [["addr", "name", "timestamp", "raw", "scaled"]];
  (state.history?.series || []).forEach((series) => {
    series.points.forEach((point) => {
      rows.push([series.addr, series.name, point.timestamp, point.raw, point.scaled]);
    });
  });
  const body = rows.map((row) => row.map((cell) => `"${String(cell ?? "").replaceAll('"', '""')}"`).join(",")).join("\n");
  const blob = new Blob([body], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `smart-shelter-history-${state.activeRange}.csv`;
  link.click();
  URL.revokeObjectURL(url);
}

async function toggleMaintenance() {
  if (state.userRole === "viewer") {
    showToast("Viewer không có quyền bật/tắt chế độ bảo trì.", "warning");
    return;
  }
  const nextEnabled = !(state.maintenance && state.maintenance.enabled);
  const res = await postJson("/api/maintenance", {
    enabled: nextEnabled,
    duration_minutes: 240,
    note: "Operator toggled maintenance from HMI"
  });
  if (!res.ok) {
    showToast("Không thể cập nhật chế độ bảo trì: " + responseMessage(res), "error");
    return;
  }
  state.maintenance = res.maintenance;
  await refreshAll();
  showToast(nextEnabled ? "Đã bật chế độ bảo trì trong 4 giờ." : "Đã tắt chế độ bảo trì.", "success");
}

// ── Bind Interactive Actions ──────────────────────────────────────
function bindEvents() {
  $$(".tab-button").forEach((button) => {
    button.addEventListener("click", () => {
      const tab = button.dataset.tab;
      $$(".tab-button").forEach((node) => node.classList.toggle("active", node === button));
      $$(".tab-panel").forEach((panel) => panel.classList.toggle("active", panel.id === tab));
      setText("#page-title", pageTitles[tab] || tab);
      if (tab === "analytics") drawChart();
    });
  });

  // Role selector event
  const userRoleEl = $("#user-role");
  if (userRoleEl) {
    userRoleEl.addEventListener("change", updateRoleEnforcement);
  }

  // Maintenance & Watchdog Quick actions
  const maintenanceBtn = $("#maintenance-mode-btn");
  if (maintenanceBtn) {
    maintenanceBtn.addEventListener("click", async () => {
      return toggleMaintenance();
    });
  }

  const watchdogBtn = $("#watchdog-reboot-btn");
  if (watchdogBtn) {
    watchdogBtn.addEventListener("click", async () => {
      if (state.userRole !== "admin") {
        showToast("Chỉ tài khoản Admin mới có quyền reset cứng thiết bị mạng.", "warning");
        return;
      }
      const yes = confirm("Bạn có chắc chắn muốn gửi lệnh ngắt nguồn cứng và khởi động lại cả Router và Switch POE thông qua các tiếp điểm Relay R89 & R90 của PLC S7-1200?");
      if (yes) {
        // Send control write directly for Address 89 & 90 = 1
        const result = await postJson("/api/control/write", {
          confirm: true,
          changes: [
            { addr: 89, value: 1, raw: 1, scaled: 1, name: "Yêu cầu Reset Router" },
            { addr: 90, value: 1, raw: 1, scaled: 1, name: "Yêu cầu Reset Switch" }
          ]
        });
        if (result.ok) {
          showToast("Đã gửi lệnh reset cứng Router & Switch. Relay sẽ tự phục hồi sau 10 giây.", "success");
        } else {
          showToast("Gửi lệnh reset thất bại: " + responseMessage(result), "error");
        }
      }
    });
  }


  // Ack Alarm Banner
  const ackBtn = $("#ack-alarm-btn");
  if (ackBtn) ackBtn.addEventListener("click", async () => {
    state.alarmAcked = true;
    const banner = $("#top-alarm-banner");
    const alarmKey = banner?.dataset?.alarmKey;
    if (alarmKey) await postJson(`/api/alarms/${encodeURIComponent(alarmKey)}/ack`, {});
    if (banner) banner.style.display = "none";
    await refreshAll();
  });

  const refreshBtn = $("#refresh-btn");
  if (refreshBtn) refreshBtn.addEventListener("click", refreshAll);

  const regSearch = $("#register-search");
  if (regSearch) regSearch.addEventListener("input", renderRegistersTable);

  const regFilter = $("#register-group-filter");
  if (regFilter) regFilter.addEventListener("change", renderRegistersTable);

  const applyControlBtn = $("#apply-control-btn");
  if (applyControlBtn) applyControlBtn.addEventListener("click", openModal);

  const modalClose = $("#modal-close");
  if (modalClose) modalClose.addEventListener("click", closeModal);

  const modalCancel = $("#modal-cancel");
  if (modalCancel) modalCancel.addEventListener("click", closeModal);

  const modalConfirm = $("#modal-confirm");
  if (modalConfirm) modalConfirm.addEventListener("click", confirmControlWrite);

  const exportBtn = $("#export-history-btn");
  if (exportBtn) exportBtn.addEventListener("click", exporthistoryCsv);


  $$(".range-button").forEach((button) => {
    button.addEventListener("click", async () => {
      state.activeRange = button.dataset.range;
      $$(".range-button").forEach((node) => node.classList.toggle("active", node === button));
      await loadhistory();
    });
  });

  // Telegram test configuration
  const saveTgBtn = $("#save-tg-btn");
  if (saveTgBtn) {
    saveTgBtn.addEventListener("click", async () => {
      if (state.userRole !== "admin") {
        showToast("Chỉ Admin mới được thay đổi cấu hình cảnh báo.", "warning");
        return;
      }
      const token = $("#alert-tg-token").value.trim();
      const chat_id = $("#alert-tg-chatid").value.trim();
      
      const res = await postJson("/api/alerts/config/save", {
        telegram: { token, chat_id }
      });
      if (res.ok) {
        showToast("Đã lưu cấu hình Telegram Bot.", "success");
      } else {
        showToast(`Lỗi khi lưu cấu hình: ${responseMessage(res)}`, "error");
      }
    });
  }

  const testTgBtn = $("#test-tg-btn");
  if (testTgBtn) {
    testTgBtn.addEventListener("click", async () => {
      const res = await postJson("/api/alerts/test", { channel: "telegram" });
      if (res.ok) {
        showToast("Đã gửi tin nhắn thử nghiệm. Vui lòng kiểm tra Telegram.", "success");
      } else {
        showToast(`Lỗi khi gửi test: ${responseMessage(res)}`, "error");
      }
    });
  }

  // Email test configuration
  const saveEmailBtn = $("#save-email-btn");
  if (saveEmailBtn) {
    saveEmailBtn.addEventListener("click", async () => {
      if (state.userRole !== "admin") {
        showToast("Chỉ Admin mới được thay đổi cấu hình email SMTP.", "warning");
        return;
      }
      const smtp_host = $("#alert-email-host").value.trim();
      const recipient = $("#alert-email-recipient").value.trim();
      
      const res = await postJson("/api/alerts/config/save", {
        email: { smtp_host, recipient }
      });
      if (res.ok) {
        showToast("Đã lưu cấu hình Email SMTP.", "success");
      } else {
        showToast(`Lỗi khi lưu cấu hình: ${responseMessage(res)}`, "error");
      }
    });
  }

  const testEmailBtn = $("#test-email-btn");
  if (testEmailBtn) {
    testEmailBtn.addEventListener("click", async () => {
      const res = await postJson("/api/alerts/test", { channel: "email" });
      if (res.ok) {
        showToast("Đã gửi email thử nghiệm.", "success");
      } else {
        showToast(`Lỗi khi gửi test: ${responseMessage(res)}`, "error");
      }
    });
  }

  window.addEventListener("resize", drawChart);

  // ── Secure Operator Login Modal Events ──────────────────────────
  const loginModal = $("#login-modal");
  const loginForm = $("#login-form");
  const loginUsernameInput = $("#login-username-input");
  const loginPasswordInput = $("#login-password-input");
  const loginError = $("#login-error");

  const authActionBtn = $("#auth-action-btn");
  if (authActionBtn && loginModal && loginError) {
    authActionBtn.addEventListener("click", async () => {
      if (state.userRole !== "viewer") {
        // Logout flow
        try {
          await postJson("/api/auth/logout", {});
        } catch(e) {}
        window.location.reload();
        return;
      }
      // Login flow
      if (loginUsernameInput) loginUsernameInput.value = "";
      if (loginPasswordInput) loginPasswordInput.value = "";
      loginError.style.display = "none";
      loginModal.classList.remove("hidden");
    });
  }

  const closeLoginModal = () => {
    if (loginModal) loginModal.classList.add("hidden");
  };

  if (loginForm) {
    loginForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!loginError) return;
      const username = loginUsernameInput ? loginUsernameInput.value.trim() : "";
      const password = loginPasswordInput ? loginPasswordInput.value : "";

      const res = await postJson("/api/auth/login", { username, password });
      if (!res.ok) {
        loginError.style.display = "block";
        return;
      }
      state.userRole = res.user?.role || "viewer";
      state.userName = res.user?.name || state.userRole;
      state.csrfToken = res.csrf_token || res.user?.csrf_token || "";
      updateRoleEnforcement();
      closeLoginModal();
      await refreshAll();
      if (state.userRole === "admin") await loadalertsConfig();
    });
  }


  // ── High-Definition CCTV Zoom Modal & Switcher Events ─────────────
  const cameraModal = $("#camera-modal");
  const cameraModalStream = $("#camera-modal-stream");
  const zoomBtn = $("#zoom-camera-btn");
  const triggerContainer = $("#cctv-container-trigger");

  // Made global so that other elements (like the Event Gallery) can access it
  window.openCameraZoom = (camId = "cam01", staticPath = null) => {
    if (staticPath) {
      cameraModalStream.src = staticPath;
      const modalTitle = $("#camera-modal h3");
      if (modalTitle) modalTitle.textContent = "HÌNH ẢNH SỰ CỐ AN NINH (SNAPSHOT)";
    } else {
      cameraModalStream.src = `/api/camera/stream?id=${camId}&t=` + Date.now();
      const modalTitle = $("#camera-modal h3");
      const details = getCameraInfo(camId);
      if (modalTitle) modalTitle.textContent = details.title.toUpperCase();
    }
    cameraModal.classList.remove("hidden");
  };

  window.closeCameraZoom = () => {
    cameraModalStream.src = "";
    cameraModal.classList.add("hidden");
  };

  const closeBtn = $("#camera-modal-close");
  if (zoomBtn) {
    zoomBtn.addEventListener("click", () => {
      const activeCam = triggerContainer ? (triggerContainer.dataset.activeCam || "cam01") : "cam01";
      openCameraZoom(activeCam);
    });
  }
  if (triggerContainer) {
    triggerContainer.addEventListener("click", () => {
      const activeCam = triggerContainer.dataset.activeCam || "cam01";
      openCameraZoom(activeCam);
    });
  }
  if (closeBtn) closeBtn.addEventListener("click", closeCameraZoom);

  if (cameraModal) {
    cameraModal.addEventListener("click", (e) => {
      if (e.target === cameraModal) {
        closeCameraZoom();
      }
    });
  }

  // Bind Overview Switcher tag buttons
  $$(".cctv-quick-tag").forEach((btn) => {
    btn.addEventListener("click", () => {
      const camId = btn.dataset.camId;
      const details = getCameraInfo(camId);
      if (!details) return;
      
      if (triggerContainer) triggerContainer.dataset.activeCam = camId;
      
      const mainImg = $("#cctv-main-image");
      if (mainImg) mainImg.src = `/api/camera/stream?id=${camId}`;
      
      setText("#cctv-main-title", details.title);
      setText("#cctv-main-caption", details.caption);
      
      $$(".cctv-quick-tag").forEach((node) => {
        const isActive = node === btn;
        node.classList.toggle("active", isActive);
        node.style.borderColor = isActive ? "var(--primary)" : "var(--line)";
        node.style.background = isActive ? "rgba(37,99,235,0.08)" : "rgba(255,255,255,0.4)";
        node.style.color = isActive ? "var(--primary)" : "var(--muted)";
      });
    });
  });

  // Bind CCTV Tab Grid triggers
  $$(".cctv-grid-trigger").forEach((el) => {
    el.addEventListener("click", () => {
      const camId = el.dataset.camId || "cam01";
      openCameraZoom(camId);
    });
  });
  $$(".cctv-zoom-grid-btn").forEach((el) => {
    el.addEventListener("click", (e) => {
      e.stopPropagation();
      const camId = el.dataset.camId || "cam01";
      openCameraZoom(camId);
    });
  });
}

async function loadalertsConfig() {
  try {
    const config = await getJson("/api/alerts/config");
    if (config.telegram) {
      $("#alert-tg-token").value = config.telegram.token || "";
      $("#alert-tg-chatid").value = config.telegram.chat_id || "";
    }
    if (config.email) {
      $("#alert-email-host").value = config.email.smtp_host || "";
      $("#alert-email-recipient").value = config.email.recipient || "";
    }
  } catch (err) {
    console.error("Lỗi khi tải cấu hình cảnh báo:", err);
  }
}

async function loadSession() {
  try {
    const session = await getJson("/api/auth/session");
    state.userRole = session.user?.role || "viewer";
    state.userName = session.user?.name || state.userRole;
    state.csrfToken = session.csrf_token || session.user?.csrf_token || "";
  } catch (err) {
    state.userRole = "viewer";
    state.userName = "viewer";
    state.csrfToken = "";
  }
  updateRoleEnforcement();
}

function renderActiveAlarms() {
  const banner = $("#top-alarm-banner");
  const details = $("#alarm-banner-details");
  if (!banner) return;
  const alarms = (state.activeAlarms || []).filter((item) => !item.acked_at);
  if (!alarms.length) {
    banner.style.display = "none";
    return;
  }
  const alarm = alarms[0];
  const title = banner.querySelector("h4");
  if (title) title.textContent = `[${alarm.severity}] ${alarm.title}`;
  if (details) {
    const since = alarm.first_seen ? `Phat hien ${timeAgo(alarm.first_seen)} truoc` : "Dang hoat dong";
    details.textContent = `${since} · ${alarm.message || ""}`;
  }
  banner.dataset.alarmKey = alarm.alarm_key;
  banner.style.display = "flex";
}

let cctvInitialized = false;

function renderCameraStatuses(cameraStatus) {
  if (!cameraStatus) return;

  const gridContainer = $("#cctv-grid-container");
  const quickSwitcher = $("#cctv-quick-switcher");

  // Nếu chưa khởi tạo Layout HTML, render động hoàn toàn từ cấu hình cameras
  if (!cctvInitialized && gridContainer && quickSwitcher) {
    cctvInitialized = true;
    
    // 1. Tạo Grid camera động
    gridContainer.innerHTML = Object.keys(cameraStatus).map((cid) => {
      const cam = cameraStatus[cid];
      return `
        <div class="plc-card" style="padding: 16px; display: flex; flex-direction: column; gap: 12px; background: var(--panel); min-height: auto; border: 1px solid var(--line); border-radius: var(--radius-lg); position: relative; transition: all 0.3s ease;">
          <div style="display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid var(--line); padding-bottom: 8px;">
            <strong style="font-size: 12.5px; color: var(--text); font-weight: 700;">${cam.name.toUpperCase()}</strong>
            <div id="cctv-badges-${cid}" style="display: flex; gap: 6px; align-items: center;"></div>
          </div>
          <div class="cctv-grid-trigger" data-cam-id="${cid}" style="width: 100%; aspect-ratio: 16/9; background: #000; border-radius: var(--radius-md); overflow: hidden; border: 1px solid var(--line); position: relative; cursor: zoom-in;" title="Click để phóng to HD">
            <img src="/api/camera/snapshot?id=${cid}" style="width: 100%; height: 100%; object-fit: cover;" alt="${cid} Stream">
            <div style="position: absolute; bottom: 8px; left: 8px; background: rgba(15,23,42,0.8); color: rgba(255,255,255,0.9); padding: 2px 6px; border-radius: 4px; font-size: 9.5px; font-family: 'JetBrains Mono', monospace;">Góc nhìn: ${cam.name.replace(/\s*\(CAM\d+\)/i, "")}</div>
          </div>
          <div style="display: flex; justify-content: space-between; align-items: center; font-size: 11px; color: var(--muted); margin-top: auto; padding-top: 4px;">
            <span id="cctv-desc-${cid}">Đang kết nối...</span>
            <button class="cctv-zoom-grid-btn" data-cam-id="${cid}" style="background: none; border: none; color: var(--primary); font-weight: 700; cursor: pointer; display: flex; align-items: center; gap: 4px; padding: 0;"><i data-lucide="maximize-2" style="width:12px; height:12px;"></i> Phóng to</button>
          </div>
        </div>
      `;
    }).join("");

    // 2. Tạo Quick Switcher Tags động
    const activeCamId = $("#cctv-container-trigger") ? ($("#cctv-container-trigger").dataset.activeCam || "cam01") : "cam01";
    quickSwitcher.innerHTML = Object.keys(cameraStatus).map((cid) => {
      const isActive = cid === activeCamId;
      const label = cid.toUpperCase();
      return `
        <button class="cctv-quick-tag ${isActive ? 'active' : ''}" data-cam-id="${cid}" style="font-size: 10px; font-weight: 700; padding: 4px 6px; border-radius: 6px; border: 1px solid ${isActive ? 'var(--primary)' : 'var(--line)'}; background: ${isActive ? 'rgba(37,99,235,0.08)' : 'rgba(255,255,255,0.4)'}; color: ${isActive ? 'var(--primary)' : 'var(--muted)'}; cursor: pointer; transition: all 0.2s;">${label}</button>
      `;
    }).join("");

    // Bind lại toàn bộ Listener cho các thẻ động vừa tạo
    $$(".cctv-grid-trigger").forEach((el) => {
      el.addEventListener("click", () => {
        const camId = el.dataset.camId || "cam01";
        openCameraZoom(camId);
      });
    });
    $$(".cctv-zoom-grid-btn").forEach((el) => {
      el.addEventListener("click", (e) => {
        e.stopPropagation();
        const camId = el.dataset.camId || "cam01";
        openCameraZoom(camId);
      });
    });

    $$(".cctv-quick-tag").forEach((btn) => {
      btn.addEventListener("click", () => {
        const camId = btn.dataset.camId;
        const details = getCameraInfo(camId);
        if (!details) return;
        
        const triggerContainer = $("#cctv-container-trigger");
        if (triggerContainer) triggerContainer.dataset.activeCam = camId;
        
        const mainImg = $("#cctv-main-image");
        if (mainImg) mainImg.src = `/api/camera/stream?id=${camId}`;
        
        setText("#cctv-main-title", details.title);
        setText("#cctv-main-caption", details.caption);
        
        $$(".cctv-quick-tag").forEach((node) => {
          const isActive = node === btn;
          node.classList.toggle("active", isActive);
          node.style.borderColor = isActive ? "var(--primary)" : "var(--line)";
          node.style.background = isActive ? "rgba(37,99,235,0.08)" : "rgba(255,255,255,0.4)";
          node.style.color = isActive ? "var(--primary)" : "var(--muted)";
        });
      });
    });

    if (typeof lucide !== 'undefined') lucide.createIcons();
  }

  // 3. Cập nhật Badge Trạng thái và Mô tả động cho từng thẻ
  Object.keys(cameraStatus).forEach((cid) => {
    const cam = cameraStatus[cid];
    const motion = cam.motion || {};
    const motionActive = Boolean(motion.enabled && motion.active);
    const badgeContainer = $(`#cctv-badges-${cid}`);
    const descSpan = $(`#cctv-desc-${cid}`);
    
    if (!cam.configured) {
      if (badgeContainer) {
        badgeContainer.innerHTML = `<span class="status-badge" style="font-size: 9px; font-weight: 700; background: rgba(148, 163, 184, 0.1); color: var(--muted); padding: 2px 6px; border-radius: 4px;">CHƯA CẤU HÌNH</span>`;
      }
      if (descSpan) descSpan.textContent = "Chưa cấu hình RTSP URL";
    } else if (!cam.connected) {
      if (badgeContainer) {
        badgeContainer.innerHTML = `<span class="status-badge" style="font-size: 9px; font-weight: 700; background: rgba(239, 68, 68, 0.1); color: var(--red); padding: 2px 6px; border-radius: 4px; animation: pulse 2s infinite;">MẤT KẾT NỐI</span>`;
      }
      if (descSpan) descSpan.textContent = "Mất kết nối";
    } else if (motionActive) {
      if (badgeContainer) {
        const score = Math.round(Number(motion.last_score || 0));
        badgeContainer.innerHTML = `
          <span class="status-badge" style="font-size: 9px; font-weight: 700; background: rgba(245, 158, 11, 0.12); color: var(--amber); padding: 2px 6px; border-radius: 4px;">MOTION ${score}</span>
          <span class="status-badge live" style="font-size: 9px; font-weight: 700; background: rgba(16, 185, 129, 0.1); color: var(--green); padding: 2px 6px; border-radius: 4px;">● LIVE</span>
        `;
      }
      if (descSpan) {
        const when = motion.last_detected ? timeAgo(motion.last_detected) : "--";
        descSpan.textContent = `Phát hiện chuyển động ${when} trước`;
      }
    } else {
      if (badgeContainer) {
        badgeContainer.innerHTML = `
          <span style="font-size: 9px; font-weight: 700; background: rgba(239, 68, 68, 0.1); color: var(--red); padding: 2px 6px; border-radius: 4px; display: flex; align-items: center; gap: 3px;"><span style="width: 5px; height: 5px; border-radius: 50%; background: var(--red); display: inline-block; animation: pulse 1s infinite;"></span>REC</span>
          <span class="status-badge live" style="font-size: 9px; font-weight: 700; background: rgba(16, 185, 129, 0.1); color: var(--green); padding: 2px 6px; border-radius: 4px;">● LIVE</span>
        `;
      }
      if (descSpan) {
        const isFHD = cid === "cam01" || cid === "cam04";
        const resStr = isFHD ? "1920x1080" : "1280x720";
        const fpsStr = isFHD ? "25fps" : "20fps";
        const mbps = isFHD ? "4.5 Mbps" : "2.2 Mbps";
        descSpan.textContent = `Phân giải: ${resStr} · ${fpsStr} · ${mbps}`;
      }
    }
  });

  // 4. Cập nhật Tiêu đề Overview dựa trên lựa chọn active
  const triggerContainer = $("#cctv-container-trigger");
  if (triggerContainer) {
    const activeCamId = triggerContainer.dataset.activeCam || "cam01";
    const cam = cameraStatus[activeCamId];
    const mainTitle = $("#cctv-main-title");
    if (cam && mainTitle) {
      const details = getCameraInfo(activeCamId);
      if (details) {
        if (!cam.configured) {
          mainTitle.textContent = `${details.title} [CHƯA CẤU HÌNH]`;
          mainTitle.style.color = "var(--muted)";
        } else if (!cam.connected) {
          mainTitle.textContent = `${details.title} [MẤT KẾT NỐI]`;
          mainTitle.style.color = "var(--red)";
        } else {
          mainTitle.textContent = details.title;
          mainTitle.style.color = "var(--muted)";
        }
      }
    }
  }
}

async function refreshAll() {
  const [overview, registers, health, alarms, maintenance, cameraStatus] = await Promise.all([
    getJson("/api/overview"),
    getJson("/api/registers/latest"),
    getJson("/api/sensor-health"),
    getJson("/api/alarms/active"),
    getJson("/api/maintenance"),
    getJson("/api/camera/status").catch(() => null),
  ]);

  state.overview = overview;
  state.registers = registers.registers;
  state.sensors = health.sensors;
  state.activeAlarms = alarms.alarms || [];
  state.maintenance = maintenance;
  state.cameras = cameraStatus || {};

  renderOverview();
  renderActiveAlarms();
  renderControlRoom();
  renderRegistersTable();
  renderSensorHealth();
  renderAlarmList();
  renderSeriesPicker();
  renderCameraStatuses(cameraStatus);
  renderEventGallery();
}

async function renderEventGallery() {
  const grid = $("#event-gallery-grid");
  if (!grid) return;
  
  try {
    const res = await getJson("/api/events?limit=24");
    const events = (res.events || []).filter(e => e.payload && e.payload.snapshot_path);
    
    if (!events.length) {
      grid.innerHTML = `
        <div style="grid-column: span 4; text-align: center; color: var(--muted); padding: 40px 24px; font-size: 13px;">
          <i data-lucide="image-off" style="width:24px; height:24px; margin: 0 auto 8px; opacity: 0.5; display:block;"></i>
          Không có sự kiện an ninh nào có hình ảnh lưu trữ
        </div>
      `;
      if (typeof lucide !== 'undefined') lucide.createIcons();
      return;
    }
    
    // Take latest 4 events with snapshots to show on UI
    const displayEvents = events.slice(0, 4);
    
    grid.innerHTML = displayEvents.map(e => `
      <div class="event-gallery-card" style="background: rgba(255,255,255,0.45); border: 1px solid var(--line); border-radius: var(--radius-md); overflow: hidden; display: flex; flex-direction: column; cursor: zoom-in; transition: transform 0.2s, box-shadow 0.2s;" onclick="openCameraZoom(null, '${e.payload.snapshot_path}')" title="Click để phóng to ảnh HD">
        <div style="width: 100%; aspect-ratio: 16/9; background: #000; overflow: hidden; position: relative; border-bottom: 1px solid var(--line);">
          <img src="${e.payload.snapshot_path}" style="width: 100%; height: 100%; object-fit: cover; transition: transform 0.3s;" onmouseover="this.style.transform='scale(1.05)'" onmouseout="this.style.transform='scale(1)'" alt="Event snapshot">
          <span style="position: absolute; top: 8px; right: 8px; font-size: 9px; font-weight: 700; background: rgba(239, 68, 68, 0.95); color: #fff; padding: 2px 6px; border-radius: 4px; text-transform: uppercase; letter-spacing: 0.5px;">
            ${e.title.toUpperCase()}
          </span>
        </div>
        <div style="padding: 12px; display: flex; flex-direction: column; gap: 4px; flex-grow: 1; justify-content: space-between;">
          <div style="font-size: 11.5px; font-weight: 800; color: var(--text); display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; line-height: 1.4;">
            ${e.message || 'Phát hiện sự cố'}
          </div>
          <div style="font-size: 9.5px; color: var(--muted); font-family: 'JetBrains Mono', monospace; display: flex; align-items: center; gap: 4px; margin-top: 6px;">
            <i data-lucide="clock" style="width:10px; height:10px;"></i>
            ${timeAgo(e.timestamp)} trước (${new Date(e.timestamp).toLocaleTimeString('vi-VN')})
          </div>
        </div>
      </div>
    `).join("");
    
    if (typeof lucide !== 'undefined') lucide.createIcons();
  } catch (err) {
    console.error("Lỗi khi tải thư viện ảnh sự kiện:", err);
    grid.innerHTML = `<div style="grid-column: span 4; text-align: center; color: var(--red); padding: 24px; font-size: 13px;">Lỗi tải thư viện ảnh sự kiện</div>`;
  }
}

async function boot() {
  bindEvents();
  await loadSession();
  try {
    await refreshAll();
    if (state.userRole === "admin") await loadalertsConfig();
    await loadhistory();
    setInterval(refreshAll, 10000); // Polling every 10 seconds

    // Vòng lặp cập nhật thông minh ảnh snapshot camera trên lưới (CCTV Grid)
    setInterval(() => {
      const cctvTab = $("#cctv");
      if (cctvTab && cctvTab.classList.contains("active") && state.cameras) {
        const time = Date.now();
        Object.keys(state.cameras).forEach((cid) => {
          const img = $(`img[alt="${cid} Stream"]`);
          if (img) {
            img.src = `/api/camera/snapshot?id=${cid}&t=${time}`;
          }
        });
      }
    }, 4000); // Tải lại ảnh snapshot mỗi 4 giây
  } catch (error) {
    setText("#side-status-text", "Lỗi API");
    setText("#side-status-sub", error.message);
    console.error(error);
  }
}

boot().then(() => {
  if (typeof lucide !== 'undefined') lucide.createIcons();
});
