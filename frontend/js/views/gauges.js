(function (global) {
  const { defineComponent, ref, onMounted, h } = Vue;

  function mmText(r) {
    // 唯一页面口径：只有规范读模型 measured=true（仪读有效且有毫米）才显示数字
    if (r && r.measured && r.wall_mm != null) return String(r.wall_mm);
    return "—";
  }

  function chronicleEventLabel(e) {
    return e.event_label || {
      measured: "测定完成",
      blank_pending: "空读挂待测",
      estimate_rejected: "估算拒绝",
      quarantined: "存量隔离",
    }[e.event_type] || e.event_type;
  }

  const GaugesView = defineComponent({
    name: "GaugesView",
    setup() {
      const rows = ref([]);
      const pending = ref([]);
      const chronicle = ref([]);
      const summary = ref({});
      const form = ref({
        sample_tube_no: "",
        kiln_slot_code: "K-A01",
        measured_mm: "", // 不再预填 1.4/1.2：空读时壁厚栏必须空着
        gauge_reading_ok: true,
      });
      const err = ref("");
      const okMsg = ref("");
      const busy = ref(false);

      async function load() {
        try {
          const a = await GlassApi.gauges.list();
          rows.value = a.items || [];
          pending.value = a.pending || [];
          summary.value = await GlassApi.gauges.summary();
          try {
            const c = await GlassApi.gauges.chronicle();
            chronicle.value = c.items || [];
          } catch (_e) {
            chronicle.value = [];
          }
        } catch (e) {
          err.value = e.message;
        }
      }

      function setGaugeState(isOk) {
        form.value.gauge_reading_ok = isOk;
        if (!isOk) {
          // 切到空读：立即清掉任何已填/借入的毫米，界面与提交都不允许带估算值
          form.value.measured_mm = "";
        }
      }

      async function submit() {
        err.value = "";
        okMsg.value = "";
        const f = form.value;
        const sample = (f.sample_tube_no || "").trim();
        const slot = (f.kiln_slot_code || "").trim();
        if (!sample) {
          err.value = "请填写样管号";
          return;
        }
        if (!slot) {
          err.value = "请填写窑位编码";
          return;
        }
        const blank = !f.gauge_reading_ok;
        // 关键：仪读为空时，无论输入框残留什么（含邻支 1.2），提交毫米一律为 null
        let measured_mm = null;
        if (!blank) {
          if (f.measured_mm === "" || f.measured_mm == null || Number.isNaN(Number(f.measured_mm))) {
            err.value = "仪读有效时必须填写实测壁厚 mm";
            return;
          }
          measured_mm = Number(f.measured_mm);
        }
        busy.value = true;
        try {
          const res = await GlassApi.gauges.create({
            sample_tube_no: sample,
            kiln_slot_code: slot,
            measured_mm: measured_mm,
            gauge_reading_ok: !!f.gauge_reading_ok,
          });
          if (res && res.state === "pending") {
            okMsg.value = "空读已挂影子待测条，壁厚留空；待仪读有效后原子升正";
          } else {
            okMsg.value = "联检记录已登记（实测 " + measured_mm + " mm）";
          }
          form.value.sample_tube_no = "";
          form.value.measured_mm = "";
          form.value.gauge_reading_ok = true;
          await load();
        } catch (e) {
          err.value = e.message;
        } finally {
          busy.value = false;
        }
      }

      async function markReturn(id) {
        err.value = "";
        try {
          await GlassApi.gauges.markReturn(id);
          await load();
        } catch (e) {
          err.value = e.message;
        }
      }

      async function reconcile() {
        err.value = "";
        okMsg.value = "";
        try {
          const r = await GlassApi.gauges.reconcile();
          okMsg.value = "已隔离 " + (r.quarantined || 0) + " 条空读估算壁厚并写入编年";
          await load();
        } catch (e) {
          err.value = e.message;
        }
      }

      onMounted(load);

      function tile(lbl, num, tone) {
        return h("div", { class: "card stat-tile" + (tone ? " " + tone : "") }, [
          h("div", { class: "num" }, String(num == null ? "—" : num)),
          h("div", { class: "lbl" }, lbl),
        ]);
      }

      function mainTable() {
        return h("div", { class: "card" }, [
          h("h3", {}, "测厚册（正式壁厚）"),
          h(
            "table",
            { class: "data" },
            h("thead", {}, [
              h("tr", {}, [
                h("th", {}, "样管号"),
                h("th", {}, "窑位"),
                h("th", {}, "仪读"),
                h("th", {}, "壁厚 mm"),
                h("th", {}, "状态"),
                h("th", {}, "操作"),
              ]),
            ]),
            h(
              "tbody",
              {},
              rows.value.map(function (r) {
                return h("tr", { key: r.id, class: r.measured ? "" : "row-blank" }, [
                  h("td", {}, r.sample_tube_no),
                  h("td", {}, r.kiln_slot_code),
                  h("td", {}, r.gauge_reading_ok ? "有效" : "空读"),
                  h("td", { class: "mm-cell" }, mmText(r)),
                  h("td", {}, r.status_label || "—"),
                  h(
                    "td",
                    {},
                    !r.sample_returned
                      ? h(
                          "button",
                          { class: "secondary", onClick: function () { markReturn(r.id); } },
                          "样已回"
                        )
                      : "已回"
                  ),
                ]);
              })
            )
          ),
        ]);
      }

      function pendingCard() {
        const head = h("thead", {}, [
          h("tr", {}, [
            h("th", {}, "样管号"),
            h("th", {}, "窑位"),
            h("th", {}, "说明"),
            h("th", {}, "登记人"),
            h("th", {}, "更新时间"),
          ]),
        ]);
        const body = h(
          "tbody",
          {},
          pending.value.length
            ? pending.value.map(function (p) {
                return h("tr", { key: "p" + p.id }, [
                  h("td", {}, p.sample_tube_no),
                  h("td", {}, p.kiln_slot_code),
                  h("td", {}, p.note || "空读待复测"),
                  h("td", {}, p.reporter_id != null ? "#" + p.reporter_id : "—"),
                  h("td", {}, p.updated_at || "—"),
                ]);
              })
            : [h("tr", { key: "empty" }, [h("td", { colspan: 5 }, "暂无影子待测条（空读会挂到这里，不含任何毫米数）")])]
        );
        return h("div", { class: "card" }, [
          h("h3", {}, "影子待测条（空读挂起 · 仪读有效才原子升正）"),
          h("table", { class: "data" }, [head, body]),
        ]);
      }

      function chronicleCard() {
        const head = h("thead", {}, [
          h("tr", {}, [
            h("th", {}, "时间"),
            h("th", {}, "样管号"),
            h("th", {}, "事件"),
            h("th", {}, "毫米"),
            h("th", {}, "录入人"),
            h("th", {}, "留痕说明"),
          ]),
        ]);
        const body = h(
          "tbody",
          {},
          chronicle.value.length
            ? chronicle.value.map(function (e) {
                return h("tr", { key: "c" + e.id }, [
                  h("td", {}, e.created_at || "—"),
                  h("td", {}, e.sample_tube_no),
                  h("td", {}, chronicleEventLabel(e)),
                  h("td", {}, e.measured_mm != null ? String(e.measured_mm) : "—"),
                  h("td", {}, e.actor_name || (e.actor_id != null ? "#" + e.actor_id : "—")),
                  h("td", {}, e.reason || ""),
                ]);
              })
            : [h("tr", { key: "empty" }, [h("td", { colspan: 6 }, "编年暂无留痕")])]
        );
        return h("div", { class: "card" }, [
          h("h3", {}, "编年审计 · 毫米留痕"),
          h("table", { class: "data" }, [head, body]),
        ]);
      }

      return function render() {
        const blank = !form.value.gauge_reading_ok;
        return h("div", {}, [
          h("h2", { class: "page-title" }, "测厚联检"),
          err.value ? h("div", { class: "alert error" }, err.value) : null,
          okMsg.value ? h("div", { class: "alert ok" }, okMsg.value) : null,
          h("div", { class: "grid-3" }, [
            tile("联检完成", summary.value.completed_count, "tone-ok"),
            tile("待回样", summary.value.pending_samples),
            tile("空读次数", summary.value.bad_reads, "tone-warn"),
            tile("拦截估算", summary.value.blocked_estimates, "tone-err"),
            tile("均值壁厚 mm", summary.value.avg_wall_mm || "—"),
          ]),
          h("div", { class: "card" }, [
            h("h3", {}, "新测录入"),
            h("label", {}, "样管号"),
            h("input", {
              value: form.value.sample_tube_no,
              placeholder: "如 G-05",
              onInput: function (e) {
                form.value.sample_tube_no = e.target.value;
              },
            }),
            h("label", {}, "窑位"),
            h("input", {
              value: form.value.kiln_slot_code,
              onInput: function (e) {
                form.value.kiln_slot_code = e.target.value;
              },
            }),
            h("label", {}, "仪读状态"),
            h(
              "select",
              {
                value: form.value.gauge_reading_ok ? "1" : "0",
                onChange: function (e) {
                  setGaugeState(e.target.value === "1");
                },
              },
              [h("option", { value: "1" }, "有效读数"), h("option", { value: "0" }, "空读（屏幕空白）")]
            ),
            h("label", {}, "壁厚 mm"),
            h("input", {
              type: "number",
              step: "0.01",
              placeholder: blank ? "空读无读数，必须留空" : "实测毫米",
              disabled: blank,
              value: form.value.measured_mm,
              onInput: function (e) {
                form.value.measured_mm = e.target.value === "" ? "" : Number(e.target.value);
              },
            }),
            blank
              ? h("div", { class: "alert error", style: "margin:0.5rem 0" },
                  "空读就是没有读数：壁厚栏已锁定留空，目测值与邻支/上一支的 1.2 mm 都不能顶上。")
              : null,
            h("div", { class: "toolbar" }, [
              h("button", { onClick: submit, disabled: busy.value }, busy.value ? "登记中…" : "登记联检"),
              h("button", { class: "secondary", onClick: reconcile }, "隔离存量估算值"),
            ]),
          ]),
          mainTable(),
          pendingCard(),
          chronicleCard(),
        ]);
      };
    },
  });

  global.GlassGaugesView = GaugesView;
})(window);
