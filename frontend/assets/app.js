/* silkreel 前端：丝绸米白 + 胭脂粉步骤条 */
(function () {
  const TOKEN_KEY = "silkreel_token";
  const USER_KEY = "silkreel_user";

  function token() {
    return localStorage.getItem(TOKEN_KEY) || "";
  }

  function authHeaders() {
    const t = token();
    return t ? { Authorization: "Bearer " + t } : {};
  }

  function saveSession(data) {
    localStorage.setItem(TOKEN_KEY, data.token);
    localStorage.setItem(USER_KEY, JSON.stringify(data.user || {}));
  }

  function clearSession() {
    localStorage.removeItem(TOKEN_KEY);
    localStorage.removeItem(USER_KEY);
    window.location.href = "/login.html";
  }

  function requireAuth() {
    if (!token()) {
      window.location.href = "/login.html";
      return false;
    }
    return true;
  }

  async function api(path, options) {
    const opts = Object.assign({ headers: {} }, options || {});
    opts.headers = Object.assign({}, authHeaders(), opts.headers || {});
    if (opts.body && typeof opts.body === "object" && !(opts.body instanceof FormData)) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    const res = await fetch(path, opts);
    const text = await res.text();
    let data;
    try {
      data = text ? JSON.parse(text) : null;
    } catch (e) {
      data = { detail: text || res.statusText };
    }
    if (!res.ok) {
      const msg = (data && data.detail) || res.statusText;
      throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
    }
    return data;
  }

  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach((k) => {
        if (k === "className") node.className = attrs[k];
        else if (k === "text") node.textContent = attrs[k];
        else if (k.startsWith("on") && typeof attrs[k] === "function") {
          node.addEventListener(k.slice(2).toLowerCase(), attrs[k]);
        } else node.setAttribute(k, attrs[k]);
      });
    }
    (children || []).forEach((c) => {
      if (typeof c === "string") node.appendChild(document.createTextNode(c));
      else if (c) node.appendChild(c);
    });
    return node;
  }

  function flash(container, message, kind) {
    if (!container) return;
    container.innerHTML = "";
    container.appendChild(el("div", { className: "flash " + (kind || "err"), text: message }));
  }

  function renderTable(columns, rows) {
    const table = el("table", { className: "data" });
    const thead = el("thead");
    const hr = el("tr");
    columns.forEach((c) => hr.appendChild(el("th", { text: c.label })));
    thead.appendChild(hr);
    table.appendChild(thead);
    const tbody = el("tbody");
    rows.forEach((row) => {
      const tr = el("tr");
      columns.forEach((c) => {
        const val = typeof c.render === "function" ? c.render(row) : row[c.key];
        if (val instanceof Node) tr.appendChild(el("td", {}, [val]));
        else tr.appendChild(el("td", { text: val == null ? "" : String(val) }));
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    return table;
  }

  function todayISO() {
    const d = new Date();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return d.getFullYear() + "-" + m + "-" + day;
  }

  function gateBadge(green, text) {
    return el("span", { className: "badge " + (green ? "gate-green" : "gate-red"), text });
  }

  function paintUserBar() {
    const bar = document.getElementById("userbar");
    if (!bar) return;
    let user = {};
    try {
      user = JSON.parse(localStorage.getItem(USER_KEY) || "{}");
    } catch (e) {
      user = {};
    }
    bar.textContent = user.display ? user.display + "（" + user.role_code + "）" : "";
    const logout = document.getElementById("logout-btn");
    if (logout) logout.addEventListener("click", clearSession);
  }

  function paintStepbar(steps, counts) {
    const host = document.getElementById("stepbar");
    if (!host || !steps) return;
    host.innerHTML = "";
    steps.forEach((s, i) => {
      const cnt = counts && counts[i] != null ? counts[i] : 0;
      const done = cnt > 0;
      host.appendChild(
        el("div", { className: "step" + (done ? " done" : "") }, [
          el("strong", { text: s.label }),
          el("span", { text: s.hint + " · " + cnt }),
        ])
      );
    });
  }

  async function loadMetaStepbar() {
    try {
      const meta = await api("/api/meta");
      const dash = await api("/api/dashboard");
      const counts = (dash.pipeline || []).map((p) => p.count);
      paintStepbar(meta.process_steps, counts);
    } catch (e) {
      /* 首页可忽略 */
    }
  }

  async function loginPage() {
    const form = document.getElementById("login-form");
    const err = document.getElementById("login-err");
    if (!form) return;
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const fd = new FormData(form);
      try {
        const data = await api("/api/login", {
          method: "POST",
          body: {
            login_name: fd.get("login_name"),
            password: fd.get("password"),
          },
        });
        saveSession(data);
        window.location.href = "/index.html";
      } catch (e) {
        flash(err, e.message, "err");
      }
    });
  }

  async function dashboardPage() {
    if (!requireAuth()) return;
    paintUserBar();
    const err = document.getElementById("dash-err");
    const kpi = document.getElementById("kpi-grid");
    const pipe = document.getElementById("pipeline-list");
    try {
      const data = await api("/api/dashboard");
      const meta = await api("/api/meta");
      paintStepbar(
        meta.process_steps,
        (data.pipeline || []).map((p) => p.count)
      );
      if (kpi) {
        kpi.innerHTML = "";
        const items = [
          ["锁定茧批", data.cocoon.locked],
          ["在煮场次", data.cook.open],
          ["封存曲线", data.denier.sealed],
          ["落丝筒管", data.bobbin.count],
          ["正式合格检", data.cohesion.formal_ok],
          ["在库丝绞", data.skein.in_stock],
        ];
        items.forEach(([label, num]) => {
          kpi.appendChild(
            el("div", { className: "kpi" }, [
              el("div", { className: "num", text: String(num) }),
              el("div", { className: "muted", text: label }),
            ])
          );
        });
      }
      const guard = document.getElementById("sr-f02-guard");
      if (guard && data.sr_f02) {
        const g = data.sr_f02;
        guard.innerHTML = "";
        guard.appendChild(
          el("div", { className: "guard-grid" }, [
            el("span", { className: "guard-item", text: "编号 " + g.case_id }),
            el("span", { className: "guard-item", text: "事故口径 " + g.incident }),
            el("span", { className: "guard-item" }, [
              document.createTextNode("互斥闸 "),
              el("b", { text: g.gate }),
            ]),
            el("span", { className: "guard-item" }, [
              document.createTextNode("缺章拦截 "),
              el("b", { text: String(g.blocked) }),
            ]),
            el("span", { className: "guard-item" }, [
              document.createTextNode("闸内出证 "),
              el("b", { text: String(g.gate_issued) }),
            ]),
            el("span", { className: "guard-item" }, [
              document.createTextNode("争用落败 "),
              el("b", { text: String(g.gate_lost) }),
            ]),
          ])
        );
      }
      if (pipe) {
        pipe.innerHTML = "";
        (data.pipeline || []).forEach((p) => {
          pipe.appendChild(
            el("div", { className: "card" }, [
              el("h3", { text: p.label + " · " + p.count }),
              el("p", { className: "muted", text: p.hint }),
            ])
          );
        });
      }
    } catch (e) {
      flash(err, e.message, "err");
    }
  }

  async function cocoonPage() {
    if (!requireAuth()) return;
    paintUserBar();
    loadMetaStepbar();
    const list = document.getElementById("batch-list");
    const err = document.getElementById("page-err");
    const form = document.getElementById("batch-form");
    async function reload() {
      try {
        const rows = await api("/api/batches");
        if (list) {
          list.innerHTML = "";
          list.appendChild(
            renderTable(
              [
                { key: "batch_code", label: "批号" },
                { key: "sort_grade", label: "分级" },
                { key: "net_kg", label: "净重kg" },
                {
                  key: "locked",
                  label: "锁定",
                  render: (r) => (r.locked ? "已锁" : "未锁"),
                },
              ],
              rows
            )
          );
        }
      } catch (e) {
        flash(err, e.message, "err");
      }
    }
    if (form) {
      form.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const fd = new FormData(form);
        try {
          await api("/api/batches", {
            method: "POST",
            body: {
              batch_code: fd.get("batch_code"),
              origin_hall: fd.get("origin_hall"),
              gross_kg: parseFloat(fd.get("gross_kg")),
              net_kg: parseFloat(fd.get("net_kg")),
              note: fd.get("note") || "",
            },
          });
          form.reset();
          reload();
        } catch (e) {
          flash(err, e.message, "err");
        }
      });
    }
    const lockForm = document.getElementById("lock-form");
    if (lockForm) {
      lockForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const id = parseInt(new FormData(lockForm).get("batch_id"), 10);
        try {
          await api("/api/batches/" + id + "/lock", { method: "POST" });
          reload();
        } catch (e) {
          flash(err, e.message, "err");
        }
      });
    }
    reload();
  }

  async function cookPage() {
    if (!requireAuth()) return;
    paintUserBar();
    loadMetaStepbar();
    const err = document.getElementById("page-err");
    const list = document.getElementById("cook-list");
    const form = document.getElementById("cook-form");
    async function reload() {
      try {
        const rows = await api("/api/cook-sessions");
        if (list) {
          list.innerHTML = "";
          list.appendChild(
            renderTable(
              [
                { key: "session_code", label: "场次" },
                { key: "batch_code", label: "茧批" },
                { key: "bath_lane", label: "槽列" },
                {
                  key: "closed",
                  label: "状态",
                  render: (r) => (r.closed ? "已收锅" : "煮茧中"),
                },
              ],
              rows
            )
          );
        }
      } catch (e) {
        flash(err, e.message, "err");
      }
    }
    if (form) {
      form.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const fd = new FormData(form);
        try {
          await api("/api/cook-sessions", {
            method: "POST",
            body: {
              session_code: fd.get("session_code"),
              batch_id: parseInt(fd.get("batch_id"), 10),
              bath_lane: fd.get("bath_lane"),
              target_cycles: parseInt(fd.get("target_cycles") || "3", 10),
              note: fd.get("note") || "",
            },
          });
          reload();
        } catch (e) {
          flash(err, e.message, "err");
        }
      });
    }
    reload();
  }

  async function denierPage() {
    if (!requireAuth()) return;
    paintUserBar();
    loadMetaStepbar();
    const err = document.getElementById("page-err");
    const list = document.getElementById("curve-list");
    const book = document.getElementById("seal-book-list");
    const shiftCode = document.getElementById("denier-shift-code");
    const shiftDay = document.getElementById("denier-shift-day");
    if (shiftDay && !shiftDay.value) shiftDay.value = todayISO();

    function shiftPayload() {
      return {
        shift_code: shiftCode ? shiftCode.value : "乙班",
        shift_day: shiftDay && shiftDay.value ? shiftDay.value : todayISO(),
      };
    }

    async function reloadBook() {
      if (!book) return;
      try {
        const data = await api("/api/seal-book?" + new URLSearchParams(shiftPayload()));
        book.innerHTML = "";
        const summary = el("div", { className: "guard-grid", style: "margin:6px 0 12px;" });
        (data.curves || []).slice(0, 12).forEach((c) => {
          summary.appendChild(
            el("span", { className: "guard-item" }, [
              document.createTextNode(c.curve_code + " · "),
              el("b", { text: c.complete ? "拓印齐套" : c.state }),
            ])
          );
        });
        book.appendChild(summary);
        book.appendChild(
          renderTable(
            [
              { key: "stamp_code", label: "拓印号" },
              { key: "curve_code", label: "曲线" },
              { key: "session_code", label: "釜次" },
              { key: "stamp_role", label: "章位" },
              { key: "shift_code", label: "班别" },
              { key: "seal_day", label: "当日" },
              { key: "actor", label: "登记人" },
              { key: "rubbed_at", label: "时间" },
            ],
            data.rows || []
          )
        );
      } catch (e) {
        flash(err, e.message, "err");
      }
    }

    async function reloadCurves() {
      try {
        const rows = await api("/api/curves");
        if (list) {
          list.innerHTML = "";
          const table = el("table", { className: "data" });
          const thead = el("thead");
          const hr = el("tr");
          ["曲线号", "均纤", "不匀%", "封存状态", "拓印数", "操作"].forEach((h) =>
            hr.appendChild(el("th", { text: h }))
          );
          thead.appendChild(hr);
          table.appendChild(thead);
          const tbody = el("tbody");
          rows.forEach((r) => {
            const tr = el("tr");
            tr.appendChild(el("td", { text: r.curve_code }));
            tr.appendChild(el("td", { text: String(r.avg_denier) }));
            tr.appendChild(el("td", { text: String(r.cv_pct) }));
            tr.appendChild(
              el("td", {}, [gateBadge(!!r.sealed, r.sealed ? "已封存·有章" : "草稿·缺封存章")])
            );
            tr.appendChild(el("td", { text: String(r.rubbing_count || 0) }));
            const tdAct = el("td");
            if (!r.sealed) {
              const btn = el("button", {
                className: "btn curve-action",
                type: "button",
                text: "封存并落拓印",
              });
              btn.addEventListener("click", async () => {
                btn.disabled = true;
                try {
                  await api("/api/curves/" + r.id + "/seal", {
                    method: "POST",
                    body: shiftPayload(),
                  });
                  flash(err, "曲线 " + r.curve_code + " 已封存并登记本班当日封存拓印", "ok");
                  await Promise.all([reloadCurves(), reloadBook()]);
                } catch (e) {
                  btn.disabled = false;
                  flash(err, e.message, "err");
                }
              });
              tdAct.appendChild(btn);
            } else {
              tdAct.appendChild(el("span", { className: "muted", text: "拓印已入簿" }));
            }
            tr.appendChild(tdAct);
            tbody.appendChild(tr);
          });
          table.appendChild(tbody);
          list.appendChild(table);
        }
      } catch (e) {
        flash(err, e.message, "err");
      }
    }

    const form = document.getElementById("curve-form");
    if (form) {
      form.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const fd = new FormData(form);
        try {
          await api("/api/curves", {
            method: "POST",
            body: {
              curve_code: fd.get("curve_code"),
              session_id: parseInt(fd.get("session_id"), 10),
              spindle_lane: fd.get("spindle_lane"),
              as_shadow: fd.get("as_shadow") === "1",
            },
          });
          form.reset();
          reloadCurves();
        } catch (e) {
          flash(err, e.message, "err");
        }
      });
    }
    const rubForm = document.getElementById("rubbing-form");
    if (rubForm) {
      const dayInput = rubForm.querySelector('[name="shift_day"]');
      if (dayInput && !dayInput.value) dayInput.value = todayISO();
      rubForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const fd = new FormData(rubForm);
        try {
          await api(
            "/api/curves/" + parseInt(fd.get("curve_id"), 10) + "/rubbings",
            {
              method: "POST",
              body: {
                stamp_role: fd.get("stamp_role"),
                shift_code: fd.get("shift_code") || "乙班",
                shift_day: fd.get("shift_day") || todayISO(),
                stamp_code: fd.get("stamp_code") || "",
              },
            }
          );
          rubForm.reset();
          if (dayInput) dayInput.value = todayISO();
          flash(err, "拓印已登记入封存拓印簿", "ok");
          reloadBook();
          reloadCurves();
        } catch (e) {
          flash(err, e.message, "err");
        }
      });
    }
    reloadCurves();
    reloadBook();
  }

  async function skeinPage() {
    if (!requireAuth()) return;
    paintUserBar();
    loadMetaStepbar();
    const err = document.getElementById("page-err");
    const lots = document.getElementById("lot-list");
    const ships = document.getElementById("ship-list");
    const gateList = document.getElementById("cert-gate-list");

    async function reloadGate() {
      if (!gateList) return;
      try {
        // 乙侧分栏：只读服务端出证核验投影，缺封存章映红、齐套正式合格才映绿。
        const board = await api("/api/skein-shipping-board");
        gateList.innerHTML = "";
        const legend = el("p", { className: "muted" }, [
          document.createTextNode("图例："),
          gateBadge(true, "可出证"),
          document.createTextNode(" 齐套·正式·合格　"),
          gateBadge(false, "拦截·缺封存章 / 影子检证"),
          document.createTextNode(" 红牌不得发运；写口闸「" + (board.gate || "抱合出证闸") + "」在后端事务内拦截。"),
        ]);
        gateList.appendChild(legend);
        if (!board.rows || !board.rows.length) {
          gateList.appendChild(el("p", { className: "muted", text: "暂无抱合检证记录；缺封存章却出合证的尝试会被写口闸拒绝并留痕。" }));
          return;
        }
        gateList.appendChild(
          renderTable(
            [
              { key: "check_code", label: "检证号" },
              { key: "curve_code", label: "纤度曲线" },
              {
                key: "shift",
                label: "班/当日",
                render: (r) => (r.shift_code || "") + " / " + (r.shift_day || ""),
              },
              {
                key: "formal",
                label: "性质",
                render: (r) => (r.is_shadow ? "影子检证" : r.formal ? "正式合证" : "非正式"),
              },
              {
                key: "qualified",
                label: "合格",
                render: (r) => (r.qualified ? "合格" : "不合格"),
              },
              { key: "cert_state", label: "封存拓印" },
              {
                key: "verdict",
                label: "发运判定",
                render: (r) => gateBadge(!!r.shipping_cert_green, r.verdict),
              },
              {
                key: "reason",
                label: "依据",
                render: (r) => el("span", { className: "cert-reason", text: r.reason || "" }),
              },
            ],
            board.rows
          )
        );
      } catch (e) {
        flash(err, e.message, "err");
      }
    }

    async function reload() {
      try {
        const lotRows = await api("/api/skein-lots");
        const shipRows = await api("/api/ship-manifests");
        if (lots) {
          lots.innerHTML = "";
          lots.appendChild(
            renderTable(
              [
                { key: "lot_code", label: "丝绞号" },
                { key: "warehouse_slot", label: "库位" },
                { key: "remaining_m", label: "余长m" },
                { key: "status", label: "状态" },
              ],
              lotRows
            )
          );
        }
        if (ships) {
          ships.innerHTML = "";
          ships.appendChild(
            renderTable(
              [
                { key: "manifest_code", label: "运单" },
                { key: "ship_kg", label: "出库kg" },
                { key: "deducted_m", label: "扣余m" },
                { key: "remaining_m_after", label: "剩余m" },
              ],
              shipRows
            )
          );
        }
      } catch (e) {
        flash(err, e.message, "err");
      }
    }
    reloadGate();
    reload();
  }

  async function stubsPage() {
    if (!requireAuth()) return;
    paintUserBar();
    const err = document.getElementById("page-err");
    const denierBox = document.getElementById("denier-stub");
    const bathBox = document.getElementById("bath-stub");
    async function reload() {
      try {
        const d = await api("/api/stubs/denier");
        const b = await api("/api/stubs/bath");
        if (denierBox) {
          denierBox.textContent =
            "纤度仪：" + (d.linked ? "已联机" : "空桩") + "，末读 " + (d.last_denier ?? "—");
        }
        if (bathBox) {
          bathBox.textContent =
            "槽温探针：" + (b.linked ? "已联机" : "空桩") + "，末读 " + (b.last_temp_c ?? "—") + "℃";
        }
      } catch (e) {
        flash(err, e.message, "err");
      }
    }
    const dForm = document.getElementById("denier-stub-form");
    if (dForm) {
      dForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const fd = new FormData(dForm);
        try {
          await api("/api/stubs/denier", {
            method: "PATCH",
            body: {
              linked: fd.get("linked") === "1",
              last_denier: parseFloat(fd.get("last_denier")),
            },
          });
          reload();
        } catch (e) {
          flash(err, e.message, "err");
        }
      });
    }
    const bForm = document.getElementById("bath-stub-form");
    if (bForm) {
      bForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const fd = new FormData(bForm);
        try {
          await api("/api/stubs/bath", {
            method: "PATCH",
            body: {
              linked: fd.get("linked") === "1",
              last_temp_c: parseFloat(fd.get("last_temp_c")),
            },
          });
          reload();
        } catch (e) {
          flash(err, e.message, "err");
        }
      });
    }
    reload();
  }

  function markNav() {
    const path = window.location.pathname.split("/").pop() || "";
    document.querySelectorAll(".hnav a").forEach((a) => {
      const href = a.getAttribute("href") || "";
      if (href.endsWith(path)) a.classList.add("active");
    });
  }

  const page = document.body && document.body.dataset.page;
  markNav();
  if (page === "login") loginPage();
  else if (page === "dashboard") dashboardPage();
  else if (page === "cocoon") cocoonPage();
  else if (page === "cook") cookPage();
  else if (page === "denier") denierPage();
  else if (page === "skein") skeinPage();
  else if (page === "stubs") stubsPage();
})();
